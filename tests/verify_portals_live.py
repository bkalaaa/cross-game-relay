"""Systematic automated live portal and render verification suite for Relay.

Executes three sequential live sessions against Godot (Sol) and Panda3D (Lune):
  - Session A (v0.1, cpu compositor): world identity, parallax, live sim delta,
    facade/trim & hidden portal, and forward/backward crossing (INV-06).
  - Session B (v0.1, gpu compositor): 6-pose live GPU vs CPU parity (INV-05).
  - Session C (v0.2, cpu compositor, skip_hidden_render=True): argv hygiene,
    negotiated handshake, 50% byte reduction when hidden, post-resume sim tick, and one
    engine frame per rendered request (ADR-022).

Outputs strictly inside --out-dir (INV-09):
  - portal_verification_sheet.png (3x4 labeled visual contact sheet)
  - verification_report.json (structured pass/fail metrics + [HW/SW] provenance)
  - frames/*.png (full-resolution captures)

Also exports pure NumPy/pygame helper functions for headless unit testing.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame as pg

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import relay as relay_cli
from relay.compositor.cpu_rgb import CpuRgbCompositor
from relay.compositor.gpu_compositor import (
    GpuShaderCompositor,
    is_available as gpu_is_available,
)
from relay.portal.geometry import (
    HALF,
    H,
    W,
    Player,
    count_aperture_pixels,
    make_grid,
    mask,
)
from relay import Session
from tests.diff_frames import compare_arrays

_HEX_TOKEN_RE = re.compile(r"^[0-9a-fA-F]{20,}$")
_PORT_RE = re.compile(r"^\d{2,5}$")


@dataclass(frozen=True)
class WorldVisualProfile:
    """Color, luminance, texture-variance, and facade palette expectations for a world."""

    name: str
    side: int
    dominant_channel: str  # "r_minus_b" or "b_minus_r"
    min_channel_delta: float
    min_mean_luma: float
    max_mean_luma: float
    min_std_luma: float
    min_floor_std_luma: float
    min_non_black_frac: float
    base_rgb: tuple[int, int, int]
    line_rgb: tuple[int, int, int]
    light_rgb: tuple[int, int, int]
    trim_rgb: tuple[int, int, int]


SOL_PROFILE = WorldVisualProfile(
    name="sol",
    side=0,
    dominant_channel="r_minus_b",
    min_channel_delta=20.0,
    min_mean_luma=70.0,
    max_mean_luma=250.0,
    min_std_luma=8.0,
    min_floor_std_luma=5.0,
    min_non_black_frac=0.90,
    base_rgb=(79, 32, 49),
    line_rgb=(126, 50, 49),
    light_rgb=(251, 156, 78),
    trim_rgb=(101, 255, 240),
)

LUNE_PROFILE = WorldVisualProfile(
    name="lune",
    side=1,
    dominant_channel="b_minus_r",
    min_channel_delta=15.0,
    min_mean_luma=8.0,
    max_mean_luma=140.0,
    min_std_luma=8.0,
    min_floor_std_luma=5.0,
    min_non_black_frac=0.90,
    base_rgb=(19, 24, 67),
    line_rgb=(37, 45, 106),
    light_rgb=(80, 151, 215),
    trim_rgb=(255, 247, 178),
)

PROFILES: dict[str, WorldVisualProfile] = {"sol": SOL_PROFILE, "lune": LUNE_PROFILE}
PROFILE_BY_SIDE: dict[int, WorldVisualProfile] = {0: SOL_PROFILE, 1: LUNE_PROFILE}


# ---------------------------------------------------------------------------
# Pure helper functions (independently unit-testable without engines)
# ---------------------------------------------------------------------------


def _validate_rgb_image(img: np.ndarray, name: str = "img") -> np.ndarray:
    arr = np.asarray(img)
    if arr.ndim != 3 or arr.shape[2] != 3:
        raise ValueError(f"Expected {name} shape (H, W, 3), got {arr.shape}")
    if arr.size == 0:
        raise ValueError(f"{name} must be non-empty")
    return arr


def _luma(rgb: np.ndarray) -> np.ndarray:
    arr = np.asarray(rgb, dtype=np.float64)
    return 0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]


def _surface_to_rgb(surf: pg.Surface) -> np.ndarray:
    w, h = surf.get_size()
    raw = pg.image.tobytes(surf, "RGB")
    return np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3).copy()


def _save_rgb_png(img: np.ndarray, path: Path) -> None:
    arr = np.ascontiguousarray(_validate_rgb_image(img), dtype=np.uint8)
    h, w, _ = arr.shape
    path.parent.mkdir(parents=True, exist_ok=True)
    surf = pg.image.frombuffer(arr.tobytes(), (w, h), "RGB")
    pg.image.save(surf, str(path))


def _make_split_tile(left: np.ndarray, right: np.ndarray) -> np.ndarray:
    """Create a horizontal 50/50 split image comparing two poses."""
    a = np.asarray(left, dtype=np.uint8)
    b = np.asarray(right, dtype=np.uint8)
    h, w, _ = a.shape
    mid = w // 2
    out = np.empty_like(a)
    out[:, :mid, :] = a[:, :mid, :]
    out[:, mid:, :] = b[:, mid:, :]
    out[:, max(0, mid - 1) : min(w, mid + 1), :] = (255, 255, 255)
    return out


def _make_amp_diff_tile(a: np.ndarray, b: np.ndarray, gain: float = 4.0) -> np.ndarray:
    """Amplify absolute pixel differences for contact-sheet visual inspection."""
    diff = np.abs(np.asarray(a, dtype=np.float64) - np.asarray(b, dtype=np.float64))
    boosted = np.clip(diff * gain, 0.0, 255.0).astype(np.uint8)
    return boosted


def erode_mask(mask_2d: np.ndarray, radius: int = 2) -> np.ndarray:
    """Pure NumPy square-kernel binary erosion treating out-of-bounds as False."""
    m = np.asarray(mask_2d, dtype=bool)
    if m.ndim != 2:
        raise ValueError(f"Expected 2D mask, got shape {m.shape}")
    r = int(radius)
    if r <= 0:
        return m.copy()
    h, w = m.shape
    padded = np.pad(m, pad_width=r, mode="constant", constant_values=False)
    out = np.ones((h, w), dtype=bool)
    for dy in range(2 * r + 1):
        for dx in range(2 * r + 1):
            out &= padded[dy : dy + h, dx : dx + w]
    return out


def floor_region_mask(p: Player, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Return foreground floor region strictly between camera and the z=0 plane.

    The ``forward > 0`` guard prevents yaw=pi rays (where ``forward <= 0``) from
    producing a bogus ``hit_y < 0`` mask on the bottom half of the screen.
    """
    c, s = math.cos(p.yaw), math.sin(p.yaw)
    forward = c - u * s
    distance = p.z / np.maximum(forward, 1e-9)
    hit_y = 1.6 + v[:, None] * distance
    return (forward > 0) & (hit_y < 0)


