"""Static geometry of the three worlds, and a mask comparison with a pixel tolerance.

Boxes are written in Relay's canonical basis (metres, +X right, +Y up, -Z forward) from the scene code of
each world. Moving objects (gems, rings, rotating frames) all stand at z > 5.5, behind a camera that faces
the doorway, and are left out.
"""

from __future__ import annotations

import math

import numpy as np

from tools.analytic_depth import Box


def godot_world() -> list[Box]:
    """Static boxes of sun/world.gd."""
    boxes = [Box((0, -0.15, 15), (60, 0.28, 30))]
    boxes += [Box((x, 0, z + 0.5), (0.974, 0.02, 0.974)) for x in range(-3, 4) for z in range(12)]
    for side in (-1, 1):
        for i in range(6):
            x, z = 4 * side, 1 + i * 2
            boxes.append(Box((x, 1.9, z), (0.58, 3.8, 0.58)))
            boxes += [Box((x, h, z), (0.94, 0.42, 0.94)) for h in (0.22, 3.6)]
            boxes.append(Box((x, 4.1, z), (0.92, 0.4, 2)))
            boxes.append(Box((side * (8 + i * 2), 0.4, 6 + i * 3), (5, 5 + i, 5), roll=0.7))
    return boxes


def panda_world() -> list[Box]:
    """Static boxes of moon.py."""
    boxes = [Box((0, -0.1, 15), (55, 0.19, 30))]
    boxes += [Box((x, 0, 14), (0.017, 0.015, 28)) for x in range(-6, 7)]
    boxes += [Box((0, 0, z), (12, 0.015, 0.018)) for z in range(1, 29)]
    for side in (-1, 1):
        for i in range(20):
            h = 3 + 2 * math.sin(i * 1.6)
            x = side * (5.2 + 1.2 * math.sin(i))
            boxes.append(Box((x, h / 2, i + 1), (1.55, h, 0.94)))
            boxes.append(Box((x, h, i + 1), (1.58, 0.075, 0.97)))
        boxes.append(Box((side * 3.4, 0.035, 9), (0.075, 0.055, 18)))
    return boxes


def vespera_world() -> list[Box]:
    """Static boxes of adapters/unity/Assets/Relay/Core/Vespera.cs."""
    boxes = [Box((0, -0.1, 10), (90, 0.2, 100))]
    for side in (-1, 1):
        for i in range(9):
            h = 4.4 + 2.2 * abs(math.sin(i * 1.9 + side))
            x, z = side * (5.3 + 0.8 * (i * 7 % 3)), 0.9 + 2.9 * i
            boxes.append(Box((x, h / 2, z), (1.3, h, 0.85)))
            boxes.append(Box((x - side * 0.66, h * 0.47, z), (0.03, h * 0.8, 0.07)))
            boxes.append(Box((x - side * 0.3, h * 0.6, z - 0.43), (0.05, h * 0.5, 0.03)))
        boxes += [Box((side * 3.4, 0.02, 1 + 2 * i), (0.06, 0.04, 1.9)) for i in range(13)]
        for i in range(4):
            h = 3.5 + 1.7 * ((i * 5 + side + 1) % 4)
            x, z = side * (1.6 + 3.1 * i), -10 - 2.3 * (i * 3 % 4)
            boxes.append(Box((x, h / 2, z), (1.5, h, 1)))
            boxes.append(Box((x, h * 0.55, z + 0.51), (0.08, h * 0.7, 0.03)))
    boxes += [Box((0, 0.006, 1.2 + 2 * i), (6.7, 0.012, 0.09)) for i in range(12)]
    boxes.append(Box((0, 3.7, 27), (3, 7.4, 1.2)))
    boxes += [Box((x, 3.7, 26.38), (0.07, 6.4, 0.04)) for x in (-0.8, 0.8)]
    return boxes


def edge_distance_ok(
    got: np.ndarray, want: np.ndarray, *, tolerance_px: int = 1, ignore: np.ndarray | None = None
) -> tuple[bool, int]:
    """Compare two masks. Each pixel must have an equal pixel in the other mask within the tolerance.

    ``ignore`` marks pixels where ``got`` is unknown.

    Returns (within tolerance, number of differing pixels).
    """

    def grow(mask: np.ndarray) -> np.ndarray:
        out = mask.copy()
        for _ in range(tolerance_px):
            pad = np.pad(out, 1)
            out = np.logical_or.reduce(
                [pad[1 + dy : pad.shape[0] - 1 + dy, 1 + dx : pad.shape[1] - 1 + dx]
                 for dy in (-1, 0, 1) for dx in (-1, 0, 1)]
            )
        return out

    unknown = np.zeros_like(got) if ignore is None else ignore
    bad = (got & ~grow(want)) | (want & ~grow(got | unknown))
    bad |= (~got & ~grow(~want)) | (~want & ~grow(~got))
    bad &= ~unknown
    return not bad.any(), int(np.count_nonzero((got ^ want) & ~unknown))
