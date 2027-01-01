"""Rigid SE(3) upright portal transforms, camera pitch, swept crossing, and unified projector."""

from __future__ import annotations

import math
from dataclasses import dataclass, fields, replace
from typing import Any, Callable, Mapping, NamedTuple, Sequence

import numpy as np

from relay.portal.theme import BASEBOARD, EMBLEM, RIB_LINE, RIB_STRIPE, PortalTheme

_HALF_TURN_Y = np.diag([-1.0, 1.0, -1.0, 1.0])

EYE_HEIGHT_M = 1.6
PLAYER_RADIUS_M = 0.14
# A crossing ends at least this far in front of the exit doorway, so crossing back needs real movement.
EXIT_HYSTERESIS_M = 0.05
# A player stopped by a wall stands this far in front of it.
WALL_GAP_M = 0.015
_MAX_CONTACTS = 8


def rotation_quaternion(yaw: float, pitch: float) -> tuple[float, float, float, float]:
    """Return the camera-to-world rotation ``R_y(-yaw) @ R_x(pitch)`` as ``(qx, qy, qz, qw)``.

    The one place where Relay turns yaw and pitch into a quaternion. Roll is always 0.
    """
    sy, cy = math.sin(yaw / 2), math.cos(yaw / 2)
    sp, cp = math.sin(pitch / 2), math.cos(pitch / 2)
    return cy * sp, -sy * cp, sy * sp, cy * cp


@dataclass(frozen=True)
class CameraPose:
    """Canonical RH Y-up -Z-forward camera pose (yaw right +, pitch up +, roll 0) and its motion.

    Yaw and pitch are the only stored orientation: the matrix, the quaternion and the angular velocity
    follow from them. ``vel`` is in world space, in m/s. The rates are in rad/s with the signs of yaw and
    pitch.
    """

    x: float
    y: float
    z: float
    yaw: float
    pitch: float = 0.0
    world_id: str = "world_a"
    vel: tuple[float, float, float] = (0.0, 0.0, 0.0)
    yaw_rate: float = 0.0
    pitch_rate: float = 0.0

    @property
    def ang_vel(self) -> tuple[float, float, float]:
        """Return the angular velocity in world space (rad/s, right-handed)."""
        return (
            self.pitch_rate * math.cos(self.yaw), -self.yaw_rate, self.pitch_rate * math.sin(self.yaw)
        )

    def to_wire(self, fov_v_deg: float) -> dict[str, Any]:
        """Return the ``camera`` object of a v0.2+ ``frame_req``."""
        return {
            "x": self.x,
            "y": self.y,
            "z": self.z,
            "yaw": self.yaw,
            "pitch": self.pitch,
            "rot_quat": list(rotation_quaternion(self.yaw, self.pitch)),
            "vel": list(self.vel),
            "ang_vel": list(self.ang_vel),
            "fov_v_deg": fov_v_deg,
        }

    def pos(self) -> np.ndarray:
        """Return world-space position vector [x, y, z]."""
        return np.array([self.x, self.y, self.z], dtype=np.float64)

    def forward(self) -> np.ndarray:
        """Return unit forward vector: (sin(yaw)*cos(pitch), sin(pitch), -cos(yaw)*cos(pitch))."""
        cp = math.cos(self.pitch)
        sp = math.sin(self.pitch)
        sy = math.sin(self.yaw)
        cy = math.cos(self.yaw)
        return np.array([sy * cp, sp, -cy * cp], dtype=np.float64)

    def right(self) -> np.ndarray:
        """Return unit right vector (roll = 0): (cos(yaw), 0, sin(yaw))."""
        return np.array([math.cos(self.yaw), 0.0, math.sin(self.yaw)], dtype=np.float64)

    def up(self) -> np.ndarray:
        """Return unit camera up vector: cross(right, forward)."""
        return np.cross(self.right(), self.forward())

    def world_matrix(self) -> np.ndarray:
        """Return 4x4 camera-to-world transform T_{W -> cam}."""
        r = self.right()
        u = self.up()
        back = -self.forward()
        mat = np.eye(4, dtype=np.float64)
        mat[:3, 0] = r
        mat[:3, 1] = u
        mat[:3, 2] = back
        mat[:3, 3] = (self.x, self.y, self.z)
        return mat

    def view_matrix(self) -> np.ndarray:
        """Return 4x4 world-to-camera view matrix inv(world_matrix())."""
        w = self.world_matrix()
        rot_t = w[:3, :3].T
        view = np.eye(4, dtype=np.float64)
        view[:3, :3] = rot_t
        view[:3, 3] = -rot_t @ w[:3, 3]
        return view

    @classmethod
    def from_world_matrix(cls, mat: np.ndarray, world_id: str) -> CameraPose:
        """Construct an upright CameraPose (roll = 0) from a 4x4 camera-to-world matrix."""
        m = np.asarray(mat, dtype=np.float64)
        if m.shape != (4, 4):
            raise ValueError(f"Expected 4x4 matrix, got {m.shape}")
        fwd = -m[:3, 2]
        sin_pitch = max(-1.0, min(1.0, float(fwd[1])))
        pitch = math.asin(sin_pitch)
        if abs(math.cos(pitch)) > 1e-9:
            yaw = math.atan2(float(fwd[0]), float(-fwd[2]))
        else:
            right = m[:3, 0]
            yaw = math.atan2(float(right[2]), float(right[0]))
        return cls(
            x=float(m[0, 3]),
            y=float(m[1, 3]),
            z=float(m[2, 3]),
            yaw=math.remainder(yaw, math.tau),
            pitch=pitch,
            world_id=world_id,
        )


