"""Exact Lengyel oblique near-plane clipping matrices and frustum-corner straddle guard."""

from __future__ import annotations

import math

import numpy as np

from relay.portal.depth import ProjectionRange
from relay.portal.transforms import CameraPose, PortalFrame

VALID_OBLIQUE_CONVENTIONS = frozenset({"opengl", "vk_d3d_std", "rev_z"})
_MIN_CLIP_DENOM = 1e-4


def _validate_persp_args(
    fov_y_rad: float,
    aspect: float,
    near_m: float,
    far_m: float,
    *,
    require_finite_far: bool = True,
) -> float:
    if not (0.0 < fov_y_rad < math.pi):
        raise ValueError(f"fov_y_rad must be in (0, pi), got {fov_y_rad}")
    if aspect <= 0.0:
        raise ValueError(f"aspect must be > 0, got {aspect}")
    if near_m <= 0.0:
        raise ValueError(f"near_m must be > 0, got {near_m}")
    if require_finite_far and far_m <= near_m:
        raise ValueError(f"far_m must be > near_m ({near_m}), got {far_m}")
    return 1.0 / math.tan(fov_y_rad * 0.5)


def perspective_gl(
    fov_y_rad: float,
    aspect: float,
    near_m: float,
    far_m: float,
) -> np.ndarray:
    """Build RH -Z-forward OpenGL perspective matrix mapping [-near, -far] to NDC [-1, +1]."""
    f = _validate_persp_args(fov_y_rad, aspect, near_m, far_m)
    m = np.zeros((4, 4), dtype=np.float64)
    m[0, 0] = f / aspect
    m[1, 1] = f
    m[2, 2] = -(far_m + near_m) / (far_m - near_m)
    m[2, 3] = -(2.0 * far_m * near_m) / (far_m - near_m)
    m[3, 2] = -1.0
    return m


def perspective_vk_d3d_std(
    fov_y_rad: float,
    aspect: float,
    near_m: float,
    far_m: float,
) -> np.ndarray:
    """Build RH -Z-forward standard perspective matrix mapping [-near, -far] to NDC [0, 1]."""
    f = _validate_persp_args(fov_y_rad, aspect, near_m, far_m)
    m = np.zeros((4, 4), dtype=np.float64)
    m[0, 0] = f / aspect
    m[1, 1] = f
    m[2, 2] = -far_m / (far_m - near_m)
    m[2, 3] = -(far_m * near_m) / (far_m - near_m)
    m[3, 2] = -1.0
    return m


def perspective_rev_z(
    fov_y_rad: float,
    aspect: float,
    near_m: float,
    far_m: float,
    infinite_far: bool = False,
) -> np.ndarray:
    """Build RH -Z-forward reversed-Z perspective matrix mapping [-near, -far] to NDC [1, 0]."""
    f = _validate_persp_args(
        fov_y_rad,
        aspect,
        near_m,
        far_m,
        require_finite_far=not infinite_far,
    )
    m = np.zeros((4, 4), dtype=np.float64)
    m[0, 0] = f / aspect
    m[1, 1] = f
    if infinite_far:
        m[2, 2] = 0.0
        m[2, 3] = near_m
    else:
        m[2, 2] = near_m / (far_m - near_m)
        m[2, 3] = (far_m * near_m) / (far_m - near_m)
    m[3, 2] = -1.0
    return m


def view_space_portal_plane(
    portal: PortalFrame,
    cam: CameraPose,
    clip_bias_m: float = -0.005,
) -> np.ndarray:
    """Return exit portal plane C = (nx, ny, nz, d) in view space (C . P_view >= 0 visible)."""
    n_world = portal.normal()
    biased_origin = portal.origin() + clip_bias_m * n_world
    view = cam.view_matrix()
    n_view = view[:3, :3] @ n_world
    p_view = view[:3, :3] @ biased_origin + view[:3, 3]
    d_view = -float(np.dot(n_view, p_view))
    return np.array([n_view[0], n_view[1], n_view[2], d_view], dtype=np.float64)


