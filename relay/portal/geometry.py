"""The player of a two-world session, and the image-level helpers of its doorway.

All math is in ``relay.portal.transforms``; the functions here apply it to a ``Player``.
"""

from __future__ import annotations

import math
from dataclasses import InitVar, dataclass
from typing import Any, Mapping

import numpy as np

from relay.portal.theme import PortalTheme
from relay.portal.transforms import (
    EYE_HEIGHT_M,
    CameraPose,
    DoorView,
    PlaneHits,
    PortalFrame,
    PortalLink,
    RoomBounds,
    count_aperture,
    move_through_doorways,
)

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


SPAWN_DISTANCE_M = 4.3
# How far a player can look up and down. At 90 degrees the heading would be lost.
MAX_PITCH_RAD = math.radians(80.0)


def default_link(world_a: str = "world_a", world_b: str = "world_b") -> PortalLink:
    """The doorway used without a configuration: at the origin of both worlds, open towards +z."""
    return PortalLink(
        link_id="link",
        portal_a=PortalFrame(world_a, "doorway", 0.0, 0.0, 0.0, 0.0, width_m=2 * HALF),
        portal_b=PortalFrame(world_b, "doorway", 0.0, 0.0, 0.0, 0.0, width_m=2 * HALF),
    )


DEFAULT_LINK = default_link()


@dataclass
class Player:
    """The player of a two-world session: a camera pose in ``world_id``, and the doorway ``link``.

    ``side`` is the position of that world in the link, 0 or 1. It is kept for callers that number
    the two worlds, and follows ``world_id``. As an argument it can also be a world_id. A player made
    without a link stands for "the first world" or "the second world" of any session with the default
    doorway. ``y`` is the height of the eyes. Worlds without an entry in ``bounds`` get the default room.
    """

    x: float = 0.0
    z: float = SPAWN_DISTANCE_M
    yaw: float = 0.0
    side: InitVar[int | str] = 0
    vx: float = 0.0
    vz: float = 0.0
    y: float = EYE_HEIGHT_M
    link: PortalLink = DEFAULT_LINK
    bounds: Mapping[str, RoomBounds] | None = None
    world_id: str | None = None
    pitch: float = 0.0  # + looks up
    yaw_rate: float = 0.0  # rad/s, set by look()
    pitch_rate: float = 0.0

    def __post_init__(self, side: int | str) -> None:
        if self.world_id is None:
            self.world_id = self._world_of(side)
        self.link.leaves_from(self.world_id)  # Raises for a world that is not part of the link.

    @classmethod
    def in_front_of(
        cls,
        link: PortalLink,
        world_id: str,
        bounds: Mapping[str, RoomBounds] | None = None,
        *,
        x: float = 0.0,
        z: float = SPAWN_DISTANCE_M,
        yaw: float = 0.0,
    ) -> Player:
        """Place a player at a doorway: ``x`` metres right of it, ``z`` in front of it, ``yaw`` off it."""
        door = link.endpoints(link.leaves_from(world_id))[0]
        wx, wy, wz = door.to_world(x, EYE_HEIGHT_M, z)
        wx, wz = (bounds or {}).get(world_id, RoomBounds()).clamp(wx, wz)
        return cls(x=wx, y=wy, z=wz, yaw=yaw + door.yaw, link=link, bounds=bounds, world_id=world_id)

    def _world_of(self, side: int | str) -> str:
        if isinstance(side, str):
            return side
        if side not in (0, 1):
            raise ValueError(f"side must be 0, 1 or a world_id, got {side!r}")
        return self.link.world_ids[side]

    @property
    def portal(self) -> PortalFrame:
        """The doorway in the player's world."""
        return self.link.endpoints(self.link.leaves_from(self.world_id))[0]

    @property
    def remote_world_id(self) -> str:
        """The world on the other side of the doorway."""
        return self.link.endpoints(self.link.leaves_from(self.world_id))[1].world_id

    @property
    def camera(self) -> CameraPose:
        """The player's own view."""
        return CameraPose(
            self.x, self.y, self.z, self.yaw, self.pitch, self.world_id,
            (self.vx, 0.0, self.vz), self.yaw_rate, self.pitch_rate,
        )

    def camera_in(self, world: int | str) -> CameraPose:
        """The view that ``world`` must draw: the player's own, or the same view through the doorway."""
        world_id = self._world_of(world)
        if world_id == self.world_id:
            return self.camera
        self.link.leaves_from(world_id)
        reverse = self.link.leaves_from(self.world_id)
        x, y, z, yaw = self.link.carry(self.x, self.y, self.z, self.yaw, reverse=reverse)
        vel = self.link.carry_velocity((self.vx, 0.0, self.vz), reverse=reverse)
        return CameraPose(x, y, z, yaw, self.pitch, world_id, vel, self.yaw_rate, self.pitch_rate)

    def view(self, side: int | str) -> dict[str, Any]:
        """``camera_in`` as the camera fields of a v0.1 request."""
        cam = self.camera_in(side)
        return dict(x=cam.x, z=cam.z, yaw=cam.yaw, active=cam.world_id == self.world_id)

    def look(self, turn: float, tilt: float, dt: float) -> None:
        """Turn by ``turn`` (+ right) and ``tilt`` (+ up) radians within ``dt`` seconds."""
        pitch = max(-MAX_PITCH_RAD, min(MAX_PITCH_RAD, self.pitch + tilt))
        self.yaw_rate = turn / dt if dt > 0 else 0.0
        self.pitch_rate = (pitch - self.pitch) / dt if dt > 0 else 0.0
        self.yaw += turn
        self.pitch = pitch

    def walk(self, ahead: float, right: float, speed: float) -> None:
        """Set a level velocity from the heading. Looking up or down does not change the speed."""
        speed /= max(1.0, math.hypot(ahead, right))
        c, s = math.cos(self.yaw), math.sin(self.yaw)
        self.vx, self.vz = speed * (right * c + ahead * s), speed * (right * s - ahead * c)

    def move(self, dt: float) -> None:
        """Walk with the current velocity: through the doorway, along walls, inside the room bounds."""
        bounds = self.bounds or {}
        res = move_through_doorways(
            self.world_id,
            (self.x, self.y, self.z),
            (self.x + self.vx * dt, self.y, self.z + self.vz * dt),
            (self.vx, 0.0, self.vz),
            self.yaw,
            self.pitch,
            lambda world_id: [(self.link, self.link.leaves_from(world_id))],
            bounds={w: bounds.get(w, RoomBounds()) for w in self.link.world_ids},
        )
        self.x, self.y, self.z = (float(v) for v in res["pos"])
        self.vx, _, self.vz = (float(v) for v in res["vel"])
        self.yaw = res["yaw"]
        self.world_id = res["world_id"]


