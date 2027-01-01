"""Analyze Relay Phase 1 benchmark CSV files and evaluate Phase 2 decision gates."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

SEGMENTS = ("hidden", "partial", "fullscreen")
STAGES = (
    "release_wait_ms",
    "dispatch_ms",
    "sun_render_ms",
    "sun_readback_ms",
    "sun_convert_ms",
    "sun_ipc_send_ms",
    "moon_render_ms",
    "moon_readback_ms",
    "moon_convert_ms",
    "moon_ipc_send_ms",
    "host_wait_first_ms",
    "host_wait_second_ms",
    "ipc_overhead_ms",
    "flip_ms",
    "mask_ms",
    "copy_blend_ms",
    "facade_trim_ms",
    "upload_scale_ms",
    "present_ms",
    "e2e_frame_ms",
)


def _load_json_if_exists(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _stats(values: list[float]) -> dict[str, float]:
    arr = np.asarray(values, dtype=np.float64)
    p25, p50, p75, p95, p99 = np.percentile(arr, [25, 50, 75, 95, 99])
    return {
        "p50": float(p50),
        "p95": float(p95),
        "p99": float(p99),
        "max": float(np.max(arr)),
        "iqr": float(p75 - p25),
    }


def _fmt_ms(val: float) -> str:
    return f"{val:.3f}"


def _build_provenance_tag(
    renderer_kinds: list[str],
    resolutions: list[str],
    env_host: dict[str, Any] | None,
    env_sun: dict[str, Any] | None,
    env_moon: dict[str, Any] | None,
) -> tuple[str, bool]:
    res_label = ", ".join(resolutions) if resolutions else "unknown"
    kind_set = set(renderer_kinds)

    sun_name = (env_sun or {}).get("video_adapter_name") or ""
    moon_name = (env_moon or {}).get("driver_renderer") or ""
    host_nvsmi = ((env_host or {}).get("nvidia_smi") or "").splitlines()
    nvsmi_gpu = ""
    nvsmi_drv = ""
    if host_nvsmi:
        parts = [p.strip() for p in host_nvsmi[0].split(",")]
        if parts:
            nvsmi_gpu = parts[0]
        if len(parts) >= 2 and parts[1]:
            nvsmi_drv = f"Driver {parts[1]}"
    display_adapters = (env_host or {}).get("display_adapters") or []
    host_gpu = nvsmi_gpu or (display_adapters[0] if display_adapters else "")

    if kind_set == {"hardware"}:
        gpu = sun_name or moon_name or host_gpu or "unknown GPU"
        drv = ""
        if nvsmi_drv and nvsmi_gpu and (
            nvsmi_gpu.lower() in gpu.lower() or gpu.lower() in nvsmi_gpu.lower()
        ):
            drv = nvsmi_drv
        extras = [p for p in (gpu, drv, res_label) if p]
        return f"[HW: {', '.join(extras)}]", True
    if kind_set == {"software"}:
        sw = sun_name or moon_name or "software renderer"
        return f"[SW: {sw}, {res_label}]", False
    mixed_parts = []
    if sun_name:
        mixed_parts.append(f"sun={sun_name}")
    if moon_name:
        mixed_parts.append(f"moon={moon_name}")
    if not mixed_parts:
        mixed_parts.append(f"kinds={','.join(sorted(kind_set)) or 'unknown'}")
    mixed_parts.append(res_label)
    return f"[SW/MIXED: {', '.join(mixed_parts)}]", False


def _stage_table_md(rows: list[dict[str, Any]]) -> list[str]:
    lines = [
        "| Stage | p50 (ms) | p95 (ms) | p99 (ms) | max (ms) | IQR (ms) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for stage in STAGES:
        if stage not in rows[0]:
            continue
        s = _stats([r[stage] for r in rows])
        lines.append(
            f"| `{stage}` | {_fmt_ms(s['p50'])} | {_fmt_ms(s['p95'])} | "
            f"{_fmt_ms(s['p99'])} | {_fmt_ms(s['max'])} | {_fmt_ms(s['iqr'])} |"
        )
    return lines


def analyze_csv(csv_path: Path) -> str:
    """Analyze bench_frames.csv and return a formatted Markdown report."""
    if not csv_path.exists() or not csv_path.is_file():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")

    env_dir = csv_path.parent
    env_host = _load_json_if_exists(env_dir / "env_host.json")
    env_sun = _load_json_if_exists(env_dir / "env_sun.json")
    env_moon = _load_json_if_exists(env_dir / "env_moon.json")

    total_rows = 0
    warmup_rows = 0
    rows: list[dict[str, Any]] = []

    with csv_path.open("r", newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise ValueError(f"CSV file is empty or missing header: {csv_path}")
        for raw in reader:
            total_rows += 1
            if int(raw["is_warmup"]) == 1:
                warmup_rows += 1
                continue
            parsed: dict[str, Any] = {
                "run_id": int(raw["run_id"]),
                "segment": raw["segment"].strip(),
                "resolution": raw["resolution"].strip(),
                "renderer_kind": raw["renderer_kind"].strip(),
                "frame_id": int(raw["frame_id"]),
                "side": int(raw["side"]),
                "aperture_px": int(raw["aperture_px"]),
                "aperture_frac": float(raw["aperture_frac"]),
                "straggler_id": raw["straggler_id"].strip(),
                "bytes_rx_total": int(raw["bytes_rx_total"]),
                "notes": (raw.get("notes") or "").strip(),
            }
            for stage in STAGES:
                if stage in raw or stage != "release_wait_ms":  # older files lack it
                    parsed[stage] = float(raw[stage])
            rows.append(parsed)

    if not rows:
        raise ValueError(f"No non-warmup rows found in {csv_path} (warmup={warmup_rows})")

    runs = sorted({r["run_id"] for r in rows})
    resolutions = sorted({r["resolution"] for r in rows})
    renderer_kinds = sorted({r["renderer_kind"] for r in rows})
    is_1080p = any(res == "1920x1080" for res in resolutions)
    is_360p = any(res == "640x360" for res in resolutions)

    prov_tag, is_hardware = _build_provenance_tag(
        renderer_kinds, resolutions, env_host, env_sun, env_moon
    )

    lines: list[str] = []
    lines.append(f"# Relay Phase 1 Benchmark Summary — {prov_tag}")
    lines.append("")
    if not is_hardware:
        lines.append(
            "> **Provenance Warning:** Software/mixed rendering run "
            f"`{prov_tag}`. Frame times validate **correctness only — NEVER speed**."
        )
        lines.append("")

    straggler_counts = Counter(r["straggler_id"] for r in rows)
    straggler_summary = ", ".join(f"`{k}`: {v}" for k, v in sorted(straggler_counts.items()))
    bytes_p50 = _stats([float(r["bytes_rx_total"]) for r in rows])["p50"]
    notes_set = sorted({r["notes"] for r in rows if r["notes"]})

    lines.append("## Run Overview")
    lines.append("")
    lines.append(f"- **Source CSV:** `{csv_path.name}`")
    lines.append(f"- **Provenance:** `{prov_tag}` (`renderer_kind={','.join(renderer_kinds)}`)")
    lines.append(f"- **Rows:** {len(rows)} analyzed ({warmup_rows} warmup discarded, {total_rows} total)")
    lines.append(f"- **Runs:** {len(runs)} (`{runs}`)")
    lines.append(f"- **Resolution:** {', '.join(f'`{res}`' for res in resolutions)}")
    lines.append(f"- **Payload bytes/frame (p50):** {bytes_p50:,.0f} B")
    lines.append(f"- **Straggler counts:** {straggler_summary}")
    if notes_set:
        lines.append(f"- **Notes:** {', '.join(f'`{n}`' for n in notes_set)}")
    lines.append(
        "- **Telemetry note:** Adapter-reported `sun_ipc_send_ms` and `moon_ipc_send_ms` lag by 1 frame "
        "(each reply header carries the previous frame's send duration)."
    )
    lines.append("")

    # Environment details from sibling env_*.json
    if env_host or env_sun or env_moon:
        lines.append("## Captured Environment Metadata")
        lines.append("")
        if env_host:
            lines.append(
                f"- **Host (`env_host.json`):** OS `{env_host.get('os', 'unknown')}`, "
                f"Python `{env_host.get('python', 'unknown')}`, "
                f"numpy `{env_host.get('numpy', 'unknown')}`, "
                f"pygame `{env_host.get('pygame', 'unknown')}`, "
                f"panda3d `{env_host.get('panda3d', 'unknown')}`"
            )
            if env_host.get("nvidia_smi"):
                lines.append(f"  - `nvidia-smi`: `{env_host['nvidia_smi']}`")
            if env_host.get("display_adapters"):
                lines.append(f"  - `display_adapters`: `{env_host['display_adapters']}`")
        if env_sun:
            lines.append(
                f"- **Sun (`env_sun.json`):** Godot `{env_sun.get('engine_version', 'unknown')}`, "
                f"method `{env_sun.get('rendering_method', 'unknown')}`, "
                f"adapter `{env_sun.get('video_adapter_name', 'unknown')}` "
                f"({env_sun.get('video_adapter_vendor', 'unknown')}), "
                f"API `{env_sun.get('video_adapter_api_version', 'unknown')}`, "
                f"RD `{env_sun.get('rendering_device_available', 'unknown')}`, "
                f"vsync `{env_sun.get('vsync_mode', 'unknown')}`"
            )
        if env_moon:
            lines.append(
                f"- **Moon (`env_moon.json`):** Panda3D pipe `{env_moon.get('pipe_interface', 'unknown')}`, "
                f"renderer `{env_moon.get('driver_renderer', 'unknown')}` "
                f"({env_moon.get('driver_vendor', 'unknown')}), "
                f"driver `{env_moon.get('driver_version', 'unknown')}`"
            )
            exts = env_moon.get("interop_extensions")
            if isinstance(exts, dict) and exts:
                present = [k for k, v in exts.items() if v]
                absent = [k for k, v in exts.items() if not v]
                lines.append(f"  - Interop ext present: {', '.join(f'`{e}`' for e in present) or 'none'}")
                lines.append(f"  - Interop ext absent: {', '.join(f'`{e}`' for e in absent) or 'none'}")
        lines.append("")

    # Overall stage breakdown
    lines.append("## Overall Stage Timings (Non-Warmup)")
    lines.append("")
    lines.extend(_stage_table_md(rows))
    lines.append("")

    # Per-regime breakdowns
    seg_rows_map: dict[str, list[dict[str, Any]]] = {}
    lines.append("## Per-Regime Stage Timings")
    lines.append("")
    for seg in SEGMENTS:
        seg_rows = [r for r in rows if r["segment"] == seg]
        if not seg_rows:
            continue
        seg_rows_map[seg] = seg_rows
        ap_px = _stats([float(r["aperture_px"]) for r in seg_rows])
        ap_frac = _stats([r["aperture_frac"] * 100.0 for r in seg_rows])
        lines.append(
            f"### Regime: `{seg}` ({len(seg_rows)} frames, "
            f"aperture px min/p50/max = {min(r['aperture_px'] for r in seg_rows)}"
            f"/{ap_px['p50']:.0f}/{ap_px['max']:.0f}, "
            f"p50 coverage = {ap_frac['p50']:.1f}%)"
        )
        lines.append("")
        lines.extend(_stage_table_md(seg_rows))
        lines.append("")

    # Overlapping critical path check
    sun_totals = [
        r["sun_render_ms"] + r["sun_readback_ms"] + r["sun_convert_ms"] + r["sun_ipc_send_ms"]
        for r in rows
    ]
    moon_totals = [
        r["moon_render_ms"] + r["moon_readback_ms"] + r["moon_convert_ms"] + r["moon_ipc_send_ms"]
        for r in rows
    ]
    max_totals = [max(s, m) for s, m in zip(sun_totals, moon_totals)]
    sum_totals = [s + m for s, m in zip(sun_totals, moon_totals)]
    host_wait_totals = [r["host_wait_first_ms"] + r["host_wait_second_ms"] for r in rows]

    s_sun = _stats(sun_totals)
    s_moon = _stats(moon_totals)
    s_max = _stats(max_totals)
    s_sum = _stats(sum_totals)
    s_wait = _stats(host_wait_totals)

    lines.append("## Overlapping Critical Path Check")
    lines.append("")
    lines.append("| Metric | p50 (ms) | p95 (ms) | p99 (ms) | max (ms) | IQR (ms) |")
    lines.append("| :--- | ---: | ---: | ---: | ---: | ---: |")
    for label, st in (
        ("`sun_total`", s_sun),
        ("`moon_total`", s_moon),
        ("`max(sun_total, moon_total)`", s_max),
        ("`sum(sun_total, moon_total)`", s_sum),
        ("`host_wait_total` (`first + second`)", s_wait),
    ):
        lines.append(
            f"| {label} | {_fmt_ms(st['p50'])} | {_fmt_ms(st['p95'])} | "
            f"{_fmt_ms(st['p99'])} | {_fmt_ms(st['max'])} | {_fmt_ms(st['iqr'])} |"
        )
    lines.append("")

    if s_max["p50"] > 0.0 and s_sum["p50"] > 0.0:
        ratio_max = s_wait["p50"] / s_max["p50"]
        ratio_sum = s_wait["p50"] / s_sum["p50"]
        diff_max = abs(s_wait["p50"] - s_max["p50"])
        diff_sum = abs(s_wait["p50"] - s_sum["p50"])
        if diff_max <= diff_sum:
            verdict = "OVERLAPPED (tracks `max(sun_total, moon_total)`)"
        else:
            verdict = "WARNING: SERIALIZED or high IPC stall (closer to `sum(sun_total, moon_total)`)"
        lines.append(
            f"- **Wait / `max(sun, moon)` (p50):** `{ratio_max:.2f}x` | "
            f"**Wait / `sum(sun, moon)` (p50):** `{ratio_sum:.2f}x` -> **{verdict}**"
        )
    else:
        lines.append(
            "- **Overlap ratio:** `N/A` (adapter-side telemetry totals are zero; "
            "run with `--telemetry` or `--bench` on instrumented adapters)"
        )
    lines.append("")

    # Phase 2 Decision Gates (ROADMAP.md §4)
    lines.append("## Phase 2 Decision Gates (`ROADMAP.md` §4)")
    lines.append("")
    if not is_hardware:
        lines.append(
            f"> **NOTE (`{prov_tag}`):** Because this run used software/mixed rendering, "
            "gate evaluations below are **correctness/diagnostic previews only**. "
            "Use an `[HW: RTX 3060 Ti]` dataset to lock Phase 2 engineering priorities."
        )
        lines.append("")

    e2e_s = _stats([r["e2e_frame_ms"] for r in rows])
    e2e_p50 = e2e_s["p50"]

    sun_xfer = [
        r["sun_readback_ms"] + r["sun_convert_ms"] + r["sun_ipc_send_ms"] for r in rows
    ]
    moon_xfer = [
        r["moon_readback_ms"] + r["moon_convert_ms"] + r["moon_ipc_send_ms"] for r in rows
    ]
    crit_xfer = [max(sx, mx) + r["ipc_overhead_ms"] for sx, mx, r in zip(sun_xfer, moon_xfer, rows)]
    xfer_p50 = _stats(crit_xfer)["p50"]
    xfer_share = (xfer_p50 / e2e_p50) if e2e_p50 > 0.0 else 0.0
    gate1_hit = (xfer_share >= 0.45) or (is_1080p and xfer_p50 > 8.0)

    sun_ren_p50 = _stats([r["sun_render_ms"] for r in rows])["p50"]
    moon_ren_p50 = _stats([r["moon_render_ms"] for r in rows])["p50"]
    if sun_ren_p50 > 0.0 and moon_ren_p50 > 0.0:
        if sun_ren_p50 >= moon_ren_p50:
            asym_ratio = sun_ren_p50 / moon_ren_p50
            asym_slower = "sun"
        else:
            asym_ratio = moon_ren_p50 / sun_ren_p50
            asym_slower = "moon"
        gate2_hit = asym_ratio > 2.0
        gate2_obs = f"`sun={sun_ren_p50:.3f} ms`, `moon={moon_ren_p50:.3f} ms` ({asym_slower} {asym_ratio:.2f}x slower)"
        gate2_rec = (
            f"Profile `{asym_slower}` first; prototype Phase 2A with `{asym_slower}` producer."
            if gate2_hit
            else "Balanced render times; pick Phase 2A producer by lowest interop risk."
        )
    else:
        gate2_hit = False
        gate2_obs = f"`sun={sun_ren_p50:.3f} ms`, `moon={moon_ren_p50:.3f} ms` (missing telemetry)"
        gate2_rec = "Re-run with adapter telemetry enabled."

    if "hidden" in seg_rows_map and "fullscreen" in seg_rows_map:
        hid_p50 = _stats([r["e2e_frame_ms"] for r in seg_rows_map["hidden"]])["p50"]
        full_p50 = _stats([r["e2e_frame_ms"] for r in seg_rows_map["fullscreen"]])["p50"]
        hid_ratio = (hid_p50 / full_p50) if full_p50 > 0.0 else 0.0
        gate3_hit = 0.85 <= hid_ratio <= 1.25
        gate3_obs = f"`hidden={hid_p50:.3f} ms`, `fullscreen={full_p50:.3f} ms` ({hid_ratio:.2f}x)"
        gate3_rec = (
            "Add `skip_render` optimization for `aperture_px == 0` in Phase 2 (keep sim ticking!)."
            if gate3_hit
            else "Hidden regime already cheaper than fullscreen."
        )
    else:
        gate3_hit = False
        gate3_obs = "Missing `hidden` or `fullscreen` regime"
        gate3_rec = "Capture all 3 regimes."

    host_comp = [
        r["mask_ms"] + r["facade_trim_ms"] + r["copy_blend_ms"] + r["upload_scale_ms"]
        for r in rows
    ]
    comp_p50 = _stats(host_comp)["p50"]
    comp_share = (comp_p50 / e2e_p50) if e2e_p50 > 0.0 else 0.0
    gate4_hit = comp_share >= 0.30

    gate5_hit = is_hardware and is_360p and sun_ren_p50 > 10.0
    if not is_hardware:
        gate5_status = "N/A (SW)"
        gate5_obs = f"`sun_render_ms={sun_ren_p50:.3f} ms` [SW]"
        gate5_rec = "Re-evaluate on `[HW: RTX 3060 Ti]` at `640x360`."
    elif not is_360p:
        gate5_status = "N/A (res)"
        gate5_obs = f"`sun_render_ms={sun_ren_p50:.3f} ms` at `{','.join(resolutions)}`"
        gate5_rec = "Check `640x360` baseline run directly."
    else:
        gate5_status = "TRIGGERED" if gate5_hit else "CLEAR"
        gate5_obs = f"`sun_render_ms={sun_ren_p50:.3f} ms` @ 640x360"
        gate5_rec = (
            "Verify renderer string (`env_sun.json`), power plan, and `vsync_mode=0`."
            if gate5_hit
            else "Godot 360p render time within expected range."
        )

    jitter_ratio = (e2e_s["p95"] / e2e_p50) if e2e_p50 > 0.0 else 0.0
    gate6_hit = jitter_ratio > 2.0

    def _status(flag: bool) -> str:
        if not is_hardware:
            return "PREVIEW-HIT" if flag else "PREVIEW-OK"
        return "TRIGGERED" if flag else "CLEAR"

    lines.append("| Gate | Observed (p50 / p95) | Status | Recommendation |")
    lines.append("| :--- | :--- | :---: | :--- |")
    lines.append(
        f"| Readback + convert + send + IPC >= 45% (or > 8 ms @ 1080p) | "
        f"`{xfer_p50:.3f} ms` ({xfer_share * 100.0:.1f}% of `{e2e_p50:.3f} ms` e2e) | "
        f"{_status(gate1_hit)} | "
        + (
            "Prioritize Phase 2 zero-copy GPU textures immediately."
            if gate1_hit
            else "Transport share below 45%; inspect render and compositing shares."
        )
        + " |"
    )
    lines.append(
        f"| Engine asymmetry > 2x | {gate2_obs} | {_status(gate2_hit)} | {gate2_rec} |"
    )
    lines.append(
        f"| Hidden ~= Fullscreen (wasted invisible render) | {gate3_obs} | {_status(gate3_hit)} | {gate3_rec} |"
    )
    lines.append(
        f"| Host CPU compositing >= 30% | "
        f"`{comp_p50:.3f} ms` ({comp_share * 100.0:.1f}% of `{e2e_p50:.3f} ms` e2e) | "
        f"{_status(gate4_hit)} | "
        + (
            "Move mask/facade/blend/upscale into Phase 2 GPU shader pass first."
            if gate4_hit
            else "Host CPU compositing below 30%."
        )
        + " |"
    )
    lines.append(
        f"| `sun_render_ms` > 10 ms @ 360p (HW) | {gate5_obs} | {gate5_status} | {gate5_rec} |"
    )
    lines.append(
        f"| Frame pacing jitter `p95 / p50 > 2.0` | "
        f"`{e2e_s['p95']:.3f} / {e2e_p50:.3f}` (`{jitter_ratio:.2f}x`) | "
        f"{_status(gate6_hit)} | "
        + (
            "Investigate GC pauses, TCP buffering, and Windows timer resolution."
            if gate6_hit
            else "Frame pacing variance within 2x median."
        )
        + " |"
    )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze Relay bench_frames.csv into Markdown summary.")
    parser.add_argument("csv_path", help="Path to bench_frames.csv")
    parser.add_argument("--out", default="", help="Output Markdown path (default: <csv_dir>/summary.md)")
    args = parser.parse_args(argv)

    csv_path = Path(args.csv_path)
    out_path = Path(args.out) if args.out else (csv_path.parent / "summary.md")

    try:
        report = analyze_csv(csv_path)
    except Exception as exc:
        print(f"ERROR analyzing {csv_path}: {exc}", file=sys.stderr)
        return 1

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