def analyze_world_signature(
    img: np.ndarray,
    region_mask: np.ndarray,
    profile: WorldVisualProfile,
    is_floor: bool = False,
) -> dict[str, Any]:
    """Validate world color polarity, luminance bounds, variance, and non-black coverage."""
    arr = _validate_rgb_image(img)
    reg = np.asarray(region_mask, dtype=bool)
    if reg.shape != arr.shape[:2]:
        raise ValueError(f"Mask shape {reg.shape} does not match image {arr.shape[:2]}")

    pixel_count = int(np.count_nonzero(reg))
    min_std = profile.min_floor_std_luma if is_floor else profile.min_std_luma
    if pixel_count == 0:
        return {
            "profile": profile.name,
            "is_floor": bool(is_floor),
            "pixel_count": 0,
            "mean_rgb": [0.0, 0.0, 0.0],
            "r_minus_b": 0.0,
            "b_minus_r": 0.0,
            "mean_luma": 0.0,
            "std_luma": 0.0,
            "non_black_frac": 0.0,
            "min_std_required": min_std,
            "failures": ["region_mask is empty (0 pixels)"],
            "passed": False,
        }

    px = arr[reg].astype(np.float64)
    mean_r = float(px[:, 0].mean())
    mean_g = float(px[:, 1].mean())
    mean_b = float(px[:, 2].mean())
    r_minus_b = mean_r - mean_b
    b_minus_r = mean_b - mean_r
    luma_vals = _luma(px)
    mean_luma = float(luma_vals.mean())
    std_luma = float(luma_vals.std())
    non_black_frac = float(np.mean(np.max(px, axis=1) > 5.0))

    failures: list[str] = []
    if profile.dominant_channel == "r_minus_b":
        if r_minus_b < profile.min_channel_delta:
            failures.append(
                f"{profile.name}: r_minus_b={r_minus_b:.2f} < {profile.min_channel_delta:.2f}"
            )
    elif profile.dominant_channel == "b_minus_r":
        if b_minus_r < profile.min_channel_delta:
            failures.append(
                f"{profile.name}: b_minus_r={b_minus_r:.2f} < {profile.min_channel_delta:.2f}"
            )
    else:
        raise ValueError(f"Unknown dominant_channel: {profile.dominant_channel!r}")

    if not (profile.min_mean_luma <= mean_luma <= profile.max_mean_luma):
        failures.append(
            f"{profile.name}: mean_luma={mean_luma:.2f} outside "
            f"[{profile.min_mean_luma:.2f}, {profile.max_mean_luma:.2f}]"
        )
    if std_luma < min_std:
        failures.append(
            f"{profile.name}: std_luma={std_luma:.2f} < {min_std:.2f} (is_floor={is_floor})"
        )
    if non_black_frac < profile.min_non_black_frac:
        failures.append(
            f"{profile.name}: non_black_frac={non_black_frac:.4f} < {profile.min_non_black_frac:.2f}"
        )

    return {
        "profile": profile.name,
        "is_floor": bool(is_floor),
        "pixel_count": pixel_count,
        "mean_rgb": [round(mean_r, 3), round(mean_g, 3), round(mean_b, 3)],
        "r_minus_b": round(r_minus_b, 3),
        "b_minus_r": round(b_minus_r, 3),
        "mean_luma": round(mean_luma, 3),
        "std_luma": round(std_luma, 3),
        "non_black_frac": round(non_black_frac, 4),
        "min_std_required": min_std,
        "failures": failures,
        "passed": len(failures) == 0,
    }


def _extract_eroded_bbox(ap_mask: np.ndarray, inset: int = 3) -> tuple[int, int, int, int, float]:
    ys, xs = np.where(ap_mask)
    if ys.size == 0:
        raise ValueError("Aperture mask is empty")
    cx = float(xs.mean())
    y0 = int(ys.min()) + inset
    y1 = int(ys.max()) + 1 - inset
    x0 = int(xs.min()) + inset
    x1 = int(xs.max()) + 1 - inset
    if y1 <= y0 or x1 <= x0:
        raise ValueError(f"Aperture bbox collapsed after {inset}px inset: y=[{y0},{y1}), x=[{x0},{x1})")
    return y0, y1, x0, x1, cx


def analyze_parallax(
    img_left: np.ndarray,
    img_right: np.ndarray,
    p_left: Player,
    p_right: Player,
    u: np.ndarray,
    v: np.ndarray,
) -> dict[str, Any]:
    """Verify off-axis parallax inside projected portal crops via 2D zero-mean NCC.

    Aligns ``crop_right[x + lag] ~= crop_left[x]`` across the middle vertical band
    ``[0.25*h : 0.75*h]``. At 640x360 with x=-0.8/+0.8 at z=4.3:
      - doorway shift ``cx_left - cx_right`` is ~116.0 px (+/- 2.0 px)
      - lag=0 px indicates a static UV sticker on the portal plane
      - lag=+116 px indicates a stuck remote camera (infinite depth)
      - lag=+142 px indicates an inverted X axis
      - valid finite-depth 3D parallax falls in [+15, +105] px.
    """
    arr_l = _validate_rgb_image(img_left, "img_left")
    arr_r = _validate_rgb_image(img_right, "img_right")
    if arr_l.shape != arr_r.shape:
        raise ValueError(f"Shape mismatch: {arr_l.shape} vs {arr_r.shape}")

    h_full, w_full, _ = arr_l.shape
    scale = w_full / 640.0
    f_px = (h_full / 2.0) / math.tan(math.pi / 6.0)

    ap_left, _ = mask(p_left, u, v)
    ap_right, _ = mask(p_right, u, v)
    failures: list[str] = []

    try:
        y0_l, y1_l, x0_l, x1_l, cx_left = _extract_eroded_bbox(ap_left, inset=3)
        y0_r, y1_r, x0_r, x1_r, cx_right = _extract_eroded_bbox(ap_right, inset=3)
    except ValueError as exc:
        return {
            "passed": False,
            "failures": [str(exc)],
            "cx_left": 0.0,
            "cx_right": 0.0,
            "cx_shift": 0.0,
            "expected_cx_shift": 116.0 * scale,
            "lag_px": 0,
            "best_ncc": 0.0,
            "interior_mad": 0.0,
            "changed_frac": 0.0,
        }

    crop_h = min(y1_l - y0_l, y1_r - y0_r)
    crop_w = min(x1_l - x0_l, x1_r - x0_r)
    crop_left = arr_l[y0_l : y0_l + crop_h, x0_l : x0_l + crop_w].astype(np.float64)
    crop_right = arr_r[y0_r : y0_r + crop_h, x0_r : x0_r + crop_w].astype(np.float64)

    cx_shift = cx_left - cx_right
    expected_cx_shift = (
        abs(p_right.x - p_left.x) * f_px / p_left.z if p_left.z > 0 else 116.0 * scale
    )
    cx_tol = 2.0 * scale
    if abs(cx_shift - expected_cx_shift) > cx_tol:
        failures.append(
            f"doorway center shift={cx_shift:.2f} px outside "
            f"{expected_cx_shift:.2f} +/- {cx_tol:.2f} px"
        )

    band_y0 = int(0.25 * crop_h)
    band_y1 = int(0.75 * crop_h)
    l_band = _luma(crop_left[band_y0:band_y1, :, :])
    r_band = _luma(crop_right[band_y0:band_y1, :, :])

    max_lag = int(round(160 * scale))
    min_overlap = max(1, int(round(60 * scale)))
    min_valid_lag = int(round(15 * scale))
    max_valid_lag = int(round(105 * scale))

    best_lag = 0
    best_ncc = -2.0
    ncc_at_zero = -2.0

    for lag in range(-max_lag, max_lag + 1):
        if lag >= 0:
            if crop_w - lag < min_overlap:
                continue
            a = l_band[:, : crop_w - lag]
            b = r_band[:, lag:]
        else:
            if crop_w + lag < min_overlap:
                continue
            a = l_band[:, -lag:]
            b = r_band[:, : crop_w + lag]
        am = a - a.mean()
        bm = b - b.mean()
        denom = math.sqrt(float(np.sum(am * am) * np.sum(bm * bm)))
        score = float(np.sum(am * bm) / denom) if denom > 1e-9 else -1.0
        if lag == 0:
            ncc_at_zero = score
        if score > best_ncc:
            best_ncc = score
            best_lag = lag

    if best_ncc < -1.5:
        failures.append(f"no valid overlap >= {min_overlap} px in lag range [{-max_lag}, +{max_lag}]")
    if not (min_valid_lag <= best_lag <= max_valid_lag):
        failures.append(
            f"parallax lag_px={best_lag} outside valid finite-depth window "
            f"[{min_valid_lag}, +{max_valid_lag}]"
        )

    abs_diff = np.abs(crop_left - crop_right)
    interior_mad = float(np.mean(abs_diff))
    changed_frac = float(np.mean(np.max(abs_diff, axis=2) > 10.0))
    if interior_mad < 10.0:
        failures.append(f"interior_mad={interior_mad:.3f} < 10.0")
    if changed_frac < 0.15:
        failures.append(f"changed_frac={changed_frac:.4f} < 0.15")

    return {
        "crop_shape": [crop_h, crop_w],
        "cx_left": round(cx_left, 3),
        "cx_right": round(cx_right, 3),
        "cx_shift": round(cx_shift, 3),
        "expected_cx_shift": round(expected_cx_shift, 3),
        "lag_px": int(best_lag),
        "lag_window": [min_valid_lag, max_valid_lag],
        "best_ncc": round(best_ncc, 5),
        "ncc_at_zero": round(ncc_at_zero, 5),
        "interior_mad": round(interior_mad, 3),
        "changed_frac": round(changed_frac, 4),
        "failures": failures,
        "passed": len(failures) == 0,
    }


