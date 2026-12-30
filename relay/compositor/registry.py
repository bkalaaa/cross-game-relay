"""Trait-based compositor backend registry."""

from __future__ import annotations

from typing import Union

from relay.compositor.cpu_rgb import CpuRgbCompositor
from relay.compositor.gpu_compositor import GpuShaderCompositor
from relay.portal.geometry import H, W
from relay.transport.framing import ERR_FORMAT_UNSUPPORTED, ProtocolError
from relay.transport.registry import CPU_TRANSPORT

CompositorBackend = Union[CpuRgbCompositor, GpuShaderCompositor]

GPU_WIN32_TRANSPORT = "gpu_win32_nt"
_REGISTERED_TRANSPORTS = frozenset({CPU_TRANSPORT})
VALID_COMPOSITOR_MODES = frozenset({"auto", "gpu", "cpu"})


def registered_compositor_transports(
    *,
    compositor_mode: str = "cpu",
    win32_gpu_enabled: bool = False,
) -> frozenset[str]:
    """Return transport trait IDs that have an active compositor backend."""
    if compositor_mode in ("gpu", "auto") and win32_gpu_enabled:
        return frozenset({CPU_TRANSPORT, GPU_WIN32_TRANSPORT})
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

    if transport == GPU_WIN32_TRANSPORT and compositor_mode in ("gpu", "auto"):
        try:
            return GpuShaderCompositor(width=width, height=height)
        except Exception as exc:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"GPU shader compositor unavailable for transport {transport!r}: {exc}",
            ) from exc

    raise ProtocolError(
        ERR_FORMAT_UNSUPPORTED,
        f"No compositor backend registered for transport {transport!r}",
    )
