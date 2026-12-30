"""Portable R32_SFLOAT depth linearization and planar camera-space -z occlusion."""

from __future__ import annotations

import numpy as np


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