def analyze_sim_delta(
    img_t0: np.ndarray,
    img_t2: np.ndarray,
    ap_mask: np.ndarray,
    fl_mask: np.ndarray,
) -> dict[str, Any]:
    """Verify inactive remote world animates through the aperture while local floor stays static."""
    a = _validate_rgb_image(img_t0, "img_t0").astype(np.float64)
    b = _validate_rgb_image(img_t2, "img_t2").astype(np.float64)
    if a.shape != b.shape:
        raise ValueError(f"Shape mismatch: {a.shape} vs {b.shape}")

    ap_e = erode_mask(ap_mask, radius=2)
    fl_e = erode_mask(fl_mask, radius=2)
    failures: list[str] = []

    ap_count = int(np.count_nonzero(ap_e))
    fl_count = int(np.count_nonzero(fl_e))
    if ap_count == 0:
        failures.append("eroded aperture mask is empty")
        ap_mad = ap_changed_frac = ap_max_err = 0.0
    else:
        diff_ap = np.abs(a[ap_e] - b[ap_e])
        ap_mad = float(np.mean(diff_ap))
        ap_changed_frac = float(np.mean(np.max(diff_ap, axis=1) > 10.0))
        ap_max_err = float(np.max(diff_ap))
        if ap_mad < 1.5:
            failures.append(f"aperture MAD={ap_mad:.3f} < 1.5")
        if ap_changed_frac < 0.015:
            failures.append(f"aperture changed_frac={ap_changed_frac:.4f} < 0.015")
        if ap_max_err < 40.0:
            failures.append(f"aperture max_err={ap_max_err:.2f} < 40.0")

    if fl_count == 0:
        failures.append("eroded floor mask is empty")
        fl_mad = 0.0
    else:
        diff_fl = np.abs(a[fl_e] - b[fl_e])
        fl_mad = float(np.mean(diff_fl))
        if fl_mad > 2.0:
            failures.append(f"floor negative-control MAD={fl_mad:.3f} > 2.0")

    return {
        "ap_px": ap_count,
        "ap_mad": round(ap_mad, 3),
        "ap_changed_frac": round(ap_changed_frac, 4),
        "ap_max_err": round(ap_max_err, 2),
        "fl_px": fl_count,
        "fl_mad": round(fl_mad, 3),
        "failures": failures,
        "passed": len(failures) == 0,
    }


def _facade_band_masks(
    p: Player, u: np.ndarray, v: np.ndarray
) -> dict[str, np.ndarray]:
    """Partition wall & ~trim into base/line/light plus trim matching geometry.py:186-196."""
    _, trim = mask(p, u, v)
    c, s = math.cos(p.yaw), math.sin(p.yaw)
    ray = c - u * s
    d = p.z / np.maximum(ray, 1e-9)
    x = np.abs(p.x + d * (s + u * c))
    y = 1.6 + v[:, None] * d
    wall = (ray > 0) & (y >= 0) & ((x > HALF) | (y >= 3.5))
    ribs = np.maximum(x - HALF, y - 3.5)
    emblem = np.abs(x - 2.52) + np.abs(y - 1.72)

    raw_light = (
        ((ribs % 0.92) < 0.023)
        | (np.abs(y - 0.14) < 0.018)
        | (emblem < 0.14)
        | (np.abs(emblem - 0.34) < 0.027)
    )
    raw_line = ((ribs % 0.46) < 0.22) & ~raw_light
    raw_base = ~(raw_line | raw_light)

    wt = wall & ~trim
    return {
        "base": wt & raw_base,
        "line": wt & raw_line,
        "light": wt & raw_light,
        "trim": trim,
    }


def analyze_facade_and_trim(
    img: np.ndarray,
    p: Player,
    u: np.ndarray,
    v: np.ndarray,
    profile: WorldVisualProfile,
) -> dict[str, Any]:
    """Verify exact RGB facade rib bands (wall & ~trim) and trim frame within L_inf <= 2."""
    arr = _validate_rgb_image(img).astype(np.int16)
    h, w, _ = arr.shape
    area_scale = (h * w) / float(W * H)

    bands = _facade_band_masks(p, u, v)
    specs = {
        "base": (profile.base_rgb, int(round(15000 * area_scale))),
        "line": (profile.line_rgb, int(round(15000 * area_scale))),
        "light": (profile.light_rgb, int(round(3000 * area_scale))),
        "trim": (profile.trim_rgb, int(round(2500 * area_scale))),
    }

    band_results: dict[str, dict[str, Any]] = {}
    failures: list[str] = []
    total_px = 0
    matched_px = 0

    for name, (expected_rgb, min_count) in specs.items():
        bmask = bands[name]
        count = int(np.count_nonzero(bmask))
        if count == 0:
            band_results[name] = {
                "count": 0,
                "min_count": min_count,
                "expected_rgb": list(expected_rgb),
                "acc_linf2": 0.0,
            }
            failures.append(f"band {name}: count=0 < {min_count}")
            continue
        target = np.array(expected_rgb, dtype=np.int16)
        linf = np.max(np.abs(arr[bmask] - target), axis=1)
        ok = int(np.count_nonzero(linf <= 2))
        acc = ok / float(count)
        total_px += count
        matched_px += ok
        band_results[name] = {
            "count": count,
            "min_count": min_count,
            "expected_rgb": list(expected_rgb),
            "acc_linf2": round(acc, 5),
        }
        if count < min_count:
            failures.append(f"band {name}: count={count} < {min_count}")
        if acc < 0.995:
            failures.append(f"band {name}: acc_linf2={acc:.5f} < 0.995")

    facade_mismatch_frac = 1.0 - (matched_px / float(total_px)) if total_px > 0 else 1.0
    if facade_mismatch_frac > 0.005:
        failures.append(f"facade_mismatch_frac={facade_mismatch_frac:.5f} > 0.005")

    return {
        "profile": profile.name,
        "bands": band_results,
        "total_px": total_px,
        "facade_mismatch_frac": round(facade_mismatch_frac, 5),
        "failures": failures,
        "passed": len(failures) == 0,
    }


def analyze_hidden_portal(
    img: np.ndarray,
    p: Player,
    u: np.ndarray,
    v: np.ndarray,
    profile: WorldVisualProfile,
    reported_ap_px: int,
) -> dict[str, Any]:
    """Verify zero portal aperture, zero trim leakage, and full-frame active world when hidden."""
    arr = _validate_rgb_image(img)
    h, w, _ = arr.shape
    f_px = (h / 2.0) / math.tan(math.pi / 6.0)
    est_ap_px = int(count_aperture_pixels(p, w, h, f=f_px, v=v))
    aperture, trim = mask(p, u, v)
    ap_sum = int(np.count_nonzero(aperture))
    trim_sum = int(np.count_nonzero(trim))

    trim_arr = np.array(profile.trim_rgb, dtype=np.int16)
    linf_trim = np.max(np.abs(arr.astype(np.int16) - trim_arr), axis=2)
    leaked_trim_frac = float(np.mean(linf_trim <= 2))

    full_mask = np.ones((h, w), dtype=bool)
    world_sig = analyze_world_signature(arr, full_mask, profile, is_floor=False)

    failures: list[str] = []
    if est_ap_px != 0:
        failures.append(f"count_aperture_pixels={est_ap_px} != 0")
    if ap_sum != 0:
        failures.append(f"aperture.sum()={ap_sum} != 0")
    if trim_sum != 0:
        failures.append(f"trim.sum()={trim_sum} != 0")
    if int(reported_ap_px) != 0:
        failures.append(f"reported_ap_px={reported_ap_px} != 0")
    if leaked_trim_frac >= 0.001:
        failures.append(f"leaked_trim_frac={leaked_trim_frac:.5f} >= 0.001")
    if not world_sig["passed"]:
        failures.extend([f"full_frame: {msg}" for msg in world_sig["failures"]])

    return {
        "profile": profile.name,
        "count_aperture_pixels": est_ap_px,
        "aperture_sum": ap_sum,
        "trim_sum": trim_sum,
        "reported_ap_px": int(reported_ap_px),
        "leaked_trim_frac": round(leaked_trim_frac, 6),
        "world_signature": world_sig,
        "failures": failures,
        "passed": len(failures) == 0,
    }


