"""Permanent RGB8 CPU golden-reference compositor (INV-05)."""

from __future__ import annotations

import math
import time
from typing import Any

import numpy as np

from relay.portal.depth import compute_visible_aperture
from relay.portal.geometry import HALF, H, W, Player, facade, make_grid, mask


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
        z_local_m: np.ndarray | None = None,
        z_portal_hit_m: np.ndarray | None = None,
        depth_epsilon_m: float = 0.005,
    ) -> tuple[np.ndarray, dict[str, Any]]:
        """Composite active and remote RGB8 views with optional planar -z depth occlusion."""
        t0 = time.perf_counter_ns()
        aperture, trim = mask(p, self.u, self.v)
        visible_aperture = aperture
        occluded_facade: np.ndarray | None = None

        if z_local_m is not None:
            expected = (self.height, self.width)
            z_local = np.asarray(z_local_m, dtype=np.float32)
            if z_local.shape != expected:
                raise ValueError(f"Expected z_local_m shape {expected}, got {z_local.shape}")

            c, s = math.cos(p.yaw), math.sin(p.yaw)
            fwd = c - self.u * s
            dist = p.z / np.maximum(fwd, 1e-9)
            hit_x = p.x + dist * (s + self.u * c)
            hit_y = 1.6 + self.v[:, None] * dist
            wall = (
                (fwd[None, :] > 0.0)
                & (hit_y >= 0.0)
                & ((np.abs(hit_x[None, :]) > HALF) | (hit_y >= 3.5))
            )
            plane_z = np.broadcast_to(
                np.where(fwd > 0.0, dist, np.inf).astype(np.float32)[None, :],
                expected,
            )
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

        active = images[p.side]
        out = active.copy()
        np.copyto(out, images[1 - p.side], where=visible_aperture[:, :, None])
        t_after_blend = time.perf_counter_ns()

        facade(out, p, self.u, self.v)
        out[trim] = (255, 247, 178) if p.side else (101, 255, 240)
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
