"""Hardware verification runner for Phase 3 (occlusion, exit clipping, pitch and the side doorway).

Turns the open [HW] exit criteria of Phase 3 into gates, with both adapters on ``gpu_win32_nt``. The
picture gates run at the default doorway (z = 0) and at the one of ``configs/doorway_90.json``:
  1. Occlusion: the outline of everything in front of the doorway is right to 1 px, in both worlds.
  2. Exit clipping: no pixel of the magenta wall behind the exit doorway; the outlines of sky, marker and
     far backdrop are right to 1 px, level and at +/-35 degrees of pitch, in both directions. A clip
     plane up to 0.3 m too far back passes, and up to 0.85 m in a world that does not use ``matrix`` mode.
  3. Walk: forwards, backwards, and diagonally while looking up 35 degrees, both ways, back to the start.
     Speed, view and pitch survive each crossing. Every picture around it is the one that the same pose
     gives when it is drawn again later, and none jumps.
  4. Direct present: the window equals the surface output, with occlusion and exit clipping on.
  5. ``relay.py --check`` on protocol v0.1 (78 frames), and on v0.2 with occlusion and exit clipping.
  6. Shared depth: while the camera moves, the depth in the shared plane equals the inline depth and the
     analytic pillar, and belongs to the frame of the picture. At every resolution and, in one more
     session, at the first again. Then a soak with the handle and memory limits of the Phase 2 runner.

On the GPU transport every gate needs the shared depth plane in both worlds. If one fell back to inline
depth, the run fails and says why: most likely the Godot extension is an old build.

Two measurements have no exit criterion, so they only fail if they cannot be taken: frame times without
depth, with inline depth, with shared depth and with clipping as well, and the frames around the
first crossing of a fresh session, where an engine could stall to build shaders. The latter run first, but
the engines and the driver keep shader caches on disk: after an earlier run they are probably warm, and a
stall that only a new machine has does not show.

``--transport cpu`` rehearses the same gates without shared textures, also on Linux. It never counts as
a hardware result.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Iterator

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from relay.session.handshake import join_variants
from relay.transport.ring import DEFAULT_FRAME_TIMEOUT_MS
from tools._phase3_checks import (
    PICTURE_VARIANTS,
    REDRAW_MAX_PIXELS,
    SIM_TIME_S,
    check_exit_clip,
    check_occlusion,
    check_seam,
    check_shared_depth,
    check_walk,
    reference_scenes,
)
from tools._verify_common import (
    PRESENT_PLAY_FRAMES,
    git_label,
    git_state,
    present_step,
    quick_edit_off,
    require_peers_active,
    run_bench_frames,
    run_gate,
    run_present_gate,
    run_soak,
    slowest_frames_markdown,
    soak_markdown,
    soak_thresholds,
    vsync_failure,
)
from tools.verify_phase2_step2b_win32 import (
    _default_gdext_dll,
    _default_godot_path,
    _parse_resolutions,
    _presented_session,
    _provenance_label,
    _require_dual_gpu_transport,
)

SIDE_DOORWAY = REPO_ROOT / "configs" / "doorway_90.json"
LAYOUTS = {"default": "default doorway", "side": "90-degree doorway"}
PICTURE_SIZE = (640, 360)
V01_CHECK_FRAMES = 78
MAX_PROBLEMS_SHOWN = 3
WRONG_PICTURE = "wrong_"  # Prefix of the pictures that a failed gate saves.
CROSSING_LEAD_FRAMES = 20
CROSSING_FRAMES_AFTER = 30
SHARED, INLINE, CLIP = "shared depth", "inline depth", "+clip"


def _bench_modes(transport: str) -> dict[str, dict[str, bool]]:
    """What the frame times compare. Without shared textures the depth only comes inline."""
    inline = {"request_depth": True, "shared_depth": False}
    if transport == "cpu":
        return {"off": {}, INLINE: inline, INLINE + CLIP: {**inline, "exit_clip": True}}
    shared = {"request_depth": True}
    return {"off": {}, INLINE: inline, SHARED: shared, SHARED + CLIP: {**shared, "exit_clip": True}}


def _default_out_dir() -> Path:
    return Path(tempfile.gettempdir()) / "relay-phase3"


def _build_plan(args: argparse.Namespace, resolutions: list[tuple[int, int]]) -> dict[str, Any]:
    gates: list[dict[str, Any]] = [
        {
            "id": "first_crossing",
            "name": "Frames around the first crossing (shader caches of earlier runs may be warm)",
            "information": True,
        }
    ]
    for layout, where in LAYOUTS.items():
        gates += [
            {
                "id": f"occlusion_{layout}",
                "name": f"Occlusion outline, {where}",
                "thresholds": {"max_outline_error_px": 1},
            },
            {
                "id": f"exit_clip_{layout}",
                "name": f"Exit clipping and sky, {where}",
                "thresholds": {"wall_pixels_clipped": 0, "max_outline_error_px": 1},
            },
            {
                "id": f"walk_{layout}",
                "name": f"Walk forwards, backwards and diagonally, {where}",
                "thresholds": {"crossings": 4, "picture_jumps": 0, "pixels_off_when_redrawn": REDRAW_MAX_PIXELS},
            },
            {
                "id": f"present_{layout}",
                "name": f"Window equals the surface output with occlusion and clipping, {where}",
                "frames": PRESENT_PLAY_FRAMES,
                "thresholds": {"max_channel_diff": 0, "readbacks": 0},
            },
        ]
    if args.transport == "gpu":
        gates += [
            {
                "id": "shared_depth",
                "name": "Shared depth equals inline depth, frame by frame under a moving camera",
                "resolutions": [f"{w}x{h}" for w, h in (*resolutions, resolutions[0])],
                "thresholds": {"max_pixels_off": REDRAW_MAX_PIXELS, "max_pillar_error_m": 0.005},
            },
            {
                "id": "shared_depth_soak",
                "name": f"{args.soak_frames}-frame handle, memory and VRAM soak with shared depth",
                "frames": args.soak_frames,
                "thresholds": soak_thresholds(),
            },
        ]
    gates += [
        {
            "id": "check_v01",
            "name": "relay.py --check on protocol v0.1",
            "thresholds": {"frames": V01_CHECK_FRAMES},
        },
        {
            "id": "check_v02",
            "name": "relay.py --check on v0.2 with occlusion and exit clipping, both doorways",
            "thresholds": {"crossings": 2},
        },
        {
            "id": "frame_times",
            "name": "Frame times without and with depth and clipping",
            "information": True,
            "frames": args.bench_frames,
            "resolutions": [f"{w}x{h}" for w, h in resolutions],
        },
    ]
    return {
        "phase": "3",
        "platform": sys.platform,
        "transport": args.transport,
        "resolution": f"{PICTURE_SIZE[0]}x{PICTURE_SIZE[1]}",
        "godot": args.godot,
        "out_dir": str(args.out_dir),
        "gates": gates,
    }


class Runner:
    """The gates. ``relay_mod`` is relay.py as a module."""

    def __init__(self, relay_mod: Any, args: argparse.Namespace, resolutions: list[tuple[int, int]], kind: str):
        self.relay = relay_mod
        self.args = args
        self.resolutions = resolutions
        self.renderer_kind = kind

    def _session_args(self, layout: str, *, pictures: bool) -> dict[str, Any]:
        """The worlds and the doorway of a layout, with the test objects of the picture gates if asked."""
        pair = self.relay.load_pair(SIDE_DOORWAY) if layout == "side" else {}
        pair["scene_variant"] = join_variants(
            pair.get("scene_variant", ""), PICTURE_VARIANTS if pictures else ""
        )
        return pair

    @contextlib.contextmanager
    def _session(self, gate: str, layout: str, *, pictures: bool = True, **kwargs: Any) -> Iterator[Any]:
        kwargs = {
            "protocol": "v0.2", "transport": self.args.transport, "compositor": "gpu", "request_depth": True,
            "exit_clip": True, **self._session_args(layout, pictures=pictures), **kwargs,
        }
        session = self.relay.Session(
            width=PICTURE_SIZE[0], height=PICTURE_SIZE[1], out_dir=self.args.out_dir / gate / layout,
            gpu_watchdog_timeout_ms=self.args.watchdog_timeout_ms, **kwargs,
        )
        try:
            session.launch(godot=self.args.godot)
            if kwargs["transport"] == "gpu":
                _require_dual_gpu_transport(session, gate)
                _require_shared_depth(session, gate, kwargs)
            yield session
            if kwargs["transport"] == "gpu":
                _require_shared_depth(session, gate, kwargs, used=True)
            if kwargs["protocol"] != "v0.1":
                require_peers_active(session, gate)
        finally:
            session.close()

    @contextlib.contextmanager
    def _presented(self, gate: str, layout: str, size: tuple[int, int], **kwargs: Any) -> Iterator[Any]:
        """A presented session; other arguments go to ``Session``."""
        pictures = kwargs.pop("pictures", False)
        kwargs = {**self._session_args(layout, pictures=pictures), **kwargs}
        out_dir = self.args.out_dir / gate / layout
        with _presented_session(
            self.relay, self.args, *size, out_dir, gate, transport=self.args.transport, **kwargs
        ) as session:
            if self.args.transport == "gpu":
                _require_shared_depth(session, gate, kwargs)
            yield session
            if self.args.transport == "gpu":  # Or was it lost on the way?
                _require_shared_depth(session, gate, kwargs, used=True)

    def _pictures(self, spec: dict[str, Any], layout: str, check: Callable[..., Any]) -> dict[str, Any]:
        wrong: dict[str, Any] = {}
        with self._session(spec["id"], layout) as session:
            problems, metrics = check(session, reference_scenes(session), wrong=wrong)
        self._save(spec["id"], wrong)
        return _result(spec, problems, metrics)

    def _save(self, gate: str, wrong: dict[str, Any]) -> None:
        save_wrong_pictures(self.args.out_dir / gate, wrong)

    def occlusion(self, spec: dict[str, Any], layout: str) -> dict[str, Any]:
        return self._pictures(spec, layout, check_occlusion)

    def exit_clip(self, spec: dict[str, Any], layout: str) -> dict[str, Any]:
        return self._pictures(spec, layout, check_exit_clip)

    def walk(self, spec: dict[str, Any], layout: str) -> dict[str, Any]:
        with self._session(spec["id"], layout) as session:
            wrong: dict[str, Any] = {}
            problems, metrics = check_walk(session, wrong=wrong)
            at_doorway, seam = check_seam(session)
        self._save(spec["id"], wrong)
        return _result(spec, problems + at_doorway, {**metrics, **seam})

    def present(self, spec: dict[str, Any], layout: str) -> dict[str, Any]:
        with self._presented(
            spec["id"], layout, PICTURE_SIZE, pictures=True, request_depth=True, exit_clip=True
        ) as session:
            return run_present_gate(
                session, player_at_doorway(session), spec_id=spec["id"], name=spec["name"],
                frames=spec["frames"], render_label=self.relay.label_font(26),
            )

    def shared_depth(self, spec: dict[str, Any]) -> dict[str, Any]:
        problems: list[str] = []
        metrics: dict[str, Any] = {}
        for i, size in enumerate((*self.resolutions, self.resolutions[0])):
            label = f"{size[0]}x{size[1]}" + (" again" if i == len(self.resolutions) else "")
            with self._presented(
                f"{spec['id']}/{label.replace(' ', '_')}", "default", size, pictures=True, request_depth=True
            ) as session:
                found, metrics[label] = check_shared_depth(
                    session, step=lambda p, i, session=session: present_step(session, p, SIM_TIME_S, i)
                )
                require_peers_active(session, spec["id"])
            problems += [f"{label}: {problem}" for problem in found]
        return _result(spec, problems, metrics)

    def shared_depth_soak(self, spec: dict[str, Any]) -> dict[str, Any]:
        with self._presented(spec["id"], "default", PICTURE_SIZE, request_depth=True, exit_clip=True) as session:
            return run_soak(
                session, player_at_doorway(session), spec_id=spec["id"], name=spec["name"], frames=spec["frames"]
            )

    def check_v01(self, spec: dict[str, Any]) -> dict[str, Any]:
        with self._session(
            spec["id"], "default", pictures=False, protocol="v0.1", transport="cpu", compositor="cpu",
            request_depth=False, exit_clip=False,
        ) as session:
            self._check(session, spec["id"])
            frames = int(session.serial)
        problems = [] if frames == V01_CHECK_FRAMES else [f"{frames} frames instead of {V01_CHECK_FRAMES}"]
        return _result(spec, problems, {"frames": frames})

    def check_v02(self, spec: dict[str, Any]) -> dict[str, Any]:
        frames = {}
        for layout in LAYOUTS:
            with self._session(spec["id"], layout, pictures=False) as session:
                self._check(session, f"{spec['id']}/{layout}")
                frames[layout] = int(session.serial)
        return _result(spec, [], {"frames": frames})

    def _check(self, session: Any, folder: str) -> None:
        import pygame as pg

        pg.display.init()
        pg.font.init()
        try:
            self.relay.check(session, out_dir=self.args.out_dir / folder)
        finally:
            # Nobody handles this window's events after the check, so it would hang.
            pg.display.quit()

    def frame_times(self, spec: dict[str, Any]) -> dict[str, Any]:
        results: dict[str, Any] = {}
        parts: list[str] = []
        for size in self.resolutions:
            label = f"{size[0]}x{size[1]}"
            runs: dict[str, Any] = {}
            for mode, features in _bench_modes(self.args.transport).items():
                gate = f"{spec['id']}/{label}/{mode.replace('+', '_').replace(' ', '_')}"
                with self._presented(gate, "default", size, **features) as session:
                    stats = run_bench_frames(
                        session, player_at_doorway(session), frames=spec["frames"], label=f"{label} {mode}",
                        gate_name=gate, renderer_kind=self.renderer_kind, notes=mode, rows=[],
                    )
                if why := vsync_failure(stats):
                    raise RuntimeError(f"{label} {mode}: {why}")
                runs[mode] = stats
            cost = {
                mode: {
                    "p50_ms": runs[mode]["e2e_p50_ms"] - runs["off"]["e2e_p50_ms"],
                    "p95_ms": runs[mode]["e2e_p95_ms"] - runs["off"]["e2e_p95_ms"],
                    "bytes": runs[mode]["max_bytes_rx_total"] - runs["off"]["max_bytes_rx_total"],
                }
                for mode in (INLINE, SHARED) if mode in runs
            }
            results[label] = {
                "frame_timings": {mode: stats.pop("frame_timing") for mode, stats in runs.items()},
                "modes": runs,
                "cost_over_off": cost,
            }
            parts.append(
                f"{label}: "
                + ", ".join(
                    f"{mode} p50={s['e2e_p50_ms']:.3f} ms (p95={s['e2e_p95_ms']:.3f}, max={s['e2e_max_ms']:.1f})"
                    for mode, s in runs.items()
                )
                + "".join(
                    f"; {mode} costs p50 {c['p50_ms']:+.3f} ms (p95 {c['p95_ms']:+.3f} ms), {c['bytes']} bytes"
                    for mode, c in cost.items()
                )
            )
        return {**_result(spec, [], {"resolutions": results}), "summary": "; ".join(parts)}

    def first_crossing(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Time the frames around the first crossing in each direction, in a fresh session per mode."""
        modes: dict[str, Any] = {}
        parts = []
        bench_modes = _bench_modes(self.args.transport)
        for mode in (list(bench_modes)[-1], "off"):  # What is measured first meets the coldest caches.
            gate = f"{spec['id']}/{mode.replace('+', '_').replace(' ', '_')}"
            with self._presented(gate, "default", PICTURE_SIZE, **bench_modes[mode]) as session:
                crossings = [_time_crossing(session, world_id) for world_id in session.world_ids]
                require_peers_active(session, gate)
            modes[mode] = crossings
            parts.append(
                f"{mode}: "
                + ", ".join(
                    f"into {c['into']} first frame {c['first_frame_ms']:.1f} ms, worst of the next "
                    f"{CROSSING_FRAMES_AFTER} {c['worst_after_ms']:.1f} ms (before: p50 {c['before_p50_ms']:.1f} ms)"
                    for c in crossings
                )
            )
        return {**_result(spec, [], {"modes": modes}), "summary": "; ".join(parts)}

    def run(self, spec: dict[str, Any]) -> dict[str, Any]:
        for old in (self.args.out_dir / spec["id"]).glob(f"{WRONG_PICTURE}*.png"):
            old.unlink()  # From an earlier run into the same folder.
        for layout in LAYOUTS:
            if spec["id"].endswith(f"_{layout}"):
                return getattr(self, spec["id"][: -len(layout) - 1])(spec, layout)
        return getattr(self, spec["id"])(spec)