@dataclass(frozen=True)
class PortalFrame:
    """Rigid upright doorway frame: origin bottom-center, +X right, +Y up, +Z outward normal."""

    world_id: str
    portal_id: str
    x: float
    y: float
    z: float
    yaw: float
    width_m: float = 3.3
    height_m: float = 3.5
    trim_m: float = 0.12

    def __post_init__(self) -> None:
        for name in ("x", "y", "z", "yaw", "width_m", "height_m", "trim_m"):
            if not math.isfinite(getattr(self, name)):
                raise ValueError(f"Portal {name} must be finite, got {getattr(self, name)}")
        if self.trim_m < 0.0:
            raise ValueError(f"Portal trim_m must be >= 0, got {self.trim_m}")
        if self.width_m <= 0.0:
            raise ValueError(f"Portal width_m must be > 0, got {self.width_m}")
        if self.height_m <= 0.0:
            raise ValueError(f"Portal height_m must be > 0, got {self.height_m}")

    @property
    def half_width_m(self) -> float:
        return self.width_m * 0.5

    @property
    def fits_player(self) -> bool:
        """Whether the opening is wide and high enough for the player."""
        return self.half_width_m > PLAYER_RADIUS_M and EYE_HEIGHT_M <= self.height_m - PLAYER_RADIUS_M

    def origin(self) -> np.ndarray:
        """Return world-space bottom-center aperture origin."""
        return np.array([self.x, self.y, self.z], dtype=np.float64)

    def right(self) -> np.ndarray:
        """Return world-space portal +X unit vector (consistent with R_y(-yaw))."""
        return np.array([math.cos(self.yaw), 0.0, math.sin(self.yaw)], dtype=np.float64)

    def up(self) -> np.ndarray:
        """Return world-space portal +Y unit vector (upright doorway: (0, 1, 0))."""
        return np.array([0.0, 1.0, 0.0], dtype=np.float64)

    def normal(self) -> np.ndarray:
        """Return world-space outward +Z unit normal pointing into the room."""
        return np.array([-math.sin(self.yaw), 0.0, math.cos(self.yaw)], dtype=np.float64)

    def local_to_world(self) -> np.ndarray:
        """Return 4x4 portal-local-to-world matrix T_{P -> W}."""
        c = math.cos(self.yaw)
        s = math.sin(self.yaw)
        mat = np.eye(4, dtype=np.float64)
        mat[0, 0] = c
        mat[0, 2] = -s
        mat[2, 0] = s
        mat[2, 2] = c
        mat[:3, 3] = (self.x, self.y, self.z)
        return mat

    def world_to_local(self) -> np.ndarray:
        """Return 4x4 world-to-portal-local matrix T_{W -> P}."""
        l2w = self.local_to_world()
        rot_t = l2w[:3, :3].T
        inv = np.eye(4, dtype=np.float64)
        inv[:3, :3] = rot_t
        inv[:3, 3] = -rot_t @ l2w[:3, 3]
        return inv

    def signed_distance(self, point_world: np.ndarray | Sequence[float]) -> float:
        """Return signed distance from point_world to the portal plane (+ on room side)."""
        pt = np.asarray(point_world, dtype=np.float64)
        return float(np.dot(pt - self.origin(), self.normal()))

    def to_local(self, x: float, y: float, z: float) -> tuple[float, float, float]:
        """Convert a world-space point to this doorway's frame."""
        c, s = math.cos(self.yaw), math.sin(self.yaw)
        dx, dz = x - self.x, z - self.z
        return dx * c + dz * s, y - self.y, dz * c - dx * s

    def to_world(self, x: float, y: float, z: float) -> tuple[float, float, float]:
        """Convert a point in this doorway's frame to world space."""
        c, s = math.cos(self.yaw), math.sin(self.yaw)
        return self.x + (x * c - z * s), y + self.y, self.z + (x * s + z * c)

    def aperture_corners_world(self) -> np.ndarray:
        """Return (4, 3) aperture corners in world space: BL, BR, TR, TL."""
        hw = self.half_width_m
        local = np.array(
            [
                [-hw, 0.0, 0.0, 1.0],
                [hw, 0.0, 0.0, 1.0],
                [hw, self.height_m, 0.0, 1.0],
                [-hw, self.height_m, 0.0, 1.0],
            ],
            dtype=np.float64,
        )
        return (self.local_to_world() @ local.T).T[:, :3]


