"""RTX 3060 Ti hardware verification runner for Phase 2 Step 2A (Panda3D Win32 zero-copy interop).

Executes the 8 Step 2A hardware exit gates:
  1. Same-backend parity: cpu vs gpu_win32_nt (MAE <= 1.5/255, p99 <= 6.0/255, SSIM >= 0.995;
     strictly stronger than the Step 2A floor MAE < 2.0/255, SSIM > 0.99), including the frames on
     both sides of a doorway crossing.
  2. 500-frame barcode integrity sweep (0 torn, 0 stale, 0 out-of-order frames).
  3. 10,000-frame leak soak in a window presented from the GPU, on the host and the process tree of every adapter: handles <= +16,
     private memory <= +64 MB, dedicated VRAM < +16 MB. An unmeasured value or an exited process
     fails the gate, and so does a CPU readback.
     If only the handle limit is exceeded, a second block of 10,000 frames decides: no process may
     gain more than 16 handles within it (ADR-018).
  4. Mid-frame adapter kill / bounded watchdog test (TerminateProcess -> host survives < 500 ms,
     SEALED_FALLBACK, handle delta <= 16, 0 stale frames over 60 more frames).
  5. Direct present (W2.3): the window equals the surface output, HUD included, and 120 more
     presented frames make no CPU readback.
  6. 500-frame barcode sweep in a presented session: the checks are queued on the GPU and read some
     frames later, so that they cannot hide a missing fence. One result per peer and frame.
  7. Adapter kill while presented frames may still be queued on the GPU.
  8. 500-frame benchmark on the GPU and the CPU transport, up to the finished present. Only that
     figure is compared with the Phase 1 RTX 3060 Ti baseline (38.707 ms p50 at 640x360), which also
     included the display. It fails if the driver reports vsync. The composited figure of the earlier reports is kept beside it.

A gate that needs the presented window fails if the window cannot present from the GPU.

Sun always runs over CPU transport here, even if its Step 2B interop library is built, so results
stay comparable with the earlier Step 2A runs. A gate fails if any other adapter negotiates the GPU.

A sealed adapter leaves healthy-looking metrics behind (including 0 ms readback), so every gate
requires all peers to still be ACTIVE after its measured frames; the kill gate requires that of the
surviving peer after 60 more frames (ADR-016).
"""

from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from relay.transport.ring import DEFAULT_FRAME_TIMEOUT_MS
from tools._process_metrics import process_handle_count
from tools._verify_common import (
    BASELINE_RESOLUTION,
    MAX_HANDLE_DELTA,
    MAX_KILL_RECOVERY_MS,
    POST_KILL_FRAMES,
    PRESENT_PLAY_FRAMES,
    bench_key,
    benchmark_markdown,
    git_label,
    git_state,
    kill_adapter,
    open_window,
    parity_poses,
    quick_edit_off,
    require_peers_active,
    run_bench_frames,
    run_gate,
    run_present_barcode_gate,
    run_present_gate,
    run_present_kill_gate,
    run_soak,
    slowest_frames_markdown,
    soak_markdown,
    soak_thresholds,
    vsync_failure,
    write_bench_csv,
)

PHASE1_RTX3060TI_BASELINE_P50_MS = 38.707
PRESENT_GATE_NAME = "Direct GPU present equals the surface output, without a CPU readback"
PRESENT_KILL_GATE_NAME = "Adapter kill in a presented session"
ADAPTER_UNDER_TEST = "moon"
_SW_KEYWORDS = ("llvmpipe", "softpipe", "swrast", "swiftshader", "basic render", "warp", "gdi generic")


def _default_godot_path() -> str:
    env_godot = os.environ.get("GODOT", "")
    if env_godot:
        return env_godot
    ver = os.environ.get("GODOT_VERSION", "4.8-stable")
    return str(REPO_ROOT / ".tools" / "windows" / f"Godot_v{ver}_win64.exe")


def _default_out_dir() -> Path:
    return Path(tempfile.gettempdir()) / "relay-phase2-step2a"


def _provenance_label(probe: dict[str, Any]) -> str:
    renderer = str(probe.get("gl_renderer", "unknown"))
    version = str(probe.get("gl_version", "unknown"))
    low = renderer.lower()
    kind = "SW" if any(k in low for k in _SW_KEYWORDS) else "HW"
    return f"[{kind}: {renderer}, GL {version}]"