def save_wrong_pictures(folder: Path, wrong: dict[str, Any]) -> None:
    """Write the pictures that a check collected as PNG files."""
    import pygame as pg

    folder.mkdir(parents=True, exist_ok=True)
    for name, rgb in wrong.items():
        height, width, _ = rgb.shape
        file = WRONG_PICTURE + "".join(c if c.isalnum() or c in "-+." else "_" for c in name) + ".png"
        pg.image.save(pg.image.frombuffer(rgb.tobytes(), (width, height), "RGB"), str(folder / file))


def _require_shared_depth(session: Any, gate_name: str, session_args: dict[str, Any], *, used: bool = False) -> None:
    """Fail if a world that should share its depth on the GPU fell back to the inline plane.

    With ``used``, after the frames of a gate: also if a world left a request for depth unanswered, or if no
    frame had shared depth at all.
    """
    if not session_args.get("request_depth") or not session_args.get("shared_depth", True):
        return
    missing = sorted(set(session.world_ids) - set(session.shared_depth_worlds))
    if missing:
        raise RuntimeError(
            f"[{gate_name}] No shared depth plane in {', '.join(missing)}: the depth came inline. The line "
            "'no shared depth plane' above says why. After an update of sun/gdext, rebuild the Godot "
            "extension with .\\run-local-windows.bat -BuildGdext"
        )
    if not used:
        return
    silent = sorted({world for (world, how), frames in session.depth_answers.items() if how == "none" and frames})
    if silent:
        raise RuntimeError(f"[{gate_name}] {', '.join(silent)} did not send the depth it was asked for")
    refused = sorted(set(session.world_ids) - session.depth_worlds)
    if refused:
        raise RuntimeError(f"[{gate_name}] The depth of {', '.join(refused)} was rejected; the lines above say why")
    if not any(frames for (_world, how), frames in session.depth_answers.items() if how == "shared"):
        raise RuntimeError(f"[{gate_name}] No frame had shared depth, so this gate showed nothing about it")


