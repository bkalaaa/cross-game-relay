"""How the wall around a doorway looks: the pattern, shared by all worlds, and each world's colours."""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, NamedTuple

RGB = tuple[int, int, int]


class _Stripe(NamedTuple):
    every_m: float
    width_m: float


class _Baseboard(NamedTuple):
    height_m: float
    half_width_m: float


class _Emblem(NamedTuple):
    beside_m: float  # From the edge of the opening to the emblem's centre, on both sides.
    height_m: float
    core_m: float
    ring_m: float
    ring_half_width_m: float


# Distances on the wall in metres, for doorways of every size. Stripes are measured outwards from the opening.
RIB_STRIPE = _Stripe(every_m=0.46, width_m=0.22)
RIB_LINE = _Stripe(every_m=0.92, width_m=0.023)
BASEBOARD = _Baseboard(height_m=0.14, half_width_m=0.018)
EMBLEM = _Emblem(beside_m=0.87, height_m=1.72, core_m=0.14, ring_m=0.34, ring_half_width_m=0.027)


@dataclass(frozen=True)
class PortalTheme:
    """The colours of one world's side of a doorway. The defaults are neutral greys."""

    base: RGB = (44, 48, 54)
    line: RGB = (66, 71, 79)
    light: RGB = (150, 158, 168)
    trim: RGB = (232, 236, 240)

    @classmethod
    def from_config(cls, raw: Any, label: str = "theme") -> PortalTheme:
        """Read the colours ``base``, ``line``, ``light`` and ``trim``, each ``[r, g, b]`` in 0..255.

        Missing colours keep their default.
        """
        if raw is None:
            return cls()
        if not isinstance(raw, dict):
            raise ValueError(f"{label} must be a JSON object, got {raw!r}")
        unknown = sorted(set(raw) - {f.name for f in fields(cls)})
        if unknown:
            raise ValueError(f"{label} has unknown key(s) {unknown}")
        colours: dict[str, RGB] = {}
        for f in fields(cls):
            if f.name not in raw:
                continue
            value = raw[f.name]
            if (
                not isinstance(value, (list, tuple))
                or len(value) != 3
                or not all(isinstance(c, int) and not isinstance(c, bool) and 0 <= c <= 255 for c in value)
            ):
                raise ValueError(f"{label}.{f.name} must be three integers in 0..255, got {value!r}")
            colours[f.name] = (value[0], value[1], value[2])
        return cls(**colours)
