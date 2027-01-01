"""Trait-based transport and sync negotiation registry."""

from __future__ import annotations

import sys
from typing import Any

from relay.transport.framing import (
    ERR_ADAPTER_MISMATCH,
    ERR_FORMAT_UNSUPPORTED,
    ProtocolError,
)

SUPPORTED_PLATFORMS = frozenset({"windows", "linux"})
VALID_CONTROL_MODES = frozenset({"host_locomotion", "native_handoff"})
CPU_TRANSPORT = "cpu_rgb8_tcp"

_PLATFORM_GPU_TRANSPORTS: dict[str, tuple[str, ...]] = {
    "windows": ("gpu_win32_nt",),
    "linux": ("gpu_linux_dmabuf",),
}
KNOWN_TRANSPORTS = frozenset({CPU_TRANSPORT}).union(*_PLATFORM_GPU_TRANSPORTS.values())

# Only what a session can really set up. A D3D12 fence is the only kind that the host creates on Windows.
_PLATFORM_SYNC_PREFERENCE: dict[str, tuple[str, ...]] = {
    "windows": ("d3d12_fence",),
    "linux": ("binary_semaphore_pair", "timeline_fence"),
}


def normalize_platform_name(platform_name: str | None = None) -> str:
    if platform_name is not None:
        return platform_name.strip().lower()
    if sys.platform == "win32":
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform.lower()


def validate_capability_traits(capabilities: dict[str, Any]) -> None:
    """Validate optional composable capability traits declared by an adapter."""
    if not isinstance(capabilities, dict):
        raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "capabilities must be an object")

    control_mode = capabilities.get("control_mode")
    if control_mode is not None:
        if not isinstance(control_mode, str) or control_mode not in VALID_CONTROL_MODES:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Invalid control_mode {control_mode!r}; expected one of {sorted(VALID_CONTROL_MODES)}",
            )
        legacy_handoff = capabilities.get("native_control_handoff")
        if legacy_handoff is not None:
            if not isinstance(legacy_handoff, bool):
                raise ProtocolError(
                    ERR_FORMAT_UNSUPPORTED,
                    "native_control_handoff must be a boolean",
                )
            if legacy_handoff != (control_mode == "native_handoff"):
                raise ProtocolError(
                    ERR_FORMAT_UNSUPPORTED,
                    "native_control_handoff disagrees with control_mode",
                )

    platforms = capabilities.get("platforms")
    if platforms is not None:
        if (
            not isinstance(platforms, list)
            or not all(isinstance(p, str) for p in platforms)
            or not SUPPORTED_PLATFORMS & set(platforms)
        ):
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"platforms must be a list that names at least one of {sorted(SUPPORTED_PLATFORMS)}",
            )


def _pick_gpu_pair(
    transports: list[str],
    sync_kinds: list[str],
    plat: str,
) -> tuple[str, str] | None:
    pref_transports = _PLATFORM_GPU_TRANSPORTS.get(plat, ())
    pref_syncs = _PLATFORM_SYNC_PREFERENCE.get(plat, ())
    selected_transport = next((t for t in pref_transports if t in transports), None)
    if selected_transport is None:
        return None
    selected_sync = next((s for s in pref_syncs if s in sync_kinds), None)
    if selected_sync is None:
        return None
    return selected_transport, selected_sync


def select_transport(
    capabilities: dict[str, Any],
    requested: str = "auto",
    platform_name: str | None = None,
    *,
    adapter_matches: bool = True,
    available_compositors: set[str] | frozenset[str] | None = None,
) -> tuple[str, str | None]:
    """Select (transport, sync_kind) solely from capability traits."""
    if requested not in ("auto", "gpu", "cpu"):
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            f"Unsupported transport request {requested!r}; expected 'auto', 'gpu', or 'cpu'",
        )

    validate_capability_traits(capabilities)
    plat = normalize_platform_name(platform_name)

    platforms = capabilities.get("platforms")
    if platforms is not None and plat not in platforms:
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            f"Adapter platforms {platforms!r} do not include host platform {plat!r}",
        )

    raw_transports = capabilities.get("transports")
    if not isinstance(raw_transports, list) or not all(isinstance(t, str) for t in raw_transports):
        raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "capabilities.transports must be a list of strings")
    raw_sync_kinds = capabilities.get("sync_kinds", [])
    if not isinstance(raw_sync_kinds, list) or not all(isinstance(s, str) for s in raw_sync_kinds):
        raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "capabilities.sync_kinds must be a list of strings")

    cpu_compositor_ok = available_compositors is None or CPU_TRANSPORT in available_compositors

    if requested == "cpu":
        if CPU_TRANSPORT not in raw_transports:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Adapter does not advertise required fallback transport {CPU_TRANSPORT!r}",
            )
        if not cpu_compositor_ok:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"No compositor backend registered for transport {CPU_TRANSPORT!r}",
            )
        return CPU_TRANSPORT, None

    gpu_pair = _pick_gpu_pair(raw_transports, raw_sync_kinds, plat)
    gpu_compositor_ok = (
        gpu_pair is not None
        and (available_compositors is None or gpu_pair[0] in available_compositors)
    )
    if requested == "gpu":
        if gpu_pair is None:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Adapter lacks compatible GPU transport/sync traits for platform {plat!r}",
            )
        if not gpu_compositor_ok:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"No compositor backend registered for transport {gpu_pair[0]!r}",
            )
        if not adapter_matches:
            raise ProtocolError(
                ERR_ADAPTER_MISMATCH,
                "GPU adapter identifier does not match host compositor device",
            )
        return gpu_pair

    # requested == "auto"
    if adapter_matches and gpu_compositor_ok and gpu_pair is not None:
        return gpu_pair
    if CPU_TRANSPORT in raw_transports and cpu_compositor_ok:
        return CPU_TRANSPORT, None
    raise ProtocolError(
        ERR_FORMAT_UNSUPPORTED,
        f"No compatible transport found for platform {plat!r} in {raw_transports!r}",
    )
