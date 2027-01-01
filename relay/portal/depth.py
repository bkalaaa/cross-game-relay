"""Portable R32_SFLOAT depth linearization and planar camera-space -z occlusion."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

# Used by every world of a session with depth unless the session or portal config overrides them.
DEFAULT_NEAR_M = 0.025
DEFAULT_FAR_M = 200.0

# Engines store the camera planes as float32, so a reported value never matches the JSON double exactly.
_PROJECTION_REL_TOL = 1e-5


@dataclass(frozen=True)
class ProjectionRange:
    """Camera near and far planes (metres) that every world of a session must use."""

    near_m: float = DEFAULT_NEAR_M
    far_m: float = DEFAULT_FAR_M

    def __post_init__(self) -> None:
        for name in ("near_m", "far_m"):
            val = getattr(self, name)
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                raise ValueError(f"{name} must be a finite number, got {val!r}")
            object.__setattr__(self, name, float(val))
        if not 0.0 < self.near_m < self.far_m:
            raise ValueError(f"Expected 0 < near_m < far_m, got near_m={self.near_m}, far_m={self.far_m}")

    @classmethod
    def resolve(
        cls, near_m: float | None, far_m: float | None, needed: bool
    ) -> "ProjectionRange | None":
        """Return the range to send to the adapters, or None to let each keep its own planes.

        They are ``needed`` once depth is compared (all worlds must share them) or exit clipping is on
        (the straddle guard depends on the near plane). Otherwise the planes only move single pixels, so
        they are left alone unless they were set explicitly.
        """
        if near_m is None and far_m is None and not needed:
            return None
        return cls(
            DEFAULT_NEAR_M if near_m is None else near_m, DEFAULT_FAR_M if far_m is None else far_m
        )

    def to_wire(self) -> dict[str, float]:
        """Return the protocol's ``projection`` object."""
        return {"near_m": self.near_m, "far_m": self.far_m}

    def mismatch(self, reported: Any) -> str:
        """Compare an adapter's reported ``projection`` with this one; return "" if they agree."""
        if not isinstance(reported, dict):
            return f"invalid projection report {reported!r}"
        for name, expected in self.to_wire().items():
            got = reported.get(name)
            # The range comes first: an integer of hundreds of digits does not fit into a float.
            if isinstance(got, bool) or not isinstance(got, (int, float)) or not 0 < got < 1e30:
                return f"invalid {name}"
            if not math.isclose(got, expected, rel_tol=_PROJECTION_REL_TOL):
                return f"{name} is {got:g} m, expected {expected:g} m"
        return ""


def background_from_m(far_m: float) -> np.float32:
    """The depth from which a pixel counts as background: nothing was drawn there."""
    return np.float32(far_m * (1.0 - 1e-3))


def depth_without_background(z_local_m: np.ndarray, far_m: float) -> np.ndarray:
    """Return local depth with background pixels (at the far plane) moved to infinity.

    Nothing was drawn there, so they must not occlude a doorway plane seen at a grazing angle, whose
    planar depth can exceed ``far_m``.
    """
    z = np.asarray(z_local_m, dtype=np.float32)
    return np.where(z >= background_from_m(far_m), np.float32(np.inf), z)


def linearize_depth_std(
    d: float | np.ndarray,
    near_m: float,
    far_m: float,
) -> np.float64 | np.ndarray:
    """Linearize standard forward-Z [0, 1] sampled depth to positive planar -z meters.

    Sampled depth is already in [0, 1] across OpenGL, Vulkan, and D3D; never apply d * 0.5 + 0.5.
    """
    if near_m <= 0.0 or far_m <= near_m:
        raise ValueError(f"Expected 0 < near_m < far_m, got near_m={near_m}, far_m={far_m}")
    d_arr = np.asarray(d, dtype=np.float64)
    return (near_m * far_m) / (far_m - d_arr * (far_m - near_m))


def linearize_depth_rev_finite(
    d: float | np.ndarray,
    near_m: float,
    far_m: float,
) -> np.float64 | np.ndarray:
    """Linearize reversed-Z [1, 0] finite-far sampled depth to positive planar -z meters."""
    if near_m <= 0.0 or far_m <= near_m:
        raise ValueError(f"Expected 0 < near_m < far_m, got near_m={near_m}, far_m={far_m}")
    d_arr = np.asarray(d, dtype=np.float64)
    return (near_m * far_m) / (near_m + d_arr * (far_m - near_m))


def linearize_depth_rev_inf(
    d: float | np.ndarray,
    near_m: float,
) -> np.float64 | np.ndarray:
    """Linearize reversed-Z [1, 0] infinite-far sampled depth to positive planar -z meters."""
    if near_m <= 0.0:
        raise ValueError(f"Expected near_m > 0, got {near_m}")
    d_arr = np.asarray(d, dtype=np.float64)
    return near_m / np.maximum(d_arr, 1e-7)


def linearize_depth(
    d: float | np.ndarray,
    near_m: float,
    far_m: float,
    reversed_z: bool = False,
    infinite_far: bool = False,
) -> np.float64 | np.ndarray:
    """Dispatch depth linearization for standard, reversed finite-far, or reversed infinite-far."""
    if reversed_z:
        if infinite_far:
            return linearize_depth_rev_inf(d, near_m)
        return linearize_depth_rev_finite(d, near_m, far_m)
    if infinite_far:
        raise ValueError("infinite_far=True requires reversed_z=True")
    return linearize_depth_std(d, near_m, far_m)


def compute_visible_aperture(
    aperture_mask: np.ndarray,
    z_local_m: np.ndarray,
    z_portal_hit_m: np.ndarray,
    depth_epsilon_m: float = 0.005,
) -> np.ndarray:
    """Return aperture pixels not occluded by closer local geometry in planar -z space."""
    mask_arr = np.asarray(aperture_mask, dtype=bool)
    z_loc = np.asarray(z_local_m)
    z_hit = np.asarray(z_portal_hit_m)
    if not np.issubdtype(z_loc.dtype, np.floating):
        z_loc = z_loc.astype(np.float64)
    if not np.issubdtype(z_hit.dtype, np.floating):
        z_hit = z_hit.astype(np.float64)
    if mask_arr.shape != z_loc.shape or mask_arr.shape != z_hit.shape:
        raise ValueError(
            f"Shape mismatch: aperture_mask={mask_arr.shape}, "
            f"z_local_m={z_loc.shape}, z_portal_hit_m={z_hit.shape}"
        )
    common_dtype = np.result_type(z_loc.dtype, z_hit.dtype)
    eps = common_dtype.type(depth_epsilon_m)
    occluded = (z_loc.astype(common_dtype, copy=False) + eps) < z_hit.astype(common_dtype, copy=False)
    return mask_arr & ~occluded
