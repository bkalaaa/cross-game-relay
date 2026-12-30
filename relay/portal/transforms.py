"""Rigid SE(3) upright portal transforms, camera pitch, swept crossing, and unified projector."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np

_HALF_TURN_Y = np.diag([-1.0, 1.0, -1.0, 1.0])


@dataclass(frozen=True)
class CameraPose:
    """Canonical RH Y-up -Z-forward camera pose (yaw right +, pitch up +, roll 0)."""

    x: float
    y: float
    z: float
    yaw: float
    pitch: float = 0.0
    world_id: str = "world_a"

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

    def __post_init__(self) -> None:
        if self.width_m <= 0.0:
            raise ValueError(f"Portal width_m must be > 0, got {self.width_m}")
        if self.height_m <= 0.0:
            raise ValueError(f"Portal height_m must be > 0, got {self.height_m}")

    @property
    def half_width_m(self) -> float:
        return self.width_m * 0.5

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
        """Transform a CameraPose across the doorway, preserving pitch and flipping world_id."""
        _, dst = self.endpoints(reverse=reverse)
        transformed = self.transform_matrix(reverse=reverse) @ pose.world_matrix()
        return CameraPose.from_world_matrix(transformed, world_id=dst.world_id)

    def transform_velocity(
        self,
        vel: np.ndarray | Sequence[float],
        reverse: bool = False,
    ) -> np.ndarray:
        """Transform a 3D linear velocity vector across the link via R @ vel."""
        v = np.asarray(vel, dtype=np.float64)
        if v.shape != (3,):
            raise ValueError(f"Expected velocity shape (3,), got {v.shape}")
        return self.rotation_matrix(reverse=reverse) @ v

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


def swept_portal_crossing(
    prev_pos: np.ndarray | Sequence[float],
    next_pos: np.ndarray | Sequence[float],
    vel: np.ndarray | Sequence[float],
    yaw: float,
    pitch: float,
    link: PortalLink,
    reverse: bool = False,
    player_radius_m: float = 0.14,
    hysteresis_m: float = 0.05,
) -> dict[str, Any]:
    """Evaluate swept segment crossing in portal-local space (forward or backward, INV-06)."""
    src, dst = link.endpoints(reverse=reverse)
    p_prev = np.asarray(prev_pos, dtype=np.float64)
    p_next = np.asarray(next_pos, dtype=np.float64)
    vel_arr = np.asarray(vel, dtype=np.float64)
    if p_prev.shape != (3,) or p_next.shape != (3,) or vel_arr.shape != (3,):
        raise ValueError("prev_pos, next_pos, and vel must each have shape (3,)")

    w2l = src.world_to_local()
    l2w = src.local_to_world()
    rot_w2l = w2l[:3, :3]
    rot_l2w = l2w[:3, :3]
    t_w2l = w2l[:3, 3]

    lp = rot_w2l @ p_prev + t_w2l
    ln = rot_w2l @ p_next + t_w2l

    d_prev = float(lp[2])
    d_next = float(ln[2])
    if d_prev > 0.0 and d_next <= 0.0:
        t_hit = d_prev / (d_prev - d_next)
        hit_x = float(lp[0] + (ln[0] - lp[0]) * t_hit)
        hit_y = float(lp[1] + (ln[1] - lp[1]) * t_hit)

        inside_x = abs(hit_x) < (src.half_width_m - player_radius_m)
        inside_y = 0.0 <= hit_y <= src.height_m
        if inside_x and inside_y:
            src_pose = CameraPose(
                x=float(p_next[0]),
                y=float(p_next[1]),
                z=float(p_next[2]),
                yaw=float(yaw),
                pitch=float(pitch),
                world_id=src.world_id,
            )
            dst_pose = link.transform_pose(src_pose, reverse=reverse)
            dst_vel = link.transform_velocity(vel_arr, reverse=reverse)

            # Guarantee >= hysteresis_m outward clearance in destination portal-local +Z.
            dst_w2l = dst.world_to_local()
            dst_l2w = dst.local_to_world()
            dst_local = dst_w2l[:3, :3] @ dst_pose.pos() + dst_w2l[:3, 3]
            if dst_local[2] < hysteresis_m:
                dst_local[2] = hysteresis_m
            dst_pos = dst_l2w[:3, :3] @ dst_local + dst_l2w[:3, 3]

            return {
                "crossed": True,
                "pos": dst_pos,
                "vel": dst_vel,
                "yaw": dst_pose.yaw,
                "pitch": dst_pose.pitch,
                "world_id": dst.world_id,
            }

        # Jamb or lintel hit: clamp slightly in front of plane and zero inward normal velocity.
        ln[2] = max(float(ln[2]), 0.015)
        clamped_pos = rot_l2w @ ln + l2w[:3, 3]
        vel_local = rot_w2l @ vel_arr
        if vel_local[2] < 0.0:
            vel_local[2] = 0.0
        slid_vel = rot_l2w @ vel_local
        return {
            "crossed": False,
            "pos": clamped_pos,
            "vel": slid_vel,
            "yaw": float(yaw),
            "pitch": float(pitch),
            "world_id": src.world_id,
        }

    return {
        "crossed": False,
        "pos": p_next.copy(),
        "vel": vel_arr.copy(),
        "yaw": float(yaw),
        "pitch": float(pitch),
        "world_id": src.world_id,
    }


class PortalProjector:
    """Unified analytic portal projector computing aperture, trim, and planar -z hit depth."""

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

    def project(
        self,
        cam: CameraPose,
        portal: PortalFrame,
        trim_m: float = 0.12,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Project portal aperture and trim, returning (aperture_mask, trim_mask, z_portal_hit_m).

        z_portal_hit_m is planar camera-space -z: dot(hit_world - cam_pos, cam_forward),
        never Euclidean ray length. Non-hit pixels are set to np.inf.
        """
        w2l = portal.world_to_local()
        rot_w2l = w2l[:3, :3]
        cam_local = rot_w2l @ cam.pos() + w2l[:3, 3]
        right_local = rot_w2l @ cam.right()
        up_local = rot_w2l @ cam.up()
        fwd_local = rot_w2l @ cam.forward()

        u_row = self.u[None, :]
        v_col = self.v[:, None]

        # Ray direction for unit camera-space -z: d = fwd + u * right + v * up.
        d_local_x = fwd_local[0] + u_row * right_local[0] + v_col * up_local[0]
        d_local_y = fwd_local[1] + u_row * right_local[1] + v_col * up_local[1]
        d_local_z = fwd_local[2] + u_row * right_local[2] + v_col * up_local[2]

        denom = -d_local_z
        cam_z = float(cam_local[2])
        valid = (cam_z > 0.0) & (denom > 0.0)

        # Since dot(d_world, cam_forward) == 1, ray parameter t equals planar camera-space -z.
        safe_denom = np.where(valid, denom, 1.0)
        z_plane = cam_z / safe_denom

        hit_x = cam_local[0] + z_plane * d_local_x
        hit_y = cam_local[1] + z_plane * d_local_y
        abs_x = np.abs(hit_x)
        half_w = portal.half_width_m

        aperture_mask = valid & (abs_x < half_w) & (hit_y >= 0.0) & (hit_y < portal.height_m)
        trim_mask = (
            valid
            & (abs_x < half_w + trim_m)
            & (hit_y >= 0.0)
            & (hit_y < portal.height_m + trim_m)
            & ~aperture_mask
        )

        hit_mask = aperture_mask | trim_mask
        z_portal_hit_m = np.where(hit_mask, z_plane, np.inf)
        return aperture_mask, trim_mask, z_portal_hit_m
