"""Windows NT shared-surface transport channel and DXGI primary AdapterLuid query."""

from __future__ import annotations

import ctypes
import sys
import time
import uuid
from typing import Any, Callable, Sequence

from relay.transport.framing import ERR_FORMAT_UNSUPPORTED, ProtocolError
from relay.transport.handles import close_win32_handle, duplicate_handle_to_child
from relay.transport.ring import (
    DEPTH_FORMAT,
    DEFAULT_FRAME_TIMEOUT_MS,
    SharedSurfaceDesc,
    SlotHandle,
    SurfaceRing,
)

_DXGI_ERROR_NOT_FOUND = 0x887A0002
_DXGI_ADAPTER_FLAG_SOFTWARE = 0x2


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_uint8 * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> _GUID:
        raw = uuid.UUID(text).bytes_le
        return cls.from_buffer_copy(raw)


class _LUID(ctypes.Structure):
    _fields_ = [
        ("LowPart", ctypes.c_uint32),
        ("HighPart", ctypes.c_int32),
    ]


class _DXGI_ADAPTER_DESC1(ctypes.Structure):
    _fields_ = [
        ("Description", ctypes.c_wchar * 128),
        ("VendorId", ctypes.c_uint32),
        ("DeviceId", ctypes.c_uint32),
        ("SubSysId", ctypes.c_uint32),
        ("Revision", ctypes.c_uint32),
        ("DedicatedVideoMemory", ctypes.c_size_t),
        ("DedicatedSystemMemory", ctypes.c_size_t),
        ("SharedSystemMemory", ctypes.c_size_t),
        ("AdapterLuid", _LUID),
        ("Flags", ctypes.c_uint32),
    ]


def _format_luid(high_part: int, low_part: int) -> str:
    return f"0x{high_part & 0xFFFFFFFF:08x}_0x{low_part & 0xFFFFFFFF:08x}"


