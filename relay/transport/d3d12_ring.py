"""Pure-ctypes Windows D3D12 host-allocated shared texture ring and timeline fence."""

from __future__ import annotations

import ctypes
import sys
import time
import uuid
from typing import Any, Callable

from relay.transport.gpu_win32 import (
    _DXGI_ADAPTER_DESC1,
    _DXGI_ADAPTER_FLAG_SOFTWARE,
    _DXGI_ERROR_NOT_FOUND,
    Win32SharedSurfaceChannel,
    _com_vtable_fn,
    _format_luid,
)
from relay.transport.handles import close_win32_handle
from relay.transport.ring import DEFAULT_FRAME_TIMEOUT_MS

# DXGI / D3D12 constants (Windows SDK dxgiformat.h / d3d12.h)
DXGI_FORMAT_R8G8B8A8_UNORM = 28
DXGI_FORMAT_R32_FLOAT = 41
D3D_FEATURE_LEVEL_11_0 = 0xB000
GENERIC_ALL = 0x10000000

D3D12_RESOURCE_DIMENSION_TEXTURE2D = 3
D3D12_TEXTURE_LAYOUT_UNKNOWN = 0
D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET = 0x1
D3D12_RESOURCE_FLAG_ALLOW_SIMULTANEOUS_ACCESS = 0x20

D3D12_HEAP_TYPE_DEFAULT = 1
D3D12_CPU_PAGE_PROPERTY_UNKNOWN = 0
D3D12_MEMORY_POOL_UNKNOWN = 0
D3D12_HEAP_FLAG_SHARED = 0x1
D3D12_RESOURCE_STATE_COMMON = 0
D3D12_FENCE_FLAG_SHARED = 0x1

DEVICE_REMOVED_FENCE_VALUE = 0xFFFFFFFFFFFFFFFF
# How long wait_fence_bounded polls without sleeping.
FENCE_SPIN_S = 0.0005

# Official COM interface IIDs
IID_IDXGIFactory1 = "{770aae78-f26f-4dba-a829-253c83d1b387}"
IID_ID3D12Device = "{189819f1-1db6-4b57-be54-1821339b85f7}"
IID_ID3D12Resource = "{696442be-a72e-4059-bc79-5b5c98040fad}"
IID_ID3D12Fence = "{0a753dcf-c4d8-4b91-adf6-be5a60d95a76}"

# Verified 64-bit Windows SDK COM vtable indices (d3d12.h / dxgi.h)
VT_IUNKNOWN_RELEASE = 2
VT_DXGI_FACTORY1_ENUM_ADAPTERS1 = 12
VT_DXGI_ADAPTER1_GET_DESC1 = 10
VT_D3D12_DEVICE_GET_RESOURCE_ALLOCATION_INFO = 25
VT_D3D12_DEVICE_CREATE_COMMITTED_RESOURCE = 27
# ID3D12Device::CreateSharedHandle is slot 31 in d3d12.h/d3d12.idl (slot 34 is MakeResident).
VT_D3D12_DEVICE_CREATE_SHARED_HANDLE = 31
VT_D3D12_DEVICE_CREATE_FENCE = 36
VT_D3D12_FENCE_GET_COMPLETED_VALUE = 8
VT_D3D12_FENCE_SIGNAL = 10


class GUID(ctypes.Structure):
    """Win32 128-bit COM GUID structure."""

    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_uint8 * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> GUID:
        raw = uuid.UUID(text).bytes_le
        return cls.from_buffer_copy(raw)


class DXGI_SAMPLE_DESC(ctypes.Structure):
    """DXGI multisampling descriptor (8 bytes, align 4)."""

    _fields_ = [
        ("Count", ctypes.c_uint32),
        ("Quality", ctypes.c_uint32),
    ]


class D3D12_HEAP_PROPERTIES(ctypes.Structure):
    """D3D12 heap properties descriptor (20 bytes, align 4)."""

    _fields_ = [
        ("Type", ctypes.c_uint32),
        ("CPUPageProperties", ctypes.c_uint32),
        ("MemoryPoolPreference", ctypes.c_uint32),
        ("CreationNodeMask", ctypes.c_uint32),
        ("VisibleNodeMask", ctypes.c_uint32),
    ]


