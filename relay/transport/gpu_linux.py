"""Linux DMA-BUF / AF_UNIX SCM_RIGHTS shared-surface transport channel."""

from __future__ import annotations

import json
import os
import shutil
import socket
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from relay.transport.framing import ERR_FORMAT_UNSUPPORTED, ProtocolError
from relay.transport.handles import recv_fds_unix, send_fds_unix
from relay.transport.ring import (
    DEFAULT_FRAME_TIMEOUT_MS,
    SharedSurfaceDesc,
    SlotHandle,
    SurfaceRing,
)


def _close_fd_quietly(fd: int) -> None:
    try:
        os.close(fd)
    except OSError:
        pass


class LinuxDmaBufChannel:
    """Host-side Linux DMA-BUF ring channel transferring FDs via AF_UNIX SCM_RIGHTS.

    Enforces ``sync_kind == "binary_semaphore_pair"`` per Section 4.3 (standard
    Linux OpenGL ``GL_EXT_semaphore_fd`` cannot import Vulkan timeline semaphores).
    """

    def __init__(
        self,
        *,
        surface_id: str,
        width: int,
        height: int,
        device_uuid: str,
        slot_fds: Sequence[int],
        write_done_fds: Sequence[int],
        read_done_fds: Sequence[int],
        drm_modifiers: Sequence[int | str],
        slot_count: int = 3,
        plane: str = "color",
        origin: str = "top_left",
        handoff_layout: str = "GENERAL",
        allocation_size_bytes: int | None = None,
        stride_bytes: int | None = None,
        dedicated_allocation: bool = True,
        sync_kind: str = "binary_semaphore_pair",
        frame_timeout_ms: float = DEFAULT_FRAME_TIMEOUT_MS,
        socket_dir: str | Path | None = None,
        close_fn: Callable[[int], None] | None = None,
    ) -> None:
        if sync_kind != "binary_semaphore_pair":
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Linux DMA-BUF channel requires sync_kind='binary_semaphore_pair', got {sync_kind!r}",
            )
        if slot_count < 1:
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"slot_count must be >= 1, got {slot_count}")
        if len(slot_fds) != slot_count:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Expected {slot_count} slot_fds, got {len(slot_fds)}",
            )
        if len(write_done_fds) != slot_count or len(read_done_fds) != slot_count:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Expected {slot_count} write_done_fds and {slot_count} read_done_fds",
            )
        if len(drm_modifiers) != slot_count:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Expected {slot_count} drm_modifiers, got {len(drm_modifiers)}",
            )
        if frame_timeout_ms <= 0:
            raise ValueError(f"frame_timeout_ms must be > 0, got {frame_timeout_ms!r}")

        self.surface_id = str(surface_id)
        self.width = int(width)
        self.height = int(height)
        self.device_uuid = str(device_uuid)
        self.slot_count = int(slot_count)
        self.plane = str(plane)
        self.origin = str(origin)
        self.handoff_layout = str(handoff_layout)
        self.stride_bytes = int(stride_bytes) if stride_bytes is not None else self.width * 4
        self.allocation_size_bytes = (
            int(allocation_size_bytes)
            if allocation_size_bytes is not None
            else self.width * self.height * 4
        )
        self.dedicated_allocation = bool(dedicated_allocation)
        self.frame_timeout_ms = float(frame_timeout_ms)

        self._slot_fds: tuple[int, ...] = tuple(int(fd) for fd in slot_fds)
        self._write_done_fds: tuple[int, ...] = tuple(int(fd) for fd in write_done_fds)
        self._read_done_fds: tuple[int, ...] = tuple(int(fd) for fd in read_done_fds)
        self._all_fds: tuple[int, ...] = (
            *self._slot_fds,
            *self._write_done_fds,
            *self._read_done_fds,
        )
        self._fds_closed = False
        self._close_fn: Callable[[int], None] = close_fn or os.close
        self._inflight_since: dict[int, float] = {}

        if socket_dir is None:
            self._owns_socket_dir = True
            self._socket_dir = Path(tempfile.mkdtemp(prefix="relay_fd_"))
            os.chmod(self._socket_dir, 0o700)
        else:
            self._owns_socket_dir = False
            self._socket_dir = Path(socket_dir)
            self._socket_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(self._socket_dir, 0o700)
        self.socket_path: Path = self._socket_dir / f"{self.surface_id}.sock"
        self._listener: socket.socket | None = None

        write_indices = list(range(self.slot_count, self.slot_count * 2))
        read_indices = list(range(self.slot_count * 2, self.slot_count * 3))
        slots = tuple(
            SlotHandle(
                slot=i,
                fd_index=i,
                stride_bytes=self.stride_bytes,
                offset_bytes=0,
                drm_modifier=drm_modifiers[i],
            )
            for i in range(self.slot_count)
        )
        desc = SharedSurfaceDesc(
            surface_id=self.surface_id,
            plane=self.plane,
            transport="gpu_linux_dmabuf",
            adapter_luid=None,
            device_uuid=self.device_uuid,
            width=self.width,
            height=self.height,
            format="R8G8B8A8_UNORM",
            colorspace="srgb_encoded_unorm",
            origin=self.origin,
            handoff_layout=self.handoff_layout,
            allocation_size_bytes=self.allocation_size_bytes,
            dedicated_allocation=self.dedicated_allocation,
            slot_count=self.slot_count,
            slots=slots,
            sync_kind="binary_semaphore_pair",
            sync={
                "write_done_fd_indices": write_indices,
                "read_done_fd_indices": read_indices,
            },
        )
        self.ring = SurfaceRing(desc)

    def create_sideband_listener(self) -> socket.socket:
        """Create and bind a user-private AF_UNIX sideband socket for SCM_RIGHTS."""
        af_unix = getattr(socket, "AF_UNIX", None)
        if af_unix is None:
            raise NotImplementedError("AF_UNIX sideband sockets are not available on this platform")
        if self._listener is not None:
            return self._listener
        if self.socket_path.exists():
            self.socket_path.unlink()
        listener = socket.socket(af_unix, socket.SOCK_STREAM)
        try:
            listener.bind(str(self.socket_path))
            os.chmod(self.socket_path, 0o600)
            listener.listen(1)
        except BaseException:
            listener.close()
            raise
        self._listener = listener
        return listener

    def surface_init_message(self) -> dict[str, Any]:
        """Return the Section 4.2 ``surface_init`` control message dict."""
        return self.ring.desc.to_wire()

    def send_surface_bundle(self, sock: socket.socket) -> dict[str, Any]:
        """Send ``surface_init`` JSON and all ring/semaphore FDs via AF_UNIX SCM_RIGHTS."""
        msg = self.surface_init_message()
        payload = json.dumps(msg, separators=(",", ":")).encode("utf-8")
        send_fds_unix(sock, payload, list(self._all_fds))
        return msg

    @staticmethod
    def recv_surface_bundle(
        sock: socket.socket,
        *,
        max_fds: int = 32,
        bufsize: int = 65536,
    ) -> tuple[dict[str, Any], list[int]]:
        """Receive ``surface_init`` JSON and FDs over AF_UNIX SCM_RIGHTS.

        Validates the received descriptor against ``SharedSurfaceDesc`` and
        closes all received FDs if parsing or validation fails.
        """
        payload, fds = recv_fds_unix(sock, max_fds=max_fds, bufsize=bufsize)
        try:
            msg = json.loads(payload.decode("utf-8"))
            desc = SharedSurfaceDesc.from_wire(msg)
            if desc.transport != "gpu_linux_dmabuf":
                raise ProtocolError(
                    ERR_FORMAT_UNSUPPORTED,
                    f"Expected gpu_linux_dmabuf surface_init, got {desc.transport!r}",
                )
            if desc.sync_kind != "binary_semaphore_pair":
                raise ProtocolError(
                    ERR_FORMAT_UNSUPPORTED,
                    f"Expected binary_semaphore_pair sync_kind, got {desc.sync_kind!r}",
                )
            return desc.to_wire(), fds
        except BaseException:
            for fd in fds:
                _close_fd_quietly(fd)
            raise

    def begin_frame(self, frame_id: int, *, now_monotonic: float | None = None) -> int:
        """Acquire a FREE ring slot for ``frame_id`` and record its dispatch time."""
        slot = self.ring.acquire_for_write(frame_id)
        now = time.monotonic() if now_monotonic is None else float(now_monotonic)
        self._inflight_since[slot] = now
        return slot

    def commit_and_begin_read(
        self,
        slot: int,
        frame_id: int,
        write_fence_value: int,
        *,
        semaphore_ready: bool,
        now_monotonic: float | None = None,
    ) -> bool:
        """Mark ``slot`` READY and gate READING on an observed-complete semaphore.

        Elapsed time never rejects a completed semaphore: the host may reach this call late
        because it was descheduled or blocked on another peer. The caller bounds how long
        an incomplete one is polled. Returns ``False`` if a stale frame was dropped cleanly;
        quarantines ``slot`` and raises ``TimeoutError`` if the semaphore is not complete.
        """
        dispatched_at = self._inflight_since.pop(slot, None)
        if not semaphore_ready:
            now = time.monotonic() if now_monotonic is None else float(now_monotonic)
            try:
                self.ring.begin_read(slot, watchdog_ready=False)
            except TimeoutError as exc:
                if dispatched_at is None:
                    raise
                raise TimeoutError(
                    f"{exc}: semaphore not complete (value {write_fence_value}) "
                    f"{(now - dispatched_at) * 1000.0:.1f} ms after dispatch "
                    f"(budget {self.frame_timeout_ms:.0f} ms)"
                ) from exc
        if not self.ring.mark_ready(slot, frame_id, write_fence_value):
            return False
        self.ring.begin_read(slot, watchdog_ready=True)
        return True

    def release_slot(self, slot: int, release_fence_value: int) -> dict[str, Any]:
        """Transition ``slot`` READING -> FREE and return the ``slot_release`` message."""
        self._inflight_since.pop(slot, None)
        return self.ring.release_after_submit(slot, release_fence_value)

    def quarantine(self, slot: int) -> None:
        """Quarantine an in-flight slot and mark the ring faulted/sealed."""
        self._inflight_since.pop(slot, None)
        self.ring.quarantine_slot(slot)

    def close_fds(self) -> None:
        """Idempotently close all host-owned slot and semaphore FDs."""
        if self._fds_closed:
            return
        self._fds_closed = True
        first_error: Exception | None = None
        for fd in self._all_fds:
            try:
                self._close_fn(fd)
            except Exception as exc:
                if first_error is None:
                    first_error = exc
        if first_error is not None:
            raise first_error

    def teardown(self) -> None:
        """Tear down ring state, listener socket, private socket directory, and owned FDs."""
        self._inflight_since.clear()
        self.ring.teardown()
        if self._listener is not None:
            try:
                self._listener.close()
            except OSError:
                pass
            self._listener = None
        try:
            if self.socket_path.exists():
                self.socket_path.unlink()
        except OSError:
            pass
        if self._owns_socket_dir:
            shutil.rmtree(self._socket_dir, ignore_errors=True)
        self.close_fds()


__all__ = ["LinuxDmaBufChannel"]