def _step2a_adapters(relay_mod: Any) -> list[dict[str, Any]]:
    """Copy the adapter configs so that only the adapter under test can take the GPU path.

    An adapter that declares ``gpu_args`` switches renderer and becomes a second GPU peer under
    ``--transport auto`` once its interop library is built (Step 2B). The Step 2A reference and
    baseline have a single GPU peer.
    """
    copied = [dict(cfg) for cfg in relay_mod.ADAPTERS]
    for entry in copied:
        if entry["id"] != ADAPTER_UNDER_TEST:
            entry.pop("gpu_args", None)
            entry.pop("gpu_requires_file", None)
    return copied


def _require_step2a_transports(session: Any, gate_name: str) -> int:
    """Require the adapter under test on the GPU and every other one on CPU; return its side."""
    names = [a["id"] for a in session.adapters]
    if ADAPTER_UNDER_TEST not in names:
        raise RuntimeError(
            f"[{gate_name}] Adapter {ADAPTER_UNDER_TEST!r} not present in session adapters: {names}"
        )
    for side, name in enumerate(names):
        expected = "gpu_win32_nt" if name == ADAPTER_UNDER_TEST else "cpu_rgb8_tcp"
        neg = session.negotiated.get(side, {})
        selected = neg.get("selected_transport")
        if selected != expected:
            raise RuntimeError(
                f"[{gate_name}] Expected {name!r} on {expected}, got {selected!r} "
                f"(fallback_reason={neg.get('fallback_reason', '')!r}, detail={neg.get('detail', '')!r})"
            )
    return names.index(ADAPTER_UNDER_TEST)


def _build_plan(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "phase": "2-step-2a",
        "platform": sys.platform,
        "resolution": f"{args.width}x{args.height}",
        "godot": args.godot,
        "out_dir": str(args.out_dir),
        "baseline_p50_ms": PHASE1_RTX3060TI_BASELINE_P50_MS,
        "gates": [
            {
                "id": "parity",
                "name": "Same-backend parity (cpu vs gpu_win32_nt)",
                "thresholds": {
                    "mae_max": 1.5,
                    "p99_max": 6.0,
                    "ssim_min": 0.995,
                    "step2a_floor_mae_lt": 2.0,
                    "step2a_floor_ssim_gt": 0.99,
                },
            },
            {
                "id": "barcode",
                "name": f"{args.barcode_frames}-frame barcode integrity sweep",
                "frames": args.barcode_frames,
                "thresholds": {"tearing_frames": 0, "stale_frames": 0},
            },
            {
                "id": "handle_soak",
                "name": f"{args.soak_frames}-frame handle, memory and VRAM leak soak",
                "frames": args.soak_frames,
                "thresholds": soak_thresholds(),
            },
            {
                "id": "watchdog_kill",
                "name": "Mid-frame adapter kill / bounded watchdog test",
                "watchdog_timeout_ms": args.watchdog_timeout_ms,
                "thresholds": {
                    "max_recovery_ms": MAX_KILL_RECOVERY_MS,
                    "expected_peer_state": "SEALED_FALLBACK",
                    "expected_survivor_state": "ACTIVE",
                    "max_handle_delta": MAX_HANDLE_DELTA,
                    "tearing_frames": 0,
                    "stale_frames": 0,
                },
            },
            {
                "id": "present",
                "name": PRESENT_GATE_NAME,
                "frames": PRESENT_PLAY_FRAMES,
                "thresholds": {"max_channel_diff": 0, "readbacks": 0},
            },
            {
                "id": "present_barcode",
                "name": f"{args.barcode_frames}-frame barcode sweep in a presented session",
                "frames": args.barcode_frames,
                "thresholds": {
                    "checks": 2 * args.barcode_frames,
                    "tearing": 0,
                    "stale": 0,
                    "missed": 0,
                    "readbacks": 0,
                },
            },
            {
                "id": "present_kill",
                "name": PRESENT_KILL_GATE_NAME,
                "thresholds": {
                    "max_recovery_ms": MAX_KILL_RECOVERY_MS,
                    "expected_peer_state": "SEALED_FALLBACK",
                    "expected_survivor_state": "ACTIVE",
                    "readbacks": 0,
                },
            },
            {
                "id": "benchmark",
                "name": f"{args.bench_frames}-frame throughput benchmark vs Phase 1 baseline",
                "frames": args.bench_frames,
                "cpu_reference_frames": args.bench_cpu_frames,
                "phase1_baseline_p50_ms": PHASE1_RTX3060TI_BASELINE_P50_MS,
            },
        ],
    }