@dataclass(frozen=True)
class PortalLink:
    """Rigid SE(3) bidirectional link pairing two upright PortalFrames (s = 1.0)."""

    link_id: str
    portal_a: PortalFrame
    portal_b: PortalFrame

    def __post_init__(self) -> None:
        a, b = self.portal_a, self.portal_b
        if (a.width_m, a.height_m) != (b.width_m, b.height_m):
            raise ValueError(
                f"Link {self.link_id!r} joins doorways of different sizes ({a.width_m} x {a.height_m} m and "
                f"{b.width_m} x {b.height_m} m); scaled portals are not supported"
            )

    @property
    def world_ids(self) -> tuple[str, str]:
        """The worlds of ``portal_a`` and ``portal_b``."""
        return self.portal_a.world_id, self.portal_b.world_id

    def leaves_from(self, world_id: str) -> bool:
        """Return the ``reverse`` flag for walking out of ``world_id`` through this doorway."""
        if world_id == self.portal_a.world_id:
            return False
        if world_id == self.portal_b.world_id:
            return True
        raise ValueError(f"World {world_id!r} is not part of link {self.link_id!r} ({self.world_ids})")

    def endpoints(self, reverse: bool = False) -> tuple[PortalFrame, PortalFrame]:
        """Return (source_portal, destination_portal) for the chosen traversal direction."""
        return (self.portal_b, self.portal_a) if reverse else (self.portal_a, self.portal_b)

    def transform_matrix(self, reverse: bool = False) -> np.ndarray:
        """Return T_AtoB = T_{P_B -> W_B} @ diag(-1, 1, -1, 1) @ T_{W_A -> P_A} (or inverse)."""
        src, dst = self.endpoints(reverse=reverse)
        return dst.local_to_world() @ _HALF_TURN_Y @ src.world_to_local()

    def rotation_matrix(self, reverse: bool = False) -> np.ndarray:
        """Return 3x3 rigid rotation block R_AtoB (or R_BtoA)."""
        return self.transform_matrix(reverse=reverse)[:3, :3]

    def transform_pose(self, pose: CameraPose, reverse: bool = False) -> CameraPose:
        """Transform a pose and its motion across the doorway, preserving pitch and flipping world_id."""
        _, dst = self.endpoints(reverse=reverse)
        transformed = self.transform_matrix(reverse=reverse) @ pose.world_matrix()
        return replace(
            CameraPose.from_world_matrix(transformed, world_id=dst.world_id),
            vel=self.carry_velocity(pose.vel, reverse=reverse),
            yaw_rate=pose.yaw_rate,
            pitch_rate=pose.pitch_rate,
        )

    def carry(
        self, x: float, y: float, z: float, yaw: float, reverse: bool = False
    ) -> tuple[float, float, float, float]:
        """Transform a position and yaw across the doorway, without normalising the yaw.

        The same transform as ``transform_pose``, in closed form. With both doorways at the origin it is
        an exact sign flip, which keeps the numbers in v0.1 requests and default images unchanged.
        """
        src, dst = self.endpoints(reverse=reverse)
        if (src.x, src.y, src.z, src.yaw) == (dst.x, dst.y, dst.z, dst.yaw) == (0.0, 0.0, 0.0, 0.0):
            return -x, y, -z, yaw + math.pi
        lx, ly, lz = src.to_local(x, y, z)
        return *dst.to_world(-lx, ly, -lz), yaw - src.yaw + dst.yaw + math.pi

    def transform_velocity(
        self,
        vel: np.ndarray | Sequence[float],
        reverse: bool = False,
    ) -> np.ndarray:
        """Transform a 3D linear velocity vector across the link via R @ vel."""
        v = np.asarray(vel, dtype=np.float64)
        if v.shape != (3,):
            raise ValueError(f"Expected velocity shape (3,), got {v.shape}")
        if self.portal_a.yaw == self.portal_b.yaw:
            return np.array([-v[0], v[1], -v[2]])  # Exactly half a turn, down to the sign of a zero.
        return self.rotation_matrix(reverse=reverse) @ v

    def carry_velocity(
        self, vel: np.ndarray | Sequence[float], reverse: bool = False
    ) -> tuple[float, float, float]:
        """``transform_velocity`` as plain numbers."""
        vx, vy, vz = self.transform_velocity(vel, reverse=reverse)
        return float(vx), float(vy), float(vz)

    def transform_angular_velocity(
        self,
        omega: np.ndarray | Sequence[float],
        reverse: bool = False,
    ) -> np.ndarray:
        """Transform a 3D angular velocity vector across the link via R @ omega."""
        w = np.asarray(omega, dtype=np.float64)
        if w.shape != (3,):
            raise ValueError(f"Expected angular velocity shape (3,), got {w.shape}")
        return self.rotation_matrix(reverse=reverse) @ w