def _time_crossing(session: Any, world_id: str) -> dict[str, Any]:
    """Walk from ``world_id`` through the doorway and time every presented frame."""
    dt = 1 / 60
    speed = 4.0
    p = session.new_player(world_id, z=CROSSING_LEAD_FRAMES * speed * dt)
    times: list[float] = []
    first_beyond = None
    for i in range(4 * CROSSING_LEAD_FRAMES + CROSSING_FRAMES_AFTER):
        p.walk(1, 0, speed)
        p.move(dt)
        t0 = time.perf_counter_ns()
        present_step(session, p, i * dt, i, wait_complete=True)
        times.append((time.perf_counter_ns() - t0) / 1e6)
        if first_beyond is None and p.world_id != world_id:
            first_beyond = i
        if first_beyond is not None and i >= first_beyond + CROSSING_FRAMES_AFTER:
            break
    if first_beyond is None:
        raise RuntimeError(f"the walk from {world_id!r} did not reach the other world")
    return {
        "into": p.world_id,
        "before_p50_ms": statistics.median(times[:first_beyond]),
        "first_frame_ms": times[first_beyond],
        "worst_after_ms": max(times[first_beyond + 1 :]),
        "frame_ms": times,
    }


def player_at_doorway(session: Any) -> Callable[..., Any]:
    """A factory like ``Player`` for the shared gates, whose arguments are measured from the doorway."""

    def make(
        x: float = 0.0, z: float = 4.3, yaw: float = 0.0, side: int = 0, vx: float = 0.0, vz: float = 0.0
    ) -> Any:
        p = session.new_player(session.world_ids[side], x=x, z=z, yaw=yaw)
        c, s = math.cos(p.portal.yaw), math.sin(p.portal.yaw)
        p.vx, p.vz = vx * c - vz * s, vx * s + vz * c
        return p

    return make