class D3D12_RESOURCE_DESC(ctypes.Structure):
    """D3D12 resource descriptor (56 bytes on x64, align 8)."""

    _fields_ = [
        ("Dimension", ctypes.c_uint32),
        ("Alignment", ctypes.c_uint64),
        ("Width", ctypes.c_uint64),
        ("Height", ctypes.c_uint32),
        ("DepthOrArraySize", ctypes.c_uint16),
        ("MipLevels", ctypes.c_uint16),
        ("Format", ctypes.c_uint32),
        ("SampleDesc", DXGI_SAMPLE_DESC),
        ("Layout", ctypes.c_uint32),
        ("Flags", ctypes.c_uint32),
    ]


class D3D12_RESOURCE_ALLOCATION_INFO(ctypes.Structure):
    """D3D12 allocation size and alignment query result (16 bytes, align 8)."""

    _fields_ = [
        ("SizeInBytes", ctypes.c_uint64),
        ("Alignment", ctypes.c_uint64),
    ]


def _check_hr(hr: int, op: str) -> None:
    code = int(hr)
    if code < 0:
        raise OSError(f"{op} failed with HRESULT 0x{code & 0xFFFFFFFF:08X}")


def _release_com(ptr: Any) -> None:
    if ptr is None:
        return
    val = getattr(ptr, "value", ptr)
    if not val:
        return
    try:
        release = _com_vtable_fn(ptr, VT_IUNKNOWN_RELEASE, ctypes.c_uint32, [])
        release(ptr)
    except Exception:
        pass


