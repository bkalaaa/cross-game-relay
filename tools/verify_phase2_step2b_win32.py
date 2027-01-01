"""RTX 3060 Ti hardware verification runner for Phase 2 Step 2B (dual-GPU: Godot + Panda3D).

Executes the 9 Step 2B dual-GPU hardware exit gates with BOTH adapters (sun and moon)
negotiating ``gpu_win32_nt`` simultaneously under ``--transport gpu --compositor gpu``:
  1. Same-backend parity: forward_plus+d3d12 CPU (RELAY_FORCE_CPU=1) vs forward_plus+d3d12 GPU
     (MAE <= 1.5/255, p99 <= 6.0/255, SSIM >= 0.995; 0 inline bytes in GPU mode), including the
     frames on both sides of a doorway crossing.
  2. 500-frame barcode integrity sweep across BOTH adapters (0 torn, 0 stale, 0 inline bytes).
  3. 10,000-frame leak soak in a window presented from the GPU, on the host and the process tree of every adapter: handles <= +16,
     private memory <= +64 MB, dedicated VRAM < +16 MB. An unmeasured value or an exited process
     fails the gate, and so does a CPU readback.
     If only the handle limit is exceeded, a second block of 10,000 frames decides: no process may
     gain more than 16 handles within it (ADR-018).
  4. Mid-frame adapter kill / bounded watchdog test (TerminateProcess -> host survives < 500 ms,
     SEALED_FALLBACK, handle delta <= 16, 0 stale frames over 60 more frames).
  5. Direct present (W2.3): the window equals the surface output, HUD included, and 120 more
     presented frames make no CPU readback.
  6. 500-frame barcode sweep of BOTH adapters in a presented session: the checks are queued on the
     GPU and read some frames later, so that they cannot hide a missing fence. One result per peer
     and frame.
  7. Adapter kill while presented frames may still be queued on the GPU.
  8. Playable build: the scripted ``relay.py --check`` walk on the GPU and the CPU transport, and
     120 frames of ``play`` in the presented window.
  9. Multi-resolution benchmark (default 640x360, 1280x720, 1920x1080): GPU vs CPU transport on the
     same engine backends, once up to the finished present and once up to the composited picture as
     in the earlier reports. Phase 1 (38.707 ms p50, display included) and Step 2A (6.436 ms p50,
     composited) are 640x360 baselines, only compared there and with the figure that ends alike.
     Fails if the driver reports vsync.

A gate that needs the presented window fails if the window cannot present from the GPU.

After a GPU fallback the host keeps compositing a sealed doorway, so a gate can look healthy while
one adapter renders nothing. Every gate therefore requires BOTH peers to still be ACTIVE (ADR-016).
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
from typing import Any, Callable, Iterator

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
    PresentCount,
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
STEP2A_RTX3060TI_BASELINE_P50_MS = 6.436  # Commit dce8c2f, both peers ACTIVE (ADR-018).
PRESENT_GATE_NAME = "Direct GPU present equals the surface output, without a CPU readback"
PLAYABLE_GATE_NAME = "Playable build walkthrough (--transport gpu and cpu)"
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


@contextlib.contextmanager
def _force_cpu_env(enabled: bool) -> Iterator[None]:
    """Set RELAY_FORCE_CPU for adapters launched inside the block, or make sure it is unset."""
    previous = os.environ.pop("RELAY_FORCE_CPU", None)
    if enabled:
        os.environ["RELAY_FORCE_CPU"] = "1"
    try:
        yield
    finally:
        os.environ.pop("RELAY_FORCE_CPU", None)
        if previous is not None:
            os.environ["RELAY_FORCE_CPU"] = previous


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
                "name": f"{args.soak_frames}-frame handle, memory and VRAM leak soak (host + sun + moon)",
                "frames": args.soak_frames,
                "thresholds": soak_thresholds(),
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
                "name": f"{args.barcode_frames}-frame dual-GPU barcode sweep in a presented session",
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
                "name": f"Adapter kill in a presented session ({args.kill_adapter})",
                "kill_adapter": args.kill_adapter,
                "thresholds": {
                    "max_recovery_ms": MAX_KILL_RECOVERY_MS,
                    "expected_peer_state": "SEALED_FALLBACK",
                    "expected_survivor_state": "ACTIVE",
                    "readbacks": 0,
                },
            },
            {
                "id": "playable",
                "name": PLAYABLE_GATE_NAME,
                "presented_play_frames": PRESENT_PLAY_FRAMES,
                "thresholds": {"crossings": 2, "scores": [3, 3], "presented_play_readbacks": 0},
            },
            {
                "id": "benchmark",
                "name": f"Multi-resolution dual-GPU benchmark ({', '.join(f'{w}x{h}' for w, h in resolutions)})",
                "frames_per_resolution": args.bench_frames,
                "cpu_reference_frames_per_resolution": args.bench_cpu_frames,
                "baseline_resolution": BASELINE_RESOLUTION,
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
        f"- **Commit:** `{git_label(report['git'])}`",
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
    width: int,
    height: int,
    out_dir: Path,
) -> dict[str, Any]:
    import numpy as np
    import pygame as pg

    from tests.diff_frames import compare_arrays

    parity_dir = out_dir / "parity"
    parity_dir.mkdir(parents=True, exist_ok=True)
    poses = parity_poses(relay_mod.Player)

    def _capture(
        transport: str, tag: str, *, force_cpu_env: bool
    ) -> tuple[dict[str, np.ndarray], int]:
        saved: dict[str, np.ndarray] = {}
        max_bytes_rx = 0
        adapters = (
            _adapters_with_windows_gpu_args(relay_mod.ADAPTERS)
            if force_cpu_env
            else None
        )
        with _force_cpu_env(force_cpu_env):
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
                    pg.image.save(surf, str(parity_dir / f"{label}_{tag}.png"))
                    w, h = surf.get_size()
                    saved[label] = (
                        np.frombuffer(pg.image.tobytes(surf, "RGB"), np.uint8).reshape(h, w, 3).copy()
                    )
                if transport == "gpu":
                    require_peers_active(sess, "parity")
            finally:
                sess.close()
        return saved, max_bytes_rx

    cpu_frames, _ = _capture("cpu", "cpu", force_cpu_env=True)
    gpu_frames, gpu_bytes_rx = _capture("gpu", "gpu", force_cpu_env=False)
    # The CPU transport as shipped lets each engine use its default backend (Godot: gl_compatibility).
    # That difference is documented, not gated: it says nothing about the transport.
    default_frames, _ = _capture("cpu", "cpu_default_backend", force_cpu_env=False)

    diffs = {label: compare_arrays(ref, gpu_frames[label]) for label, ref in cpu_frames.items()}
    backend_delta = {label: compare_arrays(ref, default_frames[label]) for label, ref in cpu_frames.items()}

    def _worst(results: dict[str, Any]) -> str:
        return (
            f"worst MAE={max(m['mae'] for m in results.values()):.3f}/255, "
            f"worst p99={max(m['p99'] for m in results.values()):.3f}/255, "
            f"min SSIM={min(m['ssim'] for m in results.values()):.5f}"
        )

    return {
        "id": "parity",
        "name": "Same-backend dual-GPU parity (forward_plus CPU vs gpu_win32_nt)",
        "passed": gpu_bytes_rx == 0 and all(m["passed"] for m in diffs.values()),
        "metrics": {
            "diffs": diffs,
            "default_backend_delta": backend_delta,
            "gpu_bytes_rx_total": gpu_bytes_rx,
        },
        "summary": (
            f"{_worst(diffs)}, gpu_bytes_rx={gpu_bytes_rx}; not gated: default engine backends "
            f"(Godot gl_compatibility) vs forward_plus, both on the CPU transport: {_worst(backend_delta)}"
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
    with _presented_session(relay_mod, args, width, height, out_dir / "handle_soak", "handle_soak") as sess:
        return run_soak(
            sess,
            relay_mod.Player,
            spec_id="handle_soak",
            name=f"{args.soak_frames}-frame handle, memory and VRAM leak soak (host + sun + moon)",
            frames=args.soak_frames,
        )


@contextlib.contextmanager
def _presented_session(
    relay_mod: Any,
    args: argparse.Namespace,
    width: int,
    height: int,
    out_dir: Path,
    gate_name: str,
    *,
    transport: str = "gpu",
    adapters: list[dict[str, Any]] | None = None,
    vsync: bool = False,
    debug_barcode: bool = False,
    **session_args: Any,
) -> Iterator[Any]:
    """A launched session that presents from the GPU into its own window."""
    with open_window(relay_mod, vsync=vsync) as presenter:
        sess = relay_mod.Session(
            width=width,
            height=height,
            out_dir=out_dir,
            telemetry=True,
            adapters=adapters,
            protocol="v0.2",
            transport=transport,
            compositor="gpu",
            debug_barcode=debug_barcode,
            gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
            presenter=presenter,
            **session_args,
        )
        try:
            sess.launch(godot=args.godot)
            if transport == "gpu":
                _require_dual_gpu_transport(sess, gate_name)
            presenter.show()
            yield sess
        finally:
            sess.close()


def _run_gate_present(
    relay_mod: Any, args: argparse.Namespace, width: int, height: int, out_dir: Path
) -> dict[str, Any]:
    with _presented_session(relay_mod, args, width, height, out_dir / "present", "present") as sess:
        return run_present_gate(
            sess,
            relay_mod.Player,
            spec_id="present",
            name=PRESENT_GATE_NAME,
            frames=PRESENT_PLAY_FRAMES,
            render_label=relay_mod.label_font(26),
        )


def _run_gate_present_barcode(
    relay_mod: Any, args: argparse.Namespace, width: int, height: int, out_dir: Path
) -> dict[str, Any]:
    with _presented_session(
        relay_mod, args, width, height, out_dir / "present_barcode", "present_barcode", debug_barcode=True
    ) as sess:
        return run_present_barcode_gate(
            sess,
            relay_mod.Player,
            spec_id="present_barcode",
            name=f"{args.barcode_frames}-frame dual-GPU barcode sweep in a presented session",
            frames=args.barcode_frames,
        )


def _run_gate_present_kill(
    relay_mod: Any, args: argparse.Namespace, width: int, height: int, out_dir: Path
) -> dict[str, Any]:
    # With vsync the swap can hold back queued work, which is the harder case for the teardown.
    with _presented_session(
        relay_mod, args, width, height, out_dir / "present_kill", "present_kill", vsync=True
    ) as sess:
        sides = {str(cfg["id"]): side for side, cfg in enumerate(sess.adapters)}
        return run_present_kill_gate(
            sess,
            relay_mod.Player,
            sides[args.kill_adapter],
            spec_id="present_kill",
            name=f"Adapter kill in a presented session ({args.kill_adapter})",
            render_label=relay_mod.label_font(26),
        )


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
    kill: dict[str, Any] = {}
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
        debug_barcode=True,
        gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
    )
    try:
        sess.launch(godot=args.godot)
        sun_side, moon_side = _require_dual_gpu_transport(sess, "watchdog_kill")
        target_side = sun_side if target_id == "sun" else moon_side
        survivor_side = moon_side if target_id == "sun" else sun_side
        ticks = itertools.count()

        def _step() -> None:
            sess.frame(relay_mod.Player(x=0.0, z=4.3, yaw=0.0, side=0), next(ticks) / 60.0)

        for _ in range(5):
            _step()
        # Killing an already sealed peer would prove nothing about recovery.
        require_peers_active(sess, "watchdog_kill:before_kill")
        handles_before = process_handle_count(host_pid)

        kill = kill_adapter(sess, target_side, _step)
        # The host must keep running with the dead peer sealed, not just survive one frame, and must
        # not accept a stale frame meanwhile.
        checked_before = int(sess.barcode_stats["checked_frames"])
        for _ in range(POST_KILL_FRAMES):
            _step()
        barcode = dict(sess.barcode_stats)
        barcode_checked = int(barcode["checked_frames"]) - checked_before
        peer_state = sess.peer_states.get(target_side, "")
        survivor_state = sess.peer_states.get(survivor_side, "")
    finally:
        sess.close()

    handles_after = process_handle_count(host_pid)
    handle_delta = handles_after - handles_before
    recovery_ms = kill["recovery_ms"]
    passed = (
        recovery_ms < MAX_KILL_RECOVERY_MS
        and peer_state == "SEALED_FALLBACK"
        and survivor_state == "ACTIVE"
        and handle_delta <= MAX_HANDLE_DELTA
        and barcode_checked >= POST_KILL_FRAMES
        and barcode["tearing_frames"] == 0
        and barcode["stale_frames"] == 0
    )
    return {
        "id": "watchdog_kill",
        "name": f"Mid-frame adapter kill / bounded watchdog test ({target_id})",
        "passed": passed,
        "metrics": {
            "kill_adapter": target_id,
            **kill,
            "peer_state": peer_state,
            "survivor_state": survivor_state,
            "post_kill_frames": POST_KILL_FRAMES,
            "post_kill_barcode_checks": barcode_checked,
            "tearing_frames": int(barcode["tearing_frames"]),
            "stale_frames": int(barcode["stale_frames"]),
            "handles_before": handles_before,
            "handles_after": handles_after,
            "handle_delta": handle_delta,
        },
        "summary": (
            f"killed={target_id}, recovery={recovery_ms:.2f} ms (< {MAX_KILL_RECOVERY_MS:.0f} ms, "
            f"sealed in frame {kill['frames_until_sealed']} after the kill), "
            f"peer_state={peer_state}, survivor_state={survivor_state} "
            f"after {POST_KILL_FRAMES} more frames, stale={barcode['stale_frames']} "
            f"(barcode checks after the kill={barcode_checked}), handle_delta={handle_delta}"
        ),
    }


def _run_gate_playable(
    relay_mod: Any,
    args: argparse.Namespace,
    width: int,
    height: int,
    out_dir: Path,
) -> dict[str, Any]:
    """Run the scripted ``relay.py --check`` walk (game window, two crossings, scores) on each transport."""
    import pygame as pg

    frames: dict[str, int] = {}
    try:
        for transport in ("gpu", "cpu"):
            run_dir = out_dir / "playable" / transport
            sess = relay_mod.Session(
                width=width,
                height=height,
                out_dir=run_dir,
                protocol="v0.2",
                transport=transport,
                compositor="gpu",
                gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
            )
            try:
                sess.launch(godot=args.godot)
                if transport == "gpu":
                    _require_dual_gpu_transport(sess, "playable")
                relay_mod.check(sess, out_dir=run_dir)
                require_peers_active(sess, f"playable:{transport}")
                frames[transport] = int(sess.serial)
            finally:
                sess.close()
        with _presented_session(
            relay_mod, args, width, height, out_dir / "playable" / "presented", "playable", vsync=True
        ) as sess:
            count = PresentCount(sess)
            relay_mod.play(sess, PRESENT_PLAY_FRAMES)
            require_peers_active(sess, "playable:presented")
            failures = count.failures(PRESENT_PLAY_FRAMES)
            window = sess.presenter.describe()
    finally:
        # No later gate handles window events, so the game window would hang through the benchmark.
        pg.display.quit()
    return {
        "id": "playable",
        "name": PLAYABLE_GATE_NAME,
        "passed": not failures,
        "metrics": {"frames": frames, "presented_play": {**count.metrics(), "window": window}},
        "summary": ", ".join(
            [
                *(f"{t}: {n} frames, two crossings, scores kept" for t, n in frames.items()),
                f"presented play: {count.metrics()['presented_frames']} frames, "
                f"readbacks={count.metrics()['readbacks']} ({window})",
                *(f"FAILED {failure}" for failure in failures),
            ]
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
    """Compare the GPU transport with the CPU transport on the same engine backends.

    A failure at one resolution fails the gate but keeps every other result.
    """
    bench_dir = out_dir / "bench"
    csv_path = bench_dir / "bench_phase2_step2b.csv"
    rows: list[dict[str, Any]] = []
    per_res: dict[str, Any] = {}

    def _measure(width: int, height: int, transport: str, presented: bool, run_id: int) -> dict[str, Any]:
        res_label = f"{width}x{height}"
        key = bench_key(transport, presented)
        gate_name = f"benchmark:{res_label}:{key}"
        on_cpu = transport == "cpu"
        adapters = _adapters_with_windows_gpu_args(relay_mod.ADAPTERS) if on_cpu else None

        def _frames(sess: Any) -> dict[str, Any]:
            return run_bench_frames(
                sess,
                relay_mod.Player,
                frames=args.bench_cpu_frames if on_cpu else args.bench_frames,
                label=f"{res_label} {key}",
                gate_name=gate_name,
                renderer_kind=renderer_kind,
                notes=f"step2b_{key}",
                rows=rows,
                run_id=run_id,
            )

        with _force_cpu_env(on_cpu):
            if presented:
                with _presented_session(
                    relay_mod,
                    args,
                    width,
                    height,
                    bench_dir / res_label / key,
                    gate_name,
                    transport=transport,
                    adapters=adapters,
                ) as sess:
                    return _frames(sess)
            sess = relay_mod.Session(
                width=width,
                height=height,
                out_dir=bench_dir / res_label / key,
                telemetry=True,
                adapters=adapters,
                protocol="v0.2",
                transport=transport,
                compositor="gpu",
                gpu_watchdog_timeout_ms=args.watchdog_timeout_ms,
            )
            try:
                sess.launch(godot=args.godot)
                if not on_cpu:
                    _require_dual_gpu_transport(sess, gate_name)
                return _frames(sess)
            finally:
                sess.close()

    run_id = 0
    for width, height in resolutions:
        entry: dict[str, Any] = {"errors": [], "frame_timings": {}}
        for transport, presented in (("gpu", True), ("cpu", True), ("gpu", False), ("cpu", False)):
            run_id += 1
            key = bench_key(transport, presented)
            try:
                stats = _measure(width, height, transport, presented, run_id)
                entry[key] = stats
                if why := vsync_failure(stats):
                    entry["errors"].append(f"{key}: {why}")
                entry["frame_timings"][key] = stats.pop("frame_timing")
            except Exception as exc:
                entry["errors"].append(f"{key}: {type(exc).__name__}: {exc}")
                timings = getattr(exc, "frame_timings", None)
                if timings is not None:
                    entry["frame_timings"][key] = timings.metrics()
        for presented in (True, False):
            key = bench_key("gpu", presented)
            gpu, cpu = entry.get(key), entry.get(bench_key("cpu", presented))
            if gpu is not None and (any(gpu["readback_p50_ms"].values()) or gpu["max_bytes_rx_total"]):
                entry["errors"].append(
                    f"{key}: pixels crossed the CPU (readback p50 {gpu['readback_p50_ms']} ms, "
                    f"bytes_rx={gpu['max_bytes_rx_total']})"
                )
            if gpu is not None and cpu is not None:
                entry[bench_key("speedup_vs_cpu", presented)] = cpu["e2e_p50_ms"] / gpu["e2e_p50_ms"]
        if f"{width}x{height}" == BASELINE_RESOLUTION:
            # Each baseline is compared with the figure that ends where the baseline ended.
            if "gpu" in entry:
                entry["speedup_vs_phase1"] = PHASE1_RTX3060TI_BASELINE_P50_MS / entry["gpu"]["e2e_p50_ms"]
            if "gpu_composited" in entry:
                entry["speedup_vs_step2a"] = (
                    STEP2A_RTX3060TI_BASELINE_P50_MS / entry["gpu_composited"]["e2e_p50_ms"]
                )
        entry["passed"] = not entry["errors"]
        per_res[f"{width}x{height}"] = entry
    write_bench_csv(csv_path, relay_mod.BENCH_COLUMNS, rows)

    summaries: list[str] = []
    for res, m in per_res.items():
        parts = []
        for presented in (True, False):
            parts += [
                f"{t} {'presented' if presented else 'composited'} p50={r['e2e_p50_ms']:.3f} ms "
                f"(p95={r['e2e_p95_ms']:.3f}, p99={r['e2e_p99_ms']:.3f}, {r['timing_summary']}, "
                f"{r['frames']} frames)"
                for t in ("gpu", "cpu")
                if (r := m.get(bench_key(t, presented))) is not None
            ]
            if (speedup := m.get(bench_key("speedup_vs_cpu", presented))) is not None:
                parts.append(f"{speedup:.2f}x vs CPU transport")
        for baseline, label in (("phase1", "Phase 1 (presented"), ("step2a", "Step 2A (composited")):
            if f"speedup_vs_{baseline}" in m:
                parts.append(f"{m[f'speedup_vs_{baseline}']:.2f}x vs {label}, {BASELINE_RESOLUTION} baseline)")
        parts += [f"FAILED {err}" for err in m["errors"]]
        summaries.append(f"{res}: {', '.join(parts)}")
    return {
        "id": "benchmark",
        "name": f"Multi-resolution dual-GPU benchmark ({', '.join(per_res)})",
        "passed": all(m["passed"] for m in per_res.values()),
        "metrics": {
            "provenance": provenance,
            "resolutions": per_res,
            "phase1_baseline_p50_ms": PHASE1_RTX3060TI_BASELINE_P50_MS,
            "step2a_baseline_p50_ms": STEP2A_RTX3060TI_BASELINE_P50_MS,
            "baseline_resolution": BASELINE_RESOLUTION,
            "csv_path": str(csv_path),
        },
        "summary": f"{provenance} " + "; ".join(summaries),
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
        help="Comma-separated WxH list for W2.6 benchmark; the first entry is used for the other gates",
    )
    parser.add_argument("--barcode-frames", type=int, default=500)
    parser.add_argument("--soak-frames", type=int, default=10000)
    parser.add_argument("--bench-frames", type=int, default=500)
    parser.add_argument(
        "--bench-cpu-frames",
        type=int,
        default=200,
        help="Frames per resolution for the CPU-transport reference (fewer, because they are slow)",
    )
    parser.add_argument("--watchdog-timeout-ms", type=float, default=DEFAULT_FRAME_TIMEOUT_MS)
    parser.add_argument("--kill-adapter", choices=["sun", "moon"], default="sun")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the 9-gate dual-GPU verification plan and exit 0 without running hardware tests",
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

    with quick_edit_off():
        return _run_hardware_gates(args, plan, resolutions)


def _run_hardware_gates(
    args: argparse.Namespace, plan: dict[str, Any], resolutions: list[tuple[int, int]]
) -> int:
    from tools.probe_win32_gl_interop import run_probe

    probe = run_probe()
    provenance = _provenance_label(probe)
    renderer_kind = "software" if provenance.startswith("[SW:") else "hardware"
    primary_w, primary_h = resolutions[0]
    git = git_state(REPO_ROOT)
    print(f"=== Relay Phase 2 Step 2B Dual-GPU Verification {provenance} ===")
    print(f"Commit: {git_label(git)}")
    if not probe.get("step2a_ready"):
        report = {
            "provenance": provenance,
            "git": git,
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
            "present": lambda: _run_gate_present(relay_mod, args, primary_w, primary_h, args.out_dir),
            "present_barcode": lambda: _run_gate_present_barcode(
                relay_mod, args, primary_w, primary_h, args.out_dir
            ),
            "present_kill": lambda: _run_gate_present_kill(
                relay_mod, args, primary_w, primary_h, args.out_dir
            ),
            "playable": lambda: _run_gate_playable(relay_mod, args, primary_w, primary_h, args.out_dir),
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
        "git": git,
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