def _com_vtable_fn(obj_ptr: ctypes.c_void_p, index: int, restype: Any, argtypes: list[Any]) -> Any:
    vtable = ctypes.cast(obj_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(vtable[index])


def query_dxgi_primary_adapter_luid() -> str | None:
    """Query the primary DXGI hardware adapter LUID on Windows.

    Returns ``"0x{HighPart:08x}_0x{LowPart:08x}"`` or ``None`` on non-Windows
    platforms or when DXGI enumeration fails.
    """
    if sys.platform != "win32":
        return None
    factory = ctypes.c_void_p()
    try:
        dxgi = ctypes.windll.dxgi
        create_factory = dxgi.CreateDXGIFactory1
        create_factory.argtypes = [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
        create_factory.restype = ctypes.c_long

        iid = _GUID.from_str("{770aae78-f26f-4dba-a829-253c83d1b387}")
        hr = create_factory(ctypes.byref(iid), ctypes.byref(factory))
        if hr < 0 or not factory.value:
            return None

        enum_adapters1 = _com_vtable_fn(
            factory,
            12,  # IDXGIFactory1::EnumAdapters1
            ctypes.c_long,
            [ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)],
        )

        fallback_luid: str | None = None
        index = 0
        while True:
            adapter = ctypes.c_void_p()
            hr = enum_adapters1(factory, index, ctypes.byref(adapter))
            index += 1
            if (hr & 0xFFFFFFFF) == _DXGI_ERROR_NOT_FOUND:
                break
            if hr < 0 or not adapter.value:
                break
            try:
                get_desc1 = _com_vtable_fn(
                    adapter,
                    10,  # IDXGIAdapter1::GetDesc1
                    ctypes.c_long,
                    [ctypes.POINTER(_DXGI_ADAPTER_DESC1)],
                )
                desc = _DXGI_ADAPTER_DESC1()
                if get_desc1(adapter, ctypes.byref(desc)) >= 0:
                    formatted = _format_luid(desc.AdapterLuid.HighPart, desc.AdapterLuid.LowPart)
                    if fallback_luid is None:
                        fallback_luid = formatted
                    if not (desc.Flags & _DXGI_ADAPTER_FLAG_SOFTWARE):
                        return formatted
            finally:
                release_adapter = _com_vtable_fn(adapter, 2, ctypes.c_uint32, [])
                release_adapter(adapter)
        return fallback_luid
    except Exception:
        return None
    finally:
        if factory.value:
            try:
                release_factory = _com_vtable_fn(factory, 2, ctypes.c_uint32, [])
                release_factory(factory)
            except Exception:
                pass


class Win32SharedSurfaceChannel:
    """Host-side Windows NT shared-surface ring channel with TDR-safe watchdog.

    With ``color_surface_id`` it describes the depth plane of that colour surface. Such a channel only
    hands out and closes handles: the slots and the fence are those of the colour channel.
    """

    def __init__(
        self,
        *,
        surface_id: str,
        width: int,
        height: int,
        adapter_luid: str,
        source_handles: Sequence[int],
        fence_handle: int = 0,
        slot_count: int = 3,
        plane: str = "color",
        color_surface_id: str | None = None,
        origin: str = "top_left",
        handoff_layout: str = "GENERAL",
        allocation_size_bytes: int | None = None,
        stride_bytes: int | None = None,
        dedicated_allocation: bool = True,
        frame_timeout_ms: float = DEFAULT_FRAME_TIMEOUT_MS,
        dup_fn: Callable[[int, int], int] | None = None,
        close_fn: Callable[[int], None] | None = None,
    ) -> None:
        if slot_count < 1:
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"slot_count must be >= 1, got {slot_count}")
        if len(source_handles) != slot_count:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Expected {slot_count} source_handles, got {len(source_handles)}",
            )
        if color_surface_id is not None:
            plane = "depth"
        elif not fence_handle:
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "fence_handle must be non-zero")
        if any(not h for h in source_handles):
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "All source_handles must be non-zero")
        if frame_timeout_ms <= 0:
            raise ValueError(f"frame_timeout_ms must be > 0, got {frame_timeout_ms!r}")

        self.surface_id = str(surface_id)
        self.width = int(width)
        self.height = int(height)
        self.adapter_luid = str(adapter_luid)
        self.slot_count = int(slot_count)
        self.plane = str(plane)
        self.color_surface_id = color_surface_id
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

        self._source_handles: tuple[int, ...] = tuple(int(h) for h in source_handles)
        self._source_fence_handle: int = int(fence_handle)
        self._host_handles_closed = False
        self._dup_fn: Callable[[int, int], int] = dup_fn or duplicate_handle_to_child
        self._close_fn: Callable[[int], None] = close_fn or close_win32_handle
        self._inflight_since: dict[int, float] = {}
        self.exported_handles: dict[str, Any] | None = None

        self.ring: SurfaceRing = self._build_ring(self._source_handles, self._source_fence_handle)

    def _build_ring(self, slot_handles: Sequence[int], fence_handle: int) -> SurfaceRing:
        is_depth = self.color_surface_id is not None
        slots = tuple(
            SlotHandle(
                slot=i,
                handle=f"0x{int(h):08X}",
                stride_bytes=self.stride_bytes,
                offset_bytes=0,
                drm_modifier=None,
            )
            for i, h in enumerate(slot_handles)
        )
        desc = SharedSurfaceDesc(
            surface_id=self.surface_id,
            plane=self.plane,
            transport="gpu_win32_nt",
            adapter_luid=self.adapter_luid,
            device_uuid=None,
            width=self.width,
            height=self.height,
            format=DEPTH_FORMAT if is_depth else "R8G8B8A8_UNORM",
            colorspace="none" if is_depth else "srgb_encoded_unorm",
            origin=self.origin,
            handoff_layout=self.handoff_layout,
            allocation_size_bytes=self.allocation_size_bytes,
            dedicated_allocation=self.dedicated_allocation,
            slot_count=self.slot_count,
            slots=slots,
            sync_kind="d3d12_fence",
            sync={} if is_depth else {"fence_handle": f"0x{int(fence_handle):08X}"},
            color_surface_id=self.color_surface_id,
        )
        return SurfaceRing(desc)

    def export_to_child(self, child_pid: int) -> dict[str, Any]:
        """Duplicate ring texture handles and fence handle into ``child_pid``.

        Source handles remain open in the host until ``close_host_handles()`` is
        called after GPU import completes (never uses ``DUPLICATE_CLOSE_SOURCE``).
        """
        if self._host_handles_closed:
            raise RuntimeError(f"Host handles for surface {self.surface_id!r} are already closed")
        dup_slots = [self._dup_fn(h, int(child_pid)) for h in self._source_handles]
        fence = self._source_fence_handle
        dup_fence = self._dup_fn(fence, int(child_pid)) if fence else 0
        self.exported_handles = {
            "child_pid": int(child_pid),
            "slots": tuple(dup_slots),
            "fence": dup_fence,
        }
        self._inflight_since.clear()
        self.ring = self._build_ring(dup_slots, dup_fence)
        return self.surface_init_message()

    def surface_init_message(self) -> dict[str, Any]:
        """Return the Section 4.2 ``surface_init`` control message dict."""
        return self.ring.desc.to_wire()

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
        fence_completed: bool,
        now_monotonic: float | None = None,
    ) -> bool:
        """Mark ``slot`` READY and gate READING on an observed-complete fence.

        Elapsed time never rejects a completed fence: the host may reach this call late
        because it was descheduled or blocked on another peer. The caller bounds how long
        an incomplete one is polled. Returns ``False`` if a stale frame was dropped cleanly;
        quarantines ``slot`` and raises ``TimeoutError`` if the fence is not complete.
        """
        dispatched_at = self._inflight_since.pop(slot, None)
        if not fence_completed:
            now = time.monotonic() if now_monotonic is None else float(now_monotonic)
            try:
                self.ring.begin_read(slot, watchdog_ready=False)
            except TimeoutError as exc:
                if dispatched_at is None:
                    raise
                raise TimeoutError(
                    f"{exc}: fence not complete (value {write_fence_value}) "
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

    def close_host_handles(self) -> None:
        """Idempotently close the host's own NT handle copies after GPU import."""
        if self._host_handles_closed:
            return
        self._host_handles_closed = True
        first_error: Exception | None = None
        for handle in (*self._source_handles, self._source_fence_handle):
            if not handle:
                continue
            try:
                self._close_fn(handle)
            except Exception as exc:
                if first_error is None:
                    first_error = exc
        if first_error is not None:
            raise first_error

    def teardown(self) -> None:
        """Quarantine-to-FAULTED ring teardown and symmetric host handle close."""
        self._inflight_since.clear()
        self.ring.teardown()
        self.close_host_handles()


__all__ = [
    "Win32SharedSurfaceChannel",
    "query_dxgi_primary_adapter_luid",
]
