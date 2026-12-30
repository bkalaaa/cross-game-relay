"""Same-backend frame pixel-diff gate (MAE, p99, max error, pure-NumPy SSIM)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

MAX_MAE = 1.5
MAX_P99 = 6.0
MIN_SSIM = 0.995


def _box_mean(img: np.ndarray, win: int) -> np.ndarray:
    """Compute valid-region 2D box filter mean in O(H*W) via separable prefix sums."""
    pad = np.pad(img, ((1, 0), (1, 0)), mode="constant", constant_values=0.0)
    cs = pad.cumsum(axis=0).cumsum(axis=1)
    area = float(win * win)
    return (cs[win:, win:] - cs[:-win, win:] - cs[win:, :-win] + cs[:-win, :-win]) / area


def _compute_ssim(ref: np.ndarray, test: np.ndarray, win_size: int = 7) -> float:
    """Compute mean SSIM (Wang et al. 2004) in [0, 255] dynamic range using pure NumPy."""
    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2

    h, w = ref.shape[:2]
    win = min(win_size, h, w)
    if win < 1:
        raise ValueError(f"Invalid image dimensions for SSIM: {ref.shape}")

    if ref.ndim == 2:
        channels = [(ref, test)]
    elif ref.ndim == 3:
        channels = [(ref[:, :, c], test[:, :, c]) for c in range(ref.shape[2])]
    else:
        raise ValueError(f"Unsupported image rank {ref.ndim}; expected 2D or 3D array")

    scores: list[float] = []
    for x, y in channels:
        mu_x = _box_mean(x, win)
        mu_y = _box_mean(y, win)

        mu_x2 = mu_x * mu_x
        mu_y2 = mu_y * mu_y
        mu_xy = mu_x * mu_y

        var_x = np.maximum(0.0, _box_mean(x * x, win) - mu_x2)
        var_y = np.maximum(0.0, _box_mean(y * y, win) - mu_y2)
        cov_xy = _box_mean(x * y, win) - mu_xy

        num = (2.0 * mu_xy + c1) * (2.0 * cov_xy + c2)
        den = (mu_x2 + mu_y2 + c1) * (var_x + var_y + c2)
        scores.append(float(np.mean(num / den)))

    return float(np.mean(scores))


def compare_arrays(ref: np.ndarray, test: np.ndarray) -> dict[str, Any]:
    """Compare two image arrays in 0..255 scale and check Phase 2 parity thresholds."""
    a = np.asarray(ref, dtype=np.float64)
    b = np.asarray(test, dtype=np.float64)
    if a.shape != b.shape:
        raise ValueError(f"Image shape mismatch: ref={a.shape}, test={b.shape}")
    if a.size == 0:
        raise ValueError("Cannot compare empty arrays")

    abs_err = np.abs(a - b)
    mae = float(np.mean(abs_err))
    p99 = float(np.percentile(abs_err, 99))
    max_err = float(np.max(abs_err))
    ssim = _compute_ssim(a, b)
    passed = bool(mae <= MAX_MAE and p99 <= MAX_P99 and ssim >= MIN_SSIM)

    return {
        "mae": mae,
        "p99": p99,
        "max_err": max_err,
        "ssim": ssim,
        "passed": passed,
    }


def _load_rgb_image(path: Path) -> np.ndarray:
    import os

    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    import pygame as pg

    surf = pg.image.load(str(path))
    w, h = surf.get_size()
    raw = pg.image.tobytes(surf, "RGB")
    return np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3).copy()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare reference and test frames for Phase 2 parity")
    parser.add_argument("ref", type=Path, help="Reference PNG image path")
    parser.add_argument("test", type=Path, help="Test PNG image path")
    args = parser.parse_args(argv)

    ref_arr = _load_rgb_image(args.ref)
    test_arr = _load_rgb_image(args.test)
    metrics = compare_arrays(ref_arr, test_arr)
    print(json.dumps(metrics, indent=2))
    return 0 if metrics["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
