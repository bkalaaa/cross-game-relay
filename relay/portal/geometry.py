"""Pure portal projection, ray-plane aperture, and traversal math."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

W, H = 640, 360
F = H / 2 / math.tan(math.pi / 6)
HALF = 1.65
U = (np.arange(W) + 0.5 - W / 2) / F
V = (H / 2 - np.arange(H) - 0.5) / F


def make_grid(width: int, height: int) -> tuple[float, np.ndarray, np.ndarray]:
    f = height / 2 / math.tan(math.pi / 6)
    u = (np.arange(width) + 0.5 - width / 2) / f
    v = (height / 2 - np.arange(height) - 0.5) / f
    return f, u, v


@dataclass
class Player:
    x: float = 0.0
    z: float = 4.3
    yaw: float = 0.0
    side: int = 0
    vx: float = 0.0
    vz: float = 0.0

    def view(self, side: int) -> dict[str, Any]:
        if side == self.side:
            return dict(x=self.x, z=self.z, yaw=self.yaw, active=True)
        return dict(x=-self.x, z=-self.z, yaw=self.yaw + math.pi, active=False)

    def move(self, dt: float) -> None:
        nx, nz = self.x + self.vx * dt, self.z + self.vz * dt
        if nz <= 0 and self.z > 0:
            # Test where the swept segment crosses, not where it ends.
            at = self.x + (nx - self.x) * self.z / (self.z - nz)
            if abs(at) < HALF - 0.14:
                nx, nz = -nx, -nz
                self.yaw = math.remainder(self.yaw + math.pi, math.tau)
                self.vx, self.vz = -self.vx, -self.vz
                self.side ^= 1
            else:
                nz = 0.015
                self.vz = 0
        self.x = max(-3.0, min(3.0, nx))
        self.z = max(0.001, min(11.0, nz))


def mask(p: Player, u: np.ndarray = U, v: np.ndarray = V) -> tuple[np.ndarray, np.ndarray]:
    # Intersect unnormalised world rays with the local z=0 plane.
    c, s = math.cos(p.yaw), math.sin(p.yaw)
    forward = c - u * s
    distance = p.z / np.maximum(forward, 1e-9)
    hit_x = p.x + distance * (s + u * c)
    inside = (forward > 0) & (abs(hit_x) < HALF)
    hit_y = 1.6 + v[:, None] * distance
    aperture = inside & (hit_y >= 0) & (hit_y < 3.5)
    trim = (
        (forward > 0)
        & (abs(hit_x) < HALF + 0.12)
        & (hit_y >= 0)
        & (hit_y < 3.62)
        & ~aperture
    )
    return aperture, trim


def facade(out: np.ndarray, p: Player, u: np.ndarray = U, v: np.ndarray = V) -> None:
    # Inset ribs around the aperture, on the plane shared by both scenes.
    c, s = math.cos(p.yaw), math.sin(p.yaw)
    ray = c - u * s
    d = p.z / np.maximum(ray, 1e-9)
    x = abs(p.x + d * (s + u * c))
    y = 1.6 + v[:, None] * d
    wall = (ray > 0) & (y >= 0) & ((x > HALF) | (y >= 3.5))
    ribs = np.maximum(x - HALF, y - 3.5)
    base, line, light = (
        [(79, 32, 49), (126, 50, 49), (251, 156, 78)],
        [(19, 24, 67), (37, 45, 106), (80, 151, 215)],
    )[p.side]
    out[wall] = base
    out[wall & ((ribs % 0.46) < 0.22)] = line
    out[wall & (((ribs % 0.92) < 0.023) | (abs(y - 0.14) < 0.018))] = light
    emblem = abs(x - 2.52) + abs(y - 1.72)
    out[wall & ((emblem < 0.14) | (abs(emblem - 0.34) < 0.027))] = light
