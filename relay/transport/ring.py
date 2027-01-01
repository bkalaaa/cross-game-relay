"""Host-allocated triple-buffered shared-surface descriptor and slot ring FSM."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from relay.transport.framing import ERR_FORMAT_UNSUPPORTED, ProtocolError

# Interactive `frame_timeout_ms` (docs/SYSTEM_DESIGN_AGENTS.md Section 3.5): total budget per frame
# for a GPU peer to reply and complete its fence. A hitch shorter than this never seals a peer.
DEFAULT_FRAME_TIMEOUT_MS = 2000.0

VALID_SYNC_KINDS = frozenset({"d3d12_fence", "timeline_fence", "binary_semaphore_pair"})
VALID_ORIGINS = frozenset({"top_left", "bottom_left"})
VALID_HANDOFF_LAYOUTS = frozenset({"GENERAL", "SHADER_READ_ONLY_OPTIMAL"})

_REQUIRED_SURFACE_FIELDS = (
    "surface_id",
    "plane",
    "transport",
    "adapter_luid",
    "device_uuid",
    "width",
    "height",
    "format",
    "colorspace",
    "origin",
    "handoff_layout",
    "allocation_size_bytes",
    "dedicated_allocation",
    "slot_count",
    "slots",
    "sync_kind",
    "sync",
)
# A depth plane is a colour texture with one float per pixel: the linear view-space -z in metres.
DEPTH_FORMAT = "R32_SFLOAT"

_REQUIRED_SLOT_FIELDS = ("slot", "stride_bytes", "offset_bytes", "drm_modifier")


class SlotState(str, Enum):
    """Lifecycle states for each slot in a host-allocated shared-surface ring."""

    FREE = "FREE"
    WRITING = "WRITING"
    READY = "READY"
    READING = "READING"
    QUARANTINED = "QUARANTINED"
    FAULTED = "FAULTED"


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class SlotHandle:
    """Platform-specific exported handle/FD metadata for one ring slot."""

    slot: int
    handle: str | None = None
    fd_index: int | None = None
    stride_bytes: int = 0
    offset_bytes: int = 0
    drm_modifier: int | str | None = None

    def to_wire(self, transport: str | None = None) -> dict[str, Any]:
        """Serialize slot metadata matching the Section 4.2 surface_init schema."""
        out: dict[str, Any] = {"slot": self.slot}
        if transport == "gpu_linux_dmabuf" or (
            transport != "gpu_win32_nt" and self.fd_index is not None and self.handle is None
        ):
            out["fd_index"] = self.fd_index
        else:
            out["handle"] = self.handle
        out["stride_bytes"] = self.stride_bytes
        out["offset_bytes"] = self.offset_bytes
        out["drm_modifier"] = self.drm_modifier
        return out

    @classmethod
    def from_wire(cls, data: dict[str, Any]) -> SlotHandle:
        """Validate and parse a wire slot entry into a SlotHandle."""
        if not isinstance(data, dict):
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "Slot entry must be an object")
        for key in _REQUIRED_SLOT_FIELDS:
            if key not in data:
                raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"Missing required slot field {key!r}")

        slot = data["slot"]
        stride_bytes = data["stride_bytes"]
        offset_bytes = data["offset_bytes"]
        if not _is_strict_int(slot) or slot < 0:
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"Invalid slot index {slot!r}")
        if not _is_strict_int(stride_bytes) or stride_bytes < 0:
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"Invalid stride_bytes {stride_bytes!r}")
        if not _is_strict_int(offset_bytes) or offset_bytes < 0:
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"Invalid offset_bytes {offset_bytes!r}")

        handle = data.get("handle")
        if handle is not None and (not isinstance(handle, str) or not handle):
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"Invalid slot handle {handle!r}")

        fd_index = data.get("fd_index")
        if fd_index is not None and (not _is_strict_int(fd_index) or fd_index < 0):
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"Invalid slot fd_index {fd_index!r}")

        drm_modifier = data["drm_modifier"]
        if drm_modifier is not None and not (
            _is_strict_int(drm_modifier) or isinstance(drm_modifier, str)
        ):
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"Invalid drm_modifier {drm_modifier!r}")

        return cls(
            slot=slot,
            handle=handle,
            fd_index=fd_index,
            stride_bytes=stride_bytes,
            offset_bytes=offset_bytes,
            drm_modifier=drm_modifier,
        )


@dataclass(frozen=True)
class SharedSurfaceDesc:
    """Host-allocated shared-surface descriptor matching Section 4.2 verbatim.

    A depth surface belongs to the colour surface named in ``color_surface_id``: a frame uses the same
    slot of both, and the colour surface's fence covers both, so it has no fence handle of its own.
    """

    surface_id: str
    plane: str
    transport: str
    adapter_luid: str | None
    device_uuid: str | None
    width: int
    height: int
    format: str = "R8G8B8A8_UNORM"
    colorspace: str = "srgb_encoded_unorm"
    origin: str = "top_left"
    handoff_layout: str = "GENERAL"
    allocation_size_bytes: int = 0
    dedicated_allocation: bool = True
    slot_count: int = 3
    slots: tuple[SlotHandle, ...] = ()
    sync_kind: str = "d3d12_fence"
    sync: dict[str, Any] = field(default_factory=dict)
    color_surface_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.slots, tuple):
            object.__setattr__(self, "slots", tuple(self.slots))
        self.validate()

    def validate(self) -> None:
        """Validate all required fields, bounds, sync kinds, and handle invariants."""
        for name in ("surface_id", "plane", "transport", "format", "colorspace"):
            val = getattr(self, name)
            if not isinstance(val, str) or not val:
                raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"{name} must be a non-empty string")

        if self.adapter_luid is not None and (
            not isinstance(self.adapter_luid, str) or not self.adapter_luid
        ):
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "adapter_luid must be a non-empty string or null")
        if self.device_uuid is not None and (
            not isinstance(self.device_uuid, str) or not self.device_uuid
        ):
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "device_uuid must be a non-empty string or null")

        if not _is_strict_int(self.width) or self.width < 1:
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"width must be >= 1, got {self.width!r}")
        if not _is_strict_int(self.height) or self.height < 1:
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"height must be >= 1, got {self.height!r}")

        if self.origin not in VALID_ORIGINS:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Invalid origin {self.origin!r}; expected one of {sorted(VALID_ORIGINS)}",
            )
        if self.handoff_layout not in VALID_HANDOFF_LAYOUTS:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Invalid handoff_layout {self.handoff_layout!r}; "
                f"expected one of {sorted(VALID_HANDOFF_LAYOUTS)}",
            )
        if self.sync_kind not in VALID_SYNC_KINDS:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Invalid sync_kind {self.sync_kind!r}; expected one of {sorted(VALID_SYNC_KINDS)}",
            )
        if not isinstance(self.dedicated_allocation, bool):
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "dedicated_allocation must be a boolean")

        if not _is_strict_int(self.slot_count) or self.slot_count < 1:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"slot_count must be >= 1, got {self.slot_count!r}",
            )

        min_alloc = self.width * self.height * 4
        if not _is_strict_int(self.allocation_size_bytes) or self.allocation_size_bytes < min_alloc:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"allocation_size_bytes ({self.allocation_size_bytes!r}) must be >= {min_alloc} "
                f"(width * height * 4)",
            )

        if len(self.slots) != self.slot_count:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"slots length ({len(self.slots)}) must equal slot_count ({self.slot_count})",
            )

        if not isinstance(self.sync, dict):
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "sync must be an object")

        if self.plane == "depth":
            if self.format != DEPTH_FORMAT:
                raise ProtocolError(
                    ERR_FORMAT_UNSUPPORTED, f"A depth surface must be {DEPTH_FORMAT}, got {self.format!r}"
                )
            if not isinstance(self.color_surface_id, str) or not self.color_surface_id:
                raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "A depth surface requires color_surface_id")
            if self.sync.get("fence_handle") is not None:
                raise ProtocolError(
                    ERR_FORMAT_UNSUPPORTED,
                    "A depth surface has no fence of its own: its colour surface's fence covers it",
                )

        if self.transport == "gpu_win32_nt":
            if self.adapter_luid is None:
                raise ProtocolError(
                    ERR_FORMAT_UNSUPPORTED,
                    "gpu_win32_nt requires non-null adapter_luid",
                )
            if self.sync_kind == "d3d12_fence" and self.plane != "depth":
                fence_handle = self.sync.get("fence_handle")
                if not isinstance(fence_handle, str) or not fence_handle:
                    raise ProtocolError(
                        ERR_FORMAT_UNSUPPORTED,
                        "gpu_win32_nt with d3d12_fence requires non-empty sync.fence_handle",
                    )
        elif self.transport == "gpu_linux_dmabuf":
            if self.device_uuid is None:
                raise ProtocolError(
                    ERR_FORMAT_UNSUPPORTED,
                    "gpu_linux_dmabuf requires non-null device_uuid",
                )

        min_stride = self.width * 4
        seen_slots: set[int] = set()
        for entry in self.slots:
            if not isinstance(entry, SlotHandle):
                raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "slots entries must be SlotHandle instances")
            if entry.slot < 0 or entry.slot >= self.slot_count or entry.slot in seen_slots:
                raise ProtocolError(
                    ERR_FORMAT_UNSUPPORTED,
                    f"Duplicate or out-of-range slot index {entry.slot!r} for slot_count={self.slot_count}",
                )
            seen_slots.add(entry.slot)
            if entry.stride_bytes < min_stride:
                raise ProtocolError(
                    ERR_FORMAT_UNSUPPORTED,
                    f"Slot {entry.slot} stride_bytes ({entry.stride_bytes}) must be >= {min_stride} (width * 4)",
                )
            if entry.offset_bytes < 0 or entry.offset_bytes >= self.allocation_size_bytes:
                raise ProtocolError(
                    ERR_FORMAT_UNSUPPORTED,
                    f"Slot {entry.slot} offset_bytes ({entry.offset_bytes}) must satisfy "
                    f"0 <= offset_bytes < allocation_size_bytes ({self.allocation_size_bytes})",
                )
            if self.transport == "gpu_win32_nt" and not entry.handle:
                raise ProtocolError(
                    ERR_FORMAT_UNSUPPORTED,
                    f"Slot {entry.slot} for gpu_win32_nt requires non-empty handle",
                )
            if self.transport == "gpu_linux_dmabuf":
                if entry.fd_index is None:
                    raise ProtocolError(
                        ERR_FORMAT_UNSUPPORTED,
                        f"Slot {entry.slot} for gpu_linux_dmabuf requires fd_index",
                    )
                if entry.drm_modifier is None or (
                    isinstance(entry.drm_modifier, str) and not entry.drm_modifier
                ):
                    raise ProtocolError(
                        ERR_FORMAT_UNSUPPORTED,
                        f"Slot {entry.slot} for gpu_linux_dmabuf requires non-null drm_modifier",
                    )

    def to_wire(self) -> dict[str, Any]:
        """Serialize to the exact Section 4.2 surface_init wire message."""
        return {
            "type": "surface_init",
            "surface_id": self.surface_id,
            "plane": self.plane,
            "transport": self.transport,
            "adapter_luid": self.adapter_luid,
            "device_uuid": self.device_uuid,
            "width": self.width,
            "height": self.height,
            "format": self.format,
            "colorspace": self.colorspace,
            "origin": self.origin,
            "handoff_layout": self.handoff_layout,
            "allocation_size_bytes": self.allocation_size_bytes,
            "dedicated_allocation": self.dedicated_allocation,
            "slot_count": self.slot_count,
            "slots": [s.to_wire(self.transport) for s in self.slots],
            "sync_kind": self.sync_kind,
            "sync": dict(self.sync),
            **({} if self.color_surface_id is None else {"color_surface_id": self.color_surface_id}),
        }

    @classmethod
    def from_wire(cls, data: dict[str, Any]) -> SharedSurfaceDesc:
        """Validate and deserialize a Section 4.2 surface_init dict."""
        if not isinstance(data, dict):
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "surface_init payload must be an object")
        msg_type = data.get("type")
        if msg_type is not None and msg_type != "surface_init":
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Expected message type 'surface_init', got {msg_type!r}",
            )
        for key in _REQUIRED_SURFACE_FIELDS:
            if key not in data:
                raise ProtocolError(
                    ERR_FORMAT_UNSUPPORTED,
                    f"Missing required surface_init field {key!r}",
                )

        raw_slots = data["slots"]
        if not isinstance(raw_slots, list):
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "slots must be a list")
        parsed_slots = tuple(SlotHandle.from_wire(item) for item in raw_slots)

        return cls(
            surface_id=data["surface_id"],
            plane=data["plane"],
            transport=data["transport"],
            adapter_luid=data["adapter_luid"],
            device_uuid=data["device_uuid"],
            width=data["width"],
            height=data["height"],
            format=data["format"],
            colorspace=data["colorspace"],
            origin=data["origin"],
            handoff_layout=data["handoff_layout"],
            allocation_size_bytes=data["allocation_size_bytes"],
            dedicated_allocation=data["dedicated_allocation"],
            slot_count=data["slot_count"],
            slots=parsed_slots,
            sync_kind=data["sync_kind"],
            sync=dict(data["sync"]) if isinstance(data["sync"], dict) else data["sync"],
            color_surface_id=data.get("color_surface_id"),
        )


class SurfaceRing:
    """Crash-safe host slot-ownership FSM for a shared texture ring (Section 4.4)."""

    def __init__(self, desc: SharedSurfaceDesc) -> None:
        desc.validate()
        self.desc = desc
        self.states: list[SlotState] = [SlotState.FREE] * desc.slot_count
        self.slot_frame_ids: list[int | None] = [None] * desc.slot_count
        self.slot_write_fences: list[int] = [0] * desc.slot_count
        self.slot_release_fences: list[int] = [0] * desc.slot_count
        self.latest_committed_frame_id: int = -1
        self.faulted: bool = False
        self.sealed_fallback: bool = False
        self._next_cursor: int = 0

    def _check_slot(self, slot: int) -> None:
        if not _is_strict_int(slot) or slot < 0 or slot >= self.desc.slot_count:
            raise IndexError(f"Slot index {slot!r} out of range 0..{self.desc.slot_count - 1}")

    def acquire_for_write(self, frame_id: int) -> int:
        """Transition a FREE slot to WRITING for frame_id and return its index."""
        if self.faulted:
            raise RuntimeError(
                f"SurfaceRing {self.desc.surface_id!r} is FAULTED (SEALED_FALLBACK)"
            )
        if not _is_strict_int(frame_id) or frame_id < 0:
            raise ValueError(f"frame_id must be a non-negative integer, got {frame_id!r}")

        n = self.desc.slot_count
        for offset in range(n):
            idx = (self._next_cursor + offset) % n
            if self.states[idx] is SlotState.FREE:
                self.states[idx] = SlotState.WRITING
                self.slot_frame_ids[idx] = frame_id
                self._next_cursor = (idx + 1) % n
                return idx
        raise RuntimeError(
            f"No FREE slot available in SurfaceRing {self.desc.surface_id!r}"
        )

    def mark_ready(self, slot: int, frame_id: int, write_fence_value: int) -> bool:
        """Mark a WRITING slot READY, dropping stale frame_id < latest_committed_frame_id."""
        self._check_slot(slot)
        if not _is_strict_int(frame_id) or frame_id < 0:
            raise ValueError(f"frame_id must be a non-negative integer, got {frame_id!r}")
        if not _is_strict_int(write_fence_value) or write_fence_value < 0:
            raise ValueError(
                f"write_fence_value must be a non-negative integer, got {write_fence_value!r}"
            )

        state = self.states[slot]
        if self.faulted or state in (SlotState.QUARANTINED, SlotState.FAULTED):
            return False
        if state is not SlotState.WRITING:
            raise RuntimeError(
                f"Cannot mark_ready slot {slot} in state {state.value} (expected WRITING)"
            )
        if self.slot_frame_ids[slot] is not None and self.slot_frame_ids[slot] != frame_id:
            raise ValueError(
                f"Slot {slot} frame_id mismatch: expected {self.slot_frame_ids[slot]}, got {frame_id}"
            )
        if frame_id < self.latest_committed_frame_id:
            self.states[slot] = SlotState.FREE
            self.slot_frame_ids[slot] = None
            return False

        self.latest_committed_frame_id = frame_id
        self.slot_write_fences[slot] = write_fence_value
        self.states[slot] = SlotState.READY
        return True

    def begin_read(self, slot: int, watchdog_ready: bool) -> None:
        """Verify watchdog readiness before transitioning READY -> READING (TDR prevention)."""
        self._check_slot(slot)
        if self.faulted:
            raise RuntimeError(
                f"SurfaceRing {self.desc.surface_id!r} is FAULTED (SEALED_FALLBACK)"
            )
        state = self.states[slot]
        if not watchdog_ready:
            if state not in (SlotState.WRITING, SlotState.READY):
                raise RuntimeError(
                    f"Cannot begin_read slot {slot} in state {state.value} "
                    "(expected WRITING or READY)"
                )
            self.quarantine_slot(slot)
            raise TimeoutError(
                f"Watchdog timeout on surface {self.desc.surface_id!r} slot {slot}; "
                "slot quarantined (SEALED_FALLBACK)"
            )
        if state is not SlotState.READY:
            raise RuntimeError(
                f"Cannot begin_read slot {slot} in state {state.value} (expected READY)"
            )
        self.states[slot] = SlotState.READING

    def release_after_submit(self, slot: int, release_fence_value: int) -> dict[str, Any]:
        """Transition READING -> FREE and return the wire slot_release control message."""
        self._check_slot(slot)
        if not _is_strict_int(release_fence_value) or release_fence_value < 0:
            raise ValueError(
                f"release_fence_value must be a non-negative integer, got {release_fence_value!r}"
            )
        state = self.states[slot]
        if state is not SlotState.READING:
            raise RuntimeError(
                f"Cannot release slot {slot} in state {state.value} (expected READING)"
            )
        self.slot_release_fences[slot] = release_fence_value
        self.slot_frame_ids[slot] = None
        self.states[slot] = SlotState.FREE
        return {
            "type": "slot_release",
            "surface_id": self.desc.surface_id,
            "slot": slot,
            "release_fence_value": release_fence_value,
        }

    def quarantine_slot(self, slot: int) -> None:
        """Quarantine a timed-out/failed slot and fault the ring (never reuse slot)."""
        self._check_slot(slot)
        self.states[slot] = SlotState.QUARANTINED
        self.faulted = True
        self.sealed_fallback = True

    def teardown(self) -> None:
        """Transition QUARANTINED slots to FAULTED and mark the ring faulted."""
        for idx, state in enumerate(self.states):
            if state is SlotState.QUARANTINED:
                self.states[idx] = SlotState.FAULTED
                self.slot_frame_ids[idx] = None
        self.faulted = True
        self.sealed_fallback = True
