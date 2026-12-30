"""Compositor backends and trait-based registry."""

from relay.compositor.cpu_rgb import CpuRgbCompositor
from relay.compositor.gpu_compositor import GpuShaderCompositor, is_available
from relay.compositor.registry import registered_compositor_transports, select_compositor

__all__ = [
    "CpuRgbCompositor",
    "GpuShaderCompositor",
    "is_available",
    "registered_compositor_transports",
    "select_compositor",
]
