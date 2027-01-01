"""Permanent RGB8 CPU golden-reference compositor (INV-05)."""

from __future__ import annotations

import time
from typing import Any, Mapping

import numpy as np

from relay.portal.depth import compute_visible_aperture
from relay.portal.geometry import H, W, Player, door_view, image_keys, make_grid
from relay.portal.theme import PortalTheme
from relay.portal.transforms import PortalProjector


class CpuRgbCompositor:
    """Deterministic RGB8 software compositor preserving the v0.1 reference path."""

    def __init__(self, width: int = W, height: int = H) -> None:
        self.width = int(width)
        self.height = int(height)
        self.f, self.u, self.v = make_grid(self.width, self.height)
        self.projector = PortalProjector(self.width, self.height)
        # The doorway colours of each world; a world without an entry gets the neutral ones.
        self.themes: dict[str, PortalTheme] = {}

    def normalize_buffer(self, raw: bytes, *, bottom_up: bool = False) -> np.ndarray:
        """View raw packed RGB8 bytes as an (H, W, 3) uint8 array, flipping vertically if needed."""
        data = np.frombuffer(raw, np.uint8).reshape(self.height, self.width, 3)
        return data[::-1] if bottom_up else data

    def composite(
        self,
        images: Mapping[int | str, np.ndarray],
        p: Player,
        z_local_m: np.ndarray | None = None,
        z_portal_hit_m: np.ndarray | None = None,
        depth_epsilon_m: float = 0.005,
    ) -> tuple[np.ndarray, dict[str, Any]]:
        """Composite active and remote RGB8 views with optional planar -z depth occlusion."""
        t0 = time.perf_counter_ns()
        view = door_view(p)
        hits = self.projector.hits(view)
        aperture = hits.aperture(view)
        trim = hits.trim(view, aperture)
        wall = hits.wall(view)
        visible_aperture = aperture
        occluded_facade: np.ndarray | None = None

        if z_local_m is not None:
            expected = (self.height, self.width)
            z_local = np.asarray(z_local_m, dtype=np.float32)
            if z_local.shape != expected:
                raise ValueError(f"Expected z_local_m shape {expected}, got {z_local.shape}")

            plane_z = self.projector.plane_depth(hits)
            if z_portal_hit_m is not None:
                z_hit = np.asarray(z_portal_hit_m, dtype=np.float32)
                if z_hit.shape != expected:
                    raise ValueError(f"Expected z_portal_hit_m shape {expected}, got {z_hit.shape}")
            else:
                z_hit = plane_z

            visible_aperture = compute_visible_aperture(
                aperture, z_local, z_hit, depth_epsilon_m=depth_epsilon_m
            )
            eps32 = np.float32(depth_epsilon_m)
            wall_z = np.where(np.isfinite(z_hit), z_hit, plane_z)
            occluded_wall = (z_local + eps32) < wall_z
            occluded_trim = (z_local + eps32) < z_hit
            occluded_facade = (trim & occluded_trim) | (wall & ~trim & occluded_wall)
        t_after_mask = time.perf_counter_ns()

        active_key, remote_key = image_keys(p, images)
        active = images[active_key]
        out = active.copy()
        np.copyto(out, images[remote_key], where=visible_aperture[:, :, None])
        t_after_blend = time.perf_counter_ns()

        theme = self.themes.get(p.world_id, PortalTheme())
        hits.paint_wall(out, view, theme, wall)
        out[trim] = theme.trim
        if occluded_facade is not None:
            np.copyto(out, active, where=occluded_facade[:, :, None])
        t_after_facade = time.perf_counter_ns()

        aperture_px = int(np.count_nonzero(visible_aperture))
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