def _sgn(val: float) -> float:
    if val > 0.0:
        return 1.0
    if val < 0.0:
        return -1.0
    return 0.0


def _far_corner_dot(proj: np.ndarray, c_view: np.ndarray, far_z_clip: float) -> float:
    """Return C' . Q_clip, with Q_clip the far frustum corner that lies deepest behind the plane."""
    c_clip = np.linalg.inv(proj).T @ c_view
    q_clip = np.array([_sgn(float(c_clip[0])), _sgn(float(c_clip[1])), far_z_clip, 1.0], dtype=np.float64)
    return float(np.dot(c_clip, q_clip))


def oblique_projection(
    M: np.ndarray,
    C_view: np.ndarray,
    convention: str,
) -> np.ndarray:
    """Replace row 2 of projection M using Lengyel oblique clipping with view-space C_view."""
    if convention not in VALID_OBLIQUE_CONVENTIONS:
        raise ValueError(
            f"Unsupported oblique convention {convention!r}; expected one of {sorted(VALID_OBLIQUE_CONVENTIONS)}"
        )
    proj = np.array(M, dtype=np.float64, copy=True)
    c_view = np.asarray(C_view, dtype=np.float64)
    if proj.shape != (4, 4):
        raise ValueError(f"Expected 4x4 projection matrix, got {proj.shape}")
    if c_view.shape != (4,):
        raise ValueError(f"Expected 4-element plane vector, got {c_view.shape}")

    denom = _far_corner_dot(proj, c_view, 0.0 if convention == "rev_z" else 1.0)
    if abs(denom) < 1e-12:
        raise ValueError(f"Degenerate oblique clip plane denominator: {denom}")

    m3 = proj[3, :]
    # Numerator MUST use view-space C_view (never clip-space C') because M'_2 multiplies P_view.
    if convention == "opengl":
        proj[2, :] = c_view * (2.0 / denom) - m3
    elif convention == "vk_d3d_std":
        proj[2, :] = c_view * (1.0 / denom)
    else:  # rev_z
        proj[2, :] = m3 - c_view * (1.0 / denom)
    return proj


def frustum_straddle_distance(near_m: float, fov_x_rad: float, fov_y_rad: float) -> float:
    """Compute exact near-plane frustum-corner half-diagonal distance for the straddle guard."""
    return near_m * math.sqrt(
        1.0 + math.tan(fov_x_rad * 0.5) ** 2 + math.tan(fov_y_rad * 0.5) ** 2
    )


def should_disable_oblique_clip(
    cam: CameraPose,
    portal: PortalFrame,
    near_m: float,
    fov_x_rad: float,
    fov_y_rad: float,
    denom: float,
) -> bool:
    """Return True when the oblique clip plane is degenerate or pierced by a near-plane corner."""
    if abs(denom) < _MIN_CLIP_DENOM:
        return True
    signed_dist = portal.signed_distance(cam.pos())
    return abs(signed_dist) < frustum_straddle_distance(near_m, fov_x_rad, fov_y_rad)


def exit_clip_plane(
    exit_portal: PortalFrame,
    cam: CameraPose,
    projection: ProjectionRange,
    fov_x_rad: float,
    fov_y_rad: float,
) -> list[float] | None:
    """Return the view-space clip plane for a camera that looks out through ``exit_portal``.

    The plane hides what stands between the camera and the doorway. The result is None where the view
    must stay unclipped: when the straddle guard applies, when the camera is not behind the doorway, and
    when nothing beyond the doorway is in view.
    """
    if exit_portal.signed_distance(cam.pos()) >= 0.0:
        return None
    plane = view_space_portal_plane(exit_portal, cam)
    aspect = math.tan(fov_x_rad * 0.5) / math.tan(fov_y_rad * 0.5)
    proj = perspective_gl(fov_y_rad, aspect, projection.near_m, projection.far_m)
    denom = _far_corner_dot(proj, plane, 1.0)
    if denom < _MIN_CLIP_DENOM or should_disable_oblique_clip(
        cam, exit_portal, projection.near_m, fov_x_rad, fov_y_rad, denom
    ):
        return None
    return [float(c) for c in plane]