def _render_markdown_report(report: dict[str, Any]) -> str:
    lines = [
        "# Relay Phase 2 Step 2A Verification Report",
        "",
        f"- **Provenance:** `{report['provenance']}`",
        f"- **Commit:** `{git_label(report['git'])}`",
        f"- **Overall Result:** `{'PASS' if report['passed'] else 'FAIL'}`",
        f"- **Resolution:** `{report['resolution']}`",
        f"- **DXGI AdapterLuid:** `{report.get('probe', {}).get('adapter_luid', 'unknown')}`",
        "",
        "| Gate | Status | Key Metrics |",
        "| :--- | :---: | :--- |",
    ]
    for gate in report["gates"]:
        status = "PASS" if gate.get("passed") else "FAIL"
        summary = gate.get("summary", "")
        lines.append(f"| {gate['name']} | **{status}** | {summary} |")
    lines.append("")
    lines += benchmark_markdown(report["gates"])
    lines += soak_markdown(report["gates"])
    lines += slowest_frames_markdown(report["gates"])
    return "\n".join(lines)


def _write_reports(out_dir: Path, report: dict[str, Any]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (out_dir / "report.md").write_text(_render_markdown_report(report), encoding="utf-8")


def _run_gate_parity(
    relay_mod: Any,
    args: argparse.Namespace,
    out_dir: Path,
) -> dict[str, Any]:
    import numpy as np
    import pygame as pg

    from tests.diff_frames import compare_arrays

    parity_dir = out_dir / "parity"
    parity_dir.mkdir(parents=True, exist_ok=True)
    poses = parity_poses(relay_mod.Player)

    def _capture(transport: str, tag: str) -> dict[str, Path]:
        saved: dict[str, Path] = {}
        sess = relay_mod.Session(
            width=args.width,
            height=args.height,
            out_dir=parity_dir / tag,
            adapters=_step2a_adapters(relay_mod),
            protocol="v0.2",
            transport=transport,
            compositor="gpu",
            gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
        )
        try:
            sess.launch(godot=args.godot)
            if transport != "cpu":
                _require_step2a_transports(sess, "parity")
            # Warmup for deterministic animation state parity
            for i in range(2):
                sess.frame(relay_mod.Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.25 * i)
            for idx, (label, pose) in enumerate(poses):
                surf = sess.frame(pose, 1.0 + idx * 0.1)
                path = parity_dir / f"{label}_{tag}.png"
                pg.image.save(surf, str(path))
                saved[label] = path
            if transport != "cpu":
                require_peers_active(sess, "parity")
        finally:
            sess.close()
        return saved

    cpu_paths = _capture("cpu", "cpu")
    gpu_paths = _capture("auto", "gpu")

    diffs: dict[str, Any] = {}
    all_ok = True
    worst_mae = 0.0
    worst_p99 = 0.0
    worst_ssim = 1.0
    for label in cpu_paths:
        ref = pg.image.load(str(cpu_paths[label]))
        tst = pg.image.load(str(gpu_paths[label]))
        w, h = ref.get_size()
        ref_arr = np.frombuffer(pg.image.tobytes(ref, "RGB"), np.uint8).reshape(h, w, 3).copy()
        tst_arr = np.frombuffer(pg.image.tobytes(tst, "RGB"), np.uint8).reshape(h, w, 3).copy()
        metrics = compare_arrays(ref_arr, tst_arr)
        diffs[label] = metrics
        worst_mae = max(worst_mae, metrics["mae"])
        worst_p99 = max(worst_p99, metrics["p99"])
        worst_ssim = min(worst_ssim, metrics["ssim"])
        if not (metrics["passed"] and metrics["mae"] < 2.0 and metrics["ssim"] > 0.99):
            all_ok = False

    return {
        "id": "parity",
        "name": "Same-backend parity (cpu vs gpu_win32_nt)",
        "passed": all_ok,
        "metrics": diffs,
        "summary": (
            f"worst MAE={worst_mae:.3f}/255, worst p99={worst_p99:.3f}/255, "
            f"min SSIM={worst_ssim:.5f}"
        ),
    }


def _run_gate_barcode(
    relay_mod: Any,
    args: argparse.Namespace,
    out_dir: Path,
    renderer_kind: str,
) -> dict[str, Any]:
    barcode_dir = out_dir / "barcode"
    sess = relay_mod.Session(
        width=args.width,
        height=args.height,
        out_dir=barcode_dir,
        adapters=_step2a_adapters(relay_mod),
        protocol="v0.2",
        transport="auto",
        compositor="gpu",
        debug_barcode=True,
        gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
    )
    try:
        sess.launch(godot=args.godot)
        _require_step2a_transports(sess, "barcode")
        report = relay_mod.run_barcode_sweep(
            sess,
            n_frames=args.barcode_frames,
            out_dir=barcode_dir,
            renderer_kind=renderer_kind,
        )
        require_peers_active(sess, "barcode")
    finally:
        sess.close()

    return {
        "id": "barcode",
        "name": f"{args.barcode_frames}-frame barcode integrity sweep",
        "passed": bool(report["passed"]),
        "metrics": report,
        "summary": (
            f"checked={report['checked_frames']}, tearing={report['tearing_frames']}, "
            f"stale={report['stale_frames']}"
        ),
    }


def _run_gate_handle_soak(
    relay_mod: Any,
    args: argparse.Namespace,
    out_dir: Path,
) -> dict[str, Any]:
    with _presented_session(relay_mod, args, out_dir / "handle_soak", "handle_soak") as sess:
        return run_soak(
            sess,
            relay_mod.Player,
            spec_id="handle_soak",
            name=f"{args.soak_frames}-frame handle, memory and VRAM leak soak",
            frames=args.soak_frames,
        )


@contextlib.contextmanager
def _presented_session(
    relay_mod: Any,
    args: argparse.Namespace,
    out_dir: Path,
    gate_name: str,
    *,
    transport: str = "auto",
    vsync: bool = False,
    debug_barcode: bool = False,
) -> Iterator[Any]:
    """A launched session that presents from the GPU into its own window."""
    with open_window(relay_mod, vsync=vsync) as presenter:
        sess = relay_mod.Session(
            width=args.width,
            height=args.height,
            out_dir=out_dir,
            telemetry=True,
            adapters=_step2a_adapters(relay_mod),
            protocol="v0.2",
            transport=transport,
            compositor="gpu",
            debug_barcode=debug_barcode,
            gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
            presenter=presenter,
        )
        try:
            sess.launch(godot=args.godot)
            if transport != "cpu":
                _require_step2a_transports(sess, gate_name)
            presenter.show()
            yield sess
        finally:
            sess.close()


def _run_gate_present(relay_mod: Any, args: argparse.Namespace, out_dir: Path) -> dict[str, Any]:
    with _presented_session(relay_mod, args, out_dir / "present", "present") as sess:
        return run_present_gate(
            sess,
            relay_mod.Player,
            spec_id="present",
            name=PRESENT_GATE_NAME,
            frames=PRESENT_PLAY_FRAMES,
            render_label=relay_mod.label_font(26),
        )


def _run_gate_present_barcode(relay_mod: Any, args: argparse.Namespace, out_dir: Path) -> dict[str, Any]:
    with _presented_session(
        relay_mod, args, out_dir / "present_barcode", "present_barcode", debug_barcode=True
    ) as sess:
        return run_present_barcode_gate(
            sess,
            relay_mod.Player,
            spec_id="present_barcode",
            name=f"{args.barcode_frames}-frame barcode sweep in a presented session",
            frames=args.barcode_frames,
        )


def _run_gate_present_kill(relay_mod: Any, args: argparse.Namespace, out_dir: Path) -> dict[str, Any]:
    # With vsync the swap can hold back queued work, which is the harder case for the teardown.
    with _presented_session(
        relay_mod, args, out_dir / "present_kill", "present_kill", vsync=True
    ) as sess:
        return run_present_kill_gate(
            sess,
            relay_mod.Player,
            _require_step2a_transports(sess, "present_kill"),
            spec_id="present_kill",
            name=PRESENT_KILL_GATE_NAME,
            render_label=relay_mod.label_font(26),
        )


def _run_gate_watchdog_kill(
    relay_mod: Any,
    args: argparse.Namespace,
    out_dir: Path,
) -> dict[str, Any]:
    kill_dir = out_dir / "watchdog_kill"
    host_pid = os.getpid()
    handles_before = 0
    kill: dict[str, Any] = {}
    peer_state = ""
    survivor_states: dict[str, str] = {}
    sess = relay_mod.Session(
        width=args.width,
        height=args.height,
        out_dir=kill_dir,
        adapters=_step2a_adapters(relay_mod),
        protocol="v0.2",
        transport="auto",
        compositor="gpu",
        debug_barcode=True,
        gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
    )
    try:
        sess.launch(godot=args.godot)
        moon_side = _require_step2a_transports(sess, "watchdog_kill")
        ticks = itertools.count()

        def _step() -> None:
            sess.frame(relay_mod.Player(x=0.0, z=4.3, yaw=0.0, side=0), next(ticks) / 60.0)

        for _ in range(5):
            _step()
        # Killing an already sealed peer would prove nothing about recovery.
        require_peers_active(sess, "watchdog_kill:before_kill")
        handles_before = process_handle_count(host_pid)

        kill = kill_adapter(sess, moon_side, _step)
        # The host must keep running with the dead peer sealed, not just survive one frame, and must
        # not accept a stale frame meanwhile.
        checked_before = int(sess.barcode_stats["checked_frames"])
        for _ in range(POST_KILL_FRAMES):
            _step()
        barcode = dict(sess.barcode_stats)
        barcode_checked = int(barcode["checked_frames"]) - checked_before
        peer_state = sess.peer_states.get(moon_side, "")
        survivor_states = {
            str(cfg["id"]): sess.peer_states.get(side, "")
            for side, cfg in enumerate(sess.adapters)
            if side != moon_side
        }
    finally:
        sess.close()

    handles_after = process_handle_count(host_pid)
    handle_delta = handles_after - handles_before
    recovery_ms = kill["recovery_ms"]
    passed = (
        recovery_ms < MAX_KILL_RECOVERY_MS
        and peer_state == "SEALED_FALLBACK"
        and all(state == "ACTIVE" for state in survivor_states.values())
        and handle_delta <= MAX_HANDLE_DELTA
        and barcode_checked >= POST_KILL_FRAMES
        and barcode["tearing_frames"] == 0
        and barcode["stale_frames"] == 0
    )
    return {
        "id": "watchdog_kill",
        "name": "Mid-frame adapter kill / bounded watchdog test",
        "passed": passed,
        "metrics": {
            **kill,
            "peer_state": peer_state,
            "survivor_states": survivor_states,
            "post_kill_frames": POST_KILL_FRAMES,
            "post_kill_barcode_checks": barcode_checked,
            "tearing_frames": int(barcode["tearing_frames"]),
            "stale_frames": int(barcode["stale_frames"]),
            "handles_before": handles_before,
            "handles_after": handles_after,
            "handle_delta": handle_delta,
        },
        "summary": (
            f"recovery={recovery_ms:.2f} ms (< {MAX_KILL_RECOVERY_MS:.0f} ms, "
            f"sealed in frame {kill['frames_until_sealed']} after the kill), "
            f"peer_state={peer_state}, survivors="
            f"{', '.join(f'{aid}={state}' for aid, state in survivor_states.items())} "
            f"after {POST_KILL_FRAMES} more frames, stale={barcode['stale_frames']} "
            f"(barcode checks after the kill={barcode_checked}), handle_delta={handle_delta}"
        ),
    }


def _run_gate_benchmark(
    relay_mod: Any,
    args: argparse.Namespace,
    out_dir: Path,
    provenance: str,
    renderer_kind: str,
) -> dict[str, Any]:
    bench_dir = out_dir / "bench"
    csv_path = bench_dir / "bench_phase2_step2a.csv"
    resolution = f"{args.width}x{args.height}"
    rows: list[dict[str, Any]] = []
    entry: dict[str, Any] = {"frame_timings": {}}

    def _measure(sess: Any, transport: str, key: str) -> None:
        stats = run_bench_frames(
            sess,
            relay_mod.Player,
            frames=args.bench_cpu_frames if transport == "cpu" else args.bench_frames,
            label=f"{resolution} {key}",
            gate_name=f"benchmark:{key}",
            renderer_kind=renderer_kind,
            notes=f"step2a_{key}",
            rows=rows,
            run_id=len(entry["frame_timings"]) + 1,
        )
        entry["frame_timings"][key] = stats.pop("frame_timing")
        entry[key] = stats

    try:
        for transport in ("gpu", "cpu"):
            session_transport = "cpu" if transport == "cpu" else "auto"
            key = bench_key(transport, True)
            with _presented_session(
                relay_mod, args, bench_dir / key, "benchmark", transport=session_transport
            ) as sess:
                _measure(sess, transport, key)
        key = bench_key("gpu", False)
        sess = relay_mod.Session(
            width=args.width,
            height=args.height,
            out_dir=bench_dir / key,
            telemetry=True,
            adapters=_step2a_adapters(relay_mod),
            protocol="v0.2",
            transport="auto",
            compositor="gpu",
            gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
        )
        try:
            sess.launch(godot=args.godot)
            _require_step2a_transports(sess, "benchmark")
            _measure(sess, "gpu", key)
        finally:
            sess.close()
    finally:
        write_bench_csv(csv_path, relay_mod.BENCH_COLUMNS, rows)

    gpu, cpu, composited = entry["gpu"], entry["cpu"], entry["gpu_composited"]
    p50 = gpu["e2e_p50_ms"]
    readback = max(
        stats["readback_p50_ms"][ADAPTER_UNDER_TEST] for stats in (gpu, composited)
    )
    capped = [f"{key}: {why}" for key in ("gpu", "cpu") if (why := vsync_failure(entry[key]))]
    entry["speedup_vs_cpu"] = cpu["e2e_p50_ms"] / p50
    speedup = None
    versus = f"Phase 1 baseline not comparable at {resolution}"
    if resolution == BASELINE_RESOLUTION:
        speedup = PHASE1_RTX3060TI_BASELINE_P50_MS / p50
        versus = f"vs Phase 1 {PHASE1_RTX3060TI_BASELINE_P50_MS:.3f} ms ({speedup:.2f}x)"
    return {
        "id": "benchmark",
        "name": f"{args.bench_frames}-frame throughput benchmark vs Phase 1 baseline",
        "passed": readback == 0.0 and not capped,
        "metrics": {
            "provenance": provenance,
            "resolutions": {resolution: entry},
            "phase1_baseline_p50_ms": PHASE1_RTX3060TI_BASELINE_P50_MS,
            "speedup_vs_phase1": speedup,
            "csv_path": str(csv_path),
        },
        "summary": (
            f"{provenance} presented p50={p50:.3f} ms (p95={gpu['e2e_p95_ms']:.3f}, "
            f"p99={gpu['e2e_p99_ms']:.3f}) {versus}, "
            f"{entry['speedup_vs_cpu']:.2f}x vs CPU transport ({cpu['e2e_p50_ms']:.3f} ms), "
            f"{gpu['timing_summary']}; composited, as in earlier reports: "
            f"p50={composited['e2e_p50_ms']:.3f} ms (p95={composited['e2e_p95_ms']:.3f}, "
            f"p99={composited['e2e_p99_ms']:.3f}), {composited['timing_summary']}; "
            f"{ADAPTER_UNDER_TEST}_readback={readback:.3f} ms"
            + "".join(f"; FAILED {why}" for why in capped)
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify Relay Phase 2 Step 2A zero-copy Panda3D Win32 interop on RTX 3060 Ti"
    )
    parser.add_argument("--godot", default=_default_godot_path(), help="Path to Godot 4.8 executable")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=_default_out_dir(),
        help="Output directory for JSON/Markdown reports and captured artifacts (default: OS temp dir)",
    )
    parser.add_argument("--width", type=int, default=640)
    parser.add_argument("--height", type=int, default=360)
    parser.add_argument("--barcode-frames", type=int, default=500)
    parser.add_argument("--soak-frames", type=int, default=10000)
    parser.add_argument("--bench-frames", type=int, default=500)
    parser.add_argument(
        "--bench-cpu-frames",
        type=int,
        default=200,
        help="Frames for the CPU-transport reference (fewer, because they are slow)",
    )
    parser.add_argument("--watchdog-timeout-ms", type=float, default=DEFAULT_FRAME_TIMEOUT_MS)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the 8-gate verification plan and exit 0 without running hardware tests",
    )
    args = parser.parse_args(argv)

    plan = _build_plan(args)
    if args.dry_run:
        print(json.dumps({"mode": "dry_run", "plan": plan}, indent=2))
        return 0

    if sys.platform != "win32":
        print(
            f"[SW/non-win32: {sys.platform}] Phase 2 Step 2A hardware verification requires "
            "Windows + RTX 3060 Ti. Re-run with --dry-run to inspect the gate plan.",
            file=sys.stderr,
        )
        return 2

    with quick_edit_off():
        return _run_hardware_gates(args, plan)