@dataclass(frozen=True)
class RoomBounds:
    """Where a player can stand in one world: an axis-aligned rectangle on the floor plan."""

    min_x: float = -3.0
    max_x: float = 3.0
    min_z: float = 0.001
    max_z: float = 11.0

    def __post_init__(self) -> None:
        for f in fields(self):
            if not math.isfinite(getattr(self, f.name)):
                raise ValueError(f"Room bound {f.name} must be finite, got {getattr(self, f.name)}")
        if self.min_x >= self.max_x or self.min_z >= self.max_z:
            raise ValueError(f"Room bounds are empty: {self}")

    def clamp(self, x: float, z: float) -> tuple[float, float]:
        """Return the nearest point inside the room."""
        return max(self.min_x, min(self.max_x, x)), max(self.min_z, min(self.max_z, z))

    def require_doorway(self, portal: PortalFrame) -> None:
        """Raise unless a player can stand just in front of every passable part of ``portal``."""
        half = max(0.0, portal.half_width_m - PLAYER_RADIUS_M)
        for lx in (-half, half):
            x, _, z = portal.to_world(lx, 0.0, EXIT_HYSTERESIS_M)
            cx, cz = self.clamp(x, z)
            if max(abs(cx - x), abs(cz - z)) > 1e-6:
                raise ValueError(
                    f"Doorway {portal.portal_id!r} of world {portal.world_id!r} is not inside its room "
                    f"bounds: ({x:.3f}, {z:.3f}) is outside {self}"
                )


def _is_free(pos: np.ndarray, walls: Sequence[tuple[PortalLink, bool]], room: RoomBounds | None) -> bool:
    """Return whether a player can stand at ``pos``: in front of every wall and inside the room."""
    if room is not None and room.clamp(float(pos[0]), float(pos[2])) != (pos[0], pos[2]):
        return False
    return len(_walls_ahead(pos, walls)) == len(walls)


Doors = Callable[[str], Sequence[tuple[PortalLink, bool]]]


