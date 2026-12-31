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


def camera_pitch(p: Player) -> float:
    """Return the camera pitch of a player that has one (+ looks up), else 0."""
    return float(getattr(p, "pitch", 0.0))


def plane_hits(
    p: Player, u: np.ndarray = U, v: np.ndarray = V
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Intersect unnormalised world rays with the local z=0 plane.

    Returns (forward, distance, hit_x, hit_y). Rays have a camera-space -z of 1, so ``distance`` is
    the planar depth of the hit, valid where ``forward > 0``. Without pitch the first three depend
    only on the column and stay 1-D, which keeps the v0.1 reference path unchanged and fast.
    """
    c, s = math.cos(p.yaw), math.sin(p.yaw)
    pitch = camera_pitch(p)
    if pitch == 0.0:
        forward = c - u * s
        distance = p.z / np.maximum(forward, 1e-9)
        return forward, distance, p.x + distance * (s + u * c), 1.6 + v[:, None] * distance
    cp, sp = math.cos(pitch), math.sin(pitch)
    level = cp - v[:, None] * sp
    forward = c * level - u * s
    distance = p.z / np.maximum(forward, 1e-9)
    hit_x = p.x + distance * (s * level + u * c)
    hit_y = 1.6 + (sp + v[:, None] * cp) * distance
    return forward, distance, hit_x, hit_y


def mask(p: Player, u: np.ndarray = U, v: np.ndarray = V) -> tuple[np.ndarray, np.ndarray]:
    forward, _, hit_x, hit_y = plane_hits(p, u, v)
    inside = (forward > 0) & (abs(hit_x) < HALF)
    aperture = inside & (hit_y >= 0) & (hit_y < 3.5)
    trim = (
        (forward > 0)
        & (abs(hit_x) < HALF + 0.12)
        & (hit_y >= 0)
        & (hit_y < 3.62)
        & ~aperture
    )
    return aperture, trim


def count_aperture_pixels(
    p: Player,
    width: int = W,
    height: int = H,
    f: float | None = None,
    v: np.ndarray | None = None,
) -> int:
    """Count exact portal aperture pixels, in O(height) via linear half-line clipping without pitch."""
    if width <= 0 or height <= 0:
        return 0
    focal = (height / 2 / math.tan(math.pi / 6)) if f is None else float(f)
    v_arr = ((height / 2 - np.arange(height) - 0.5) / focal) if v is None else v
    if camera_pitch(p) != 0.0:
        u_arr = (np.arange(width) + 0.5 - width / 2) / focal
        return int(np.count_nonzero(mask(p, u_arr, np.asarray(v_arr))[0]))

    c, s = math.cos(p.yaw), math.sin(p.yaw)
    u_min = (0.5 - width / 2) / focal
    u_max = (width - 0.5 - width / 2) / focal
    lo = u_min
    hi = u_max

    def _clip_const(a: float, b: float, strict: bool) -> bool:
        nonlocal lo, hi
        if a == 0.0:
            return (b > 0.0) if strict else (b >= 0.0)
        bound = -b / a
        if a > 0.0:
            if bound > lo:
                lo = bound
        else:
            if bound < hi:
                hi = bound
        return lo <= hi

    # Constraint 1: forward = c - u * s > 0
    if not _clip_const(-s, c, strict=True):
        return 0
    # Constraint 2: hit_x < HALF  =>  (HALF - x)*(c - u*s) - z*(s + u*c) > 0
    if not _clip_const(-(HALF - p.x) * s - p.z * c, (HALF - p.x) * c - p.z * s, strict=True):
        return 0
    # Constraint 3: hit_x > -HALF => (x + HALF)*(c - u*s) + z*(s + u*c) > 0
    if not _clip_const(-(p.x + HALF) * s + p.z * c, (p.x + HALF) * c + p.z * s, strict=True):
        return 0

    def _is_inside_col(col: int, vr: float) -> bool:
        if col < 0 or col >= width:
            return False
        uc = (col + 0.5 - width / 2) / focal
        fwd = c - uc * s
        if fwd <= 0.0:
            return False
        dist = p.z / max(fwd, 1e-9)
        hit_x = p.x + dist * (s + uc * c)
        if abs(hit_x) >= HALF:
            return False
        hit_y = 1.6 + vr * dist
        return 0.0 <= hit_y < 3.5

    total = 0
    half_w = width / 2.0
    eps = 1e-9
    for vr in v_arr:
        r_lo = lo
        r_hi = hi
        vf = float(vr)
        # hit_y >= 0   => (-1.6*s)*u + (1.6*c + vr*z) >= 0
        a0, b0 = -1.6 * s, 1.6 * c + vf * p.z
        if a0 == 0.0:
            if b0 < 0.0:
                continue
        elif a0 > 0.0:
            bound = -b0 / a0
            if bound > r_lo:
                r_lo = bound
        else:
            bound = -b0 / a0
            if bound < r_hi:
                r_hi = bound
        # hit_y < 3.5  => (1.9*s)*u + (-1.9*c + vr*z) < 0  => (-1.9*s)*u + (1.9*c - vr*z) > 0
        a1, b1 = -1.9 * s, 1.9 * c - vf * p.z
        if a1 == 0.0:
            if b1 <= 0.0:
                continue
        elif a1 > 0.0:
            bound = -b1 / a1
            if bound > r_lo:
                r_lo = bound
        else:
            bound = -b1 / a1
            if bound < r_hi:
                r_hi = bound

        if r_lo > r_hi + eps:
            continue

        c_lo = max(0, int(math.floor(r_lo * focal + half_w - 0.5)) - 1)
        c_hi = min(width - 1, int(math.ceil(r_hi * focal + half_w - 0.5)) + 1)
        while c_lo <= c_hi and not _is_inside_col(c_lo, vf):
            c_lo += 1
        while c_hi >= c_lo and not _is_inside_col(c_hi, vf):
            c_hi -= 1
        if c_lo <= c_hi:
            total += c_hi - c_lo + 1
    return total


def facade(out: np.ndarray, p: Player, u: np.ndarray = U, v: np.ndarray = V) -> None:
    # Inset ribs around the aperture, on the plane shared by both scenes.
    ray, _, hit_x, y = plane_hits(p, u, v)
    x = abs(hit_x)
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
