"""Relay — thin CLI and v0.1/Phase 1 compatibility facade over the modular relay/ package."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pygame as pg

from relay.portal.depth import DEFAULT_FAR_M, DEFAULT_NEAR_M, ProjectionRange
from relay.portal.geometry import (
    F,
    H,
    HALF,
    U,
    V,
    W,
    Player,
    facade,
    make_grid,
    mask,
)
from relay.session.session import Session as _CoreSession
from relay.transport.ring import DEFAULT_FRAME_TIMEOUT_MS

ROOT = Path(__file__).resolve().parent
ADAPTERS = json.loads((ROOT / "adapters.json").read_text(encoding="utf-8"))

BENCH_COLUMNS = [
    "run_id",
    "segment",
    "resolution",
    "renderer_kind",
    "frame_id",
    "is_warmup",
    "side",
    "aperture_px",
    "aperture_frac",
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
    "straggler_id",
    "bytes_rx_total",
    "flip_ms",
    "mask_ms",
    "copy_blend_ms",
    "facade_trim_ms",
    "upload_scale_ms",
    "present_ms",
    "e2e_frame_ms",
    "notes",
]

_SW_KEYWORDS = ("llvmpipe", "softpipe", "swrast", "swiftshader", "basic render", "warp", "gdi generic")


class Session(_CoreSession):
    """Compatibility subclass preserving the Phase 0/1 `launch(godot=...)` keyword API."""

    def __init__(
        self,
        width: int = W,
        height: int = H,
        out_dir: Path | None = None,
        telemetry: bool = False,
        adapters: list[dict[str, Any]] | None = None,
        protocol: str = "v0.1",
        transport: str = "cpu",
        compositor: str = "cpu",
        skip_hidden_render: bool = False,
        debug_barcode: bool = False,
        host_adapter_luid: str | None = None,
        host_device_uuid: str | None = None,
        request_depth: bool = False,
        gpu_ring_factory: Any = None,
        host_gl_ring_factory: Any = None,
        gpu_watchdog_timeout_ms: float = DEFAULT_FRAME_TIMEOUT_MS,
        platform_name: str | None = None,
        near_m: float | None = None,
        far_m: float | None = None,
        scene_variant: str = "",
        exit_clip: bool = False,
    ) -> None:
        super().__init__(
            width=width,
            height=height,
            out_dir=out_dir,
            telemetry=telemetry,
            adapters=adapters if adapters is not None else ADAPTERS,
            protocol=protocol,
            transport=transport,
            compositor=compositor,
            skip_hidden_render=skip_hidden_render,
            debug_barcode=debug_barcode,
            host_adapter_luid=host_adapter_luid,
            host_device_uuid=host_device_uuid,
            request_depth=request_depth,
            gpu_ring_factory=gpu_ring_factory,
            host_gl_ring_factory=host_gl_ring_factory,
            gpu_watchdog_timeout_ms=gpu_watchdog_timeout_ms,
            platform_name=platform_name,
            near_m=near_m,
            far_m=far_m,
            scene_variant=scene_variant,
            exit_clip=exit_clip,
        )

    def launch(
        self,
        godot: str = "",
        connect_timeout_s: float = 25.0,
        command_vars: dict[str, Any] | None = None,
    ) -> None:
        vars_map: dict[str, Any] = {"godot": godot, "root": ROOT}
        if command_vars:
            vars_map.update(command_vars)
        super().launch(
            engine_binary=godot,
            connect_timeout_s=connect_timeout_s,
            command_vars=vars_map,
        )


def _is_software_renderer(text: str) -> bool:
    low = text.lower()
    return any(k in low for k in _SW_KEYWORDS)


def detect_renderer_kind(out_dir: Path | None, override: str = "auto") -> tuple[str, dict[str, Any]]:
    if override in ("hardware", "software", "mixed"):
        return override, {}
    meta_by_id: dict[str, Any] = {}
    if out_dir is None:
        return "software" if os.getenv("LIBGL_ALWAYS_SOFTWARE") == "1" else "hardware", meta_by_id
    flags: list[bool] = []
    for cfg in ADAPTERS:
        aid = cfg["id"]
        p = out_dir / f"env_{aid}.json"
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                meta_by_id[aid] = data
                renderer_str = " ".join(
                    str(data.get(k, ""))
                    for k in ("video_adapter_name", "driver_renderer", "driver_vendor")
                )
                flags.append(_is_software_renderer(renderer_str))
            except Exception:
                pass
    if not flags:
        return ("software" if os.getenv("LIBGL_ALWAYS_SOFTWARE") == "1" else "hardware"), meta_by_id
    if all(flags):
        return "software", meta_by_id
    if not any(flags):
        return "hardware", meta_by_id
    return "mixed", meta_by_id


def write_host_metadata(out_dir: Path, width: int, height: int, godot: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    gpu_info: list[str] = []
    if sys.platform == "win32":
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_VideoController).Name"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            gpu_info = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        except Exception:
            pass
    nvidia_smi = ""
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0:
            nvidia_smi = res.stdout.strip()
    except Exception:
        pass
    try:
        import panda3d
        panda_ver = getattr(panda3d, "__version__", "unknown")
    except Exception:
        panda_ver = "unknown"
    meta = {
        "os": platform.platform(),
        "system": platform.system(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "numpy": np.__version__,
        "pygame": pg.version.ver,
        "panda3d": panda_ver,
        "godot_arg": godot,
        "width": width,
        "height": height,
        "display_adapters": gpu_info,
        "nvidia_smi": nvidia_smi,
    }
    (out_dir / "env_host.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")


def _current_scores(session: Session) -> list[int]:
    if session.protocol in ("v0.2", "v1.0"):
        return [
            int(session.hud_kv.get(i, {}).get("score", session.scores[i]))
            for i in range(len(session.adapters))
        ]
    return list(session.scores)


def _parse_dump_frame(raw: list[str] | tuple[str, str] | None) -> tuple[int, Path] | None:
    if raw is None:
        return None
    if len(raw) != 2:
        raise ValueError("--dump-frame requires exactly 2 arguments: <frame_id> <path.png>")
    try:
        frame_id = int(raw[0])
    except ValueError as exc:
        raise ValueError(f"--dump-frame frame_id must be an integer, got {raw[0]!r}") from exc
    if frame_id < 1:
        raise ValueError(f"--dump-frame frame_id must be >= 1, got {frame_id}")
    out_path = str(raw[1]).strip()
    if not out_path:
        raise ValueError("--dump-frame output path must be non-empty")
    return frame_id, Path(out_path)


def _maybe_dump_frame(
    session: Session,
    surf: pg.Surface,
    dump_frame: tuple[int, Path] | None,
) -> bool:
    if dump_frame is None:
        return False
    target_id, target_path = dump_frame
    if session.serial != target_id:
        return False
    target_path.parent.mkdir(parents=True, exist_ok=True)
    pg.image.save(surf, str(target_path))
    return True


def play(
    session: Session,
    frame_limit: int | None = None,
    dump_frame: tuple[int, Path] | None = None,
) -> None:
    window = pg.display.set_mode((1152, 648))
    pg.display.set_caption("RELAY    /    Sol + Lune")
    clock = pg.time.Clock()
    font = pg.font.Font(None, 26)
    p = Player()
    start = time.monotonic()
    while True:
        dt = min(clock.tick(60) / 1000, 0.08)
        for e in pg.event.get():
            if e.type == pg.QUIT or (e.type == pg.KEYDOWN and e.key == pg.K_ESCAPE):
                return
            if e.type == pg.KEYDOWN and e.key == pg.K_r:
                p = Player()
            if e.type == pg.MOUSEMOTION and e.buttons[0]:
                p.yaw += e.rel[0] * 0.005
        keys = pg.key.get_pressed()
        p.yaw += 2.1 * dt * (keys[pg.K_RIGHT] - keys[pg.K_LEFT])
        f = keys[pg.K_w] - keys[pg.K_s]
        r = keys[pg.K_d] - keys[pg.K_a]
        speed = 3.8 / max(1, math.hypot(f, r))
        c, s = math.cos(p.yaw), math.sin(p.yaw)
        p.vx, p.vz = speed * (r * c + f * s), speed * (r * s - f * c)
        p.move(dt)
        surf = session.frame(p, time.monotonic() - start)
        _maybe_dump_frame(session, surf, dump_frame)
        pg.transform.scale(surf.convert(window), window.get_size(), window)
        label = session.adapters[p.side]["title"]
        score = sum(_current_scores(session))
        for pos, text in [
            ((22, 22), label),
            (
                (22, 605),
                "WASD   Move      Arrows / drag   Turn      R   Recenter      Esc   Exit",
            ),
            (
                (940, 22),
                f"  SHARDS   {score} / 6  " if score < 6 else "  LINK COMPLETE  ",
            ),
        ]:
            window.blit(font.render(" " + text + " ", True, "#f1ffff", "#14203a"), pos)
        pg.display.flip()
        if frame_limit and session.serial >= frame_limit:
            return


def check(
    session: Session,
    out_dir: Path | None = None,
    dump_frame: tuple[int, Path] | None = None,
) -> None:
    save_root = out_dir if out_dir is not None else Path(".")
    save_root.mkdir(parents=True, exist_ok=True)
    play(session, 8, dump_frame=dump_frame)
    p = Player()
    for i in range(4):
        image = session.frame(p, i * 0.25)
        _maybe_dump_frame(session, image, dump_frame)
    pg.image.save(image, str(save_root / "sol.png"))
    p.x = 0.5
    p.yaw = -0.17
    angle_image = session.frame(p, 0.9)
    _maybe_dump_frame(session, angle_image, dump_frame)
    pg.image.save(angle_image, str(save_root / "angle.png"))
    p = Player()
    p.vz = -4
    for i in range(26):
        p.move(0.1)
        image = session.frame(p, 1 + i * 0.1)
        _maybe_dump_frame(session, image, dump_frame)
    scores = _current_scores(session)
    assert p.side == 1 and scores == [0, 1], scores
    p.yaw = 0
    p.vz = -4
    for i in range(33):
        p.move(0.1)
        image = session.frame(p, 4 + i * 0.1)
        _maybe_dump_frame(session, image, dump_frame)
        if i == 4:
            pg.image.save(image, str(save_root / "lune.png"))
    scores = _current_scores(session)
    assert p.side == 0 and scores == [1, 1], scores
    for side in (0, 1):
        for x in (0, -1.8, 1.8):
            image = session.frame(Player(x, (6 if side else 7) + abs(x), side=side), 10.0)
            _maybe_dump_frame(session, image, dump_frame)
    scores = _current_scores(session)
    if scores != [3, 3]:
        raise AssertionError(scores)
    if session.request_depth:
        _check_depth_arrived(session)
    if session.exit_clip:
        _check_clip_requested(session)
    print(
        "PASS",
        session.serial,
        "paired frames, two crossings, persistent scores",
        scores,
    )


def _check_depth_arrived(session: Session) -> None:
    """Fail unless every world that offers depth sent it, and at least one world does."""
    sides = {i for i, ack in session.negotiated.items() if ack["selected_features"]["depth_plane"]}
    counts = {session.adapters[i]["id"]: session.depth_frames_rx.get(i, 0) for i in sorted(sides)}
    if not counts or min(counts.values()) == 0 or session.depth_sides != sides:
        raise AssertionError(f"--occlusion is on, but accepted depth frames per world are {counts}")
    print("Foreground occlusion: accepted depth frames", counts)


def _check_clip_requested(session: Session) -> None:
    """Fail unless every world that can clip was asked to, and at least one world can."""
    counts = {
        session.adapters[i]["id"]: session.clip_frames_tx.get(i, 0) for i in sorted(session.clip_sides)
    }
    if not counts or min(counts.values()) == 0:
        raise AssertionError(f"--exit-clip is on, but clipped frames requested per world are {counts}")
    print("Exit clipping: clipped frames requested", counts)


def _bench_segment_poses(segment: str, count: int) -> list[Player]:
    poses: list[Player] = []
    if segment == "hidden":
        for i in range(count):
            frac = i / max(1, count - 1)
            x = -1.5 + 3.0 * frac
            poses.append(Player(x=x, z=4.3, yaw=math.pi, side=0))
    elif segment == "partial":
        pause_start = int(count * 0.75)
        for i in range(count):
            if i < pause_start:
                frac = i / max(1, pause_start - 1)
                x = -2.2 + (-0.4 - (-2.2)) * frac
                z = 6.0 + (2.2 - 6.0) * frac
                yaw = -0.45 + (0.25 - (-0.45)) * frac
                poses.append(Player(x=x, z=z, yaw=yaw, side=0))
            else:
                poses.append(Player(x=0.0, z=0.35, yaw=0.0, side=0))
    elif segment == "fullscreen":
        # Centered fullscreen view -> single forward crossing (without resetting vz)
        # -> 180 deg turn -> fullscreen hold on side=1 -> single return crossing.
        p = Player(x=0.0, z=0.45, yaw=0.0, side=0)
        hold1_end = max(1, int(count * 0.35))
        cross1_end = max(hold1_end + 1, int(count * 0.42))
        turn_end = max(cross1_end + 1, int(count * 0.52))
        hold2_end = max(turn_end + 1, int(count * 0.90))
        for i in range(count):
            if i < hold1_end:
                frac = i / max(1, hold1_end - 1) if hold1_end > 1 else 0.0
                p.z = 0.45 - 0.40 * frac
                p.yaw = 0.0
                p.vx, p.vz = 0.0, 0.0
            elif i < cross1_end:
                if i == hold1_end:
                    p.z = min(p.z, 0.05)
                    p.yaw = 0.0
                    p.vx, p.vz = 0.0, -3.8
                p.move(1.0 / 60.0)
            elif i < turn_end:
                frac = (i + 1 - cross1_end) / max(1, turn_end - cross1_end)
                p.yaw = math.pi * (1.0 - frac)
                p.vx, p.vz = 0.0, 0.0
            elif i < hold2_end:
                frac = (i - turn_end) / max(1, hold2_end - turn_end - 1) if (hold2_end - turn_end) > 1 else 0.0
                p.z = max(0.05, 0.45 - 0.40 * frac)
                p.yaw = 0.0
                p.vx, p.vz = 0.0, 0.0
            else:
                if i == hold2_end:
                    p.z = min(p.z, 0.05)
                    p.yaw = 0.0
                    p.vx, p.vz = 0.0, -3.8
                p.move(1.0 / 60.0)
            poses.append(Player(x=p.x, z=p.z, yaw=p.yaw, side=p.side))
    else:
        raise ValueError(f"Unknown segment: {segment}")
    return poses


def run_barcode_sweep(
    session: Session,
    n_frames: int,
    out_dir: Path | None = None,
    renderer_kind: str = "auto",
) -> dict[str, Any]:
    """Run deterministic rapid sinusoidal yaw sweep and assert zero tearing/stale frames."""
    if n_frames <= 0:
        raise ValueError(f"n_frames must be positive, got {n_frames}")
    for i in range(n_frames):
        t = i / 60.0
        yaw = 1.2 * math.sin(2.0 * math.pi * 3.0 * t)
        session.frame(Player(x=0.0, z=4.3, yaw=yaw, side=0), t)

    detected_kind = renderer_kind
    if out_dir is not None or renderer_kind == "auto":
        detected_kind, _ = detect_renderer_kind(out_dir, override=renderer_kind)

    stats = session.barcode_stats
    report: dict[str, Any] = {
        "frames": int(n_frames),
        "checked_frames": int(stats["checked_frames"]),
        "tearing_frames": int(stats["tearing_frames"]),
        "stale_frames": int(stats["stale_frames"]),
        "renderer_kind": detected_kind,
        "resolution": f"{session.width}x{session.height}",
        "protocol": session.protocol,
        "compositor": session.requested_compositor,
        "passed": (
            stats["checked_frames"] > 0
            and stats["tearing_frames"] == 0
            and stats["stale_frames"] == 0
        ),
    }
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "barcode_report.json").write_text(
            json.dumps(report, indent=2),
            encoding="utf-8",
        )
    if not report["passed"]:
        raise AssertionError(
            f"BARCODE SWEEP FAIL: checked={report['checked_frames']} "
            f"tearing={report['tearing_frames']} stale={report['stale_frames']} "
            f"[renderer_kind={detected_kind}]"
        )
    print(
        f"BARCODE SWEEP PASS: {report['checked_frames']} frame checks across "
        f"{n_frames} paired frames (tearing=0, stale=0) "
        f"[renderer_kind={detected_kind}, {report['resolution']}]"
    )
    return report


def run_benchmark(args: argparse.Namespace) -> None:
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    write_host_metadata(out_dir, args.width, args.height, args.godot)

    runs = 1 if args.smoke else args.runs
    warmup_frames = 2 if args.smoke else args.warmup
    seg_frames = 10 if args.smoke else args.frames_per_segment
    resolution = f"{args.width}x{args.height}"
    csv_path = out_dir / "bench_frames.csv"
    protocol = getattr(args, "protocol", "v0.1")
    transport = getattr(args, "transport", "cpu")
    raw_compositor = getattr(args, "compositor", None)
    compositor = raw_compositor if raw_compositor is not None else ("gpu" if transport == "gpu" else "cpu")
    skip_hidden_render = bool(getattr(args, "skip_hidden_render", False))
    debug_barcode = bool(getattr(args, "debug_frame_barcode", False))
    dump_frame = _parse_dump_frame(getattr(args, "dump_frame", None))

    pg.display.init()
    pg.font.init()
    window = pg.display.set_mode((1152, 648))
    pg.display.set_caption(f"RELAY BENCH ({resolution})")
    clock = pg.time.Clock()
    font = pg.font.Font(None, 24)

    rows: list[dict[str, Any]] = []
    detected_kind = args.renderer_kind

    try:
        for run_id in range(1, runs + 1):
            session = Session(
                width=args.width,
                height=args.height,
                out_dir=out_dir,
                telemetry=True,
                protocol=protocol,
                transport=transport,
                compositor=compositor,
                skip_hidden_render=skip_hidden_render,
                debug_barcode=debug_barcode,
                request_depth=bool(getattr(args, "occlusion", False)),
                near_m=getattr(args, "near_m", None),
                far_m=getattr(args, "far_m", None),
                scene_variant=str(getattr(args, "scene_variant", "")),
                exit_clip=bool(getattr(args, "exit_clip", False)),
            )
            try:
                session.launch(args.godot)
                detected_kind, _ = detect_renderer_kind(out_dir, override=args.renderer_kind)

                # Build full deterministic frame sequence: warmup + 3 regimes
                schedule: list[tuple[str, int, Player]] = []
                for i in range(warmup_frames):
                    schedule.append(("partial", 1, Player(x=0.0, z=4.3, yaw=0.0, side=0)))
                for seg in ("hidden", "partial", "fullscreen"):
                    for pose in _bench_segment_poses(seg, seg_frames):
                        schedule.append((seg, 0, pose))

                for idx, (segment, is_warmup, pose) in enumerate(schedule):
                    if not args.uncapped:
                        clock.tick(60)
                    for e in pg.event.get():
                        if e.type == pg.QUIT:
                            return

                    sim_t = idx / 60.0
                    surf = session.frame(pose, sim_t)
                    if run_id == 1:
                        _maybe_dump_frame(session, surf, dump_frame)
                    m = session.last_metrics
                    adapter_tel = m.get("adapter_telemetry", {})
                    sun_t = adapter_tel.get("sun", {})
                    moon_t = adapter_tel.get("moon", {})

                    t_up_start = time.perf_counter_ns()
                    pg.transform.scale(surf.convert(window), window.get_size(), window)
                    t_up_end = time.perf_counter_ns()

                    t_pres_start = t_up_end
                    hud = f"RUN {run_id}/{runs}  {segment.upper()}  {resolution}  [{detected_kind}]"
                    window.blit(font.render(hud, True, "#f1ffff", "#14203a"), (16, 16))
                    pg.display.flip()
                    t_pres_end = time.perf_counter_ns()

                    upload_scale_ms = m["surf_ms"] + (t_up_end - t_up_start) / 1e6
                    present_ms = (t_pres_end - t_pres_start) / 1e6
                    e2e_frame_ms = (t_pres_end - m["t_frame_start_ns"]) / 1e6

                    rows.append(
                        {
                            "run_id": run_id,
                            "segment": segment,
                            "resolution": resolution,
                            "renderer_kind": detected_kind,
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
                            "upload_scale_ms": f"{upload_scale_ms:.4f}",
                            "present_ms": f"{present_ms:.4f}",
                            "e2e_frame_ms": f"{e2e_frame_ms:.4f}",
                            "notes": "uncapped" if args.uncapped else "",
                        }
                    )
            finally:
                session.close()
    finally:
        pg.quit()

    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=BENCH_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    print(
        f"BENCH DONE: wrote {len(rows)} rows ({runs} run(s), {resolution}, renderer_kind={detected_kind}) to {csv_path}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Relay — Cross-game portal runtime")
    parser.add_argument("--godot", default=os.getenv("GODOT", "godot"))
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--bench", action="store_true")
    parser.add_argument("--smoke", action="store_true", help="Short 10-frame-per-segment CI benchmark smoke run")
    parser.add_argument("--uncapped", action="store_true", help="Skip 60 FPS cap during --bench")
    parser.add_argument("--telemetry", action="store_true", help="Enable v0.1+telemetry reply tokens")
    parser.add_argument("--protocol", choices=["v0.1", "v0.2", "v1.0"], default="v0.1", help="Control wire protocol version")
    parser.add_argument("--transport", choices=["auto", "gpu", "cpu"], default="cpu", help="Frame transport selection")
    parser.add_argument(
        "--compositor",
        choices=["auto", "gpu", "cpu"],
        default=None,
        help="Compositor backend (default: gpu when --transport gpu, else cpu for deterministic --check)",
    )
    parser.add_argument(
        "--skip-hidden-render",
        action="store_true",
        help="Send skip_render=true on v0.2/v1.0 when aperture_px == 0 (simulation keeps ticking)",
    )
    parser.add_argument(
        "--occlusion",
        action="store_true",
        help="Let foreground objects hide the doorway, using the active world's depth (v0.2/v1.0; default: off)",
    )
    parser.add_argument(
        "--exit-clip",
        action="store_true",
        help="In the world seen through the doorway, hide what stands behind its exit doorway "
        "(v0.2/v1.0; default: off)",
    )
    parser.add_argument(
        "--scene-variant",
        default="",
        metavar="NAME[+NAME]",
        help="Ask every world for test variants of its scene: foreground_pillar, exit_wall (v0.2/v1.0)",
    )
    parser.add_argument(
        "--near-m",
        type=float,
        default=None,
        help="Camera near plane of every world in metres (v0.2/v1.0; default: "
        f"{DEFAULT_NEAR_M} with --occlusion or --exit-clip, else each world keeps its own)",
    )
    parser.add_argument(
        "--far-m",
        type=float,
        default=None,
        help="Camera far plane of every world in metres (v0.2/v1.0; default: "
        f"{DEFAULT_FAR_M:g} with --occlusion or --exit-clip, else each world keeps its own)",
    )
    parser.add_argument(
        "--debug-frame-barcode",
        action="store_true",
        help="Enable 16-bit frame_id barcode stamping and tearing/stale-frame verification on v0.2/v1.0",
    )
    parser.add_argument(
        "--barcode-sweep",
        action="store_true",
        help="Run deterministic rapid sinusoidal yaw sweep (1.2 rad @ 3 Hz) asserting 0 tearing/stale frames",
    )
    parser.add_argument(
        "--barcode-frames",
        type=int,
        default=0,
        help="Frame count for --barcode-sweep (default: 120 with --smoke, else 500)",
    )
    parser.add_argument(
        "--dump-frame",
        nargs=2,
        metavar=("FRAME_ID", "PATH"),
        default=None,
        help="Save the composited surface for exact FRAME_ID to PATH (PNG); creates parent directories",
    )
    parser.add_argument("--width", type=int, default=W)
    parser.add_argument("--height", type=int, default=H)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--warmup", type=int, default=60)
    parser.add_argument("--frames-per-segment", type=int, default=120)
    parser.add_argument("--out-dir", default="")
    parser.add_argument("--renderer-kind", choices=["auto", "hardware", "software", "mixed"], default="auto")
    args = parser.parse_args()
    args.compositor = (
        args.compositor
        if args.compositor is not None
        else ("gpu" if args.transport == "gpu" else "cpu")
    )

    try:
        dump_frame = _parse_dump_frame(args.dump_frame)
    except ValueError as exc:
        parser.error(str(exc))

    if args.barcode_frames < 0:
        parser.error("--barcode-frames must be >= 0")
    if args.barcode_sweep and args.protocol not in ("v0.2", "v1.0"):
        parser.error("--barcode-sweep requires --protocol v0.2 or v1.0")
    if args.debug_frame_barcode and args.protocol not in ("v0.2", "v1.0"):
        parser.error("--debug-frame-barcode requires --protocol v0.2 or v1.0")
    try:
        projection = ProjectionRange.resolve(
            args.near_m, args.far_m, args.occlusion or args.exit_clip
        )
    except ValueError as exc:
        parser.error(str(exc))
    if args.protocol == "v0.1":
        for flag, used in (
            ("--occlusion", args.occlusion),
            ("--exit-clip", args.exit_clip),
            ("--scene-variant", bool(args.scene_variant)),
            ("--near-m/--far-m", projection is not None),
        ):
            if used:
                parser.error(f"{flag} requires --protocol v0.2 or v1.0")

    if args.bench:
        if not args.out_dir:
            args.out_dir = "artifacts/phase1"
        run_benchmark(args)
        return

    out_dir = Path(args.out_dir) if args.out_dir else None
    debug_barcode = bool(args.debug_frame_barcode or args.barcode_sweep)
    session = Session(
        width=args.width,
        height=args.height,
        out_dir=out_dir,
        telemetry=args.telemetry,
        protocol=args.protocol,
        transport=args.transport,
        compositor=args.compositor,
        skip_hidden_render=args.skip_hidden_render,
        debug_barcode=debug_barcode,
        request_depth=args.occlusion,
        near_m=args.near_m,
        far_m=args.far_m,
        scene_variant=args.scene_variant,
        exit_clip=args.exit_clip,
    )
    try:
        session.launch(args.godot)
        if args.barcode_sweep:
            n_frames = args.barcode_frames or (120 if args.smoke else 500)
            run_barcode_sweep(
                session,
                n_frames=n_frames,
                out_dir=out_dir,
                renderer_kind=args.renderer_kind,
            )
            return
        pg.display.init()
        pg.font.init()
        if args.check:
            check(session, out_dir=out_dir, dump_frame=dump_frame)
        else:
            play(session, dump_frame=dump_frame)
    finally:
        session.close()
        pg.quit()


__all__ = [
    "W",
    "H",
    "F",
    "HALF",
    "U",
    "V",
    "make_grid",
    "Player",
    "mask",
    "facade",
    "Session",
    "BENCH_COLUMNS",
    "detect_renderer_kind",
    "write_host_metadata",
    "play",
    "check",
    "run_barcode_sweep",
    "run_benchmark",
    "main",
]


if __name__ == "__main__":
    main()