def _walls_ahead(
    pos: np.ndarray, doors: Sequence[tuple[PortalLink, bool]]
) -> list[tuple[PortalLink, bool]]:
    """Return the doorways that ``pos`` is in front of. Only their walls can stop or carry the player."""
    return [
        (link, reverse)
        for link, reverse in doors
        if link.endpoints(reverse=reverse)[0].to_local(*pos)[2] > 0.0
    ]


def _first_wall(
    pos: np.ndarray, target: np.ndarray, walls: Sequence[tuple[PortalLink, bool]]
) -> tuple[float, PortalLink, bool, np.ndarray, np.ndarray] | None:
    """Return the first wall that pos -> target enters: (t, link, reverse, local pos, local target)."""
    best = None
    for link, reverse in walls:
        src, _ = link.endpoints(reverse=reverse)
        a = np.array(src.to_local(*pos), dtype=np.float64)
        b = np.array(src.to_local(*target), dtype=np.float64)
        if b[2] <= 0.0:
            # After a contact with another wall, pos can lie on this one's plane (a corner): t = 0.
            t = float(a[2] / (a[2] - b[2])) if a[2] > 0.0 else 0.0
            if best is None or (t, link.link_id) < (best[0], best[1].link_id):
                best = (t, link, reverse, a, b)
    return best


def move_through_doorways(
    world_id: str,
    prev_pos: np.ndarray | Sequence[float],
    next_pos: np.ndarray | Sequence[float],
    vel: np.ndarray | Sequence[float],
    yaw: float,
    pitch: float,
    doors: Doors,
    *,
    bounds: Mapping[str, RoomBounds] | None = None,
    player_radius_m: float = PLAYER_RADIUS_M,
    hysteresis_m: float = EXIT_HYSTERESIS_M,
) -> dict[str, Any]:
    """Move a player for one time step, through doorways and along walls (INV-06).

    ``doors(world_id)`` lists the (link, reverse) pairs that lead out of a world. Each doorway sits in
    a wall that fills its whole plane, so the room lies on the +Z side of every doorway in it.

    The whole path is swept, so the result does not depend on where a long step happens to end:

    - A path from the front of a doorway plane to on or behind it (d_prev > 0 and d_next <= 0) crosses
      if the player, a circle of ``player_radius_m``, fits through at that point. The rest of the step
      continues in the other world, and ends at least ``hysteresis_m`` in front of the exit doorway,
      also where another wall or the room's bounds push the player back towards it.
      The direction the player faces plays no part. The way back is open at once: it only takes
      real movement of that distance.
    - Anywhere else the wall stops the motion into it, and the player slides along with the rest.
    - A step crosses once at most. A second doorway in its path stops it until the next step.
    - ``bounds`` limits where the step can end; a world without an entry is unlimited.
    - Where walls or bounds meet so sharply that sliding along one always leads into the other, the
      step ends at the last contact where the player can stand.
    """
    pos = np.array(prev_pos, dtype=np.float64)
    target = np.array(next_pos, dtype=np.float64)
    vel_out = np.array(vel, dtype=np.float64)
    if pos.shape != (3,) or target.shape != (3,) or vel_out.shape != (3,):
        raise ValueError("prev_pos, next_pos, and vel must each have shape (3,)")
    yaw_out, pitch_out = float(yaw), float(pitch)
    crossing: tuple[PortalLink, bool] | None = None
    walls = _walls_ahead(pos, doors(world_id))
    free = pos  # Where the player can stand if the rest of the step leads nowhere.

    settled = False
    for _ in range(_MAX_CONTACTS):
        hit = _first_wall(pos, target, walls)
        if hit is None:
            room = bounds.get(world_id) if bounds is not None else None
            if room is None:
                settled = True
                break
            x, z = room.clamp(float(target[0]), float(target[2]))
            if x == target[0] and z == target[2]:
                settled = True
                break
            target = np.array([x, target[1], z])
            continue
        t, link, reverse, a, b = hit
        src, dst = link.endpoints(reverse=reverse)
        at = a + (b - a) * t
        at[2] = 0.0
        fits = (
            abs(at[0]) < src.half_width_m - player_radius_m
            and 0.0 <= at[1] <= src.height_m - player_radius_m
        )
        if fits and crossing is None:
            crossing = (link, reverse)
            world_id = dst.world_id
            entry = np.array(dst.to_world(-at[0], at[1], hysteresis_m))
            *moved, yaw_out = link.carry(*(float(v) for v in target), yaw_out, reverse=reverse)
            yaw_out = math.remainder(yaw_out, math.tau)
            vel_out = link.transform_velocity(vel_out, reverse=reverse)
            if -b[2] < hysteresis_m:
                moved = dst.to_world(-b[0], b[1], hysteresis_m)
            pos, target = entry, np.array(moved)
            free, walls = pos, _walls_ahead(pos, doors(world_id))
            continue
        if not fits:
            n = src.normal()
            into = float(np.dot(vel_out, n))
            if into < 0.0:
                vel_out = vel_out - into * n
        at[2] = b[2] = WALL_GAP_M
        pos = np.array(src.to_world(*at))
        target = np.array(src.to_world(*b)) if not fits else pos.copy()
        if _is_free(pos, walls, bounds.get(world_id) if bounds is not None else None):
            free = pos
    if not settled:
        target = free
    if crossing is not None:
        # Another wall or the bounds can have pushed the player back towards the exit doorway.
        exit_door = crossing[0].endpoints(reverse=crossing[1])[1]
        short = hysteresis_m - exit_door.to_local(*target)[2]
        if short > 1e-9:
            target = target + short * exit_door.normal()
            if not _is_free(target, walls, bounds.get(world_id) if bounds is not None else None):
                target = entry

    link_out, reverse_out = crossing if crossing is not None else (None, False)
    return {
        "crossed": crossing is not None,
        "pos": target,
        "vel": vel_out,
        "yaw": yaw_out,
        "pitch": pitch_out,
        "world_id": world_id,
        "link": link_out,
        "reverse": reverse_out,
    }