def _result(spec: dict[str, Any], problems: list[str], metrics: dict[str, Any]) -> dict[str, Any]:
    shown = problems[:MAX_PROBLEMS_SHOWN]
    if len(problems) > len(shown):
        shown.append(f"{len(problems) - len(shown)} more in report.json")
    numbers = ", ".join(f"{k}={v:.4g}" if isinstance(v, float) else f"{k}={v}" for k, v in metrics.items())
    return {
        "id": spec["id"],
        "name": spec["name"],
        "passed": not problems,
        "metrics": {**metrics, "problems": problems},
        "summary": "; ".join([*(f"FAILED {p}" for p in shown), numbers]),
    }


def _tag(gate: dict[str, Any]) -> str:
    return "FAIL" if not gate["passed"] else "INFO" if gate.get("information") else "PASS"


def _overall(report: dict[str, Any]) -> str:
    result = "PASS" if report["passed"] else "FAIL"
    return f"REHEARSAL {result}, not a hardware result" if report["transport"] == "cpu" else result


def _render_markdown_report(report: dict[str, Any]) -> str:
    lines = [
        "# Relay Phase 3 Verification Report",
        "",
        f"- **Provenance:** `{report['provenance']}`",
        f"- **Commit:** `{git_label(report['git'])}`",
        f"- **Overall Result:** `{_overall(report)}`",
        f"- **Transport:** `{report['transport']}`; picture gates at `{report['resolution']}`",
        *(f"- **Renderer of {world}:** `{name}`" for world, name in report.get("renderers", {}).items()),
        "",
        "`INFO` rows are measurements without an exit criterion. They fail only if they could not be taken.",
        "",
        "| Gate | Status | Key Metrics |",
        "| :--- | :---: | :--- |",
        *(f"| {g['name']} | **{_tag(g)}** | {g.get('summary', '').replace('|', '/')} |" for g in report["gates"]),
        "",
    ]
    return "\n".join(lines + soak_markdown(report["gates"]) + slowest_frames_markdown(report["gates"]))