def build_contact_sheet(tiles: list[dict[str, Any]], header_text: str, out_path: Path) -> None:
    """Render a 3x4 labeled visual contact sheet without display.set_mode() or .convert()."""
    pg.font.init()
    cols, rows = 3, 4
    tile_w, tile_h = 320, 180
    caption_h = 38
    pad = 10
    header_h = 52

    sheet_w = cols * tile_w + (cols + 1) * pad
    sheet_h = header_h + rows * (tile_h + caption_h) + (rows + 1) * pad

    canvas = pg.Surface((sheet_w, sheet_h))
    canvas.fill((18, 22, 32))

    header_rect = pg.Rect(0, 0, sheet_w, header_h)
    pg.draw.rect(canvas, (28, 36, 54), header_rect)
    pg.draw.line(canvas, (72, 108, 168), (0, header_h - 1), (sheet_w, header_h - 1), 2)

    font_header = pg.font.Font(None, 22)
    font_label = pg.font.Font(None, 18)
    font_small = pg.font.Font(None, 15)
    font_badge = pg.font.Font(None, 16)

    hdr_surf = font_header.render(header_text[:120], True, (238, 244, 252))
    canvas.blit(hdr_surf, (pad, (header_h - hdr_surf.get_height()) // 2))

    badge_colors = {
        "PASS": (38, 166, 91),
        "FAIL": (214, 69, 65),
        "SKIP": (122, 132, 148),
    }

    for idx in range(cols * rows):
        col = idx % cols
        row = idx // cols
        x = pad + col * (tile_w + pad)
        y = header_h + pad + row * (tile_h + caption_h + pad)

        cell_rect = pg.Rect(x, y, tile_w, tile_h + caption_h)
        pg.draw.rect(canvas, (26, 32, 46), cell_rect)

        if idx < len(tiles):
            tile = tiles[idx]
            status = str(tile.get("status", "SKIP")).upper()
            label = str(tile.get("label", f"Slot {idx + 1}"))
            metrics = str(tile.get("metrics", ""))
            img = tile.get("image")
        else:
            status = "SKIP"
            label = f"Empty ({idx + 1})"
            metrics = ""
            img = None

        img_rect = pg.Rect(x, y, tile_w, tile_h)
        if img is not None:
            arr = np.ascontiguousarray(img, dtype=np.uint8)
            ih, iw, _ = arr.shape
            raw_surf = pg.image.frombuffer(arr.tobytes(), (iw, ih), "RGB")
            if (iw, ih) != (tile_w, tile_h):
                raw_surf = pg.transform.smoothscale(raw_surf, (tile_w, tile_h))
            canvas.blit(raw_surf, (x, y))
        else:
            pg.draw.rect(canvas, (36, 42, 58), img_rect)
            placeholder = font_label.render("NO CAPTURE", True, (130, 140, 160))
            canvas.blit(
                placeholder,
                (
                    x + (tile_w - placeholder.get_width()) // 2,
                    y + (tile_h - placeholder.get_height()) // 2,
                ),
            )

        border_color = badge_colors.get(status, (100, 110, 130))
        pg.draw.rect(canvas, border_color, cell_rect, 2)

        badge_surf = font_badge.render(f" {status} ", True, (255, 255, 255))
        bw = badge_surf.get_width() + 6
        bh = badge_surf.get_height() + 4
        badge_rect = pg.Rect(x + tile_w - bw - 6, y + 6, bw, bh)
        pg.draw.rect(canvas, border_color, badge_rect, border_radius=3)
        canvas.blit(badge_surf, (badge_rect.x + 3, badge_rect.y + 2))

        cap_y = y + tile_h
        lbl_surf = font_label.render(label[:42], True, (235, 240, 248))
        canvas.blit(lbl_surf, (x + 6, cap_y + 4))
        if metrics:
            met_surf = font_small.render(metrics[:56], True, (176, 190, 214))
            canvas.blit(met_surf, (x + 6, cap_y + 21))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    pg.image.save(canvas, str(out_path))


# ---------------------------------------------------------------------------
# Protocol v0.2 argv hygiene + Session C check (importable for mock tests)
# ---------------------------------------------------------------------------


def _audit_v02_proc_args(session: Session) -> dict[str, Any]:
    """Check spawned v0.2 subprocess argv for leaked tokens or positional port/token pairs."""
    children = list(getattr(session.supervisor, "children", []))
    child_reports: list[dict[str, Any]] = []
    failures: list[str] = []

    if len(children) != len(session.adapters):
        failures.append(f"expected {len(session.adapters)} children, found {len(children)}")

    for idx, proc in enumerate(children):
        raw_args = getattr(proc, "args", [])
        args = [str(a) for a in raw_args] if isinstance(raw_args, (list, tuple)) else [str(raw_args)]
        token_hits = [
            a
            for a in args
            if "token" in a.lower() or _HEX_TOKEN_RE.match(a)
        ]
        # Check for bare positional port (legacy v0.1 places `<port> <token>` after `--` or script).
        positional_port_hits: list[str] = []
        skip_next = False
        for a in args:
            if skip_next:
                skip_next = False
                continue
            if a in ("--port", "--width", "--height", "--path", "--audio-driver", "--position", "--script", "--meta-out"):
                skip_next = True
                continue
            if _PORT_RE.match(a):
                positional_port_hits.append(a)

        port_flag_present = "--port" in args
        if token_hits:
            failures.append(f"child[{idx}] leaked token-like arg in proc.args: {token_hits}")
        if positional_port_hits:
            failures.append(
                f"child[{idx}] has positional port-like arg in proc.args: {positional_port_hits}"
            )
        child_reports.append(
            {
                "index": idx,
                "pid": getattr(proc, "pid", None),
                "token_in_argv": bool(token_hits),
                "positional_port_in_argv": bool(positional_port_hits),
                "port_flag_present": port_flag_present,
            }
        )

    return {
        "children": child_reports,
        "note": (
            "Auth token is strictly env-only (RELAY_AUTH_TOKEN). "
            "relay/session/session.py:155-156 currently passes named '--port <port>' in argv."
        ),
        "failures": failures,
        "passed": len(failures) == 0,
    }


def run_v02_check(
    session: Session,
    *,
    width: int,
    height: int,
    ref_t1a: np.ndarray | None = None,
    ref_t1b: np.ndarray | None = None,
    frames_dir: Path | None = None,
) -> tuple[dict[str, Any], np.ndarray | None]:
    """Run T7 v0.2 verification against an already-launched Session."""
    failures: list[str] = []
    single_frame_bytes = width * height * 3
    double_frame_bytes = 2 * single_frame_bytes

    argv_audit = _audit_v02_proc_args(session)
    if not argv_audit["passed"]:
        failures.extend(argv_audit["failures"])

    accepted: dict[str, bool] = {}
    for side in range(len(session.adapters)):
        ack = session.negotiated.get(side, {})
        ok = bool(ack.get("accepted", False))
        accepted[str(side)] = ok
        if not ok:
            failures.append(f"negotiated[{side}]['accepted'] is {ok!r}")

    # 2 warm-up frames
    session.frame(Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.0)
    session.frame(Player(x=0.0, z=4.3, yaw=0.0, side=1), 0.0)

    # Frame 1: visible portal at t=0.5 (side=0)
    p0 = Player(x=0.0, z=4.3, yaw=0.0, side=0)
    img_f1 = _surface_to_rgb(session.frame(p0, 0.5))
    bytes_f1 = int(session.last_metrics["bytes_rx_total"])
    ap_f1 = int(session.last_metrics["aperture_px"])
    if bytes_f1 != double_frame_bytes:
        failures.append(f"frame1 bytes_rx_total={bytes_f1} != {double_frame_bytes}")
    f1_parity: dict[str, Any] | None = None
    if ref_t1a is not None:
        f1_parity = compare_arrays(ref_t1a, img_f1)
        if not f1_parity["passed"]:
            failures.append(f"frame1 vs v0.1 T1a parity failed: {f1_parity}")

    # Frame 2: hidden portal (yaw=pi, t=1.5) -> skip_render drops remote bytes to 0 (50% total)
    p_hidden = Player(x=0.0, z=4.3, yaw=math.pi, side=0)
    img_f2 = _surface_to_rgb(session.frame(p_hidden, 1.5))
    bytes_f2 = int(session.last_metrics["bytes_rx_total"])
    ap_f2 = int(session.last_metrics["aperture_px"])
    if ap_f2 != 0:
        failures.append(f"frame2 aperture_px={ap_f2} != 0")
    if bytes_f2 != single_frame_bytes:
        failures.append(f"frame2 bytes_rx_total={bytes_f2} != {single_frame_bytes} (expected 50% drop)")

    # Frame 3: turn back (yaw=0, t=2.5) -> full bytes restored, Lune valid, sim ticked during skip
    img_f3 = _surface_to_rgb(session.frame(p0, 2.5))
    bytes_f3 = int(session.last_metrics["bytes_rx_total"])
    ap_f3 = int(session.last_metrics["aperture_px"])
    if bytes_f3 != double_frame_bytes:
        failures.append(f"frame3 bytes_rx_total={bytes_f3} != {double_frame_bytes}")

    ap_mask, _ = mask(p0, session.u, session.v)
    ap_e = erode_mask(ap_mask, radius=2)
    f3_lune_sig = analyze_world_signature(img_f3, ap_e, LUNE_PROFILE, is_floor=False)
    if not f3_lune_sig["passed"]:
        failures.extend([f"frame3 lune sig: {m}" for m in f3_lune_sig["failures"]])

    diff_ap = np.abs(img_f1[ap_e].astype(np.float64) - img_f3[ap_e].astype(np.float64))
    resume_mad = float(np.mean(diff_ap)) if diff_ap.size else 0.0
    resume_changed_frac = float(np.mean(np.max(diff_ap, axis=1) > 10.0)) if diff_ap.size else 0.0
    resume_max_err = float(np.max(diff_ap)) if diff_ap.size else 0.0
    if resume_mad < 1.5 or resume_changed_frac < 0.015 or resume_max_err < 40.0:
        failures.append(
            f"frame3 resume sim delta too small (sim paused during skip_render?): "
            f"MAD={resume_mad:.3f}, changed_frac={resume_changed_frac:.4f}, max_err={resume_max_err:.2f}"
        )

    # Frame 4: side=1 at t=0.5 -> parity vs v0.1 T1b
    p1 = Player(x=0.0, z=4.3, yaw=0.0, side=1)
    img_f4 = _surface_to_rgb(session.frame(p1, 0.5))
    bytes_f4 = int(session.last_metrics["bytes_rx_total"])
    if bytes_f4 != double_frame_bytes:
        failures.append(f"frame4 bytes_rx_total={bytes_f4} != {double_frame_bytes}")
    f4_parity: dict[str, Any] | None = None
    if ref_t1b is not None:
        f4_parity = compare_arrays(ref_t1b, img_f4)
        if not f4_parity["passed"]:
            failures.append(f"frame4 vs v0.1 T1b parity failed: {f4_parity}")

    if frames_dir is not None:
        _save_rgb_png(img_f1, frames_dir / "t7_v02_f1_visible.png")
        _save_rgb_png(img_f2, frames_dir / "t7_v02_f2_hidden_skip.png")
        _save_rgb_png(img_f3, frames_dir / "t7_v02_f3_resumed.png")
        _save_rgb_png(img_f4, frames_dir / "t7_v02_f4_side1.png")

    result = {
        "status": "PASS" if not failures else "FAIL",
        "argv_audit": argv_audit,
        "negotiated_accepted": accepted,
        "frame1": {"bytes_rx_total": bytes_f1, "aperture_px": ap_f1, "parity_vs_v01": f1_parity},
        "frame2_hidden": {"bytes_rx_total": bytes_f2, "aperture_px": ap_f2},
        "frame3_resumed": {
            "bytes_rx_total": bytes_f3,
            "aperture_px": ap_f3,
            "lune_signature": f3_lune_sig,
            "sim_delta_vs_f1": {
                "mad": round(resume_mad, 3),
                "changed_frac": round(resume_changed_frac, 4),
                "max_err": round(resume_max_err, 2),
            },
        },
        "frame4_side1": {"bytes_rx_total": bytes_f4, "parity_vs_v01": f4_parity},
        "failures": failures,
        "passed": len(failures) == 0,
    }
    return result, img_f3


def run_render_on_request_check(session: Session, *, pause_s: float = 0.5) -> dict[str, Any]:
    """Adapters that report ``frames_drawn`` draw one frame per rendered request and no other (ADR-022).

    The session must skip hidden worlds. The pauses give a free-running engine time to draw.
    """
    session.telemetry = True
    front, away = {"yaw": 0.0}, {"yaw": math.pi}
    plan = [(0, front), (0, away), (0, away), (1, away), (1, away), (0, front), (1, front), (0, front)]
    drawn: dict[str, int] = {}  # at the last rendered request
    owed: dict[str, int] = {}  # requests rendered since the first one
    failures: list[str] = []
    for i, (side, view) in enumerate(plan):
        session.frame(Player(x=0.0, z=4.3, side=side, **view), 3.0 + i / 60.0)
        visible = int(session.last_metrics["aperture_px"]) > 0
        if visible != (view is front):
            failures.append(f"frame {i}: the doorway is {'visible' if visible else 'hidden'}")
        for other, cfg in enumerate(session.adapters):
            aid = str(cfg["id"])
            count = session.last_metrics["adapter_telemetry"].get(aid, {}).get("frames_drawn")
            if count is None or (other != side and not visible):
                continue
            if aid in drawn and count != drawn[aid] + 1:
                failures.append(f"{aid} drew {count - drawn[aid]} frames for the request of frame {i}")
            owed[aid] = owed.get(aid, -1) + 1
            drawn[aid] = count
        time.sleep(pause_s if i % 3 == 0 else 0.0)
    if not drawn:
        failures.append("no adapter reports telemetry.frames_drawn, so nothing was checked")
    return {
        "status": "FAIL" if failures else "PASS",
        "checked_requests": owed,
        "failures": failures,
    }


# ---------------------------------------------------------------------------
# Helpers for metadata, provenance, and live orchestration
# ---------------------------------------------------------------------------


def _git_short_sha() -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=5,
        )
        return res.stdout.strip() if res.returncode == 0 else "unknown"
    except Exception:
        return "unknown"


def _format_provenance_tag(renderer_kind: str, env_meta: dict[str, Any]) -> str:
    parts: list[str] = []
    for aid in ("sun", "moon"):
        data = env_meta.get(aid, {})
        name = data.get("video_adapter_name") or data.get("driver_renderer") or ""
        if name:
            parts.append(f"{aid}:{str(name)[:28]}")
    prefix = "HW" if renderer_kind == "hardware" else ("SW" if renderer_kind == "software" else "MIXED")
    if parts:
        return f"[{prefix}: {', '.join(parts)}]"
    return f"[{prefix}: {renderer_kind}]"


def _check_world_identity_frame(
    img: np.ndarray,
    p: Player,
    u: np.ndarray,
    v: np.ndarray,
) -> dict[str, Any]:
    active_prof = PROFILE_BY_SIDE[p.side]
    remote_prof = PROFILE_BY_SIDE[1 - p.side]
    ap_mask, _ = mask(p, u, v)
    fl_mask = floor_region_mask(p, u, v)
    ap_e = erode_mask(ap_mask, radius=2)
    fl_e = erode_mask(fl_mask, radius=2)

    ap_sig = analyze_world_signature(img, ap_e, remote_prof, is_floor=False)
    fl_sig = analyze_world_signature(img, fl_e, active_prof, is_floor=True)
    rb_separation = abs(ap_sig["r_minus_b"] - fl_sig["r_minus_b"])

    failures = list(ap_sig["failures"]) + list(fl_sig["failures"])
    if rb_separation < 40.0:
        failures.append(f"|mean_RB(ap) - mean_RB(fl)|={rb_separation:.2f} < 40.0")

    return {
        "active_world": active_prof.name,
        "remote_world": remote_prof.name,
        "aperture": ap_sig,
        "floor": fl_sig,
        "rb_separation": round(rb_separation, 3),
        "failures": failures,
        "passed": len(failures) == 0,
    }


def _same_buffer_shader_diagnostic(
    width: int,
    height: int,
    pose: Player,
) -> dict[str, Any]:
    """Compare CPU vs GPU compositors on the exact same synthetic buffers for diagnostics."""
    xs = np.linspace(0, 255, width, dtype=np.uint8)
    ys = np.linspace(0, 255, height, dtype=np.uint8)
    gx = np.broadcast_to(xs[None, :], (height, width))
    gy = np.broadcast_to(ys[:, None], (height, width))
    img0 = np.ascontiguousarray(np.stack([gx, gy, ((gx.astype(np.uint16) + gy) // 2).astype(np.uint8)], axis=-1))
    img1 = np.ascontiguousarray(np.stack([255 - gy, gx, ((255 - gx.astype(np.uint16) + gy) // 2).astype(np.uint8)], axis=-1))

    cpu_comp = CpuRgbCompositor(width=width, height=height)
    cpu_out, _ = cpu_comp.composite({0: img0, 1: img1}, pose)
    gpu_comp = GpuShaderCompositor(width=width, height=height)
    try:
        gpu_out = gpu_comp.composite(
            {0: img0, 1: img1},
            pose,
            bottom_up_by_side={0: False, 1: False},
        )
    finally:
        gpu_comp.close()
    return compare_arrays(cpu_out, gpu_out)


def _record_test_result(
    tests: dict[str, dict[str, Any]],
    key: str,
    status: str,
    detail: dict[str, Any],
) -> None:
    entry = dict(detail)
    entry["status"] = status
    entry["passed"] = status == "PASS"
    tests[key] = entry


def run_suite(args: argparse.Namespace) -> int:
    t_start = time.monotonic()
    out_dir = Path(args.out_dir).resolve()
    frames_dir = out_dir / "frames"
    out_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    width = int(args.width)
    height = int(args.height)
    _, u, v = make_grid(width, height)

    tests: dict[str, dict[str, Any]] = {}
    tiles: list[dict[str, Any]] = []
    env_meta: dict[str, Any] = {}
    session_a_dir = out_dir / "cpu"
    renderer_kind, env_meta = detect_renderer_kind_safe(session_a_dir, args.renderer_kind)

    cpu_refs_for_gpu: dict[str, tuple[Player, np.ndarray]] = {}
    ref_t1a: np.ndarray | None = None
    ref_t1b: np.ndarray | None = None

    # ------------------------------------------------------------------
    # Session A: v0.1, CPU compositor (T1, T2, T3, T4, T5)
    # ------------------------------------------------------------------
    session_a: Session | None = None
    try:
        session_a = Session(
            width=width,
            height=height,
            out_dir=session_a_dir,
            protocol="v0.1",
            transport="cpu",
            compositor="cpu",
        )
        session_a.launch(args.godot)
        renderer_kind, env_meta = detect_renderer_kind_safe(session_a_dir, args.renderer_kind)

        # Warm-up (2 frames)
        session_a.frame(Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.0)
        session_a.frame(Player(x=0.0, z=4.3, yaw=0.0, side=1), 0.0)

        # T1: World identity on side=0 and side=1
        try:
            p_t1a = Player(x=0.0, z=4.3, yaw=0.0, side=0)
            img_t1a = _surface_to_rgb(session_a.frame(p_t1a, 0.5))
            ref_t1a = img_t1a
            cpu_refs_for_gpu["side0_center"] = (p_t1a, img_t1a)
            _save_rgb_png(img_t1a, frames_dir / "t1a_side0_sol_to_lune.png")
            r1a = _check_world_identity_frame(img_t1a, p_t1a, u, v)

            p_t1b = Player(x=0.0, z=4.3, yaw=0.0, side=1)
            img_t1b = _surface_to_rgb(session_a.frame(p_t1b, 0.5))
            ref_t1b = img_t1b
            cpu_refs_for_gpu["side1_center"] = (p_t1b, img_t1b)
            _save_rgb_png(img_t1b, frames_dir / "t1b_side1_lune_to_sol.png")
            r1b = _check_world_identity_frame(img_t1b, p_t1b, u, v)

            t1_ok = r1a["passed"] and r1b["passed"]
            _record_test_result(tests, "T1_world_identity", "PASS" if t1_ok else "FAIL", {"T1a": r1a, "T1b": r1b})
            tiles.append(
                {
                    "label": "T1a: Side 0 (Sol -> Lune)",
                    "status": "PASS" if r1a["passed"] else "FAIL",
                    "metrics": f"ap R-B={r1a['aperture']['r_minus_b']:+.1f}  fl R-B={r1a['floor']['r_minus_b']:+.1f}  sep={r1a['rb_separation']:.1f}",
                    "image": img_t1a,
                }
            )
            tiles.append(
                {
                    "label": "T1b: Side 1 (Lune -> Sol)",
                    "status": "PASS" if r1b["passed"] else "FAIL",
                    "metrics": f"ap R-B={r1b['aperture']['r_minus_b']:+.1f}  fl R-B={r1b['floor']['r_minus_b']:+.1f}  sep={r1b['rb_separation']:.1f}",
                    "image": img_t1b,
                }
            )
        except Exception as exc:
            _record_test_result(tests, "T1_world_identity", "FAIL", {"error": str(exc), "trace": traceback.format_exc()})
            tiles.append({"label": "T1a: Side 0 (Sol -> Lune)", "status": "FAIL", "metrics": str(exc)[:50], "image": None})
            tiles.append({"label": "T1b: Side 1 (Lune -> Sol)", "status": "FAIL", "metrics": str(exc)[:50], "image": None})

        # Additional CPU references for T6 GPU parity (captured before T5 gem pickups)
        try:
            p_obl = Player(x=0.5, z=3.8, yaw=-0.17, side=0)
            img_obl = _surface_to_rgb(session_a.frame(p_obl, 0.5))
            cpu_refs_for_gpu["side0_oblique"] = (p_obl, img_obl)
            _save_rgb_png(img_obl, frames_dir / "t6_ref_side0_oblique.png")

            p_near = Player(x=0.0, z=0.35, yaw=0.0, side=0)
            img_near = _surface_to_rgb(session_a.frame(p_near, 0.5))
            cpu_refs_for_gpu["side0_near_threshold"] = (p_near, img_near)
            _save_rgb_png(img_near, frames_dir / "t6_ref_side0_near_threshold.png")
        except Exception:
            pass

        # T2: Off-axis parallax on side=0 and side=1
        try:
            t2_res: dict[str, Any] = {}
            for side in (0, 1):
                p_l = Player(x=-0.8, z=4.3, yaw=0.0, side=side)
                p_r = Player(x=+0.8, z=4.3, yaw=0.0, side=side)
                img_l = _surface_to_rgb(session_a.frame(p_l, 0.5))
                img_r = _surface_to_rgb(session_a.frame(p_r, 0.5))
                _save_rgb_png(img_l, frames_dir / f"t2_side{side}_left.png")
                _save_rgb_png(img_r, frames_dir / f"t2_side{side}_right.png")
                res = analyze_parallax(img_l, img_r, p_l, p_r, u, v)
                t2_res[f"side{side}"] = res
                tiles.append(
                    {
                        "label": f"T2{'a' if side == 0 else 'b'}: Parallax Side {side} (L | R)",
                        "status": "PASS" if res["passed"] else "FAIL",
                        "metrics": f"lag={res['lag_px']:+d}px  shift={res['cx_shift']:.1f}  MAD={res['interior_mad']:.1f}  ncc={res['best_ncc']:.2f}",
                        "image": _make_split_tile(img_l, img_r),
                    }
                )
            t2_ok = t2_res["side0"]["passed"] and t2_res["side1"]["passed"]
            _record_test_result(tests, "T2_off_axis_parallax", "PASS" if t2_ok else "FAIL", t2_res)
        except Exception as exc:
            _record_test_result(tests, "T2_off_axis_parallax", "FAIL", {"error": str(exc), "trace": traceback.format_exc()})
            tiles.append({"label": "T2a: Parallax Side 0", "status": "FAIL", "metrics": str(exc)[:50], "image": None})
            tiles.append({"label": "T2b: Parallax Side 1", "status": "FAIL", "metrics": str(exc)[:50], "image": None})

        # T3: Live inactive-world simulation (INV-01) on side=0 and side=1
        try:
            t3_res: dict[str, Any] = {}
            for side in (0, 1):
                p_s = Player(x=0.0, z=4.3, yaw=0.0, side=side)
                img_t0 = _surface_to_rgb(session_a.frame(p_s, 0.0))
                img_t2 = _surface_to_rgb(session_a.frame(p_s, 2.0))
                _save_rgb_png(img_t0, frames_dir / f"t3_side{side}_t0.png")
                _save_rgb_png(img_t2, frames_dir / f"t3_side{side}_t2.png")
                ap_m, _ = mask(p_s, u, v)
                fl_m = floor_region_mask(p_s, u, v)
                res = analyze_sim_delta(img_t0, img_t2, ap_m, fl_m)
                t3_res[f"side{side}"] = res
                tiles.append(
                    {
                        "label": f"T3{'a' if side == 0 else 'b'}: Sim Delta Side {side} (x4)",
                        "status": "PASS" if res["passed"] else "FAIL",
                        "metrics": f"ap MAD={res['ap_mad']:.2f}  chg={res['ap_changed_frac']*100:.1f}%  fl MAD={res['fl_mad']:.2f}",
                        "image": _make_amp_diff_tile(img_t0, img_t2, gain=4.0),
                    }
                )
            t3_ok = t3_res["side0"]["passed"] and t3_res["side1"]["passed"]
            _record_test_result(tests, "T3_live_sim_delta", "PASS" if t3_ok else "FAIL", t3_res)
        except Exception as exc:
            _record_test_result(tests, "T3_live_sim_delta", "FAIL", {"error": str(exc), "trace": traceback.format_exc()})
            tiles.append({"label": "T3a: Sim Delta Side 0", "status": "FAIL", "metrics": str(exc)[:50], "image": None})
            tiles.append({"label": "T3b: Sim Delta Side 1", "status": "FAIL", "metrics": str(exc)[:50], "image": None})

        # T4: Facade, trim, and hidden portal checks on both sides
        try:
            t4_res: dict[str, Any] = {"hidden": {}, "facade": {}}
            for side in (0, 1):
                prof = PROFILE_BY_SIDE[side]
                p_hid = Player(x=0.0, z=4.3, yaw=math.pi, side=side)
                img_hid = _surface_to_rgb(session_a.frame(p_hid, 0.5))
                reported_ap = int(session_a.last_metrics["aperture_px"])
                cpu_refs_for_gpu[f"side{side}_hidden"] = (p_hid, img_hid)
                _save_rgb_png(img_hid, frames_dir / f"t4_side{side}_hidden.png")
                hres = analyze_hidden_portal(img_hid, p_hid, u, v, prof, reported_ap)
                t4_res["hidden"][f"side{side}"] = hres

                p_vis = Player(x=0.0, z=4.3, yaw=0.0, side=side)
                img_vis = ref_t1a if (side == 0 and ref_t1a is not None) else (
                    ref_t1b if (side == 1 and ref_t1b is not None) else _surface_to_rgb(session_a.frame(p_vis, 0.5))
                )
                fres = analyze_facade_and_trim(img_vis, p_vis, u, v, prof)
                t4_res["facade"][f"side{side}"] = fres

                side_ok = hres["passed"] and fres["passed"]
                tiles.append(
                    {
                        "label": f"T4{'a' if side == 0 else 'b'}: Hidden+Facade Side {side}",
                        "status": "PASS" if side_ok else "FAIL",
                        "metrics": f"hid_ap={hres['reported_ap_px']}  leak={hres['leaked_trim_frac']*100:.2f}%  fac_err={fres['facade_mismatch_frac']*100:.2f}%",
                        "image": img_hid,
                    }
                )
            t4_ok = all(r["passed"] for r in t4_res["hidden"].values()) and all(
                r["passed"] for r in t4_res["facade"].values()
            )
            _record_test_result(tests, "T4_facade_trim_hidden", "PASS" if t4_ok else "FAIL", t4_res)
        except Exception as exc:
            _record_test_result(tests, "T4_facade_trim_hidden", "FAIL", {"error": str(exc), "trace": traceback.format_exc()})
            tiles.append({"label": "T4a: Hidden+Facade Side 0", "status": "FAIL", "metrics": str(exc)[:50], "image": None})
            tiles.append({"label": "T4b: Hidden+Facade Side 1", "status": "FAIL", "metrics": str(exc)[:50], "image": None})

        # T5: Forward & Backward Crossing (INV-06) — RUN LAST IN SESSION A
        try:
            p = Player(x=0.0, z=4.3, yaw=0.0, side=0, vz=-4.0)
            for i in range(20):
                p.move(0.1)
                session_a.frame(p, 1.0 + i * 0.1)

            fwd_failures: list[str] = []
            if p.side != 1:
                fwd_failures.append(f"forward cross ended on side={p.side}, expected 1")
            if abs(abs(p.yaw) - math.pi) > 1e-9:
                fwd_failures.append(f"forward cross yaw={p.yaw:.6f}, expected +/-pi")
            if p.vz <= 0.0:
                fwd_failures.append(f"forward cross vz={p.vz:.3f}, expected > 0")

            # Turn on side=1 to verify Sol is rendered through the portal
            p_turn = Player(x=p.x, z=p.z, yaw=0.0, side=p.side)
            img_fwd = _surface_to_rgb(session_a.frame(p_turn, 3.0))
            _save_rgb_png(img_fwd, frames_dir / "t5a_forward_cross_side1.png")
            fwd_id = _check_world_identity_frame(img_fwd, p_turn, u, v)
            fwd_failures.extend(fwd_id["failures"])

            # Backward crossing 1 -> 0: face away (yaw=pi) and back up (vz=-4); NEVER touch p.yaw after!
            p.yaw = math.pi
            p.vx = 0.0
            p.vz = -4.0
            speed_before = math.hypot(p.vx, p.vz)
            for i in range(20):
                p.move(0.1)
                img_bwd = _surface_to_rgb(session_a.frame(p, 3.1 + i * 0.1))

            speed_after = math.hypot(p.vx, p.vz)
            bwd_failures: list[str] = []
            if p.side != 0:
                bwd_failures.append(f"backward cross ended on side={p.side}, expected 0")
            if abs(p.yaw) > 1e-9:
                bwd_failures.append(f"backward cross yaw={p.yaw:.6f}, expected 0.0")
            if abs(speed_after - speed_before) > 1e-9:
                bwd_failures.append(f"speed changed: before={speed_before:.4f}, after={speed_after:.4f}")
            if p.vz <= 0.0:
                bwd_failures.append(f"backward cross vz={p.vz:.3f}, expected > 0")

            _save_rgb_png(img_bwd, frames_dir / "t5b_backward_cross_side0.png")
            bwd_id = _check_world_identity_frame(img_bwd, p, u, v)
            bwd_failures.extend(bwd_id["failures"])

            t5_ok = not fwd_failures and not bwd_failures
            _record_test_result(
                tests,
                "T5_crossing_inv06",
                "PASS" if t5_ok else "FAIL",
                {
                    "forward": {"side": 1, "failures": fwd_failures, "world_identity": fwd_id},
                    "backward": {
                        "side": p.side,
                        "yaw": p.yaw,
                        "vz": p.vz,
                        "z": round(p.z, 3),
                        "speed_before": speed_before,
                        "speed_after": speed_after,
                        "failures": bwd_failures,
                        "world_identity": bwd_id,
                    },
                },
            )
            tiles.append(
                {
                    "label": "T5a: Forward Cross (0 -> 1)",
                    "status": "PASS" if not fwd_failures else "FAIL",
                    "metrics": f"side=1  ap R-B={fwd_id['aperture']['r_minus_b']:+.1f}  sep={fwd_id['rb_separation']:.1f}",
                    "image": img_fwd,
                }
            )
            tiles.append(
                {
                    "label": "T5b: Backward Cross (1 -> 0)",
                    "status": "PASS" if not bwd_failures else "FAIL",
                    "metrics": f"side={p.side}  yaw={p.yaw:.2f}  vz={p.vz:+.1f}  |v|={speed_after:.1f}",
                    "image": img_bwd,
                }
            )
        except Exception as exc:
            _record_test_result(tests, "T5_crossing_inv06", "FAIL", {"error": str(exc), "trace": traceback.format_exc()})
            tiles.append({"label": "T5a: Forward Cross (0 -> 1)", "status": "FAIL", "metrics": str(exc)[:50], "image": None})
            tiles.append({"label": "T5b: Backward Cross (1 -> 0)", "status": "FAIL", "metrics": str(exc)[:50], "image": None})
    except Exception as exc:
        err = {"error": str(exc), "trace": traceback.format_exc()}
        for k in ("T1_world_identity", "T2_off_axis_parallax", "T3_live_sim_delta", "T4_facade_trim_hidden", "T5_crossing_inv06"):
            if k not in tests:
                _record_test_result(tests, k, "FAIL", err)
    finally:
        if session_a is not None:
            session_a.close()

    # ------------------------------------------------------------------
    # Session B: v0.1, GPU compositor parity (T6)
    # ------------------------------------------------------------------
    if not args.compositor_parity:
        _record_test_result(tests, "T6_gpu_cpu_parity", "SKIP", {"reason": "disabled via --no-compositor-parity"})
        tiles.append({"label": "T6: GPU vs CPU Parity", "status": "SKIP", "metrics": "disabled", "image": None})
    elif not gpu_is_available():
        _record_test_result(tests, "T6_gpu_cpu_parity", "SKIP", {"reason": "moderngl OpenGL 3.3 unavailable"})
        tiles.append({"label": "T6: GPU vs CPU Parity", "status": "SKIP", "metrics": "GL 3.3 unavailable", "image": None})
    else:
        session_b_dir = out_dir / "gpu"
        session_b: Session | None = None
        try:
            session_b = Session(
                width=width,
                height=height,
                out_dir=session_b_dir,
                protocol="v0.1",
                transport="cpu",
                compositor="gpu",
            )
            session_b.launch(args.godot)
            session_b.frame(Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.0)
            session_b.frame(Player(x=0.0, z=4.3, yaw=0.0, side=1), 0.0)

            pose_names = (
                "side0_center",
                "side1_center",
                "side0_oblique",
                "side0_near_threshold",
                "side0_hidden",
                "side1_hidden",
            )
            pose_results: dict[str, Any] = {}
            failures_t6: list[str] = []
            worst_mae = -1.0
            worst_name = ""
            worst_diff_tile: np.ndarray | None = None

            for pname in pose_names:
                if pname not in cpu_refs_for_gpu:
                    failures_t6.append(f"missing CPU reference for {pname}")
                    continue
                pose, cpu_img = cpu_refs_for_gpu[pname]
                gpu_img = _surface_to_rgb(session_b.frame(pose, 0.5))
                _save_rgb_png(gpu_img, frames_dir / f"t6_gpu_{pname}.png")
                metrics = compare_arrays(cpu_img, gpu_img)
                if not metrics["passed"]:
                    diag = _same_buffer_shader_diagnostic(width, height, pose)
                    metrics["same_buffer_diagnostic"] = diag
                    failures_t6.append(f"{pname}: {metrics}")
                pose_results[pname] = metrics
                if metrics["mae"] > worst_mae:
                    worst_mae = metrics["mae"]
                    worst_name = pname
                    worst_diff_tile = _make_amp_diff_tile(cpu_img, gpu_img, gain=10.0)

            t6_ok = len(failures_t6) == 0 and len(pose_results) == len(pose_names)
            _record_test_result(
                tests,
                "T6_gpu_cpu_parity",
                "PASS" if t6_ok else "FAIL",
                {"poses": pose_results, "worst_pose": worst_name, "failures": failures_t6},
            )
            tiles.append(
                {
                    "label": f"T6: GPU vs CPU ({worst_name or 'diff'} x10)",
                    "status": "PASS" if t6_ok else "FAIL",
                    "metrics": f"worst MAE={worst_mae:.3f}" if worst_mae >= 0 else "missing refs",
                    "image": worst_diff_tile,
                }
            )
        except Exception as exc:
            _record_test_result(tests, "T6_gpu_cpu_parity", "FAIL", {"error": str(exc), "trace": traceback.format_exc()})
            tiles.append({"label": "T6: GPU vs CPU Parity", "status": "FAIL", "metrics": str(exc)[:50], "image": None})
        finally:
            if session_b is not None:
                session_b.close()

    # ------------------------------------------------------------------
    # Session C: v0.2, CPU compositor, skip_hidden_render=True (T7)
    # ------------------------------------------------------------------
    if args.skip_v02:
        _record_test_result(tests, "T7_v02_skip_render", "SKIP", {"reason": "skipped via --skip-v02"})
        tiles.append({"label": "T7: v0.2 Skip-Render Resume", "status": "SKIP", "metrics": "skipped via flag", "image": None})
    else:
        session_c_dir = out_dir / "v02"
        session_c: Session | None = None
        try:
            session_c = Session(
                width=width,
                height=height,
                out_dir=session_c_dir,
                protocol="v0.2",
                transport="cpu",
                compositor="cpu",
                skip_hidden_render=True,
            )
            try:
                session_c.launch(args.godot)
            except Exception as launch_exc:
                if args.require_v02:
                    raise
                _record_test_result(
                    tests,
                    "T7_v02_skip_render",
                    "SKIP",
                    {"reason": f"v0.2 launch unavailable: {launch_exc}"},
                )
                tiles.append(
                    {
                        "label": "T7: v0.2 Skip-Render Resume",
                        "status": "SKIP",
                        "metrics": "v0.2 unavailable",
                        "image": None,
                    }
                )
            else:
                res_t7, img_f3 = run_v02_check(
                    session_c,
                    width=width,
                    height=height,
                    ref_t1a=ref_t1a,
                    ref_t1b=ref_t1b,
                    frames_dir=frames_dir,
                )
                _record_test_result(tests, "T7_v02_skip_render", res_t7["status"], res_t7)
                res_t9 = run_render_on_request_check(session_c)
                _record_test_result(tests, "T9_render_on_request", res_t9["status"], res_t9)
                sd = res_t7["frame3_resumed"]["sim_delta_vs_f1"]
                tiles.append(
                    {
                        "label": "T7: v0.2 Skip-Render Resume",
                        "status": res_t7["status"],
                        "metrics": f"hidB={res_t7['frame2_hidden']['bytes_rx_total']}  rMAD={sd['mad']:.2f}",
                        "image": img_f3,
                    }
                )
        except Exception as exc:
            _record_test_result(tests, "T7_v02_skip_render", "FAIL", {"error": str(exc), "trace": traceback.format_exc()})
            tiles.append({"label": "T7: v0.2 Skip-Render Resume", "status": "FAIL", "metrics": str(exc)[:50], "image": None})
        finally:
            if session_c is not None:
                session_c.close()

    # ------------------------------------------------------------------
    # T8: Contact sheet & JSON report (ALWAYS written)
    # ------------------------------------------------------------------
    elapsed_s = time.monotonic() - t_start
    git_sha = _git_short_sha()
    provenance_tag = _format_provenance_tag(renderer_kind, env_meta)

    non_skip_statuses = [t["status"] for t in tests.values() if t["status"] != "SKIP"]
    overall_passed = bool(non_skip_statuses) and all(s == "PASS" for s in non_skip_statuses)
    if args.require_v02 and tests.get("T7_v02_skip_render", {}).get("status") != "PASS":
        overall_passed = False

    overall_label = "PASS" if overall_passed else "FAIL"
    sheet_path = out_dir / "portal_verification_sheet.png"
    report_path = out_dir / "verification_report.json"

    header_text = (
        f"RELAY PORTAL VERIFY  |  {overall_label}  |  {provenance_tag}  |  "
        f"{width}x{height}  |  sha:{git_sha}  |  {elapsed_s:.1f}s"
    )
    build_contact_sheet(tiles, header_text, sheet_path)

    sheet_ok = sheet_path.exists()
    if not sheet_ok:
        overall_passed = False
        overall_label = "FAIL"

    _record_test_result(
        tests,
        "T8_report_and_sheet",
        "PASS" if sheet_ok else "FAIL",
        {
            "contact_sheet": str(sheet_path),
            "report_json": str(report_path),
            "frames_dir": str(frames_dir),
            "tile_count": len(tiles),
        },
    )

    report = {
        "overall_passed": overall_passed,
        "overall_status": overall_label,
        "renderer_kind": renderer_kind,
        "provenance_tag": provenance_tag,
        "resolution": f"{width}x{height}",
        "git_sha": git_sha,
        "elapsed_s": round(elapsed_s, 3),
        "out_dir": str(out_dir),
        "env_metadata": env_meta,
        "tests": tests,
    }
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(
        f"PORTAL VERIFY {overall_label} {provenance_tag} {width}x{height} "
        f"elapsed={elapsed_s:.1f}s sheet={sheet_path} report={report_path}"
    )
    for name, entry in tests.items():
        print(f"  [{entry['status']}] {name}")
    return 0 if overall_passed else 1


def detect_renderer_kind_safe(out_dir: Path, override: str) -> tuple[str, dict[str, Any]]:
    """Reuse relay.detect_renderer_kind without failing if metadata files are absent."""
    try:
        return relay_cli.detect_renderer_kind(out_dir, override=override)
    except Exception:
        return (override if override != "auto" else "software"), {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Automated live portal & render verification suite for Relay"
    )
    parser.add_argument("--godot", default=os.getenv("GODOT", "godot"))
    parser.add_argument(
        "--out-dir",
        default="ci-artifacts/portal-verify",
        help="Output directory for report, contact sheet, frames, and logs",
    )
    parser.add_argument("--width", type=int, default=W)
    parser.add_argument("--height", type=int, default=H)
    parser.add_argument(
        "--compositor-parity",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Run Session B live GPU vs CPU compositor parity check (default: True)",
    )
    parser.add_argument(
        "--require-v02",
        action="store_true",
        help="Fail overall verification if v0.2 Session C cannot run or does not pass",
    )
    parser.add_argument(
        "--skip-v02",
        action="store_true",
        help="Skip v0.2 Session C verification",
    )
    parser.add_argument(
        "--renderer-kind",
        choices=["auto", "hardware", "software", "mixed"],
        default="auto",
    )
    args = parser.parse_args(argv)
    if args.require_v02 and args.skip_v02:
        parser.error("--require-v02 and --skip-v02 are mutually exclusive")
    if args.width <= 0 or args.height <= 0:
        parser.error("--width and --height must be positive")
    return run_suite(args)


if __name__ == "__main__":
    sys.exit(main())