def swept_portal_crossing(
    prev_pos: np.ndarray | Sequence[float],
    next_pos: np.ndarray | Sequence[float],
    vel: np.ndarray | Sequence[float],
    yaw: float,
    pitch: float,
    link: PortalLink,
    reverse: bool = False,
    player_radius_m: float = PLAYER_RADIUS_M,
    hysteresis_m: float = EXIT_HYSTERESIS_M,
) -> dict[str, Any]:
    """``move_through_doorways`` for a world with one doorway and no bounds."""
    src, _ = link.endpoints(reverse=reverse)
    return move_through_doorways(
        src.world_id,
        prev_pos,
        next_pos,
        vel,
        yaw,
        pitch,
        lambda world_id: [(link, reverse)] if world_id == src.world_id else [],
        player_radius_m=player_radius_m,
        hysteresis_m=hysteresis_m,
    )


class DoorView(NamedTuple):
    """A camera in the frame of one doorway, with the doorway's size: all that drawing it needs.

    ``x``, ``y`` and ``z`` are the camera's offset right of the doorway's centre, above its threshold
    and in front of its plane. The host's compositors and the shader's uniforms are filled from this.
    """

    x: float
    y: float
    z: float
    yaw: float
    pitch: float
    half_width_m: float
    height_m: float
    trim_m: float

    @classmethod
    def of(cls, cam: CameraPose, portal: PortalFrame) -> DoorView:
        x, y, z = portal.to_local(cam.x, cam.y, cam.z)
        return cls(
            x, y, z, cam.yaw - portal.yaw, cam.pitch, portal.half_width_m, portal.height_m, portal.trim_m
        )

    def uniforms(self) -> dict[str, float]:
        """Return the shader's geometry uniforms by name."""
        return {
            "u_half": self.half_width_m,
            "u_height": self.height_m,
            "u_trim_half": self.half_width_m + self.trim_m,
            "u_trim_height": self.height_m + self.trim_m,
            "u_px": self.x,
            "u_py": self.y,
            "u_pz": self.z,
            "u_emblem_x": self.half_width_m + EMBLEM.beside_m,
            "u_cos_yaw": math.cos(self.yaw),
            "u_sin_yaw": math.sin(self.yaw),
            "u_cos_pitch": math.cos(self.pitch),
            "u_sin_pitch": math.sin(self.pitch),
        }