def _side(p: Player) -> int:
    return p.link.world_ids.index(p.world_id)


def _set_side(p: Player, side: int | str) -> None:
    p.world_id = p._world_of(side)


# Not in the class body, where it would be taken for the default value of the constructor argument.
Player.side = property(_side, _set_side)  # type: ignore[assignment]


def door_view(p: Player) -> DoorView:
    """Return the player's camera in the frame of the doorway in front of them."""
    return DoorView.of(p.camera, p.portal)


def image_keys(p: Player, *images: Mapping[Any, Any] | None) -> tuple[Any, Any]:
    """Return the keys of the player's world and of the other one in mappings with one entry per world.

    Keys are world_ids, or the numbers 0 and 1 (``Player.side``) from callers that number the worlds.
    """
    if any(isinstance(key, str) for m in images if m for key in m):
        return p.world_id, p.remote_world_id
    return p.side, 1 - p.side


def mask(p: Player, u: np.ndarray = U, v: np.ndarray = V) -> tuple[np.ndarray, np.ndarray]:
    """Return the (aperture, trim) masks for the pixel grid ``u``, ``v``."""
    view = door_view(p)
    hits = PlaneHits.of(view, u, v)
    aperture = hits.aperture(view)
    return aperture, hits.trim(view, aperture)


def count_aperture_pixels(
    p: Player,
    width: int = W,
    height: int = H,
    f: float | None = None,
    v: np.ndarray | None = None,
) -> int:
    """Count the pixels that ``mask`` marks as aperture."""
    if width <= 0 or height <= 0:
        return 0
    focal = (height / 2 / math.tan(math.pi / 6)) if f is None else float(f)
    v_arr = ((height / 2 - np.arange(height) - 0.5) / focal) if v is None else v
    return count_aperture(door_view(p), width, height, focal, v_arr)


def facade(
    out: np.ndarray,
    p: Player,
    u: np.ndarray = U,
    v: np.ndarray = V,
    theme: PortalTheme = PortalTheme(),
) -> None:
    """Paint the wall around the doorway into ``out``."""
    view = door_view(p)
    hits = PlaneHits.of(view, u, v)
    hits.paint_wall(out, view, theme, hits.wall(view))
