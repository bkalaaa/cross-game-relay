"""RTX 3060 Ti hardware verification runner for Phase 2 Step 2B (dual-GPU: Godot + Panda3D).

Executes the 5 Step 2B dual-GPU hardware exit gates with BOTH adapters (sun and moon)
negotiating ``gpu_win32_nt`` simultaneously under ``--transport gpu --compositor gpu``:
  1. Same-backend parity: forward_plus+d3d12 CPU (RELAY_FORCE_CPU=1) vs forward_plus+d3d12 GPU
     (MAE <= 1.5/255, p99 <= 6.0/255, SSIM >= 0.995; 0 inline bytes in GPU mode).
  2. 500-frame barcode integrity sweep across BOTH adapters (0 torn, 0 stale, 0 inline bytes).
  3. 10,000-frame NT handle leak soak (GetProcessHandleCount delta <= 16 on host, sun, and moon;
     a zero count means the process exited and fails the gate).
  4. Mid-frame adapter kill / bounded watchdog test (TerminateProcess -> host survives < 500 ms,
     0 TDRs, SEALED_FALLBACK, handle delta <= 16).
  5. Multi-resolution throughput benchmark (default 640x360, 1280x720, 1920x1080) vs Phase 1
     RTX 3060 Ti baseline (38.707 ms p50) and Step 2A baseline (8.163 ms p50).

After a GPU fallback the host keeps compositing a sealed doorway, so a gate can look healthy while
one adapter renders nothing. Every gate therefore requires BOTH peers to still be ACTIVE (ADR-016).
"""

from __future__ import annotations

import argparse
import ctypes
import csv
import json
import math
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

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
STEP2A_RTX3060TI_BASELINE_P50_MS = 8.163  # Unconfirmed until Step 2A is re-run (ADR-017).
MAX_HANDLE_DELTA = 16
MAX_KILL_RECOVERY_MS = 500.0
POST_KILL_FRAMES = 60
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SW_KEYWORDS = ("llvmpipe", "softpipe", "swrast", "swiftshader", "basic render", "warp", "gdi generic")


def _default_godot_path() -> str:
    env_godot = os.environ.get("GODOT", "")
    if env_godot:
        return env_godot
    ver = os.environ.get("GODOT_VERSION", "4.8-stable")
    return str(REPO_ROOT / ".tools" / "windows" / f"Godot_v{ver}_win64.exe")


def _default_gdext_dll() -> Path:
    return REPO_ROOT / "sun" / "bin" / "relay_godot_interop.dll"


def _default_out_dir() -> Path:
    return Path(tempfile.gettempdir()) / "relay-phase2-step2b"


