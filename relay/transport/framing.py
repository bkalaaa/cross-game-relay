"""Length-prefixed v0.2/v1.0 wire framing, inline planes, and single-writer channel."""

from __future__ import annotations

import json
import selectors
import socket
import struct
import threading
import time
from typing import Any

from relay.session.supervision import SocketBuffer

MAX_CONTROL_MSG = 1_048_576  # 1 MiB
MAX_INLINE_BYTES = 67_108_864  # 64 MiB
PROTOCOL_VERSION_V02 = "0.2.0"
PROTOCOL_VERSION_V10 = "1.0.0"
HELLO_TIMEOUT_S = 5.0  # From the connection to the complete hello.

_HEADER_STRUCT = struct.Struct("<I")
_HEADER_SIZE = _HEADER_STRUCT.size

# Structured error codes. docs/protocol-v1.0.md says which of them really travel on the wire.
ERR_BAD_TOKEN = 1001
ERR_VERSION_MISMATCH = 1002
ERR_FRAME_TOO_LARGE = 1003
ERR_DUPLICATE_ID = 1004
ERR_ADAPTER_MISMATCH = 2001
ERR_HANDLE_IMPORT = 2002
ERR_GPU_DEVICE_LOST = 2003
ERR_FORMAT_UNSUPPORTED = 2004
ERR_INVALID_PORTAL = 3001
ERR_CLIP_DEGENERATE = 3002
ERR_CONNECT_TIMEOUT = 4001
ERR_FRAME_TIMEOUT = 4002
ERR_HEARTBEAT_LOST = 4003
ERR_HANDOFF_NACK = 5001
ERR_RESERVATION_EXPIRED = 5002
ERR_INPUT_EPOCH_STALE = 5003


class ProtocolError(Exception):
    """Structured wire-protocol error carrying numeric code and detail."""

    def __init__(self, code: int, detail: str) -> None:
        self.code = int(code)
        self.detail = str(detail)
        super().__init__(f"[{self.code}] {self.detail}")


class PeerError(ProtocolError, RuntimeError):
    """An adapter broke the protocol during a session, or reported an error itself."""


class PeerTimeout(ProtocolError, TimeoutError):
    """An adapter did not answer in time."""


def _not_json(name: str) -> Any:
    raise ValueError(f"{name} is not a JSON number")


def _validate_inline_planes(
    msg: dict[str, Any],
    *,
    max_inline_bytes: int = MAX_INLINE_BYTES,
) -> list[int]:
    """Validate inline_planes metadata and return exact byte lengths in order."""
    raw_planes = msg.get("inline_planes")
    if raw_planes is None:
        return []
    if not isinstance(raw_planes, list):
        raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "inline_planes must be a list")

    lengths: list[int] = []
    total = 0
    for idx, entry in enumerate(raw_planes):
        if not isinstance(entry, dict):
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"inline_planes[{idx}] must be an object",
            )
        plane = entry.get("plane")
        fmt = entry.get("format")
        byte_len = entry.get("byte_len")
        if not isinstance(plane, str) or not plane:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"inline_planes[{idx}].plane must be a non-empty string",
            )
        if not isinstance(fmt, str) or not fmt:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"inline_planes[{idx}].format must be a non-empty string",
            )
        if isinstance(byte_len, bool) or not isinstance(byte_len, int) or byte_len < 0:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"inline_planes[{idx}].byte_len must be a non-negative integer",
            )
        if byte_len > max_inline_bytes or total > max_inline_bytes - byte_len:
            raise ProtocolError(
                ERR_FRAME_TOO_LARGE,
                f"inline_planes total bytes exceed MAX_INLINE_BYTES ({max_inline_bytes})",
            )
        total += byte_len
        lengths.append(byte_len)
    return lengths