class D3D12SharedRing:
    """Host-allocated Windows D3D12 shared RGBA8 texture ring and shared fence."""

    def __init__(
        self,
        width: int,
        height: int,
        slot_count: int = 3,
        *,
        initial_fence_value: int = 0,
        frame_timeout_ms: float = DEFAULT_FRAME_TIMEOUT_MS,
        close_fn: Callable[[int], None] | None = None,
    ) -> None:
        if sys.platform != "win32":
            raise RuntimeError("D3D12 shared ring requires Windows")
        if width < 1 or height < 1:
            raise ValueError(f"Invalid texture dimensions: {width}x{height}")
        if slot_count < 1:
            raise ValueError(f"slot_count must be >= 1, got {slot_count}")
        if initial_fence_value < 0:
            raise ValueError(f"initial_fence_value must be >= 0, got {initial_fence_value}")
        if frame_timeout_ms <= 0:
            raise ValueError(f"frame_timeout_ms must be > 0, got {frame_timeout_ms}")

        self.width = int(width)
        self.height = int(height)
        self.slot_count = int(slot_count)
        self.frame_timeout_ms = float(frame_timeout_ms)

        self.adapter_luid: str = ""
        self.allocation_size_bytes: int = 0
        self.slot_handles: list[int] = []
        self.depth_handles: list[int] = []  # Of the optional depth plane: see create_depth_channel().
        self.fence_handle: int = 0
        self._close_fn: Callable[[int], None] = close_fn or close_win32_handle

        self._factory: ctypes.c_void_p | None = None
        self._adapter: ctypes.c_void_p | None = None
        self._device: ctypes.c_void_p | None = None
        self._resources: list[ctypes.c_void_p] = []
        self._depth_resources: list[ctypes.c_void_p] = []
        self._fence: ctypes.c_void_p | None = None
        self._closed: bool = False

        try:
            self._init_native(int(initial_fence_value))
        except BaseException:
            self.close()
            raise

    def _init_native(self, initial_fence_value: int) -> None:
        dxgi = ctypes.windll.dxgi
        d3d12 = ctypes.windll.d3d12

        create_factory = dxgi.CreateDXGIFactory1
        create_factory.argtypes = [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        create_factory.restype = ctypes.c_long

        factory = ctypes.c_void_p()
        iid_factory = GUID.from_str(IID_IDXGIFactory1)
        _check_hr(create_factory(ctypes.byref(iid_factory), ctypes.byref(factory)), "CreateDXGIFactory1")
        if not factory.value:
            raise RuntimeError("CreateDXGIFactory1 returned a null factory")
        self._factory = factory

        enum_adapters1 = _com_vtable_fn(
            factory,
            VT_DXGI_FACTORY1_ENUM_ADAPTERS1,
            ctypes.c_long,
            [ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)],
        )

        selected_adapter: ctypes.c_void_p | None = None
        selected_luid = ""
        index = 0
        while True:
            candidate = ctypes.c_void_p()
            hr = enum_adapters1(factory, index, ctypes.byref(candidate))
            index += 1
            if (int(hr) & 0xFFFFFFFF) == _DXGI_ERROR_NOT_FOUND:
                break
            if int(hr) < 0 or not candidate.value:
                break
            desc1 = _DXGI_ADAPTER_DESC1()
            get_desc1 = _com_vtable_fn(
                candidate,
                VT_DXGI_ADAPTER1_GET_DESC1,
                ctypes.c_long,
                [ctypes.POINTER(_DXGI_ADAPTER_DESC1)],
            )
            desc_hr = get_desc1(candidate, ctypes.byref(desc1))
            if int(desc_hr) >= 0 and not (desc1.Flags & _DXGI_ADAPTER_FLAG_SOFTWARE):
                selected_adapter = candidate
                selected_luid = _format_luid(desc1.AdapterLuid.HighPart, desc1.AdapterLuid.LowPart)
                break
            _release_com(candidate)

        if selected_adapter is None:
            raise RuntimeError("No hardware DXGI adapter found for D3D12SharedRing")
        self._adapter = selected_adapter
        self.adapter_luid = selected_luid

        create_device = d3d12.D3D12CreateDevice
        create_device.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        create_device.restype = ctypes.c_long

        device = ctypes.c_void_p()
        iid_device = GUID.from_str(IID_ID3D12Device)
        _check_hr(
            create_device(
                selected_adapter,
                D3D_FEATURE_LEVEL_11_0,
                ctypes.byref(iid_device),
                ctypes.byref(device),
            ),
            "D3D12CreateDevice",
        )
        if not device.value:
            raise RuntimeError("D3D12CreateDevice returned a null device")
        self._device = device

        self._resources, self.slot_handles, self.allocation_size_bytes = self._create_shared_textures(
            DXGI_FORMAT_R8G8B8A8_UNORM
        )
        create_shared_handle = self._create_shared_handle_fn()

        create_fence = _com_vtable_fn(
            device,
            VT_D3D12_DEVICE_CREATE_FENCE,
            ctypes.c_long,
            [
                ctypes.c_uint64,
                ctypes.c_uint32,
                ctypes.POINTER(GUID),
                ctypes.POINTER(ctypes.c_void_p),
            ],
        )
        fence = ctypes.c_void_p()
        iid_fence = GUID.from_str(IID_ID3D12Fence)
        _check_hr(
            create_fence(
                device,
                initial_fence_value,
                D3D12_FENCE_FLAG_SHARED,
                ctypes.byref(iid_fence),
                ctypes.byref(fence),
            ),
            "CreateFence",
        )
        if not fence.value:
            raise RuntimeError("CreateFence returned a null fence")
        self._fence = fence

        fence_nt = ctypes.c_void_p()
        _check_hr(
            create_shared_handle(
                device,
                fence,
                None,
                GENERIC_ALL,
                None,
                ctypes.byref(fence_nt),
            ),
            "CreateSharedHandle(fence)",
        )
        fence_int = int(fence_nt.value or 0)
        if not fence_int:
            raise RuntimeError("CreateSharedHandle returned null NT handle for fence")
        self.fence_handle = fence_int

    def _create_shared_handle_fn(self) -> Any:
        return _com_vtable_fn(
            self._device,
            VT_D3D12_DEVICE_CREATE_SHARED_HANDLE,
            ctypes.c_long,
            [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.c_wchar_p,
                ctypes.POINTER(ctypes.c_void_p),
            ],
        )

    def _create_shared_textures(self, dxgi_format: int) -> tuple[list[ctypes.c_void_p], list[int], int]:
        """Create one shared texture per slot; return them, their NT handles and the size of each."""
        res_desc = D3D12_RESOURCE_DESC(
            Dimension=D3D12_RESOURCE_DIMENSION_TEXTURE2D,
            Alignment=0,
            Width=self.width,
            Height=self.height,
            DepthOrArraySize=1,
            MipLevels=1,
            Format=dxgi_format,
            SampleDesc=DXGI_SAMPLE_DESC(Count=1, Quality=0),
            Layout=D3D12_TEXTURE_LAYOUT_UNKNOWN,
            Flags=D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET | D3D12_RESOURCE_FLAG_ALLOW_SIMULTANEOUS_ACCESS,
        )

        # MSVC x64 COM ABI passes a hidden sret buffer pointer immediately after `this`
        # for C++ virtual methods returning D3D12_RESOURCE_ALLOCATION_INFO by value.
        alloc_info = D3D12_RESOURCE_ALLOCATION_INFO()
        get_alloc_info = _com_vtable_fn(
            self._device,
            VT_D3D12_DEVICE_GET_RESOURCE_ALLOCATION_INFO,
            ctypes.POINTER(D3D12_RESOURCE_ALLOCATION_INFO),
            [
                ctypes.POINTER(D3D12_RESOURCE_ALLOCATION_INFO),
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.POINTER(D3D12_RESOURCE_DESC),
            ],
        )
        get_alloc_info(self._device, ctypes.byref(alloc_info), 0, 1, ctypes.byref(res_desc))
        alloc_bytes = int(alloc_info.SizeInBytes)
        min_bytes = self.width * self.height * 4
        if alloc_bytes == DEVICE_REMOVED_FENCE_VALUE or alloc_bytes < min_bytes:
            raise RuntimeError(
                f"GetResourceAllocationInfo returned invalid size {alloc_bytes} "
                f"(expected >= {min_bytes})"
            )

        heap_props = D3D12_HEAP_PROPERTIES(
            Type=D3D12_HEAP_TYPE_DEFAULT,
            CPUPageProperties=D3D12_CPU_PAGE_PROPERTY_UNKNOWN,
            MemoryPoolPreference=D3D12_MEMORY_POOL_UNKNOWN,
            CreationNodeMask=1,
            VisibleNodeMask=1,
        )
        create_committed = _com_vtable_fn(
            self._device,
            VT_D3D12_DEVICE_CREATE_COMMITTED_RESOURCE,
            ctypes.c_long,
            [
                ctypes.POINTER(D3D12_HEAP_PROPERTIES),
                ctypes.c_uint32,
                ctypes.POINTER(D3D12_RESOURCE_DESC),
                ctypes.c_uint32,
                ctypes.c_void_p,
                ctypes.POINTER(GUID),
                ctypes.POINTER(ctypes.c_void_p),
            ],
        )
        create_shared_handle = self._create_shared_handle_fn()

        iid_resource = GUID.from_str(IID_ID3D12Resource)
        resources: list[ctypes.c_void_p] = []
        handles: list[int] = []
        try:
            for slot in range(self.slot_count):
                resource = ctypes.c_void_p()
                _check_hr(
                    create_committed(
                        self._device,
                        ctypes.byref(heap_props),
                        D3D12_HEAP_FLAG_SHARED,
                        ctypes.byref(res_desc),
                        D3D12_RESOURCE_STATE_COMMON,
                        None,
                        ctypes.byref(iid_resource),
                        ctypes.byref(resource),
                    ),
                    f"CreateCommittedResource(slot={slot})",
                )
                if not resource.value:
                    raise RuntimeError(f"CreateCommittedResource returned null for slot {slot}")
                resources.append(resource)

                nt_handle = ctypes.c_void_p()
                _check_hr(
                    create_shared_handle(
                        self._device,
                        resource,
                        None,
                        GENERIC_ALL,
                        None,
                        ctypes.byref(nt_handle),
                    ),
                    f"CreateSharedHandle(slot={slot})",
                )
                handle_int = int(nt_handle.value or 0)
                if not handle_int:
                    raise RuntimeError(f"CreateSharedHandle returned null NT handle for slot {slot}")
                handles.append(handle_int)
        except BaseException:
            for handle in handles:
                self._close_fn(handle)
            for resource in resources:
                _release_com(resource)
            raise
        return resources, handles, alloc_bytes

    def create_depth_channel(
        self, surface_id: str, color_surface_id: str, origin: str = "top_left"
    ) -> Win32SharedSurfaceChannel:
        """Add a depth texture to every slot and construct its channel. The ring's fence covers both."""
        if self._closed:
            raise RuntimeError("D3D12SharedRing is closed")
        if self.depth_handles or self._depth_resources:
            raise RuntimeError("D3D12SharedRing already has a depth plane")
        self._depth_resources, self.depth_handles, size = self._create_shared_textures(DXGI_FORMAT_R32_FLOAT)
        return Win32SharedSurfaceChannel(
            surface_id=surface_id,
            color_surface_id=color_surface_id,
            width=self.width,
            height=self.height,
            adapter_luid=self.adapter_luid,
            source_handles=list(self.depth_handles),
            slot_count=self.slot_count,
            origin=origin,
            allocation_size_bytes=size,
            frame_timeout_ms=self.frame_timeout_ms,
            close_fn=self._close_owned_handle,
        )

    def close_depth(self) -> None:
        """Idempotently free the depth textures alone. Nothing may use them any more."""
        for handle in list(getattr(self, "depth_handles", ())):
            self._close_owned_handle(handle)
        for resource in getattr(self, "_depth_resources", ()):
            _release_com(resource)
        self._depth_resources = []

    def fence_completed_value(self) -> int:
        """Query ID3D12Fence::GetCompletedValue()."""
        if self._closed or self._fence is None:
            raise RuntimeError("D3D12SharedRing is closed")
        get_completed = _com_vtable_fn(
            self._fence,
            VT_D3D12_FENCE_GET_COMPLETED_VALUE,
            ctypes.c_uint64,
            [],
        )
        return int(get_completed(self._fence))

    def wait_fence_bounded(self, target_value: int, timeout_ms: float) -> bool:
        """Bounded CPU watchdog poll waiting until fence reaches target_value.

        Returns False on timeout or device-removed sentinel (UINT64_MAX) so the
        host never queues an unbounded GPU wait (Windows TDR protection).
        """
        target = int(target_value)
        # Not time.monotonic(): it ticks in 15.6 ms steps on Windows before Python 3.13.
        start = time.perf_counter()
        deadline = start + max(0.0, float(timeout_ms)) / 1000.0
        while True:
            completed = self.fence_completed_value()
            if completed == DEVICE_REMOVED_FENCE_VALUE:
                return False
            if completed >= target:
                return True
            remaining = deadline - time.perf_counter()
            if remaining <= 0.0:
                return False
            # A sleep lasts at least 0.5 ms, longer than many waits: only yield at first.
            time.sleep(min(0.0005, remaining) if time.perf_counter() - start > FENCE_SPIN_S else 0)

    def _close_owned_handle(self, handle: int) -> None:
        """Close an NT handle at most once if still owned by this ring."""
        h = int(handle)
        if not h:
            return
        owned = False
        if getattr(self, "fence_handle", 0) == h:
            self.fence_handle = 0
            owned = True
        for handles in (getattr(self, "slot_handles", []), getattr(self, "depth_handles", [])):
            if h in handles:
                handles.remove(h)
                owned = True
        if owned:
            close_fn = getattr(self, "_close_fn", close_win32_handle)
            close_fn(h)

    def to_win32_channel(self, surface_id: str, origin: str = "top_left") -> Win32SharedSurfaceChannel:
        """Construct the matching Section 4.2 Win32SharedSurfaceChannel."""
        if self._closed:
            raise RuntimeError("D3D12SharedRing is closed")
        return Win32SharedSurfaceChannel(
            surface_id=surface_id,
            width=self.width,
            height=self.height,
            adapter_luid=self.adapter_luid,
            source_handles=list(self.slot_handles),
            fence_handle=self.fence_handle,
            slot_count=self.slot_count,
            plane="color",
            origin=origin,
            handoff_layout="GENERAL",
            allocation_size_bytes=self.allocation_size_bytes,
            stride_bytes=self.width * 4,
            dedicated_allocation=True,
            frame_timeout_ms=self.frame_timeout_ms,
            close_fn=self._close_owned_handle,
        )

    def close(self) -> None:
        """Idempotently close all NT handles and release all COM interfaces."""
        if getattr(self, "_closed", True):
            return
        self._closed = True

        handles = [*getattr(self, "slot_handles", ()), *getattr(self, "depth_handles", ())]
        fence_handle = getattr(self, "fence_handle", 0)
        if fence_handle:
            handles.append(fence_handle)

        first_error: Exception | None = None
        for handle in handles:
            if not handle:
                continue
            try:
                self._close_owned_handle(handle)
            except Exception as exc:
                if first_error is None:
                    first_error = exc
        self.slot_handles = []
        self.fence_handle = 0

        self.depth_handles = []
        for resource in (*getattr(self, "_resources", ()), *getattr(self, "_depth_resources", ())):
            _release_com(resource)
        self._resources = []
        self._depth_resources = []

        _release_com(getattr(self, "_fence", None))
        self._fence = None
        _release_com(getattr(self, "_device", None))
        self._device = None
        _release_com(getattr(self, "_adapter", None))
        self._adapter = None
        _release_com(getattr(self, "_factory", None))
        self._factory = None

        if first_error is not None:
            raise first_error

    def __enter__(self) -> D3D12SharedRing:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