class PlaneHits(NamedTuple):
    """Where each pixel's ray meets a doorway plane, in the doorway's frame.

    ``depth`` is planar camera-space -z, never the length of the ray. All fields are valid only where
    ``ahead`` is set. Without pitch, all but ``y`` depend only on the column and are 1-D.
    """

    ahead: np.ndarray
    depth: np.ndarray
    x: np.ndarray
    y: np.ndarray

    @classmethod
    def of(cls, view: DoorView, u: np.ndarray, v: np.ndarray) -> PlaneHits:
        """Return the hits of the grid of columns ``u`` and rows ``v``."""
        return cls.along_rows(view, u, v[:, None])

    @classmethod
    def along_rows(cls, view: DoorView, u: np.ndarray, v: np.ndarray) -> PlaneHits:
        """Return the hits of the rays ``u``, ``v``, two arrays that broadcast against each other."""
        # Rays are not normalised: their camera-space -z is 1, so the ray parameter is the depth.
        c, s = math.cos(view.yaw), math.sin(view.yaw)
        in_front = view.z > 0.0
        if view.pitch == 0.0:
            forward = c - u * s
            depth = view.z / np.maximum(forward, 1e-9)
            y = view.y + v * depth
            return cls((forward > 0) & in_front, depth, view.x + depth * (s + u * c), y)
        cp, sp = math.cos(view.pitch), math.sin(view.pitch)
        level = cp - v * sp
        forward = c * level - u * s
        depth = view.z / np.maximum(forward, 1e-9)
        x = view.x + depth * (s * level + u * c)
        y = view.y + (sp + v * cp) * depth
        return cls((forward > 0) & in_front, depth, x, y)

    def aperture(self, view: DoorView) -> np.ndarray:
        """Pixels that look through the doorway."""
        return (
            self.ahead & (abs(self.x) < view.half_width_m) & (self.y >= 0) & (self.y < view.height_m)
        )

    def trim(self, view: DoorView, aperture: np.ndarray) -> np.ndarray:
        """Pixels of the frame around the doorway."""
        return (
            self.ahead
            & (abs(self.x) < view.half_width_m + view.trim_m)
            & (self.y >= 0)
            & (self.y < view.height_m + view.trim_m)
            & ~aperture
        )

    def wall(self, view: DoorView) -> np.ndarray:
        """Pixels of the wall around the opening, including the part that the trim covers."""
        return self.ahead & (self.y >= 0) & ((abs(self.x) > view.half_width_m) | (self.y >= view.height_m))

    def paint_wall(self, out: np.ndarray, view: DoorView, theme: PortalTheme, wall: np.ndarray) -> None:
        """Paint the wall with its ribs, baseboard and emblems. The shader repeats this pattern."""
        x, y = abs(self.x), self.y
        ribs = np.maximum(x - view.half_width_m, y - view.height_m)
        emblem = abs(x - (view.half_width_m + EMBLEM.beside_m)) + abs(y - EMBLEM.height_m)
        out[wall] = theme.base
        out[wall & ((ribs % RIB_STRIPE.every_m) < RIB_STRIPE.width_m)] = theme.line
        lines = (ribs % RIB_LINE.every_m) < RIB_LINE.width_m
        baseboard = abs(y - BASEBOARD.height_m) < BASEBOARD.half_width_m
        out[wall & (lines | baseboard)] = theme.light
        ring = abs(emblem - EMBLEM.ring_m) < EMBLEM.ring_half_width_m
        out[wall & ((emblem < EMBLEM.core_m) | ring)] = theme.light


