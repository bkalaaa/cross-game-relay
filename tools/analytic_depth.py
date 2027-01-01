"""Analytic planar depth of boxes, to check the depth an adapter sends against known geometry.

Canonical basis (metres, +X right, +Y up, -Z forward). The ray caster shares no code with the compositors
or the adapters.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from relay.portal.transforms import CameraPose


@dataclass(frozen=True)
class Box:
    """A box with its centre, full size and rotation around its own Z axis."""

    center: tuple[float, float, float]
    size: tuple[float, float, float]
    roll: float = 0.0


# The scene variant "foreground_pillar" (docs/SYSTEM_DESIGN_AGENTS.md Section 5.4) adds this one opaque box
# to a world's normal scene.
PILLAR_VARIANT = "foreground_pillar"
PILLAR = Box((0.7, 1.3, 2.0), (0.4, 2.6, 0.4))

# The scene variant "exit_wall" (Section 5.3) adds an unlit magenta wall behind the doorway, an unlit yellow
# marker just in front of it, an unlit cyan backdrop far beyond it, and a uniform blue sky.
WALL_VARIANT = "exit_wall"
WALL = Box((0.0, 1.8, -0.8), (6.0, 3.6, 0.1))
EXIT_MARKER = Box((-0.9, 1.0, 0.06), (1.0, 1.0, 0.1))
BACKDROP = Box((0.0, 16.0, 35.0), (12.0, 10.0, 1.0))


# The scene variant "axis_markers" adds one unlit box on each canonical axis: red to the right, green up and
# blue ahead of a visitor who looks at the doorway.
MARKERS_VARIANT = "axis_markers"
AXIS_MARKERS = {
    "red": Box((1.2, 1.6, 2.0), (0.5, 0.5, 0.5)),
    "green": Box((0.0, 2.5, 2.0), (0.5, 0.5, 0.5)),
    "blue": Box((0.0, 1.6, 1.5), (0.5, 0.7, 0.5)),
}


_CORNERS = np.array([(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)], dtype=np.float64)


def render_depth(
    boxes: list[Box], cam: CameraPose, width: int, height: int
) -> tuple[np.ndarray, np.ndarray]:
    """Return per pixel the planar camera-space -z and index of the nearest box (inf and -1 if none)."""
    focal = height / 2 / math.tan(math.pi / 6)
    u = (np.arange(width) + 0.5 - width / 2) / focal
    v = (height / 2 - np.arange(height) - 0.5) / focal
    # dot(ray, forward) is 1, so the ray parameter is the planar depth and not the Euclidean distance.
    rays = cam.forward() + u[None, :, None] * cam.right() + v[:, None, None] * cam.up()
    best = np.full((height, width), np.inf)
    index = np.full((height, width), -1)
    for i, box in enumerate(boxes):
        c, s = math.cos(box.roll), math.sin(box.roll)
        to_box = np.array([[c, s, 0.0], [-s, c, 0.0], [0.0, 0.0, 1.0]])
        origin = to_box @ (cam.pos() - np.asarray(box.center, dtype=np.float64))
        half = np.asarray(box.size, dtype=np.float64) / 2
        # Only the pixel rectangle around the projected corners can show the box.
        corners = (_CORNERS * half - origin) @ to_box
        depth = corners @ cam.forward()
        if (depth <= 0).all():
            continue
        rows, cols = slice(None), slice(None)
        if (depth > 1e-3).all():
            px = corners @ cam.right() / depth * focal + width / 2
            py = height / 2 - corners @ cam.up() / depth * focal
            cols = slice(max(0, int(px.min()) - 1), max(0, int(px.max()) + 2))
            rows = slice(max(0, int(py.min()) - 1), max(0, int(py.max()) + 2))
        dirs = rays[rows, cols] @ to_box.T
        with np.errstate(divide="ignore", invalid="ignore"):
            t0, t1 = (-half - origin) / dirs, (half - origin) / dirs
        low, high = np.minimum(t0, t1), np.maximum(t0, t1)
        # Much faster than max(axis=-1) over an axis of three.
        enter = np.maximum(np.maximum(low[..., 0], low[..., 1]), low[..., 2])
        leave = np.minimum(np.minimum(high[..., 0], high[..., 1]), high[..., 2])
        nearer = (enter > 0) & (enter <= leave) & (enter < best[rows, cols])
        best[rows, cols] = np.where(nearer, enter, best[rows, cols])
        index[rows, cols] = np.where(nearer, i, index[rows, cols])
    return best, index


def interior(index: np.ndarray) -> np.ndarray:
    """Return the pixels whose 3x3 neighbourhood shows a single box, so no edge can affect them."""
    pad = np.pad(index, 1, mode="edge")
    same = index >= 0
    for dy in (0, 1, 2):
        for dx in (0, 1, 2):
            same &= pad[dy : dy + index.shape[0], dx : dx + index.shape[1]] == index
    return same