__all__ = [
    "DXGI_FORMAT_R8G8B8A8_UNORM",
    "DXGI_FORMAT_R32_FLOAT",
    "D3D_FEATURE_LEVEL_11_0",
    "GENERIC_ALL",
    "D3D12_RESOURCE_DIMENSION_TEXTURE2D",
    "D3D12_TEXTURE_LAYOUT_UNKNOWN",
    "D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET",
    "D3D12_RESOURCE_FLAG_ALLOW_SIMULTANEOUS_ACCESS",
    "D3D12_HEAP_TYPE_DEFAULT",
    "D3D12_HEAP_FLAG_SHARED",
    "D3D12_RESOURCE_STATE_COMMON",
    "D3D12_FENCE_FLAG_SHARED",
    "DEVICE_REMOVED_FENCE_VALUE",
    "IID_IDXGIFactory1",
    "IID_ID3D12Device",
    "IID_ID3D12Resource",
    "IID_ID3D12Fence",
    "VT_IUNKNOWN_RELEASE",
    "VT_DXGI_FACTORY1_ENUM_ADAPTERS1",
    "VT_DXGI_ADAPTER1_GET_DESC1",
    "VT_D3D12_DEVICE_GET_RESOURCE_ALLOCATION_INFO",
    "VT_D3D12_DEVICE_CREATE_COMMITTED_RESOURCE",
    "VT_D3D12_DEVICE_CREATE_SHARED_HANDLE",
    "VT_D3D12_DEVICE_CREATE_FENCE",
    "VT_D3D12_FENCE_GET_COMPLETED_VALUE",
    "VT_D3D12_FENCE_SIGNAL",
    "GUID",
    "DXGI_SAMPLE_DESC",
    "D3D12_HEAP_PROPERTIES",
    "D3D12_RESOURCE_DESC",
    "D3D12_RESOURCE_ALLOCATION_INFO",
    "D3D12SharedRing",
]