def _parse_resolutions(raw: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for token in raw.split(","):
        item = token.strip().lower()
        if not item:
            continue
        if "x" not in item:
            raise ValueError(f"Invalid resolution {token!r}; expected WIDTHxHEIGHT")
        w_s, h_s = item.split("x", 1)
        w, h = int(w_s), int(h_s)
        if w < 128 or h < 16:
            raise ValueError(f"Resolution {w}x{h} must be >= 128x16 for barcode verification")
        out.append((w, h))
    if not out:
        raise ValueError("At least one resolution must be specified via --resolutions")
    return out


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


def _require_dual_gpu_transport(session: Any, gate_name: str) -> tuple[int, int]:
    names = [a["id"] for a in session.adapters]
    for req_id in ("sun", "moon"):
        if req_id not in names:
            raise RuntimeError(f"[{gate_name}] Adapter {req_id!r} not present in session adapters: {names}")
    sun_side = names.index("sun")
    moon_side = names.index("moon")
    for label, side in (("sun", sun_side), ("moon", moon_side)):
        neg = session.negotiated.get(side, {})
        selected = neg.get("selected_transport")
        if selected != "gpu_win32_nt":
            raise RuntimeError(
                f"[{gate_name}] Expected {label!r} on gpu_win32_nt, got {selected!r} "
                f"(fallback_reason={neg.get('fallback_reason', '')!r}, detail={neg.get('detail', '')!r})"
            )
    return sun_side, moon_side


def _adapters_with_windows_gpu_args(base_adapters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy adapter configs injecting declared Windows gpu_args for same-backend CPU parity."""
    copied: list[dict[str, Any]] = []
    for cfg in base_adapters:
        entry = dict(cfg)
        gpu_args = entry.get("gpu_args", {})
        win_args = gpu_args.get("windows", []) if isinstance(gpu_args, dict) else []
        cmd = list(entry.get("command", []))
        if win_args and cmd:
            if "--" in cmd:
                sep = cmd.index("--")
                cmd = cmd[:sep] + list(win_args) + cmd[sep:]
            else:
                cmd = cmd + list(win_args)
            entry["command"] = cmd
        copied.append(entry)
    return copied


def _build_plan(args: argparse.Namespace, resolutions: list[tuple[int, int]]) -> dict[str, Any]:
    primary_w, primary_h = resolutions[0]
    return {
        "phase": "2-step-2b",
        "platform": sys.platform,
        "resolution": f"{primary_w}x{primary_h}",
        "resolutions": [f"{w}x{h}" for w, h in resolutions],
        "godot": args.godot,
        "gdext_dll": str(_default_gdext_dll()),
        "out_dir": str(args.out_dir),
        "kill_adapter": args.kill_adapter,
        "phase1_baseline_p50_ms": PHASE1_RTX3060TI_BASELINE_P50_MS,
        "step2a_baseline_p50_ms": STEP2A_RTX3060TI_BASELINE_P50_MS,
        "gates": [
            {
                "id": "parity",
                "name": "Same-backend dual-GPU parity (forward_plus CPU vs gpu_win32_nt)",
                "thresholds": {
                    "mae_max": 1.5,
                    "p99_max": 6.0,
                    "ssim_min": 0.995,
                    "gpu_bytes_rx_total": 0,
                },
            },
            {
                "id": "barcode",
                "name": f"{args.barcode_frames}-frame dual-GPU barcode integrity sweep",
                "frames": args.barcode_frames,
                "thresholds": {
                    "checked_frames": 2 * args.barcode_frames,
                    "tearing_frames": 0,
                    "stale_frames": 0,
                    "bytes_rx_total": 0,
                },
            },
            {
                "id": "handle_soak",
                "name": f"{args.soak_frames}-frame NT handle leak soak (host + sun + moon)",
                "frames": args.soak_frames,
                "thresholds": {"max_handle_delta": MAX_HANDLE_DELTA},
            },
            {
                "id": "watchdog_kill",
                "name": f"Mid-frame adapter kill / bounded watchdog test ({args.kill_adapter})",
                "kill_adapter": args.kill_adapter,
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
                "name": f"Multi-resolution dual-GPU benchmark ({', '.join(f'{w}x{h}' for w, h in resolutions)})",
                "frames_per_resolution": args.bench_frames,
                "phase1_baseline_p50_ms": PHASE1_RTX3060TI_BASELINE_P50_MS,
                "step2a_baseline_p50_ms": STEP2A_RTX3060TI_BASELINE_P50_MS,
            },
        ],
    }


def _render_markdown_report(report: dict[str, Any]) -> str:
    lines = [
        "# Relay Phase 2 Step 2B Verification Report (Dual-GPU: Godot + Panda3D)",
        "",
        f"- **Provenance:** `{report['provenance']}`",
        f"- **Overall Result:** `{'PASS' if report['passed'] else 'FAIL'}`",
        f"- **Resolutions:** `{', '.join(report.get('resolutions', [report['resolution']]))}`",
        f"- **DXGI AdapterLuid:** `{report.get('probe', {}).get('adapter_luid', 'unknown')}`",
        "",
        "| Gate | Status | Key Metrics |",
        "| :--- | :---: | :--- |",
    ]
    for gate in report["gates"]:
        status = "PASS" if gate.get("passed") else "FAIL"
        lines.append(f"| {gate['name']} | **{status}** | {gate.get('summary', '')} |")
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
    width: int,
    height: int,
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

    def _capture(transport: str, tag: str, *, force_cpu_env: bool) -> tuple[dict[str, Path], int]:
        saved: dict[str, Path] = {}
        max_bytes_rx = 0
        adapters = (
            _adapters_with_windows_gpu_args(relay_mod.ADAPTERS)
            if force_cpu_env
            else None
        )
        prev_force = os.environ.get("RELAY_FORCE_CPU")
        if force_cpu_env:
            os.environ["RELAY_FORCE_CPU"] = "1"
        else:
            os.environ.pop("RELAY_FORCE_CPU", None)
        try:
            sess = relay_mod.Session(
                width=width,
                height=height,
                out_dir=parity_dir / tag,
                adapters=adapters,
                protocol="v0.2",
                transport=transport,
                compositor="gpu",
                gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
            )
            try:
                sess.launch(godot=args.godot)
                if transport == "gpu":
                    _require_dual_gpu_transport(sess, "parity")
                for i in range(2):
                    sess.frame(relay_mod.Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.25 * i)
                for idx, (label, pose) in enumerate(poses):
                    surf = sess.frame(pose, 1.0 + idx * 0.1)
                    max_bytes_rx = max(max_bytes_rx, int(sess.last_metrics.get("bytes_rx_total", 0)))
                    path = parity_dir / f"{label}_{tag}.png"
                    pg.image.save(surf, str(path))
                    saved[label] = path
                if transport == "gpu":
                    require_peers_active(sess, "parity")
            finally:
                sess.close()
        finally:
            if prev_force is None:
                os.environ.pop("RELAY_FORCE_CPU", None)
            else:
                os.environ["RELAY_FORCE_CPU"] = prev_force
        return saved, max_bytes_rx

    cpu_paths, _ = _capture("cpu", "cpu", force_cpu_env=True)
    gpu_paths, gpu_bytes_rx = _capture("gpu", "gpu", force_cpu_env=False)

    diffs: dict[str, Any] = {}
    all_ok = gpu_bytes_rx == 0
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
        if not metrics["passed"]:
            all_ok = False

    return {
        "id": "parity",
        "name": "Same-backend dual-GPU parity (forward_plus CPU vs gpu_win32_nt)",
        "passed": all_ok,
        "metrics": {"diffs": diffs, "gpu_bytes_rx_total": gpu_bytes_rx},
        "summary": (
            f"worst MAE={worst_mae:.3f}/255, worst p99={worst_p99:.3f}/255, "
            f"min SSIM={worst_ssim:.5f}, gpu_bytes_rx={gpu_bytes_rx}"
        ),
    }


def _run_gate_barcode(
    relay_mod: Any,
    args: argparse.Namespace,
    width: int,
    height: int,
    out_dir: Path,
    renderer_kind: str,
) -> dict[str, Any]:
    barcode_dir = out_dir / "barcode"
    sess = relay_mod.Session(
        width=width,
        height=height,
        out_dir=barcode_dir,
        protocol="v0.2",
        transport="gpu",
        compositor="gpu",
        debug_barcode=True,
        gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
    )
    try:
        sess.launch(godot=args.godot)
        _require_dual_gpu_transport(sess, "barcode")
        report = relay_mod.run_barcode_sweep(
            sess,
            n_frames=args.barcode_frames,
            out_dir=barcode_dir,
            renderer_kind=renderer_kind,
        )
        require_peers_active(sess, "barcode")
        bytes_rx = int(sess.last_metrics.get("bytes_rx_total", 0))
    finally:
        sess.close()

    expected_checks = 2 * args.barcode_frames
    passed = (
        bool(report["passed"])
        and int(report["checked_frames"]) == expected_checks
        and bytes_rx == 0
    )
    return {
        "id": "barcode",
        "name": f"{args.barcode_frames}-frame dual-GPU barcode integrity sweep",
        "passed": passed,
        "metrics": dict(report, bytes_rx_total=bytes_rx),
        "summary": (
            f"checked={report['checked_frames']}/{expected_checks}, tearing={report['tearing_frames']}, "
            f"stale={report['stale_frames']}, bytes_rx={bytes_rx}"
        ),
    }


def _run_gate_handle_soak(
    relay_mod: Any,
    args: argparse.Namespace,
    width: int,
    height: int,
    out_dir: Path,
) -> dict[str, Any]:
    soak_dir = out_dir / "handle_soak"
    timings = FrameTimings()
    sess = relay_mod.Session(
        width=width,
        height=height,
        out_dir=soak_dir,
        telemetry=True,
        protocol="v0.2",
        transport="gpu",
        compositor="gpu",
        gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
    )
    try:
        sess.launch(godot=args.godot)
        sun_side, moon_side = _require_dual_gpu_transport(sess, "handle_soak")
        sun_pid = int(sess.supervisor.children[sun_side].pid)
        moon_pid = int(sess.supervisor.children[moon_side].pid)
        host_pid = os.getpid()

        for i in range(50):
            sess.frame(relay_mod.Player(x=0.0, z=4.3, yaw=0.15 * math.sin(i * 0.1), side=0), i / 60.0)
        require_peers_active(sess, "handle_soak:warmup")

        host_before = _get_process_handle_count(host_pid)
        sun_before = _get_process_handle_count(sun_pid)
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
            sun_after = _get_process_handle_count(sun_pid)
            moon_after = _get_process_handle_count(moon_pid)
    finally:
        sess.close()

    host_delta = host_after - host_before
    sun_delta = sun_after - sun_before
    moon_delta = moon_after - moon_before
    exited = exited_process_note(
        {
            "host_before": host_before,
            "host_after": host_after,
            "sun_before": sun_before,
            "sun_after": sun_after,
            "moon_before": moon_before,
            "moon_after": moon_after,
        }
    )
    passed = (
        not exited
        and host_delta <= MAX_HANDLE_DELTA
        and sun_delta <= MAX_HANDLE_DELTA
        and moon_delta <= MAX_HANDLE_DELTA
    )
    return {
        "id": "handle_soak",
        "name": f"{args.soak_frames}-frame NT handle leak soak (host + sun + moon)",
        "passed": passed,
        "metrics": {
            "frames": args.soak_frames,
            "host_handles_before": host_before,
            "host_handles_after": host_after,
            "host_delta": host_delta,
            "sun_handles_before": sun_before,
            "sun_handles_after": sun_after,
            "sun_delta": sun_delta,
            "moon_handles_before": moon_before,
            "moon_handles_after": moon_after,
            "moon_delta": moon_delta,
            "max_allowed_delta": MAX_HANDLE_DELTA,
            "frame_timing": timings.metrics(),
        },
        "summary": (
            f"host_delta={host_delta} ({host_before}->{host_after}), "
            f"sun_delta={sun_delta} ({sun_before}->{sun_after}), "
            f"moon_delta={moon_delta} ({moon_before}->{moon_after}), {timings.summary()}"
            + (f", {exited}" if exited else "")
        ),
    }


def _run_gate_watchdog_kill(
    relay_mod: Any,
    args: argparse.Namespace,
    width: int,
    height: int,
    out_dir: Path,
) -> dict[str, Any]:
    kill_dir = out_dir / "watchdog_kill"
    host_pid = os.getpid()
    handles_before = 0
    recovery_ms = 0.0
    peer_state = ""
    survivor_state = ""
    target_id = str(getattr(args, "kill_adapter", "sun"))
    sess = relay_mod.Session(
        width=width,
        height=height,
        out_dir=kill_dir,
        protocol="v0.2",
        transport="gpu",
        compositor="gpu",
        gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
    )
    try:
        sess.launch(godot=args.godot)
        sun_side, moon_side = _require_dual_gpu_transport(sess, "watchdog_kill")
        target_side = sun_side if target_id == "sun" else moon_side
        survivor_side = moon_side if target_id == "sun" else sun_side
        target_pid = int(sess.supervisor.children[target_side].pid)

        for i in range(5):
            sess.frame(relay_mod.Player(x=0.0, z=4.3, yaw=0.0, side=0), i / 60.0)
        # Killing an already sealed peer would prove nothing about recovery.
        require_peers_active(sess, "watchdog_kill:before_kill")
        handles_before = _get_process_handle_count(host_pid)

        _terminate_process_win32(target_pid)
        t0 = time.perf_counter_ns()
        sess.frame(relay_mod.Player(x=0.0, z=4.3, yaw=0.0, side=0), 6 / 60.0)
        recovery_ms = (time.perf_counter_ns() - t0) / 1e6
        # The host must keep running with the dead peer sealed, not just survive one frame.
        for i in range(POST_KILL_FRAMES):
            sess.frame(relay_mod.Player(x=0.0, z=4.3, yaw=0.0, side=0), (7 + i) / 60.0)
        peer_state = sess.peer_states.get(target_side, "")
        survivor_state = sess.peer_states.get(survivor_side, "")
    finally:
        sess.close()

    handles_after = _get_process_handle_count(host_pid)
    handle_delta = handles_after - handles_before
    passed = (
        recovery_ms < MAX_KILL_RECOVERY_MS
        and peer_state == "SEALED_FALLBACK"
        and survivor_state == "ACTIVE"
        and handle_delta <= MAX_HANDLE_DELTA
    )
    return {
        "id": "watchdog_kill",
        "name": f"Mid-frame adapter kill / bounded watchdog test ({target_id})",
        "passed": passed,
        "metrics": {
            "kill_adapter": target_id,
            "recovery_ms": recovery_ms,
            "peer_state": peer_state,
            "survivor_state": survivor_state,
            "post_kill_frames": POST_KILL_FRAMES,
            "handles_before": handles_before,
            "handles_after": handles_after,
            "handle_delta": handle_delta,
        },
        "summary": (
            f"killed={target_id}, recovery={recovery_ms:.2f} ms (< {MAX_KILL_RECOVERY_MS:.0f} ms), "
            f"peer_state={peer_state}, survivor_state={survivor_state} "
            f"after {POST_KILL_FRAMES} more frames, handle_delta={handle_delta}"
        ),
    }


def _run_gate_benchmark(
    relay_mod: Any,
    args: argparse.Namespace,
    resolutions: list[tuple[int, int]],
    out_dir: Path,
    provenance: str,
    renderer_kind: str,
) -> dict[str, Any]:
    bench_dir = out_dir / "bench"
    bench_dir.mkdir(parents=True, exist_ok=True)
    csv_path = bench_dir / "bench_phase2_step2b.csv"
    all_rows: list[dict[str, Any]] = []
    per_res: dict[str, Any] = {}
    all_ok = True

    for run_idx, (width, height) in enumerate(resolutions, start=1):
        res_label = f"{width}x{height}"
        sess = relay_mod.Session(
            width=width,
            height=height,
            out_dir=bench_dir / res_label,
            telemetry=True,
            protocol="v0.2",
            transport="gpu",
            compositor="gpu",
            gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
        )
        e2e_samples: list[float] = []
        sun_rb_samples: list[float] = []
        moon_rb_samples: list[float] = []
        max_bytes_rx = 0
        timings = FrameTimings(label=res_label)
        try:
            sess.launch(godot=args.godot)
            _require_dual_gpu_transport(sess, f"benchmark:{res_label}")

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

                    sess.frame(pose, idx / 60.0)
                    t_end = time.perf_counter_ns()
                    m = sess.last_metrics
                    e2e_ms = (t_end - m["t_frame_start_ns"]) / 1e6
                    tel = m.get("adapter_telemetry", {})
                    sun_t = tel.get("sun", {})
                    moon_t = tel.get("moon", {})
                    bytes_rx = int(m.get("bytes_rx_total", 0))
                    if not is_warmup:
                        e2e_samples.append(e2e_ms)
                        timings.add(sess, e2e_ms)
                        sun_rb_samples.append(float(sun_t.get("readback_ms", 0.0)))
                        moon_rb_samples.append(float(moon_t.get("readback_ms", 0.0)))
                        max_bytes_rx = max(max_bytes_rx, bytes_rx)
                    all_rows.append(
                        {
                            "run_id": run_idx,
                            "segment": seg,
                            "resolution": res_label,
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
                            "bytes_rx_total": bytes_rx,
                            "flip_ms": f"{m['flip_ms']:.4f}",
                            "mask_ms": f"{m['mask_ms']:.4f}",
                            "copy_blend_ms": f"{m['copy_blend_ms']:.4f}",
                            "facade_trim_ms": f"{m['facade_trim_ms']:.4f}",
                            "upload_scale_ms": f"{m['surf_ms']:.4f}",
                            "present_ms": "0.0000",
                            "e2e_frame_ms": f"{e2e_ms:.4f}",
                            "notes": "step2b_dual_gpu_uncapped",
                        }
                    )
                require_peers_active(sess, f"benchmark:{res_label}")
        finally:
            sess.close()

        p50 = statistics.median(e2e_samples)
        p95 = _percentile(e2e_samples, 95.0)
        p99 = _percentile(e2e_samples, 99.0)
        sun_rb_p50 = statistics.median(sun_rb_samples)
        moon_rb_p50 = statistics.median(moon_rb_samples)
        ok_res = bool(e2e_samples and sun_rb_p50 == 0.0 and moon_rb_p50 == 0.0 and max_bytes_rx == 0)
        if not ok_res:
            all_ok = False
        per_res[res_label] = {
            "frames": len(e2e_samples),
            "e2e_p50_ms": p50,
            "e2e_p95_ms": p95,
            "e2e_p99_ms": p99,
            "e2e_max_ms": max(e2e_samples),
            "sun_readback_p50_ms": sun_rb_p50,
            "moon_readback_p50_ms": moon_rb_p50,
            "max_bytes_rx_total": max_bytes_rx,
            "speedup_vs_phase1": PHASE1_RTX3060TI_BASELINE_P50_MS / p50 if p50 > 0 else 0.0,
            "speedup_vs_step2a": STEP2A_RTX3060TI_BASELINE_P50_MS / p50 if p50 > 0 else 0.0,
            "frame_timing": timings.metrics(),
            "timing_summary": timings.summary(),
            "passed": ok_res,
        }

    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=relay_mod.BENCH_COLUMNS)
        writer.writeheader()
        writer.writerows(all_rows)

    summary_parts = [
        f"{res}: p50={m['e2e_p50_ms']:.3f} ms (p95={m['e2e_p95_ms']:.3f}, "
        f"{m['timing_summary']}, "
        f"{m['speedup_vs_phase1']:.2f}x vs P1, {m['speedup_vs_step2a']:.2f}x vs 2A)"
        for res, m in per_res.items()
    ]
    return {
        "id": "benchmark",
        "name": f"Multi-resolution dual-GPU benchmark ({', '.join(per_res.keys())})",
        "passed": all_ok,
        "metrics": {
            "provenance": provenance,
            "resolutions": per_res,
            "phase1_baseline_p50_ms": PHASE1_RTX3060TI_BASELINE_P50_MS,
            "step2a_baseline_p50_ms": STEP2A_RTX3060TI_BASELINE_P50_MS,
            "csv_path": str(csv_path),
        },
        "summary": f"{provenance} " + "; ".join(summary_parts),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify Relay Phase 2 Step 2B dual-GPU zero-copy interop (Godot + Panda3D) on RTX 3060 Ti"
    )
    parser.add_argument("--godot", default=_default_godot_path(), help="Path to Godot 4.8 executable")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=_default_out_dir(),
        help="Output directory for JSON/Markdown reports and captured artifacts (default: OS temp dir)",
    )
    parser.add_argument(
        "--resolutions",
        default="640x360,1280x720,1920x1080",
        help="Comma-separated WxH list for W2.6 benchmark; first entry is used for gates 1-4",
    )
    parser.add_argument("--barcode-frames", type=int, default=500)
    parser.add_argument("--soak-frames", type=int, default=10000)
    parser.add_argument("--bench-frames", type=int, default=500)
    parser.add_argument("--watchdog-timeout-ms", type=float, default=DEFAULT_FRAME_TIMEOUT_MS)
    parser.add_argument("--kill-adapter", choices=["sun", "moon"], default="sun")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the 5-gate dual-GPU verification plan and exit 0 without running hardware tests",
    )
    args = parser.parse_args(argv)

    try:
        resolutions = _parse_resolutions(args.resolutions)
    except ValueError as exc:
        parser.error(str(exc))

    plan = _build_plan(args, resolutions)
    if args.dry_run:
        print(json.dumps({"mode": "dry_run", "plan": plan}, indent=2))
        return 0

    if sys.platform != "win32":
        print(
            f"[SW/non-win32: {sys.platform}] Phase 2 Step 2B dual-GPU hardware verification requires "
            "Windows + RTX 3060 Ti. Re-run with --dry-run to inspect the gate plan.",
            file=sys.stderr,
        )
        return 2

    gdext_dll = _default_gdext_dll()
    if not gdext_dll.is_file():
        print(
            f"FAIL: Missing Godot GDExtension DLL at {gdext_dll}. Run sun\\gdext\\build_win64.ps1 first.",
            file=sys.stderr,
        )
        return 1

    from tools.probe_win32_gl_interop import run_probe

    probe = run_probe()
    provenance = _provenance_label(probe)
    renderer_kind = "software" if provenance.startswith("[SW:") else "hardware"
    primary_w, primary_h = resolutions[0]
    print(f"=== Relay Phase 2 Step 2B Dual-GPU Verification {provenance} ===")
    if not probe.get("step2a_ready"):
        report = {
            "provenance": provenance,
            "resolution": f"{primary_w}x{primary_h}",
            "resolutions": [f"{w}x{h}" for w, h in resolutions],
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
        gate_fns: dict[str, Callable[[], dict[str, Any]]] = {
            "parity": lambda: _run_gate_parity(relay_mod, args, primary_w, primary_h, args.out_dir),
            "barcode": lambda: _run_gate_barcode(relay_mod, args, primary_w, primary_h, args.out_dir, renderer_kind),
            "handle_soak": lambda: _run_gate_handle_soak(relay_mod, args, primary_w, primary_h, args.out_dir),
            "watchdog_kill": lambda: _run_gate_watchdog_kill(relay_mod, args, primary_w, primary_h, args.out_dir),
            "benchmark": lambda: _run_gate_benchmark(
                relay_mod, args, resolutions, args.out_dir, provenance, renderer_kind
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
        "resolution": f"{primary_w}x{primary_h}",
        "resolutions": [f"{w}x{h}" for w, h in resolutions],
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
