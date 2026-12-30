"""Permanent RGB8 CPU golden-reference compositor (INV-05)."""

from __future__ import annotations

import time
from typing import Any

import numpy as np

from relay.portal.geometry import H, W, Player, facade, make_grid, mask


class CpuRgbCompositor:
    """Deterministic RGB8 software compositor preserving the v0.1 reference path."""

    def __init__(self, width: int = W, height: int = H) -> None:
        self.width = int(width)
        self.height = int(height)
        self.f, self.u, self.v = make_grid(self.width, self.height)

    def normalize_buffer(self, raw: bytes, *, bottom_up: bool = False) -> np.ndarray:
        """View raw packed RGB8 bytes as an (H, W, 3) uint8 array, flipping vertically if needed."""
        data = np.frombuffer(raw, np.uint8).reshape(self.height, self.width, 3)
        return data[::-1] if bottom_up else data

    def composite(
        self,
        images: dict[int, np.ndarray],
        p: Player,
    ) -> tuple[np.ndarray, dict[str, Any]]:
        """Composite active and remote RGB8 views with analytic aperture mask and facade ribs."""
        t0 = time.perf_counter_ns()
        aperture, trim = mask(p, self.u, self.v)
        t_after_mask = time.perf_counter_ns()

        out = images[p.side].copy()
        np.copyto(out, images[1 - p.side], where=aperture[:, :, None])
        t_after_blend = time.perf_counter_ns()

        facade(out, p, self.u, self.v)
        out[trim] = (255, 247, 178) if p.side else (101, 255, 240)
        t_after_facade = time.perf_counter_ns()

        aperture_px = int(np.count_nonzero(aperture))
        stats = {
            "aperture_px": aperture_px,
            "aperture_frac": aperture_px / float(self.width * self.height),
            "mask_ms": (t_after_mask - t0) / 1e6,
            "copy_blend_ms": (t_after_blend - t_after_mask) / 1e6,
            "facade_trim_ms": (t_after_facade - t_after_blend) / 1e6,
        }
        return out, stats

    def to_surface(self, out: np.ndarray) -> Any:
        """Convert an (H, W, 3) uint8 array into a pygame RGB Surface."""
        import pygame as pg

        return pg.image.frombuffer(out.tobytes(), (self.width, self.height), "RGB")
