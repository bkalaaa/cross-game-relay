"""Compositor backends and trait-based registry."""

from relay.compositor.cpu_rgb import CpuRgbCompositor
from relay.compositor.registry import registered_compositor_transports, select_compositor

__all__ = ["CpuRgbCompositor", "registered_compositor_transports", "select_compositor"]
