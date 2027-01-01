"""Convert Relay's canonical coordinates to those of your engine. Standard library only; copy it or port it.

Canonical: right-handed, +X right, +Y up, -Z forward, metres, quaternions as (x, y, z, w). Pick a basis from
``BASES`` by the axes of your engine, or write its three rows down yourself:

    from basis import BASES
    unity = BASES["lh_y_up_z_forward_m"]
    position = unity.position(cam["x"], cam["y"], cam["z"])
    rotation = unity.quaternion(*cam["rot_quat"])

Check the result with tools/relay_conformance.py: its axis_markers and camera_rotation checks find sign errors.
"""

from __future__ import annotations

from typing import NamedTuple

Vector = tuple[float, float, float]


class Basis(NamedTuple):
    """Axes of an engine: each row gives one engine axis in canonical (x, y, z), with entries 0, 1 or -1."""

    rows: tuple[Vector, Vector, Vector]
    units_per_m: float = 1.0

    @property
    def handedness(self) -> float:
        """1.0 if the engine is right-handed like Relay, -1.0 if it is left-handed."""
        (a, b, c), (d, e, f), (g, h, i) = self.rows
        return a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)

    def direction(self, x: float, y: float, z: float) -> Vector:
        """Convert a direction without a length, such as a normal."""
        return tuple(a * x + b * y + c * z for a, b, c in self.rows)  # type: ignore[return-value]

    def position(self, x: float, y: float, z: float) -> Vector:
        """Convert a position or a linear velocity (``camera.vel``)."""
        return tuple(v * self.units_per_m for v in self.direction(x, y, z))  # type: ignore[return-value]

    def angular_velocity(self, x: float, y: float, z: float) -> Vector:
        """Convert ``camera.ang_vel`` (rad/s). In a left-handed engine positive turns run the other way."""
        sign = self.handedness
        return tuple(v * sign for v in self.direction(x, y, z))  # type: ignore[return-value]

    def quaternion(self, x: float, y: float, z: float, w: float) -> tuple[float, float, float, float]:
        """Convert a rotation such as ``camera.rot_quat``; the result turns the engine's own axes."""
        return (*self.angular_velocity(x, y, z), w)

    def plane(self, nx: float, ny: float, nz: float, d: float) -> tuple[float, float, float, float]:
        """Convert ``oblique_clip_plane`` to a camera space whose axes are the engine's own.

        Many engines hand their shaders and projection matrices a view space that is right-handed with -Z
        forward whatever their world looks like. Such a view space needs no conversion.
        """
        return (*self.direction(nx, ny, nz), d * self.units_per_m)


BASES = {
    # Godot, OpenGL
    "rh_y_up_minus_z_forward_m": Basis(((1, 0, 0), (0, 1, 0), (0, 0, 1))),
    # Panda3D, Blender objects
    "rh_z_up_y_forward_m": Basis(((1, 0, 0), (0, 0, -1), (0, 1, 0))),
    # Unity
    "lh_y_up_z_forward_m": Basis(((1, 0, 0), (0, 1, 0), (0, 0, -1))),
    # Unreal
    "lh_z_up_x_forward_cm": Basis(((0, 0, -1), (1, 0, 0), (0, 1, 0)), 100.0),
}