def _write_reports(out_dir: Path, report: dict[str, Any]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (out_dir / "report.md").write_text(_render_markdown_report(report), encoding="utf-8")


def _renderers(out_dir: Path, world_ids: list[str]) -> dict[str, str]:
    """The renderer that each adapter reported in its newest metadata file."""
    found = {}
    for world_id in world_ids:
        files = sorted(out_dir.rglob(f"env_{world_id}.json"), key=lambda path: path.stat().st_mtime)
        if files:
            try:
                meta = json.loads(files[-1].read_text(encoding="utf-8"))
            except (OSError, ValueError):  # Cut short when the adapter died. Keep the report anyway.
                found[world_id] = f"unknown: {files[-1].name} is unreadable"
                continue
            names = (meta.get(key) for key in ("video_adapter_name", "driver_renderer"))
            found[world_id] = next((str(name) for name in names if name), "unknown")
    return found


def _rehearsal_label() -> str:
    """Names the renderer, but never as [HW] or [SW]: this run is no evidence for a hardware criterion."""
    try:
        import moderngl

        ctx = moderngl.create_standalone_context(require=330)
        renderer = ctx.info["GL_RENDERER"]
        ctx.release()
    except Exception as exc:
        renderer = f"unknown renderer: {exc}"
    return f"[REHEARSAL on the CPU transport: {renderer}]"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Relay Phase 3 on a Windows GPU")
    parser.add_argument("--godot", default=_default_godot_path(), help="Path to Godot 4.8 executable")
    parser.add_argument(
        "--out-dir", type=Path, default=_default_out_dir(),
        help="Folder for the reports and for pictures that failed (default: OS temp dir)",
    )
    parser.add_argument(
        "--resolutions", default="640x360,1920x1080", help="Comma-separated WxH list for the frame times"
    )
    parser.add_argument("--bench-frames", type=int, default=150, help="Measured frames per resolution and mode")
    parser.add_argument("--soak-frames", type=int, default=3000, help="Frames of the soak with shared depth")
    parser.add_argument("--watchdog-timeout-ms", type=float, default=DEFAULT_FRAME_TIMEOUT_MS)
    parser.add_argument(
        "--transport", choices=["gpu", "cpu"], default="gpu",
        help="cpu rehearses the gates without shared textures, on any system. That is no hardware result",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print the gates and exit")
    args = parser.parse_args(argv)
    try:
        resolutions = _parse_resolutions(args.resolutions)
    except ValueError as exc:
        parser.error(str(exc))
    if args.bench_frames < 3:
        parser.error("--bench-frames must be at least 3")

    plan = _build_plan(args, resolutions)
    if args.dry_run:
        print(json.dumps({"mode": "dry_run", "plan": plan}, indent=2))
        return 0
    if args.transport == "gpu":
        if sys.platform != "win32":
            print(
                f"[SW/non-win32: {sys.platform}] The Phase 3 hardware verification requires Windows and a GPU. "
                "Use --transport cpu to rehearse the gates, or --dry-run to list them.",
                file=sys.stderr,
            )
            return 2
        gdext_dll = _default_gdext_dll()
        if not gdext_dll.is_file():
            print(
                f"FAIL: Missing Godot GDExtension DLL at {gdext_dll}. "
                "Run .\\run-local-windows.bat -BuildGdext first.",
                file=sys.stderr,
            )
            return 1
    with quick_edit_off():
        return _run_hardware_gates(args, plan, resolutions)


def _run_hardware_gates(
    args: argparse.Namespace, plan: dict[str, Any], resolutions: list[tuple[int, int]]
) -> int:
    probe: dict[str, Any] = {}
    if args.transport == "gpu":
        from tools.probe_win32_gl_interop import run_probe

        probe = run_probe()
        provenance = _provenance_label(probe)
    else:
        provenance = _rehearsal_label()
    git = git_state(REPO_ROOT)
    report: dict[str, Any] = {
        "provenance": provenance, "git": git, "transport": args.transport, "resolution": plan["resolution"],
        "probe": probe, "passed": False, "gates": [],
    }
    print(f"=== Relay Phase 3 Verification {provenance} ===")
    print(f"Commit: {git_label(git)}", flush=True)
    if args.transport == "gpu" and not probe.get("step2a_ready"):
        report["gates"] = [
            {"id": "probe", "name": "Win32 GL interop readiness probe", "passed": False,
             "summary": f"step2a_ready=False (status={probe.get('status')})"}
        ]
        _write_reports(args.out_dir, report)
        print(f"FAIL: Win32 GL interop not ready: {probe}", file=sys.stderr)
        return 1

    import importlib.util

    import pygame as pg

    spec = importlib.util.spec_from_file_location("relay_root_cli", REPO_ROOT / "relay.py")
    assert spec is not None and spec.loader is not None
    relay_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(relay_mod)

    runner = Runner(relay_mod, args, resolutions, "hardware" if provenance.startswith("[HW:") else "software")
    pg.init()
    try:
        for gate_spec in plan["gates"]:
            t0 = time.perf_counter()
            with contextlib.redirect_stdout(sys.stderr):  # --check prints its own PASS line.
                gate = run_gate(gate_spec, lambda gate_spec=gate_spec: runner.run(gate_spec))
            gate["information"] = bool(gate_spec.get("information"))
            gate["seconds"] = time.perf_counter() - t0
            report["gates"].append(gate)
            print(f"[{_tag(gate)}] {gate['name']}: {gate['summary']}", flush=True)
    finally:
        pg.quit()
        report["renderers"] = _renderers(args.out_dir, [str(cfg["id"]) for cfg in relay_mod.ADAPTERS])
        # Ctrl+C leaves a report too; it cannot pass without all gates.
        report["passed"] = len(report["gates"]) == len(plan["gates"]) and all(g["passed"] for g in report["gates"])
        _write_reports(args.out_dir, report)
    print(f"Wrote reports to {args.out_dir / 'report.json'} and {args.out_dir / 'report.md'}")
    print(f"OVERALL: {_overall(report)} {provenance}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