def encode_frame(
    msg: dict[str, Any],
    inline_payloads: list[bytes] | None = None,
    *,
    max_control_msg: int = MAX_CONTROL_MSG,
    max_inline_bytes: int = MAX_INLINE_BYTES,
) -> bytes:
    """Serialize a control message dict and optional raw inline plane payloads."""
    if not isinstance(msg, dict):
        raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "Control message must be a JSON object")

    declared_lengths = _validate_inline_planes(msg, max_inline_bytes=max_inline_bytes)
    payloads = list(inline_payloads) if inline_payloads is not None else []
    if len(payloads) != len(declared_lengths):
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            f"inline_payloads count ({len(payloads)}) does not match inline_planes ({len(declared_lengths)})",
        )

    normalized: list[bytes] = []
    total_inline = 0
    for idx, (expected_len, raw) in enumerate(zip(declared_lengths, payloads)):
        if not isinstance(raw, (bytes, bytearray, memoryview)):
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"inline_payloads[{idx}] must be bytes-like",
            )
        chunk = bytes(raw)
        if len(chunk) != expected_len:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"inline_payloads[{idx}] length ({len(chunk)}) != declared byte_len ({expected_len})",
            )
        if len(chunk) > max_inline_bytes or total_inline > max_inline_bytes - len(chunk):
            raise ProtocolError(
                ERR_FRAME_TOO_LARGE,
                f"inline_payloads total bytes exceed MAX_INLINE_BYTES ({max_inline_bytes})",
            )
        total_inline += len(chunk)
        normalized.append(chunk)

    try:
        json_bytes = json.dumps(
            msg,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"Failed to encode JSON control message: {exc}") from exc

    json_len = len(json_bytes)
    if json_len == 0 or json_len > max_control_msg:
        raise ProtocolError(
            ERR_FRAME_TOO_LARGE,
            f"Control JSON length {json_len} out of bounds (1..{max_control_msg})",
        )

    header = _HEADER_STRUCT.pack(json_len)
    if not normalized:
        return header + json_bytes
    return header + json_bytes + b"".join(normalized)


class FrameDecoder:
    """Incremental non-blocking state machine decoding v0.2 framed messages."""

    _STATE_HEADER = 0
    _STATE_JSON = 1
    _STATE_PLANES = 2

    def __init__(
        self,
        *,
        max_control_msg: int = MAX_CONTROL_MSG,
        max_inline_bytes: int = MAX_INLINE_BYTES,
    ) -> None:
        self.max_control_msg = int(max_control_msg)
        self.max_inline_bytes = int(max_inline_bytes)
        self._buf = bytearray()
        self._state = self._STATE_HEADER
        self._payload_len = 0
        self._pending_msg: dict[str, Any] | None = None
        # The planes of that message, and how much of them has arrived. Their bytes go straight into
        # their own buffers: a picture of some megabytes is not collected first and copied out later.
        self._planes: list[bytearray] = []
        self._plane_index = 0
        self._plane_filled = 0
        self._error: ProtocolError | None = None

    @property
    def buffered_bytes(self) -> int:
        return len(self._buf) + sum(map(len, self._planes[: self._plane_index])) + self._plane_filled

    @property
    def mid_frame(self) -> bool:
        """True if a partly received frame is held. Only meaningful after ``pop_frame()`` returned None."""
        return self._state != self._STATE_HEADER or bool(self._buf)

    def feed(self, chunk: bytes | bytearray | memoryview) -> None:
        if self._error is not None:
            return
        rest = memoryview(chunk)
        while len(rest) and (room := self.writable()) is not None:
            n = min(len(room), len(rest))
            room[:n] = rest[:n]
            self.wrote(n)
            rest = rest[n:]
        if len(rest):
            self._buf.extend(rest)

    def writable(self) -> memoryview | None:
        """Where the next received bytes belong, if they are part of a plane. Report them with ``wrote``."""
        if self._error is not None or self._plane_index == len(self._planes):
            return None
        return memoryview(self._planes[self._plane_index])[self._plane_filled :]

    def wrote(self, count: int) -> None:
        """Note that ``count`` bytes were written to the start of ``writable()``."""
        self._plane_filled += count
        self._skip_full_planes()

    def _skip_full_planes(self) -> None:
        while self._plane_index < len(self._planes) and self._plane_filled == len(self._planes[self._plane_index]):
            self._plane_index += 1
            self._plane_filled = 0

    def _fail(self, err: ProtocolError) -> ProtocolError:
        self._error = err
        self._buf.clear()
        self._pending_msg = None
        self._planes = []
        self._plane_index = self._plane_filled = 0
        return err

    def pop_frame(self) -> tuple[dict[str, Any], list[bytes | bytearray]] | None:
        """Return the next decoded (msg, inline_planes) tuple, or None if incomplete."""
        if self._error is not None:
            raise self._error

        while True:
            if self._state == self._STATE_HEADER:
                if len(self._buf) < _HEADER_SIZE:
                    return None
                (payload_len,) = _HEADER_STRUCT.unpack_from(self._buf, 0)
                if payload_len == 0 or payload_len > self.max_control_msg:
                    raise self._fail(
                        ProtocolError(
                            ERR_FRAME_TOO_LARGE,
                            f"Control frame length {payload_len} out of bounds (1..{self.max_control_msg})",
                        )
                    )
                del self._buf[:_HEADER_SIZE]
                self._payload_len = payload_len
                self._state = self._STATE_JSON

            if self._state == self._STATE_JSON:
                if len(self._buf) < self._payload_len:
                    return None
                raw_json = bytes(self._buf[: self._payload_len])
                del self._buf[: self._payload_len]
                try:
                    text = raw_json.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise self._fail(
                        ProtocolError(ERR_FORMAT_UNSUPPORTED, f"Invalid UTF-8 in control frame: {exc}")
                    ) from exc
                try:
                    msg = json.loads(text, parse_constant=_not_json)
                # ValueError is also raised for an integer of thousands of digits, RecursionError for deep nesting.
                except (ValueError, RecursionError) as exc:
                    raise self._fail(
                        ProtocolError(ERR_FORMAT_UNSUPPORTED, f"Invalid JSON in control frame: {exc}")
                    ) from exc
                if not isinstance(msg, dict):
                    raise self._fail(
                        ProtocolError(ERR_FORMAT_UNSUPPORTED, "Control frame JSON root must be an object")
                    )
                try:
                    plane_lengths = _validate_inline_planes(
                        msg,
                        max_inline_bytes=self.max_inline_bytes,
                    )
                except ProtocolError as exc:
                    raise self._fail(exc) from exc

                self._payload_len = 0
                if not plane_lengths:
                    self._state = self._STATE_HEADER
                    return msg, []
                self._pending_msg = msg
                self._planes = [bytearray(length) for length in plane_lengths]
                self._plane_index = self._plane_filled = 0
                self._skip_full_planes()
                self._state = self._STATE_PLANES
                early, self._buf = self._buf, bytearray()
                self.feed(early)

            if self._state == self._STATE_PLANES:
                if self._plane_index < len(self._planes):
                    return None
                msg, planes = self._pending_msg, self._planes
                self._pending_msg = None
                self._planes = []
                self._plane_index = self._plane_filled = 0
                self._state = self._STATE_HEADER
                assert msg is not None
                return msg, planes