def _run_hardware_gates(args: argparse.Namespace, plan: dict[str, Any]) -> int:
    from tools.probe_win32_gl_interop import run_probe

    probe = run_probe()
    provenance = _provenance_label(probe)
    renderer_kind = "software" if provenance.startswith("[SW:") else "hardware"
    git = git_state(REPO_ROOT)
    print(f"=== Relay Phase 2 Step 2A Verification {provenance} ===")
    print(f"Commit: {git_label(git)}")
    if not probe.get("step2a_ready"):
        report = {
            "provenance": provenance,
            "git": git,
            "resolution": f"{args.width}x{args.height}",
            "probe": probe,
            "passed": False,
            "gates": [
                {
                    "id": "probe",
                    "name": "Win32 GL interop readiness probe",
                    "passed": False,
                    "summary": f"step2a_ready=False (status={probe.get('status')})",
                }
            ],
        }
        _write_reports(args.out_dir, report)
        print(f"FAIL: Win32 GL interop not ready: {probe}", file=sys.stderr)
        return 1

    import importlib.util

    spec = importlib.util.spec_from_file_location("relay_root_cli", REPO_ROOT / "relay.py")
    assert spec is not None and spec.loader is not None
    relay_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(relay_mod)

    import pygame as pg

    pg.init()
    gates: list[dict[str, Any]] = []
    try:
        gate_fns = {
            "parity": lambda: _run_gate_parity(relay_mod, args, args.out_dir),
            "barcode": lambda: _run_gate_barcode(relay_mod, args, args.out_dir, renderer_kind),
            "handle_soak": lambda: _run_gate_handle_soak(relay_mod, args, args.out_dir),
            "watchdog_kill": lambda: _run_gate_watchdog_kill(relay_mod, args, args.out_dir),
            "present": lambda: _run_gate_present(relay_mod, args, args.out_dir),
            "present_barcode": lambda: _run_gate_present_barcode(relay_mod, args, args.out_dir),
            "present_kill": lambda: _run_gate_present_kill(relay_mod, args, args.out_dir),
            "benchmark": lambda: _run_gate_benchmark(
                relay_mod, args, args.out_dir, provenance, renderer_kind
            ),
        }
        for spec in plan["gates"]:
            res = run_gate(spec, gate_fns[spec["id"]])
            gates.append(res)
            tag = "PASS" if res["passed"] else "FAIL"
            print(f"[{tag}] {res['name']}: {res.get('summary', '')}")
    finally:
        pg.quit()

    passed = all(g["passed"] for g in gates)
    report = {
        "provenance": provenance,
        "git": git,
        "renderer_kind": renderer_kind,
        "resolution": f"{args.width}x{args.height}",
        "probe": probe,
        "passed": passed,
        "gates": gates,
    }
    _write_reports(args.out_dir, report)
    print(f"Wrote reports to {args.out_dir / 'report.json'} and {args.out_dir / 'report.md'}")
    print(f"OVERALL: {'PASS' if passed else 'FAIL'} {provenance}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