def count_aperture(view: DoorView, width: int, height: int, focal: float, v_arr: np.ndarray) -> int:
    """Count exactly the pixels of ``PlaneHits.aperture``, in O(height).

    In each row, every edge of the doorway is a linear condition on ``u``, so the pixels inside form one
    run of columns. Its ends are estimated from those conditions and then tested with the same arithmetic
    as the masks.
    """
    if view.z <= 0.0:
        return 0
    v = np.asarray(v_arr, dtype=np.float64)
    c, s = math.cos(view.yaw), math.sin(view.yaw)
    cp, sp = math.cos(view.pitch), math.sin(view.pitch)
    level = cp - v * sp  # Each ray's component along the heading, and below the one upwards.
    rise = sp + v * cp
    half, x, z = view.half_width_m, view.x, view.z
    lo = np.full(v.shape, (0.5 - width / 2) / focal)
    hi = np.full(v.shape, (width - 0.5 - width / 2) / focal)
    empty = np.zeros(v.shape, dtype=bool)
    # a * u + b > 0 for: in front of the camera, left of the right jamb, right of the left jamb, above the
    # threshold, below the lintel.
    above = view.height_m - view.y
    for a, b in (
        (-s, c * level),
        (-(half - x) * s - z * c, ((half - x) * c - z * s) * level),
        (-(x + half) * s + z * c, ((x + half) * c + z * s) * level),
        (-view.y * s, view.y * c * level + rise * z),
        (-above * s, above * c * level - rise * z),
    ):
        if a == 0.0:
            empty |= b < 0.0
        elif a > 0.0:
            np.maximum(lo, -b / a, out=lo)
        else:
            np.minimum(hi, -b / a, out=hi)
    # The estimate can be off by rounding, so look at the columns around both ends of each run.
    around = np.arange(-2, 3)
    last = width - 1
    first = np.clip(np.ceil(lo * focal + width / 2 - 0.5), 0, last).astype(np.int64)
    final = np.clip(np.floor(hi * focal + width / 2 - 0.5), 0, last).astype(np.int64)
    rows = np.flatnonzero(~empty & (first <= final + 2))
    if rows.size == 0:
        return 0
    cols = np.clip(np.concatenate([first[rows, None] + around, final[rows, None] + around], axis=1), 0, last)
    u = (cols + 0.5 - width / 2) / focal
    inside = PlaneHits.along_rows(view, u, v[rows, None]).aperture(view)
    start = np.where(inside, cols, width).min(axis=1)
    end = np.where(inside, cols, -1).max(axis=1)
    return int(np.maximum(0, end - start + 1).sum())


class PortalProjector:
    """The one description of a drawn doorway: aperture, trim, wall and depth, for any upright pose.

    The CPU compositor draws from it, the shader mirrors it with the uniforms of ``DoorView``, and the
    frame planner and ``skip_render`` count its pixels.
    """

    def __init__(self, width: int, height: int, fov_y_deg: float = 60.0) -> None:
        if width <= 0 or height <= 0:
            raise ValueError(f"Resolution must be positive, got ({width}, {height})")
        if not (0.0 < fov_y_deg < 180.0):
            raise ValueError(f"fov_y_deg must be in (0, 180), got {fov_y_deg}")
        self.width = int(width)
        self.height = int(height)
        self.fov_y_deg = float(fov_y_deg)
        self.fov_y_rad = math.radians(self.fov_y_deg)
        self.focal = (self.height / 2.0) / math.tan(self.fov_y_rad / 2.0)
        self.fov_x_rad = 2.0 * math.atan((self.width / 2.0) / self.focal)
        self.u = (np.arange(self.width, dtype=np.float64) + 0.5 - self.width / 2.0) / self.focal
        self.v = (self.height / 2.0 - np.arange(self.height, dtype=np.float64) - 0.5) / self.focal

    def hits(self, view: DoorView) -> PlaneHits:
        """Intersect every pixel's ray with the doorway's plane."""
        return PlaneHits.of(view, self.u, self.v)

    def count_aperture(self, view: DoorView) -> int:
        """Count the pixels that look through the doorway, without building the masks."""
        return count_aperture(view, self.width, self.height, self.focal, self.v)

    def plane_depth(self, hits: PlaneHits) -> np.ndarray:
        """Return the (H, W) float32 depth of the doorway plane, inf where a ray does not meet it."""
        return np.broadcast_to(
            np.where(hits.ahead, hits.depth, np.inf).astype(np.float32), (self.height, self.width)
        )

    def project(
        self,
        cam: CameraPose,
        portal: PortalFrame,
        trim_m: float | None = None,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Project portal aperture and trim, returning (aperture_mask, trim_mask, z_portal_hit_m).

        z_portal_hit_m is planar camera-space -z: dot(hit_world - cam_pos, cam_forward),
        never Euclidean ray length. Non-hit pixels are set to np.inf. ``trim_m`` replaces the
        doorway's own trim width.
        """
        view = DoorView.of(cam, portal)
        if trim_m is not None:
            view = view._replace(trim_m=float(trim_m))
        hits = self.hits(view)
        aperture = hits.aperture(view)
        trim = hits.trim(view, aperture)
        return aperture, trim, np.where(aperture | trim, hits.depth, np.inf)
