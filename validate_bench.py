"""Validate Relay Phase 1 benchmark CSV files against ROADMAP.md schema."""

from __future__ import annotations

import argparse
import csv
import math
import re
import statistics
import sys
from pathlib import Path
from typing import Any

from analyze_bench import bench_worlds
from relay import bench_columns

VALID_RENDERER_KINDS = {"hardware", "software", "mixed"}
REQUIRED_SEGMENTS = ("hidden", "partial", "fullscreen")
# Added after the first reports were written; older files stay valid without it.
OPTIONAL_COLUMNS = {"release_wait_ms"}
_RES_RE = re.compile(r"^[1-9]\d*x[1-9]\d*$")


def _parse_int(raw: str | None) -> int:
    if raw is None or raw.strip() == "":
        raise ValueError("empty integer")
    return int(raw)


def _parse_nonneg_finite_float(raw: str | None) -> float:
    if raw is None or raw.strip() == "":
        raise ValueError("empty float")
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"non-finite float {raw!r}")
    if val < 0.0:
        raise ValueError(f"negative float {val}")
    return val


def validate_csv(csv_path: Path) -> tuple[list[str], dict[str, Any]]:
    """Validate bench_frames.csv and return (violations, summary_info)."""
    violations: list[str] = []
    info: dict[str, Any] = {
        "path": str(csv_path),
        "rows": 0,
        "non_warmup_rows": 0,
        "runs": [],
        "resolutions": [],
        "renderer_kinds": [],
    }

    if not csv_path.exists():
        return [f"File does not exist: {csv_path}"], info
    if not csv_path.is_file():
        return [f"Path is not a file: {csv_path}"], info

    try:
        with csv_path.open("r", newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            fieldnames = reader.fieldnames
            if not fieldnames:
                return ["CSV file is empty or missing header row"], info

            worlds = bench_worlds(fieldnames)
            if len(worlds) != 2:
                violations.append(f"Expected the timing columns of 2 worlds, found {worlds}")
            columns = bench_columns(worlds)
            timing_columns = [col for col in columns if col.endswith("_ms")]
            missing = [col for col in columns if col not in fieldnames and col not in OPTIONAL_COLUMNS]
            if missing:
                violations.append(f"Missing required column(s): {', '.join(missing)}")
            if len(fieldnames) != len(set(fieldnames)):
                seen: set[str] = set()
                dups: list[str] = []
                for col in fieldnames:
                    if col in seen and col not in dups:
                        dups.append(col)
                    seen.add(col)
                violations.append(f"Duplicate column(s): {', '.join(dups)}")

            if missing or len(worlds) != 2:
                return violations, info

            last_frame_by_run: dict[int, int] = {}
            runs_seen: set[int] = set()
            resolutions_seen: set[str] = set()
            kinds_seen: set[str] = set()
            non_warmup_segments: set[str] = set()
            nonzero_aperture_by_seg: dict[str, int] = {seg: 0 for seg in REQUIRED_SEGMENTS}
            fullscreen_fracs: list[float] = []
            row_count = 0
            non_warmup_count = 0

            for line_num, row in enumerate(reader, start=2):
                row_count += 1
                row_tag = f"row {line_num}"

                try:
                    run_id = _parse_int(row.get("run_id"))
                    runs_seen.add(run_id)
                except ValueError as exc:
                    violations.append(f"{row_tag}: invalid run_id {row.get('run_id')!r} ({exc})")
                    run_id = None

                try:
                    frame_id = _parse_int(row.get("frame_id"))
                except ValueError as exc:
                    violations.append(f"{row_tag}: invalid frame_id {row.get('frame_id')!r} ({exc})")
                    frame_id = None

                if run_id is not None and frame_id is not None:
                    prev = last_frame_by_run.get(run_id)
                    if prev is not None and frame_id <= prev:
                        violations.append(
                            f"{row_tag}: non-monotonic frame_id {frame_id} after {prev} in run_id={run_id}"
                        )
                    last_frame_by_run[run_id] = frame_id

                renderer_kind = (row.get("renderer_kind") or "").strip()
                if renderer_kind not in VALID_RENDERER_KINDS:
                    violations.append(
                        f"{row_tag}: invalid renderer_kind {renderer_kind!r} "
                        f"(expected one of {sorted(VALID_RENDERER_KINDS)})"
                    )
                else:
                    kinds_seen.add(renderer_kind)

                resolution = (row.get("resolution") or "").strip()
                if not _RES_RE.match(resolution):
                    violations.append(f"{row_tag}: invalid resolution {resolution!r}")
                else:
                    resolutions_seen.add(resolution)

                segment = (row.get("segment") or "").strip()
                if segment not in REQUIRED_SEGMENTS:
                    violations.append(
                        f"{row_tag}: invalid segment {segment!r} (expected one of {list(REQUIRED_SEGMENTS)})"
                    )

                try:
                    is_warmup = _parse_int(row.get("is_warmup"))
                    if is_warmup not in (0, 1):
                        raise ValueError("must be 0 or 1")
                except ValueError as exc:
                    violations.append(f"{row_tag}: invalid is_warmup {row.get('is_warmup')!r} ({exc})")
                    is_warmup = None

                try:
                    side = _parse_int(row.get("side"))
                    if side not in (0, 1):
                        raise ValueError("must be 0 or 1")
                except ValueError as exc:
                    violations.append(f"{row_tag}: invalid side {row.get('side')!r} ({exc})")

                try:
                    aperture_px = _parse_int(row.get("aperture_px"))
                    if aperture_px < 0:
                        raise ValueError("must be >= 0")
                except ValueError as exc:
                    violations.append(f"{row_tag}: invalid aperture_px {row.get('aperture_px')!r} ({exc})")
                    aperture_px = None

                try:
                    aperture_frac = _parse_nonneg_finite_float(row.get("aperture_frac"))
                    if aperture_frac > 1.0:
                        raise ValueError("must be <= 1.0")
                except ValueError as exc:
                    violations.append(
                        f"{row_tag}: invalid aperture_frac {row.get('aperture_frac')!r} ({exc})"
                    )
                    aperture_frac = None

                if is_warmup == 0:
                    non_warmup_count += 1
                    if segment in REQUIRED_SEGMENTS:
                        non_warmup_segments.add(segment)
                        if aperture_px is not None:
                            if segment == "hidden" and aperture_px != 0:
                                violations.append(
                                    f"{row_tag}: non-warmup hidden row has aperture_px={aperture_px} (expected 0)"
                                )
                            if aperture_px > 0:
                                nonzero_aperture_by_seg[segment] += 1
                        if segment == "fullscreen" and aperture_frac is not None:
                            fullscreen_fracs.append(aperture_frac)

                for col in timing_columns:
                    if col not in fieldnames:
                        continue
                    try:
                        _parse_nonneg_finite_float(row.get(col))
                    except ValueError as exc:
                        violations.append(f"{row_tag}: invalid {col} {row.get(col)!r} ({exc})")

                try:
                    bytes_rx = _parse_int(row.get("bytes_rx_total"))
                    if bytes_rx <= 0:
                        raise ValueError("must be > 0")
                except ValueError as exc:
                    violations.append(
                        f"{row_tag}: invalid bytes_rx_total {row.get('bytes_rx_total')!r} ({exc})"
                    )

            info["rows"] = row_count
            info["non_warmup_rows"] = non_warmup_count
            info["runs"] = sorted(runs_seen)
            info["resolutions"] = sorted(resolutions_seen)
            info["renderer_kinds"] = sorted(kinds_seen)

            if row_count == 0:
                violations.append("CSV contains zero data rows")
            elif non_warmup_count == 0:
                violations.append("CSV contains zero non-warmup rows (is_warmup == 0)")
            else:
                missing_segs = [s for s in REQUIRED_SEGMENTS if s not in non_warmup_segments]
                if missing_segs:
                    violations.append(
                        f"Non-warmup rows missing required segment(s): {', '.join(missing_segs)}"
                    )
                for seg in ("partial", "fullscreen"):
                    if seg in non_warmup_segments and nonzero_aperture_by_seg[seg] == 0:
                        violations.append(
                            f"Non-warmup '{seg}' rows have no frames with aperture_px > 0"
                        )
                if "fullscreen" in non_warmup_segments and fullscreen_fracs:
                    med_full = statistics.median(fullscreen_fracs)
                    if med_full <= 0.0:
                        violations.append(
                            f"Non-warmup 'fullscreen' rows have median aperture_frac={med_full:.6f} (expected > 0.0)"
                        )
    except UnicodeDecodeError as exc:
        violations.append(f"CSV UTF-8 decode error: {exc}")
    except csv.Error as exc:
        violations.append(f"CSV parse error: {exc}")

    return violations, info


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Relay bench_frames.csv schema and invariants.")
    parser.add_argument("csv_path", help="Path to bench_frames.csv")
    args = parser.parse_args(argv)

    violations, info = validate_csv(Path(args.csv_path))
    if violations:
        print(f"FAIL {args.csv_path}: {len(violations)} violation(s)")
        for v in violations:
            print(f"  - {v}")
        return 1

    print(
        "PASS "
        f"{info['rows']} rows ({info['non_warmup_rows']} non-warmup), "
        f"runs={info['runs']}, "
        f"resolution={','.join(info['resolutions'])}, "
        f"renderer_kind={','.join(info['renderer_kinds'])}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
