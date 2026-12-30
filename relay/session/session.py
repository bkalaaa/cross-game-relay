"""Modular host Session supporting legacy v0.1 NDJSON and v0.2/v1.0 framed protocols."""

from __future__ import annotations

import json
import math
import os
import secrets
import selectors
import socket
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

from relay.compositor.gpu_compositor import GpuShaderCompositor
from relay.compositor.registry import registered_compositor_transports, select_compositor
from relay.portal.geometry import H, W, Player, count_aperture_pixels
from relay.session.handshake import negotiate_hello, resolve_adapter_command
from relay.session.supervision import ProcessSupervisor, SocketBuffer
from relay.transport.barcode import (
    MIN_BARCODE_HEIGHT,
    MIN_BARCODE_WIDTH,
    verify_frame_barcode,
)
from relay.transport.framing import (
    ERR_FORMAT_UNSUPPORTED,
    FrameChannel,
    ProtocolError,
)
from relay.transport.registry import CPU_TRANSPORT

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_default_adapters() -> list[dict[str, Any]]:
    manifest = _REPO_ROOT / "adapters.json"
    if not manifest.exists():
        return []
    return json.loads(manifest.read_text(encoding="utf-8"))


class Session:
    """Manages adapter subprocesses, wire protocol framing, and per-frame compositing."""

    def __init__(
        self,
        width: int = W,
        height: int = H,
        out_dir: Path | None = None,
        telemetry: bool = False,
        adapters: list[dict[str, Any]] | None = None,
        protocol: str = "v0.1",
        transport: str = "cpu",
        compositor: str = "cpu",
        skip_hidden_render: bool = False,
        debug_barcode: bool = False,
        host_adapter_luid: str | None = None,
        host_device_uuid: str | None = None,
        request_depth: bool = False,
    ) -> None:
        if protocol not in ("v0.1", "v0.2", "v1.0"):
            raise ValueError(
                f"Unsupported protocol {protocol!r}; expected 'v0.1', 'v0.2', or 'v1.0'"
            )
        if transport not in ("auto", "gpu", "cpu"):
            raise ValueError(f"Unsupported transport {transport!r}; expected 'auto', 'gpu', or 'cpu'")
        if compositor not in ("auto", "gpu", "cpu"):
            raise ValueError(f"Unsupported compositor {compositor!r}; expected 'auto', 'gpu', or 'cpu'")

        self.width = int(width)
        self.height = int(height)
        self.debug_barcode = bool(debug_barcode)
        if self.debug_barcode and (
            self.width < MIN_BARCODE_WIDTH or self.height < MIN_BARCODE_HEIGHT
        ):
            raise ValueError(
                f"debug_barcode requires resolution >= {MIN_BARCODE_WIDTH}x{MIN_BARCODE_HEIGHT}, "
                f"got {self.width}x{self.height}"
            )
        self.out_dir = out_dir.resolve() if out_dir is not None else None
        self.telemetry = bool(telemetry)
        self.adapters = adapters if adapters is not None else _load_default_adapters()
        self.protocol = protocol
        self.requested_transport = transport
        self.requested_compositor = compositor
        self.skip_hidden_render = bool(skip_hidden_render)
        self.host_adapter_luid = host_adapter_luid
        self.host_device_uuid = host_device_uuid
        self.request_depth = bool(request_depth)

        self.compositor = select_compositor(
            CPU_TRANSPORT,
            width=self.width,
            height=self.height,
            compositor_mode=compositor,
        )
        self.u = self.compositor.u
        self.v = self.compositor.v

        log_dir = (self.out_dir / "logs") if self.out_dir is not None else None
        self.supervisor = ProcessSupervisor(log_dir=log_dir)
        self.links: dict[int, SocketBuffer] = {}
        self.channels: dict[int, FrameChannel] = {}
        self.negotiated: dict[int, dict[str, Any]] = {}
        self.hud_kv: dict[int, dict[str, Any]] = {}
        self._last_raw_frames: dict[int, bytes] = {}
        self._last_skipped_sides: set[int] = set()
        self.barcode_stats: dict[str, Any] = {
            "checked_frames": 0,
            "tearing_frames": 0,
            "stale_frames": 0,
            "last_results": {},
        }
        self.serial = 0
        self.scores = [0] * len(self.adapters)
        self.last_metrics: dict[str, Any] = {}
        self._last_sim_t: float | None = None

    def _is_bottom_up(self, side: int) -> bool:
        if self.protocol in ("v0.2", "v1.0"):
            origin = self.negotiated[side]["selected_features"].get("origin")
            if origin in ("top_left", "bottom_left"):
                return origin == "bottom_left"
        return bool(self.adapters[side].get("bottom_up", False))

    def launch(
        self,
        engine_binary: str = "",
        connect_timeout_s: float = 25.0,
        command_vars: dict[str, Any] | None = None,
    ) -> None:
        token = secrets.token_hex(12)
        template_vars: dict[str, Any] = {"root": _REPO_ROOT, "python": sys.executable}
        if engine_binary:
            template_vars["engine_binary"] = engine_binary
        if command_vars:
            template_vars.update(command_vars)

        try:
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                listener.settimeout(0.25)
                port = str(listener.getsockname()[1])

                for config in self.adapters:
                    cmd = resolve_adapter_command(config, template_vars=template_vars)
                    if self.protocol == "v0.1":
                        extra = [
                            port,
                            token,
                            "--width",
                            str(self.width),
                            "--height",
                            str(self.height),
                        ]
                        if self.out_dir is not None:
                            self.out_dir.mkdir(parents=True, exist_ok=True)
                            extra += ["--meta-out", str(self.out_dir / f"env_{config['id']}.json")]
                        self.supervisor.spawn(cmd + extra, adapter_id=config["id"])
                    else:
                        # v0.2+: auth token travels strictly via environment variable, never argv.
                        extra = [
                            "--port",
                            port,
                            "--width",
                            str(self.width),
                            "--height",
                            str(self.height),
                        ]
                        env = dict(os.environ)
                        env["RELAY_AUTH_TOKEN"] = token
                        env["RELAY_HOST"] = "127.0.0.1"
                        env["RELAY_PORT"] = port
                        env["RELAY_ADAPTER_ID"] = str(config["id"])
                        if self.out_dir is not None:
                            self.out_dir.mkdir(parents=True, exist_ok=True)
                            env["RELAY_META_OUT"] = str(self.out_dir / f"env_{config['id']}.json")
                        self.supervisor.spawn(cmd + extra, adapter_id=config["id"], env=env)

                deadline = time.monotonic() + connect_timeout_s
                names = [a["id"] for a in self.adapters]
                allowed_ids = set(names)
                connected_ids: set[str] = set()

                def _connected_count() -> int:
                    return len(self.links) if self.protocol == "v0.1" else len(self.channels)

                while _connected_count() < len(self.adapters):
                    dead = self.supervisor.check_alive()
                    if dead is not None:
                        idx, rc = dead
                        raise RuntimeError(
                            f"Adapter '{self.adapters[idx]['id']}' exited early during launch with code {rc}"
                        )
                    if time.monotonic() > deadline:
                        raise TimeoutError(
                            f"Timed out after {connect_timeout_s}s waiting for adapters "
                            f"({_connected_count()}/{len(self.adapters)} connected)"
                        )
                    try:
                        conn, _ = listener.accept()
                    except socket.timeout:
                        continue
                    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    conn.setblocking(False)
                    sbuf = SocketBuffer(conn)

                    if self.protocol == "v0.1":
                        try:
                            hello_raw = sbuf.read_line_blocking(timeout_s=5.0, max_len=160)
                            hello = hello_raw.decode("utf-8").split()
                        except Exception:
                            sbuf.close()
                            continue
                        if (
                            len(hello) != 2
                            or hello[0] not in names
                            or hello[1] != token
                            or names.index(hello[0]) in self.links
                        ):
                            sbuf.close()
                            continue
                        side = names.index(hello[0])
                        self.links[side] = sbuf
                    else:
                        channel = FrameChannel(sbuf)
                        try:
                            msg, _ = channel.recv_frame(timeout_s=5.0)
                        except ProtocolError as exc:
                            try:
                                channel.send_frame(
                                    {
                                        "type": "error",
                                        "code": exc.code,
                                        "fatal": True,
                                        "detail": exc.detail,
                                    },
                                    timeout_s=1.0,
                                )
                            except Exception:
                                pass
                            channel.close()
                            continue
                        except Exception:
                            channel.close()
                            continue

                        ack = negotiate_hello(
                            msg,
                            expected_token=token,
                            connected_ids=connected_ids,
                            allowed_ids=allowed_ids,
                            requested_transport=self.requested_transport,
                            host_adapter_luid=self.host_adapter_luid,
                            host_device_uuid=self.host_device_uuid,
                            available_compositors=registered_compositor_transports(),
                        )
                        try:
                            channel.send_frame(ack, timeout_s=5.0)
                        except Exception:
                            channel.close()
                            continue
                        if not ack["accepted"]:
                            channel.close()
                            continue

                        adapter_id = msg["adapter_id"]
                        side = names.index(adapter_id)
                        connected_ids.add(adapter_id)
                        self.channels[side] = channel
                        self.negotiated[side] = ack
        except BaseException:
            self.close()
            raise

    def _receive_all_frames_v01(
        self,
        timeout_s: float = 10.0,
    ) -> tuple[dict[int, bytes], dict[int, dict[str, int]], float, float, str]:
        expected_bytes = self.width * self.height * 3
        pending: dict[int, dict[str, Any]] = {
            side: {"header_done": False, "size": expected_bytes, "telemetry": {}}
            for side in self.links
        }
        raw_frames: dict[int, bytes] = {}
        adapter_tel: dict[int, dict[str, int]] = {}
        t_start = time.perf_counter_ns()
        t_first: int | None = None
        t_second: int | None = None
        straggler_side = 0

        sel = selectors.DefaultSelector()
        try:
            for side, sbuf in self.links.items():
                sel.register(sbuf.sock, selectors.EVENT_READ, data=side)

            deadline = time.monotonic() + timeout_s
            while len(raw_frames) < len(self.links):
                # Drain buffered bytearray bytes before blocking in select().
                progressed = False
                for side in list(pending.keys()):
                    if side in raw_frames:
                        continue
                    sbuf = self.links[side]
                    st = pending[side]
                    if not st["header_done"]:
                        line = sbuf.try_read_line(max_len=256)
                        if line is not None:
                            parts = line.decode("utf-8").split()
                            if len(parts) not in (3, 7):
                                raise ValueError(f"Invalid header from side {side}: {line!r}")
                            seq, score, size = int(parts[0]), int(parts[1]), int(parts[2])
                            if seq != self.serial or size != expected_bytes:
                                raise ValueError(
                                    f"Header mismatch from side {side}: {line!r} "
                                    f"(expected seq={self.serial}, size={expected_bytes})"
                                )
                            self.scores[side] = score
                            if len(parts) == 7:
                                st["telemetry"] = {
                                    "render_us": int(parts[3]),
                                    "readback_us": int(parts[4]),
                                    "convert_us": int(parts[5]),
                                    "ipc_send_us": int(parts[6]),
                                }
                            st["header_done"] = True
                            progressed = True
                    if st["header_done"]:
                        payload = sbuf.try_read_exact(expected_bytes)
                        if payload is not None:
                            now_ns = time.perf_counter_ns()
                            if t_first is None:
                                t_first = now_ns
                                straggler_side = side
                            else:
                                t_second = now_ns
                                straggler_side = side
                            raw_frames[side] = payload
                            adapter_tel[side] = st["telemetry"]
                            sel.unregister(sbuf.sock)
                            progressed = True

                if len(raw_frames) == len(self.links):
                    break
                if progressed:
                    continue

                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError(f"Timed out waiting for frame {self.serial} from adapters")
                events = sel.select(timeout=min(0.25, rem))
                if not events:
                    dead = self.supervisor.check_alive()
                    if dead is not None:
                        idx, rc = dead
                        raise RuntimeError(
                            f"Adapter '{self.adapters[idx]['id']}' crashed mid-session (rc={rc})"
                        )
                    continue
                for key, _ in events:
                    side = key.data
                    try:
                        n = self.links[side].recv_some(262144)
                    except (BlockingIOError, InterruptedError):
                        continue
                    if n == 0:
                        raise RuntimeError(f"Adapter {side} ({self.adapters[side]['id']}) disconnected")
        finally:
            sel.close()

        t_first_ns = t_first if t_first is not None else t_start
        t_second_ns = t_second if t_second is not None else t_first_ns
        host_wait_first_ms = (t_first_ns - t_start) / 1e6
        host_wait_second_ms = (t_second_ns - t_first_ns) / 1e6
        straggler_id = self.adapters[straggler_side]["id"]
        return raw_frames, adapter_tel, host_wait_first_ms, host_wait_second_ms, straggler_id

    def _receive_all_frames_v02(
        self,
        timeout_s: float = 10.0,
        expected_skip_sides: set[int] | None = None,
    ) -> tuple[
        dict[int, bytes],
        dict[int, np.ndarray],
        dict[int, dict[str, int]],
        float,
        float,
        str,
        int,
    ]:
        expected_bytes = self.width * self.height * 3
        expected_depth_bytes = self.width * self.height * 4
        skip_sides = expected_skip_sides if expected_skip_sides is not None else set()
        actual_skipped_sides: set[int] = set()
        raw_frames: dict[int, bytes] = {}
        depth_frames: dict[int, np.ndarray] = {}
        bytes_rx_by_side: dict[int, int] = {}
        adapter_tel: dict[int, dict[str, int]] = {}
        t_start = time.perf_counter_ns()
        t_first: int | None = None
        t_second: int | None = None
        straggler_side = 0

        sel = selectors.DefaultSelector()
        try:
            for side, channel in self.channels.items():
                sel.register(channel.sock, selectors.EVENT_READ, data=side)

            deadline = time.monotonic() + timeout_s
            while len(raw_frames) < len(self.channels):
                progressed = False
                for side in list(self.channels.keys()):
                    if side in raw_frames:
                        continue
                    channel = self.channels[side]
                    decoded = channel.pop_frame()
                    if decoded is None:
                        continue
                    progressed = True
                    msg, planes = decoded
                    mtype = msg.get("type")
                    if mtype == "heartbeat":
                        channel.send_frame(
                            {
                                "type": "heartbeat_ack",
                                "seq": msg.get("seq", 0),
                                "monotonic_ms": int(time.monotonic() * 1000),
                            },
                            timeout_s=1.0,
                        )
                        continue
                    if mtype == "error":
                        raise ProtocolError(
                            int(msg.get("code", ERR_FORMAT_UNSUPPORTED)),
                            str(msg.get("detail", "Adapter reported error")),
                        )
                    if mtype != "frame_resp":
                        raise ProtocolError(
                            ERR_FORMAT_UNSUPPORTED,
                            f"Unexpected message type {mtype!r} from side {side}",
                        )
                    frame_id = msg.get("frame_id")
                    if isinstance(frame_id, bool) or not isinstance(frame_id, int):
                        raise ProtocolError(
                            ERR_FORMAT_UNSUPPORTED,
                            f"Invalid frame_id {frame_id!r} from side {side}",
                        )
                    if frame_id < self.serial:
                        # Drop stale/late replies per Section 4.4.
                        continue
                    if frame_id > self.serial:
                        raise ValueError(
                            f"Future frame_id {frame_id} from side {side} (expected {self.serial})"
                        )
                    status = msg.get("status", "ok")
                    if status == "skipped":
                        if side not in skip_sides:
                            raise RuntimeError(
                                f"Adapter side {side} returned status 'skipped' when skip_render was False"
                            )
                        actual_skipped_sides.add(side)
                        bytes_rx_by_side[side] = 0
                        color_payload = self._last_raw_frames.get(side)
                        if color_payload is None:
                            color_payload = bytes(expected_bytes)
                        depth_payload = None
                    elif status != "ok":
                        raise RuntimeError(f"Adapter side {side} returned status {status!r}")
                    else:
                        inline_meta = msg.get("inline_planes") or []
                        color_payload = None
                        depth_payload = None
                        for entry, payload in zip(inline_meta, planes):
                            plane_name = entry.get("plane")
                            if plane_name == "color" and color_payload is None:
                                if entry.get("format") != "RGB8":
                                    raise ProtocolError(
                                        ERR_FORMAT_UNSUPPORTED,
                                        f"Expected RGB8 inline color plane, got {entry.get('format')!r}",
                                    )
                                color_payload = payload
                            elif plane_name == "depth" and depth_payload is None:
                                if entry.get("format") != "R32_SFLOAT":
                                    raise ProtocolError(
                                        ERR_FORMAT_UNSUPPORTED,
                                        f"Expected R32_SFLOAT inline depth plane, got {entry.get('format')!r}",
                                    )
                                if (
                                    entry.get("byte_len") != expected_depth_bytes
                                    or len(payload) != expected_depth_bytes
                                ):
                                    raise ProtocolError(
                                        ERR_FORMAT_UNSUPPORTED,
                                        f"Depth plane byte count mismatch from side {side}: "
                                        f"got {len(payload)}, expected {expected_depth_bytes}",
                                    )
                                depth_payload = payload
                        if color_payload is None:
                            if side in skip_sides:
                                actual_skipped_sides.add(side)
                                bytes_rx_by_side[side] = 0
                                color_payload = self._last_raw_frames.get(side)
                                if color_payload is None:
                                    color_payload = bytes(expected_bytes)
                            else:
                                raise ProtocolError(
                                    ERR_FORMAT_UNSUPPORTED,
                                    f"Color plane byte count mismatch from side {side}: got None, expected {expected_bytes}",
                                )
                        elif len(color_payload) != expected_bytes:
                            raise ProtocolError(
                                ERR_FORMAT_UNSUPPORTED,
                                f"Color plane byte count mismatch from side {side}: got {len(color_payload)}, expected {expected_bytes}",
                            )
                        else:
                            bytes_rx_by_side[side] = len(color_payload)
                            self._last_raw_frames[side] = color_payload

                    if depth_payload is not None:
                        bytes_rx_by_side[side] += len(depth_payload)
                        depth_arr = np.frombuffer(depth_payload, dtype=np.float32).reshape(
                            self.height, self.width
                        )
                        if self._is_bottom_up(side):
                            depth_arr = depth_arr[::-1].copy()
                        depth_frames[side] = depth_arr

                    hud = msg.get("hud_kv")
                    if isinstance(hud, dict):
                        self.hud_kv[side] = dict(hud)
                    tel = msg.get("telemetry")
                    adapter_tel[side] = dict(tel) if isinstance(tel, dict) else {}

                    now_ns = time.perf_counter_ns()
                    if t_first is None:
                        t_first = now_ns
                        straggler_side = side
                    else:
                        t_second = now_ns
                        straggler_side = side
                    raw_frames[side] = color_payload
                    sel.unregister(channel.sock)

                if len(raw_frames) == len(self.channels):
                    break
                if progressed:
                    continue

                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError(f"Timed out waiting for frame {self.serial} from adapters")
                events = sel.select(timeout=min(0.25, rem))
                if not events:
                    dead = self.supervisor.check_alive()
                    if dead is not None:
                        idx, rc = dead
                        raise RuntimeError(
                            f"Adapter '{self.adapters[idx]['id']}' crashed mid-session (rc={rc})"
                        )
                    continue
                for key, _ in events:
                    side = key.data
                    try:
                        n = self.channels[side].recv_some(262144)
                    except (BlockingIOError, InterruptedError):
                        continue
                    if n == 0:
                        raise RuntimeError(f"Adapter {side} ({self.adapters[side]['id']}) disconnected")
        finally:
            sel.close()

        self._last_skipped_sides = actual_skipped_sides
        t_first_ns = t_first if t_first is not None else t_start
        t_second_ns = t_second if t_second is not None else t_first_ns
        host_wait_first_ms = (t_first_ns - t_start) / 1e6
        host_wait_second_ms = (t_second_ns - t_first_ns) / 1e6
        straggler_id = self.adapters[straggler_side]["id"]
        bytes_rx_total = sum(bytes_rx_by_side.values())
        return (
            raw_frames,
            depth_frames,
            adapter_tel,
            host_wait_first_ms,
            host_wait_second_ms,
            straggler_id,
            bytes_rx_total,
        )

    def frame(
        self,
        p: Player,
        t: float,
        oblique_clip_planes: dict[int, list[float]] | None = None,
    ) -> Any:
        validated_clip_planes: dict[int, list[float]] = {}
        if oblique_clip_planes is not None:
            for side_key, raw_plane in oblique_clip_planes.items():
                if raw_plane is None:
                    continue
                if isinstance(raw_plane, (str, bytes, bytearray)):
                    raise ValueError(
                        f"Expected 4-float oblique clip plane for side {side_key}, got {raw_plane!r}"
                    )
                try:
                    items = list(raw_plane)
                except TypeError as exc:
                    raise ValueError(
                        f"Expected 4-float oblique clip plane for side {side_key}, got {raw_plane!r}"
                    ) from exc
                if len(items) != 4:
                    raise ValueError(
                        f"Expected 4-float oblique clip plane for side {side_key}, got {len(items)} values"
                    )
                coeffs: list[float] = []
                for val in items:
                    if isinstance(val, bool):
                        raise ValueError(
                            f"Invalid oblique clip plane coefficient for side {side_key}: {val!r}"
                        )
                    fval = float(val)
                    if not math.isfinite(fval):
                        raise ValueError(
                            f"Non-finite oblique clip plane coefficient for side {side_key}: {val!r}"
                        )
                    coeffs.append(fval)
                nx, ny, nz, _ = coeffs
                if nx * nx + ny * ny + nz * nz <= 1e-12:
                    raise ValueError(
                        f"Degenerate zero-normal oblique clip plane for side {side_key}: {coeffs!r}"
                    )
                validated_clip_planes[side_key] = coeffs

        t_frame_start = time.perf_counter_ns()
        self.serial += 1
        dt_s = 0.0 if self._last_sim_t is None else max(0.0, t - self._last_sim_t)
        self._last_sim_t = t

        skip_hidden = False
        if self.skip_hidden_render:
            aperture_est = count_aperture_pixels(
                p,
                self.width,
                self.height,
                f=self.compositor.f,
                v=self.compositor.v,
            )
            skip_hidden = aperture_est == 0

        depth_frames: dict[int, np.ndarray] = {}
        if self.protocol == "v0.1":
            self._last_skipped_sides = set()
            for side, sbuf in self.links.items():
                req = dict(id=self.serial, t=t, **p.view(side))
                if self.telemetry:
                    req["telemetry"] = True
                sbuf.send_all((json.dumps(req) + "\n").encode("utf-8"))
            t_after_dispatch = time.perf_counter_ns()
            raw_frames, adapter_tel, wait_first_ms, wait_second_ms, straggler_id = (
                self._receive_all_frames_v01()
            )
            bytes_rx_total = sum(len(b) for b in raw_frames.values())
        else:
            expected_skip_sides: set[int] = set()
            pitch = float(getattr(p, "pitch", 0.0))
            for side, channel in self.channels.items():
                view = p.view(side)
                skip_this_side = bool(skip_hidden and not view["active"])
                if skip_this_side:
                    expected_skip_sides.add(side)
                req = {
                    "type": "frame_req",
                    "frame_id": self.serial,
                    "sim_time_s": t,
                    "dt_s": dt_s,
                    "active": bool(view["active"]),
                    "skip_render": skip_this_side,
                    "camera": {
                        "x": view["x"],
                        "y": 1.6,
                        "z": view["z"],
                        "yaw": view["yaw"],
                        "pitch": pitch,
                    },
                }
                if self.request_depth:
                    req["request_depth"] = True
                if side in validated_clip_planes:
                    req["oblique_clip_plane"] = list(validated_clip_planes[side])
                if self.telemetry:
                    req["telemetry"] = True
                if self.debug_barcode:
                    req["debug_barcode"] = True
                channel.send_frame(req)
            t_after_dispatch = time.perf_counter_ns()
            (
                raw_frames,
                depth_frames,
                adapter_tel,
                wait_first_ms,
                wait_second_ms,
                straggler_id,
                bytes_rx_total,
            ) = self._receive_all_frames_v02(expected_skip_sides=expected_skip_sides)
        t_after_recv = time.perf_counter_ns()

        images: dict[int, Any] = {}
        bottom_up_by_side: dict[int, bool] = {}
        barcode_this_frame: dict[int, dict[str, Any]] = {}
        for side, raw in raw_frames.items():
            bottom_up = self._is_bottom_up(side)
            bottom_up_by_side[side] = bottom_up
            if (
                self.debug_barcode
                and self.protocol in ("v0.2", "v1.0")
                and side not in self._last_skipped_sides
            ):
                arr = np.frombuffer(raw, np.uint8).reshape(self.height, self.width, 3)
                if bottom_up:
                    arr = arr[::-1]
                res = verify_frame_barcode(arr, self.serial)
                self.barcode_stats["checked_frames"] += 1
                if res["tearing"]:
                    self.barcode_stats["tearing_frames"] += 1
                if res["stale"]:
                    self.barcode_stats["stale_frames"] += 1
                self.barcode_stats["last_results"][side] = res
                barcode_this_frame[side] = res
            images[side] = self.compositor.normalize_buffer(raw, bottom_up=bottom_up)
        t_after_flip = time.perf_counter_ns()

        z_local_m = depth_frames.get(p.side)
        if isinstance(self.compositor, GpuShaderCompositor):
            out, comp_stats = self.compositor.composite_with_stats(
                images,
                p,
                bottom_up_by_side=bottom_up_by_side,
                z_local_m=z_local_m,
            )
        else:
            out, comp_stats = self.compositor.composite(
                images,
                p,
                z_local_m=z_local_m,
            )
        t_after_composite = time.perf_counter_ns()

        surf = self.compositor.to_surface(out)
        t_after_surf = time.perf_counter_ns()

        active_sides = self.links if self.protocol == "v0.1" else self.channels
        adapter_telemetry: dict[str, dict[str, float]] = {}
        max_adapter_ms = 0.0
        for side in active_sides:
            aid = self.adapters[side]["id"]
            tel = adapter_tel.get(side, {})
            entry = {
                "render_ms": tel.get("render_us", 0) / 1000.0,
                "readback_ms": tel.get("readback_us", 0) / 1000.0,
                "convert_ms": tel.get("convert_us", 0) / 1000.0,
                "ipc_send_ms": tel.get("ipc_send_us", 0) / 1000.0,
            }
            adapter_telemetry[aid] = entry
            total = sum(entry.values())
            if total > max_adapter_ms:
                max_adapter_ms = total
        total_wait_ms = wait_first_ms + wait_second_ms

        self.last_metrics = {
            "frame_id": self.serial,
            "side": p.side,
            "aperture_px": comp_stats["aperture_px"],
            "aperture_frac": comp_stats["aperture_frac"],
            "dispatch_ms": (t_after_dispatch - t_frame_start) / 1e6,
            "adapter_telemetry": adapter_telemetry,
            "max_adapter_ms": max_adapter_ms,
            "host_wait_first_ms": wait_first_ms,
            "host_wait_second_ms": wait_second_ms,
            "ipc_overhead_ms": max(0.0, total_wait_ms - max_adapter_ms),
            "straggler_id": straggler_id,
            "bytes_rx_total": bytes_rx_total,
            "flip_ms": (t_after_flip - t_after_recv) / 1e6,
            "mask_ms": comp_stats["mask_ms"],
            "copy_blend_ms": comp_stats["copy_blend_ms"],
            "facade_trim_ms": comp_stats["facade_trim_ms"],
            "surf_ms": (t_after_surf - t_after_composite) / 1e6,
            "t_frame_start_ns": t_frame_start,
            "has_depth": bool(depth_frames),
        }
        if self.debug_barcode:
            self.last_metrics["barcode"] = barcode_this_frame
        return surf

    def close(self) -> None:
        for sbuf in self.links.values():
            sbuf.close()
        self.links.clear()
        for channel in self.channels.values():
            try:
                channel.send_frame(
                    {"type": "shutdown", "reason": "session_close"},
                    timeout_s=0.5,
                )
            except Exception:
                pass
            channel.close()
        self.channels.clear()
        self.negotiated.clear()
        self.hud_kv.clear()
        self._last_raw_frames.clear()
        self._last_skipped_sides.clear()
        close_comp = getattr(self.compositor, "close", None)
        if callable(close_comp):
            close_comp()
        self.supervisor.close()
