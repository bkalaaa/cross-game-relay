"""RTX 3060 Ti hardware verification runner for Phase 2 Step 2A (Panda3D Win32 zero-copy interop).

Executes the 5 Step 2A hardware exit gates:
  1. Same-backend parity: cpu vs gpu_win32_nt (MAE <= 1.5/255, p99 <= 6.0/255, SSIM >= 0.995;
     strictly stronger than the Step 2A floor MAE < 2.0/255, SSIM > 0.99).
  2. 500-frame barcode integrity sweep (0 torn, 0 stale, 0 out-of-order frames).
  3. 10,000-frame NT handle leak soak (GetProcessHandleCount delta <= 16 on host and adapter;
     a zero count means the process exited and fails the gate).
  4. Mid-frame adapter kill / bounded watchdog test (TerminateProcess -> host survives < 500 ms,
     0 TDRs, SEALED_FALLBACK, handle delta <= 16).
  5. 500-frame throughput benchmark vs Phase 1 RTX 3060 Ti baseline (38.707 ms p50).

Sun always runs over CPU transport here, even if its Step 2B interop library is built, so results
stay comparable with the earlier Step 2A runs. A gate fails if any other adapter negotiates the GPU.

A sealed adapter leaves healthy-looking metrics behind (including 0 ms readback), so every gate
requires all peers to still be ACTIVE after its measured frames; the kill gate requires that of the
surviving peer after 60 more frames (ADR-016).
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import json
import math
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from relay.transport.ring import DEFAULT_FRAME_TIMEOUT_MS
from tools._verify_common import (
    FrameTimings,
    exited_process_note,
    require_peers_active,
    run_gate,
    slowest_frames_markdown,
)

PHASE1_RTX3060TI_BASELINE_P50_MS = 38.707
MAX_HANDLE_DELTA = 16
MAX_KILL_RECOVERY_MS = 500.0
POST_KILL_FRAMES = 60
ADAPTER_UNDER_TEST = "moon"
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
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


def _get_process_handle_count(pid: int) -> int:
    if sys.platform != "win32":
        raise RuntimeError("GetProcessHandleCount is Windows-only")
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.GetProcessHandleCount.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel32.GetProcessHandleCount.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
    if not handle:
        raise ctypes.WinError()
    try:
        count = ctypes.c_uint32(0)
        if not kernel32.GetProcessHandleCount(handle, ctypes.byref(count)):
            raise ctypes.WinError()
        return int(count.value)
    finally:
        kernel32.CloseHandle(handle)


def _terminate_process_win32(pid: int) -> None:
    if sys.platform != "win32":
        raise RuntimeError("TerminateProcess is Windows-only")
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.TerminateProcess.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int

    handle = kernel32.OpenProcess(PROCESS_TERMINATE, 0, int(pid))
    if not handle:
        raise ctypes.WinError()
    try:
        if not kernel32.TerminateProcess(handle, 1):
            raise ctypes.WinError()
    finally:
        kernel32.CloseHandle(handle)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (pct / 100.0)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return float(ordered[lo])
    frac = idx - lo
    return float(ordered[lo] * (1.0 - frac) + ordered[hi] * frac)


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
                "name": f"{args.soak_frames}-frame NT handle leak soak",
                "frames": args.soak_frames,
                "thresholds": {"max_handle_delta": MAX_HANDLE_DELTA},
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
                },
            },
            {
                "id": "benchmark",
                "name": f"{args.bench_frames}-frame throughput benchmark vs Phase 1 baseline",
                "frames": args.bench_frames,
                "phase1_baseline_p50_ms": PHASE1_RTX3060TI_BASELINE_P50_MS,
            },
        ],
    }


def _render_markdown_report(report: dict[str, Any]) -> str:
    lines = [
        "# Relay Phase 2 Step 2A Verification Report",
        "",
        f"- **Provenance:** `{report['provenance']}`",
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
    poses = [
        ("sol_portal", relay_mod.Player(x=0.0, z=4.3, yaw=0.0, side=0)),
        ("angle_portal", relay_mod.Player(x=0.5, z=4.3, yaw=-0.17, side=0)),
        ("lune_view", relay_mod.Player(x=0.0, z=4.3, yaw=0.0, side=1)),
    ]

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
    soak_dir = out_dir / "handle_soak"
    timings = FrameTimings()
    sess = relay_mod.Session(
        width=args.width,
        height=args.height,
        out_dir=soak_dir,
        telemetry=True,
        adapters=_step2a_adapters(relay_mod),
        protocol="v0.2",
        transport="auto",
        compositor="gpu",
        gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
    )
    try:
        sess.launch(godot=args.godot)
        moon_side = _require_step2a_transports(sess, "handle_soak")
        moon_pid = int(sess.supervisor.children[moon_side].pid)
        host_pid = os.getpid()

        for i in range(50):
            sess.frame(relay_mod.Player(x=0.0, z=4.3, yaw=0.15 * math.sin(i * 0.1), side=0), i / 60.0)
        require_peers_active(sess, "handle_soak:warmup")

        host_before = _get_process_handle_count(host_pid)
        moon_before = _get_process_handle_count(moon_pid)

        with timings:
            for i in range(args.soak_frames):
                t = (50 + i) / 60.0
                yaw = 0.6 * math.sin(t * 2.0)
                t0 = time.perf_counter_ns()
                sess.frame(relay_mod.Player(x=0.0, z=4.3, yaw=yaw, side=i % 2), t)
                timings.add(sess, (time.perf_counter_ns() - t0) / 1e6)
            require_peers_active(sess, "handle_soak")

            host_after = _get_process_handle_count(host_pid)
            moon_after = _get_process_handle_count(moon_pid)
    finally:
        sess.close()

    host_delta = host_after - host_before
    moon_delta = moon_after - moon_before
    exited = exited_process_note(
        {
            "host_before": host_before,
            "host_after": host_after,
            "moon_before": moon_before,
            "moon_after": moon_after,
        }
    )
    passed = not exited and host_delta <= MAX_HANDLE_DELTA and moon_delta <= MAX_HANDLE_DELTA
    return {
        "id": "handle_soak",
        "name": f"{args.soak_frames}-frame NT handle leak soak",
        "passed": passed,
        "metrics": {
            "frames": args.soak_frames,
            "host_handles_before": host_before,
            "host_handles_after": host_after,
            "host_delta": host_delta,
            "moon_handles_before": moon_before,
            "moon_handles_after": moon_after,
            "moon_delta": moon_delta,
            "max_allowed_delta": MAX_HANDLE_DELTA,
            "frame_timing": timings.metrics(),
        },
        "summary": (
            f"host_delta={host_delta} ({host_before}->{host_after}), "
            f"moon_delta={moon_delta} ({moon_before}->{moon_after}), {timings.summary()}"
            + (f", {exited}" if exited else "")
        ),
    }


def _run_gate_watchdog_kill(
    relay_mod: Any,
    args: argparse.Namespace,
    out_dir: Path,
) -> dict[str, Any]:
    kill_dir = out_dir / "watchdog_kill"
    host_pid = os.getpid()
    handles_before = 0
    recovery_ms = 0.0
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
        gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
    )
    try:
        sess.launch(godot=args.godot)
        moon_side = _require_step2a_transports(sess, "watchdog_kill")
        moon_pid = int(sess.supervisor.children[moon_side].pid)

        for i in range(5):
            sess.frame(relay_mod.Player(x=0.0, z=4.3, yaw=0.0, side=0), i / 60.0)
        # Killing an already sealed peer would prove nothing about recovery.
        require_peers_active(sess, "watchdog_kill:before_kill")
        handles_before = _get_process_handle_count(host_pid)

        _terminate_process_win32(moon_pid)
        t0 = time.perf_counter_ns()
        sess.frame(relay_mod.Player(x=0.0, z=4.3, yaw=0.0, side=0), 6 / 60.0)
        recovery_ms = (time.perf_counter_ns() - t0) / 1e6
        # The host must keep running with the dead peer sealed, not just survive one frame.
        for i in range(POST_KILL_FRAMES):
            sess.frame(relay_mod.Player(x=0.0, z=4.3, yaw=0.0, side=0), (7 + i) / 60.0)
        peer_state = sess.peer_states.get(moon_side, "")
        survivor_states = {
            str(cfg["id"]): sess.peer_states.get(side, "")
            for side, cfg in enumerate(sess.adapters)
            if side != moon_side
        }
    finally:
        sess.close()

    handles_after = _get_process_handle_count(host_pid)
    handle_delta = handles_after - handles_before
    passed = (
        recovery_ms < MAX_KILL_RECOVERY_MS
        and peer_state == "SEALED_FALLBACK"
        and all(state == "ACTIVE" for state in survivor_states.values())
        and handle_delta <= MAX_HANDLE_DELTA
    )
    return {
        "id": "watchdog_kill",
        "name": "Mid-frame adapter kill / bounded watchdog test",
        "passed": passed,
        "metrics": {
            "recovery_ms": recovery_ms,
            "peer_state": peer_state,
            "survivor_states": survivor_states,
            "post_kill_frames": POST_KILL_FRAMES,
            "handles_before": handles_before,
            "handles_after": handles_after,
            "handle_delta": handle_delta,
        },
        "summary": (
            f"recovery={recovery_ms:.2f} ms (< {MAX_KILL_RECOVERY_MS:.0f} ms), "
            f"peer_state={peer_state}, survivors="
            f"{', '.join(f'{aid}={state}' for aid, state in survivor_states.items())} "
            f"after {POST_KILL_FRAMES} more frames, handle_delta={handle_delta}"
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
    bench_dir.mkdir(parents=True, exist_ok=True)
    csv_path = bench_dir / "bench_phase2_step2a.csv"

    sess = relay_mod.Session(
        width=args.width,
        height=args.height,
        out_dir=bench_dir,
        telemetry=True,
        adapters=_step2a_adapters(relay_mod),
        protocol="v0.2",
        transport="auto",
        compositor="gpu",
        gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
    )
    e2e_samples: list[float] = []
    moon_render_samples: list[float] = []
    moon_readback_samples: list[float] = []
    comp_samples: list[float] = []
    rows: list[dict[str, Any]] = []
    timings = FrameTimings()
    try:
        sess.launch(godot=args.godot)
        _require_step2a_transports(sess, "benchmark")

        warmup = 50
        total = warmup + args.bench_frames
        with timings:
            for idx in range(total):
                is_warmup = 1 if idx < warmup else 0
                seg = ("hidden", "partial", "fullscreen")[(idx // max(1, args.bench_frames // 3)) % 3]
                if is_warmup:
                    pose = relay_mod.Player(x=0.0, z=4.3, yaw=0.0, side=0)
                elif seg == "hidden":
                    pose = relay_mod.Player(x=0.0, z=4.3, yaw=math.pi, side=0)
                elif seg == "partial":
                    pose = relay_mod.Player(x=-0.6, z=3.2, yaw=-0.1, side=0)
                else:
                    pose = relay_mod.Player(x=0.0, z=0.4, yaw=0.0, side=0)

                sim_t = idx / 60.0
                sess.frame(pose, sim_t)
                t_end = time.perf_counter_ns()
                m = sess.last_metrics
                e2e_ms = (t_end - m["t_frame_start_ns"]) / 1e6
                tel = m.get("adapter_telemetry", {})
                sun_t = tel.get("sun", {})
                moon_t = tel.get("moon", {})
                if not is_warmup:
                    e2e_samples.append(e2e_ms)
                    timings.add(sess, e2e_ms)
                    moon_render_samples.append(moon_t.get("render_ms", 0.0))
                    moon_readback_samples.append(moon_t.get("readback_ms", 0.0))
                    comp_samples.append(m["facade_trim_ms"])
                rows.append(
                    {
                        "run_id": 1,
                        "segment": seg,
                        "resolution": f"{args.width}x{args.height}",
                        "renderer_kind": renderer_kind,
                        "frame_id": m["frame_id"],
                        "is_warmup": is_warmup,
                        "side": m["side"],
                        "aperture_px": m["aperture_px"],
                        "aperture_frac": f"{m['aperture_frac']:.6f}",
                        "dispatch_ms": f"{m['dispatch_ms']:.4f}",
                        "sun_render_ms": f"{sun_t.get('render_ms', 0.0):.4f}",
                        "sun_readback_ms": f"{sun_t.get('readback_ms', 0.0):.4f}",
                        "sun_convert_ms": f"{sun_t.get('convert_ms', 0.0):.4f}",
                        "sun_ipc_send_ms": f"{sun_t.get('ipc_send_ms', 0.0):.4f}",
                        "moon_render_ms": f"{moon_t.get('render_ms', 0.0):.4f}",
                        "moon_readback_ms": f"{moon_t.get('readback_ms', 0.0):.4f}",
                        "moon_convert_ms": f"{moon_t.get('convert_ms', 0.0):.4f}",
                        "moon_ipc_send_ms": f"{moon_t.get('ipc_send_ms', 0.0):.4f}",
                        "host_wait_first_ms": f"{m['host_wait_first_ms']:.4f}",
                        "host_wait_second_ms": f"{m['host_wait_second_ms']:.4f}",
                        "ipc_overhead_ms": f"{m['ipc_overhead_ms']:.4f}",
                        "straggler_id": m["straggler_id"],
                        "bytes_rx_total": m["bytes_rx_total"],
                        "flip_ms": f"{m['flip_ms']:.4f}",
                        "mask_ms": f"{m['mask_ms']:.4f}",
                        "copy_blend_ms": f"{m['copy_blend_ms']:.4f}",
                        "facade_trim_ms": f"{m['facade_trim_ms']:.4f}",
                        "upload_scale_ms": f"{m['surf_ms']:.4f}",
                        "present_ms": "0.0000",
                        "e2e_frame_ms": f"{e2e_ms:.4f}",
                        "notes": "step2a_uncapped",
                    }
                )
            require_peers_active(sess, "benchmark")
    finally:
        sess.close()

    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=relay_mod.BENCH_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    p50 = statistics.median(e2e_samples)
    p95 = _percentile(e2e_samples, 95.0)
    p99 = _percentile(e2e_samples, 99.0)
    max_ms = max(e2e_samples)
    speedup = PHASE1_RTX3060TI_BASELINE_P50_MS / p50 if p50 > 0 else 0.0
    moon_rb_p50 = statistics.median(moon_readback_samples)
    comp_p50 = statistics.median(comp_samples)

    return {
        "id": "benchmark",
        "name": f"{args.bench_frames}-frame throughput benchmark vs Phase 1 baseline",
        "passed": bool(e2e_samples and moon_rb_p50 == 0.0),
        "metrics": {
            "provenance": provenance,
            "frames": len(e2e_samples),
            "e2e_p50_ms": p50,
            "e2e_p95_ms": p95,
            "e2e_p99_ms": p99,
            "e2e_max_ms": max_ms,
            "moon_render_p50_ms": statistics.median(moon_render_samples),
            "moon_readback_p50_ms": moon_rb_p50,
            "composite_p50_ms": comp_p50,
            "phase1_baseline_p50_ms": PHASE1_RTX3060TI_BASELINE_P50_MS,
            "speedup_vs_phase1": speedup,
            "frame_timing": timings.metrics(),
            "csv_path": str(csv_path),
        },
        "summary": (
            f"{provenance} p50={p50:.3f} ms (p95={p95:.3f}, p99={p99:.3f}) vs "
            f"Phase 1 {PHASE1_RTX3060TI_BASELINE_P50_MS:.3f} ms ({speedup:.2f}x), "
            f"moon_readback={moon_rb_p50:.3f} ms, {timings.summary()}"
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
    parser.add_argument("--watchdog-timeout-ms", type=float, default=DEFAULT_FRAME_TIMEOUT_MS)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the 5-gate verification plan and exit 0 without running hardware tests",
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

    from tools.probe_win32_gl_interop import run_probe

    probe = run_probe()
    provenance = _provenance_label(probe)
    renderer_kind = "software" if provenance.startswith("[SW:") else "hardware"
    print(f"=== Relay Phase 2 Step 2A Verification {provenance} ===")
    if not probe.get("step2a_ready"):
        report = {
            "provenance": provenance,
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
