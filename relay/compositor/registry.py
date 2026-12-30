"""Trait-based compositor backend registry."""

from __future__ import annotations

from relay.compositor.cpu_rgb import CpuRgbCompositor
from relay.portal.geometry import H, W
from relay.transport.framing import ERR_FORMAT_UNSUPPORTED, ProtocolError
from relay.transport.registry import CPU_TRANSPORT


_REGISTERED_TRANSPORTS = frozenset({CPU_TRANSPORT})


def registered_compositor_transports() -> frozenset[str]:
    """Return transport trait IDs that have an active compositor backend."""
    return _REGISTERED_TRANSPORTS


def select_compositor(
    transport: str,
    width: int = W,
    height: int = H,
) -> CpuRgbCompositor:
    """Select compositor backend solely from the negotiated transport trait."""
    if transport == CPU_TRANSPORT and transport in _REGISTERED_TRANSPORTS:
        return CpuRgbCompositor(width=width, height=height)
    raise ProtocolError(
        ERR_FORMAT_UNSUPPORTED,
        f"No compositor backend registered for transport {transport!r}",
    )
