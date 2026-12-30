"""Trait-based compositor backend registry."""

from __future__ import annotations

from typing import Union

from relay.compositor.cpu_rgb import CpuRgbCompositor
from relay.compositor.gpu_compositor import GpuShaderCompositor
from relay.portal.geometry import H, W
from relay.transport.framing import ERR_FORMAT_UNSUPPORTED, ProtocolError
from relay.transport.registry import CPU_TRANSPORT

CompositorBackend = Union[CpuRgbCompositor, GpuShaderCompositor]

_REGISTERED_TRANSPORTS = frozenset({CPU_TRANSPORT})
VALID_COMPOSITOR_MODES = frozenset({"auto", "gpu", "cpu"})


def registered_compositor_transports() -> frozenset[str]:
    """Return transport trait IDs that have an active compositor backend."""
    return _REGISTERED_TRANSPORTS


def select_compositor(
    transport: str,
    width: int = W,
    height: int = H,
    compositor_mode: str = "cpu",
) -> CompositorBackend:
    """Select compositor backend from negotiated transport trait and mode."""
    if compositor_mode not in VALID_COMPOSITOR_MODES:
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            f"Unsupported compositor mode {compositor_mode!r}; expected 'auto', 'gpu', or 'cpu'",
        )
    if transport == CPU_TRANSPORT and transport in _REGISTERED_TRANSPORTS:
        if compositor_mode == "cpu":
            return CpuRgbCompositor(width=width, height=height)
        if compositor_mode == "gpu":
            try:
                return GpuShaderCompositor(width=width, height=height)
            except Exception as exc:
                raise ProtocolError(
                    ERR_FORMAT_UNSUPPORTED,
                    f"GPU shader compositor unavailable: {exc}",
                ) from exc
        # compositor_mode == "auto"
        try:
            return GpuShaderCompositor(width=width, height=height)
        except Exception:
            return CpuRgbCompositor(width=width, height=height)

    raise ProtocolError(
        ERR_FORMAT_UNSUPPORTED,
        f"No compositor backend registered for transport {transport!r}",
    )