class FrameChannel:
    """Thread-safe single-writer v0.2 framed socket channel over SocketBuffer."""

    def __init__(
        self,
        sbuf: SocketBuffer,
        *,
        max_control_msg: int = MAX_CONTROL_MSG,
        max_inline_bytes: int = MAX_INLINE_BYTES,
    ) -> None:
        self.sbuf = sbuf
        self.decoder = FrameDecoder(
            max_control_msg=max_control_msg,
            max_inline_bytes=max_inline_bytes,
        )
        self._write_lock = threading.Lock()
        if self.sbuf.buf:
            self.decoder.feed(bytes(self.sbuf.buf))
            self.sbuf.buf.clear()

    @property
    def sock(self) -> socket.socket:
        return self.sbuf.sock

    def send_frame(
        self,
        msg: dict[str, Any],
        inline_payloads: list[bytes] | None = None,
        timeout_s: float = 5.0,
    ) -> None:
        """Atomically encode and transmit a control message and inline planes."""
        data = encode_frame(
            msg,
            inline_payloads,
            max_control_msg=self.decoder.max_control_msg,
            max_inline_bytes=self.decoder.max_inline_bytes,
        )
        with self._write_lock:
            self.sbuf.send_all(data, timeout_s=timeout_s)

    def send_error(self, exc: ProtocolError) -> None:
        """Tell the peer why the connection is about to be closed. Never raises."""
        try:
            self.send_frame(
                {"type": "error", "code": exc.code, "fatal": True, "detail": exc.detail[:500]},
                timeout_s=1.0,
            )
        except Exception:
            pass

    def recv_some(self, max_bytes: int = 262144) -> int:
        """Read available raw socket bytes directly into the incremental decoder."""
        room = self.decoder.writable()
        if room is not None:
            n = self.sbuf.sock.recv_into(room[:max_bytes])
            self.decoder.wrote(n)
            return n
        chunk = self.sbuf.sock.recv(max_bytes)
        if not chunk:
            return 0
        self.decoder.feed(chunk)
        return len(chunk)

    def pop_frame(self) -> tuple[dict[str, Any], list[bytes | bytearray]] | None:
        return self.decoder.pop_frame()

    def recv_frame(
        self,
        timeout_s: float = 5.0,
        max_chunk: int = 262144,
    ) -> tuple[dict[str, Any], list[bytes | bytearray]]:
        """Read until a complete frame is decoded using selectors (no makefile)."""
        frame = self.pop_frame()
        if frame is not None:
            return frame

        deadline = time.monotonic() + timeout_s
        sel = selectors.DefaultSelector()
        try:
            sel.register(self.sbuf.sock, selectors.EVENT_READ)
            while True:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError(f"Timed out waiting for framed message after {timeout_s}s")
                events = sel.select(timeout=min(0.25, rem))
                if not events:
                    continue
                try:
                    n = self.recv_some(max_chunk)
                except (BlockingIOError, InterruptedError):
                    continue
                if n == 0:
                    raise EOFError("Socket closed while reading framed message")
                frame = self.pop_frame()
                if frame is not None:
                    return frame
        finally:
            sel.close()

    def close(self) -> None:
        self.sbuf.close()
