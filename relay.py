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
from typing import Any, Callable

import numpy as np
import pygame as pg

from relay.compositor.present import GlWindowPresenter, Label, PresentError
from relay.compositor.registry import WindowCompositorError
from relay.console import allow_any_text
from relay.controls import QUIT, RECENTER, PlayerControls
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
from relay.portal.transforms import PortalLink, RoomBounds
from relay.session.handshake import join_variants
from relay.session.session import Session as _CoreSession
from relay.session.supervision import AdapterFailure
from relay.session.worlds import WorldInfo
from relay.transport.framing import ProtocolError
from relay.transport.ring import DEFAULT_FRAME_TIMEOUT_MS

ROOT = Path(__file__).resolve().parent
ADAPTERS = json.loads((ROOT / "adapters.json").read_text(encoding="utf-8"))

_ADAPTER_STAGES = ("render_ms", "readback_ms", "convert_ms", "ipc_send_ms")
_BENCH_HEAD = [
    "run_id",
    "segment",
    "resolution",
    "renderer_kind",
    "frame_id",
    "is_warmup",
    "side",
    "aperture_px",
    "aperture_frac",
    "release_wait_ms",
    "dispatch_ms",
]
_BENCH_TAIL = [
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


def bench_columns(world_ids: list[str]) -> list[str]:
    """The columns of bench_frames.csv; each world has its own ``<world_id>_<stage>`` columns."""
    return [*_BENCH_HEAD, *(f"{w}_{stage}" for w in world_ids for stage in _ADAPTER_STAGES), *_BENCH_TAIL]


# The columns for the worlds in adapters.json.
BENCH_COLUMNS = bench_columns([config["id"] for config in ADAPTERS])

WINDOW_SIZE = (1152, 648)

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
        link: PortalLink | None = None,
        bounds: dict[str, RoomBounds] | None = None,
        presenter: Any = None,
        shared_depth: bool = True,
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
            link=link,
            bounds=bounds,
            presenter=presenter,
            shared_depth=shared_depth,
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


def load_pair(path: Path) -> dict[str, Any]:
    """Read a portal graph file with two worlds and one doorway as arguments for ``Session``.

    The file has the format of ``relay.graph.load_portal_graph``, so any two adapters can be paired
    without changes to the host.
    """
    from relay.graph import load_portal_graph

    graph = load_portal_graph(path)
    if len(graph.worlds) != 2 or len(graph.links) != 1:
        raise ValueError(
            f"{path} has {len(graph.worlds)} world(s) and {len(graph.links)} link(s); "
            "this app needs two worlds and the one link between them"
        )
    pair: dict[str, Any] = {
        "adapters": [{**graph.world_config(w), "id": w} for w in graph.worlds],
        "link": graph.links[0],
        "bounds": graph.bounds,
        "scene_variant": graph.scene_variant,
    }
    if graph.projection is not None:
        pair.update(near_m=graph.projection.near_m, far_m=graph.projection.far_m)
    return pair


def _apply_pair(args: argparse.Namespace) -> dict[str, Any]:
    """Return the ``Session`` arguments from ``--config``.

    Near and far flags override the file's, and ``--scene-variant`` adds to its variants.
    """
    config = getattr(args, "config", None)
    pair = load_pair(Path(config)) if config else {}
    args.scene_variant = join_variants(
        pair.pop("scene_variant", ""), getattr(args, "scene_variant", "") or ""
    )
    for name in ("near_m", "far_m"):
        value = pair.pop(name, None)
        if getattr(args, name, None) is None:
            setattr(args, name, value)
    return pair


def _command_vars(args: argparse.Namespace) -> dict[str, str]:
    return dict(item.split("=", 1) for item in getattr(args, "var", []))


class SetupError(ValueError):
    """The session cannot be set up like this; ``main`` reports it as a usage error."""


def _set_up(**kwargs: Any) -> Session:
    try:
        return Session(**kwargs)
    except ValueError as exc:
        raise SetupError(str(exc)) from exc


def detect_renderer_kind(
    out_dir: Path | None, override: str = "auto", world_ids: list[str] | None = None
) -> tuple[str, dict[str, Any]]:
    if override in ("hardware", "software", "mixed"):
        return override, {}
    meta_by_id: dict[str, Any] = {}
    if out_dir is None:
        return "software" if os.getenv("LIBGL_ALWAYS_SOFTWARE") == "1" else "hardware", meta_by_id
    flags: list[bool] = []
    for aid in world_ids if world_ids is not None else [cfg["id"] for cfg in ADAPTERS]:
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


def write_host_metadata(
    out_dir: Path, width: int, height: int, godot: str, occlusion: bool = False
) -> None:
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
        "occlusion_requested": occlusion,
        "display_adapters": gpu_info,
        "nvidia_smi": nvidia_smi,
    }
    (out_dir / "env_host.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")


def _current_scores(session: Session) -> list[int]:
    """The score of each world, in the session's order. A world that keeps none has 0."""
    return [
        int(session.hud_kv.get(w, {}).get("score", session.scores[w])) for w in session.world_ids
    ]


def _goal_label(session: Session) -> str | None:
    """The HUD text for the goals of both worlds together, None if neither has one."""
    goals = [info.goal for info in session.worlds.values() if info.goal is not None]
    if not goals:
        return None
    score = sum(_current_scores(session))
    target = sum(goal.target for goal in goals)
    return f"  {goals[0].label}   {score} / {target}  " if score < target else "  LINK COMPLETE  "


def play_caption(worlds: dict[str, WorldInfo]) -> str:
    """The title of the app's window."""
    return "RELAY    /    " + " + ".join(info.name for info in worlds.values())


def _apply_mode_defaults(args: argparse.Namespace) -> None:
    """Fill in ``--protocol``, ``--occlusion`` (ADR-026) and ``--compositor`` (ADR-030) if not given.

    Playing uses v0.2 with foreground occlusion, and the GPU compositor where it works. The scripted
    modes keep v0.1, no occlusion and the CPU compositor, so results stay comparable with earlier runs.
    ``--transport gpu`` always needs the GPU compositor.
    """
    playing = not (args.check or args.bench or args.barcode_sweep)
    if args.protocol is None:
        args.protocol = "v0.2" if playing else "v0.1"
    if args.occlusion is None:
        args.occlusion = playing and args.protocol != "v0.1"
    if args.compositor is None:
        args.compositor = "gpu" if args.transport == "gpu" else "auto" if playing else "cpu"


def _report_occlusion_off(session: Session) -> None:
    """Say that occlusion is off; the session itself reports the worlds in which it is on."""
    if not session.request_depth:
        why = " (protocol v0.1 cannot carry depth)" if session.protocol == "v0.1" else ""
        print(f"[relay] Foreground occlusion: off{why}", file=sys.stderr)


def _occlusion_note(session: Session) -> str:
    """The worlds with depth switched on, as "a+b", or "off"."""
    return "+".join(w for w in session.world_ids if w in session.depth_worlds) or "off"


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
    surf: pg.Surface | None,
    dump_frame: tuple[int, Path] | None,
) -> bool:
    """Save the session's own picture (not the scaled window); a presented one is read back for it."""
    if dump_frame is None:
        return False
    target_id, target_path = dump_frame
    if session.serial != target_id:
        return False
    target_path.parent.mkdir(parents=True, exist_ok=True)
    pg.image.save(surf if surf is not None else session.read_surface(), str(target_path))
    return True


def label_font(size: int) -> Callable[[str], pg.Surface]:
    """The HUD text renderer of both display paths."""
    font = pg.font.Font(None, size)
    return lambda text: font.render(text, True, "#f1ffff", "#14203a")


def _use_cpu_window(compositor: str) -> None:
    """Keep SDL from drawing the ``pygame`` window with OpenGL next to a GPU compositor (Linux).

    SDL assumes that its own context is still current. With a compositor created after the window it
    drew in the compositor's context and broke its texture uploads (wrong picture or crash).
    """
    if compositor != "cpu":
        os.environ.setdefault("SDL_FRAMEBUFFER_ACCELERATION", "0")


def open_presenter(
    mode: str,
    compositor: str,
    *,
    caption: str,
    vsync: bool,
    font_size: int = 26,
) -> GlWindowPresenter | None:
    """Open a window that presents from the GPU, or return None to use the CPU display path.

    ``auto`` presents from the GPU whenever the compositor runs there, and falls back with a message.
    """
    if mode == "cpu" or (mode == "auto" and compositor == "cpu"):
        _use_cpu_window(compositor)
        return None
    if compositor == "cpu":
        raise PresentError("the CPU compositor has no picture on the GPU")
    pg.font.init()
    try:
        return GlWindowPresenter(
            WINDOW_SIZE, caption=caption, vsync=vsync, render_label=label_font(font_size)
        )
    except PresentError as exc:
        if mode == "gpu":
            raise
        print(
            f"[relay] Direct GPU present unavailable ({exc}); using the CPU display path instead",
            file=sys.stderr,
        )
        _use_cpu_window(compositor)
        return None


def new_session(presenter: GlWindowPresenter | None, present: str, **kwargs: Any) -> Session:
    """Create a session that presents with ``presenter``; read ``session.presenter`` afterwards.

    With ``--compositor auto`` a GPU compositor that fails in the window is replaced by the CPU
    compositor and display path. An explicit ``--compositor gpu`` or ``--present gpu`` fails instead.
    """
    try:
        return _set_up(presenter=presenter, **kwargs)
    except WindowCompositorError as exc:
        assert presenter is not None
        presenter.close()
        if present == "gpu":
            raise PresentError(str(exc)) from exc
        if kwargs["compositor"] != "auto":
            raise
        print(f"[relay] {exc}; using the CPU compositor and display path instead", file=sys.stderr)
        return _set_up(**{**kwargs, "compositor": "cpu"})


def show_frame(
    session: Session,
    surf: pg.Surface | None,
    window: pg.Surface | None,
    render_label: Callable[[str], pg.Surface],
    labels: list[Label],
    *,
    wait_complete: bool = False,
) -> None:
    """Scale the frame to the window with its HUD and show it; adds the times to ``last_metrics``."""
    if window is None:
        session.present(labels, wait_complete=wait_complete)
        return
    t0 = time.perf_counter_ns()
    pg.transform.scale(surf.convert(window), window.get_size(), window)
    t1 = time.perf_counter_ns()
    for pos, text in labels:
        window.blit(render_label(text), pos)
    pg.display.flip()
    t2 = time.perf_counter_ns()
    session.last_metrics.update(
        scale_ms=(t1 - t0) / 1e6, present_ms=(t2 - t1) / 1e6, gpu_wait_ms=0.0
    )


def play(
    session: Session,
    frame_limit: int | None = None,
    dump_frame: tuple[int, Path] | None = None,
) -> None:
    window = None
    if session.presenter is not None:
        session.presenter.show()
    else:
        window = pg.display.set_mode(WINDOW_SIZE)
        pg.display.set_caption(play_caption(session.worlds))
    clock = pg.time.Clock()
    render_label = label_font(26)
    p = session.new_player()
    controls = PlayerControls(tilt=session.protocol != "v0.1")
    # Not time.monotonic(): it ticks in 15.6 ms steps on Windows before Python 3.13.
    start = time.perf_counter()
    try:
        while True:
            dt = min(clock.tick(60) / 1000, 0.08)
            for e in pg.event.get():
                action = controls.handle(e)
                if action == QUIT:
                    return
                if action == RECENTER:
                    p = session.new_player()
            controls.steer(p, pg.key.get_pressed(), dt)
            p.move(dt)
            surf = session.frame(p, time.perf_counter() - start)
            _maybe_dump_frame(session, surf, dump_frame)
            label = session.worlds[p.world_id].title
            goal = _goal_label(session)
            labels = [
                ((22, 22), f" {label} "),
                ((22, 605), controls.hint()),
                *([((940, 22), f" {goal} ")] if goal is not None else []),
            ]
            show_frame(session, surf, window, render_label, labels)
            if frame_limit and session.serial >= frame_limit:
                return
    finally:
        controls.capture(False)


def check(
    session: Session,
    out_dir: Path | None = None,
    dump_frame: tuple[int, Path] | None = None,
) -> None:
    """Walk to the other world and back, visit every goal, and compare the scores.

    The path is laid out from the doorway, so it suits any pair of worlds.
    """
    save_root = out_dir if out_dir is not None else Path(".")
    save_root.mkdir(parents=True, exist_ok=True)
    first, second = session.world_ids
    names = {w: f"{_file_name(info.name)}.png" for w, info in session.worlds.items()}
    if len({*names.values(), "angle.png"}) < 3:
        names = {w: f"world{i}_{_file_name(w)}.png" for i, w in enumerate(session.world_ids)}
    visited: dict[str, list[tuple[float, float]]] = {w: [] for w in session.world_ids}

    def _frame(p: Player, t: float) -> pg.Surface:
        image = session.frame(p, t)
        _maybe_dump_frame(session, image, dump_frame)
        visited[p.world_id].append((p.x, p.z))
        return image

    def _walk_to_doorway(p: Player, world_id: str, steps: int, t: float) -> pg.Surface | None:
        """Turn to the doorway in ``world_id``, walk through it, and return the fifth picture."""
        if p.world_id != world_id:
            raise AssertionError(f"expected the player in world {world_id!r}, not {p.world_id!r}")
        p.yaw = p.portal.yaw
        nx, _, nz = p.portal.normal()
        p.vx, p.vz = -4 * nx, -4 * nz
        fifth = None
        for i in range(steps):
            p.move(0.1)
            image = _frame(p, t + i * 0.1)
            fifth = image if i == 4 else fifth
        _check_goals(session, visited)
        return fifth

    play(session, 8, dump_frame=dump_frame)
    visited[first].append((session.new_player().x, session.new_player().z))
    for i in range(4):
        image = _frame(session.new_player(), i * 0.25)
    pg.image.save(image, str(save_root / names[first]))
    angle_image = _frame(session.new_player(x=0.5, yaw=-0.17), 0.9)
    pg.image.save(angle_image, str(save_root / "angle.png"))
    p = session.new_player()
    _walk_to_doorway(p, first, 26, 1)
    pg.image.save(_walk_to_doorway(p, second, 33, 4), str(save_root / names[second]))
    if p.world_id != first:
        raise AssertionError(f"the player did not come back to world {first!r}")
    for world_id, info in session.worlds.items():
        for x, z in info.goal.points if info.goal is not None else ():
            pose = session.new_player(world_id)
            pose.x, pose.z = x, z
            _frame(pose, 10.0)
    _check_goals(session, visited)
    scores = _current_scores(session)
    for score, info in zip(scores, session.worlds.values(), strict=True):
        if info.goal is not None and info.goal.points and score != info.goal.target:
            raise AssertionError(f"scores {scores}: world {info.world_id!r} should have {info.goal.target}")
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


def _file_name(name: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in name.lower())


def _check_goals(session: Session, visited: dict[str, list[tuple[float, float]]]) -> None:
    """Fail unless each world counted the goals the player reached there, and no others.

    A goal within 0.5 m of a visited position must count; one that never was within 1 m must not.
    """
    scores = _current_scores(session)
    for score, info in zip(scores, session.worlds.values(), strict=True):
        if info.goal is None or not info.goal.points:
            continue
        nearest = [
            min((math.dist(point, at) for at in visited[info.world_id]), default=math.inf)
            for point in info.goal.points
        ]
        if not sum(d <= 0.5 for d in nearest) <= score <= sum(d < 1.0 for d in nearest):
            raise AssertionError(f"scores {scores}: wrong for the goals reached in world {info.world_id!r}")


def _check_depth_arrived(session: Session) -> None:
    """Fail unless every world that offers depth sent it, and at least one world does."""
    worlds = {w for w, ack in session.negotiated.items() if ack["selected_features"]["depth_plane"]}
    counts = {w: session.depth_frames_rx.get(w, 0) for w in session.world_ids if w in worlds}
    if not counts or min(counts.values()) == 0 or session.depth_worlds != worlds:
        raise AssertionError(f"--occlusion is on, but accepted depth frames per world are {counts}")
    print("Foreground occlusion: accepted depth frames", counts)


def _check_clip_requested(session: Session) -> None:
    """Fail unless every world that can clip was asked to, and at least one world can."""
    counts = {w: session.clip_frames_tx.get(w, 0) for w in session.world_ids if w in session.clip_worlds}
    if not counts or min(counts.values()) == 0:
        raise AssertionError(f"--exit-clip is on, but clipped frames requested per world are {counts}")
    print("Exit clipping: clipped frames requested", counts)


def _bench_segment_poses(segment: str, count: int) -> list[Player]:
    """The poses of one benchmark segment, at the default doorway."""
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
        session.frame(session.new_player(yaw=yaw), t)

    detected_kind = renderer_kind
    if out_dir is not None or renderer_kind == "auto":
        detected_kind, _ = detect_renderer_kind(out_dir, renderer_kind, session.world_ids)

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
        "occlusion": _occlusion_note(session),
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


def run_benchmark(args: argparse.Namespace, pair: dict[str, Any] | None = None) -> None:
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    occlusion = bool(getattr(args, "occlusion", False))
    write_host_metadata(out_dir, args.width, args.height, args.godot, occlusion)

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
    pair = _apply_pair(args) if pair is None else pair

    pg.font.init()
    caption = f"RELAY BENCH ({resolution})"
    presenter = open_presenter(
        getattr(args, "present", "auto"),
        compositor,
        caption=caption,
        vsync=not args.uncapped,
        font_size=24,
    )

    def _cpu_window() -> pg.Surface:
        pg.display.init()
        opened = pg.display.set_mode(WINDOW_SIZE)
        pg.display.set_caption(caption)
        return opened

    window = _cpu_window() if presenter is None else None
    clock = pg.time.Clock()
    render_label = label_font(24)

    rows: list[dict[str, Any]] = []
    detected_kind = args.renderer_kind
    world_ids: list[str] = []

    try:
        for run_id in range(1, runs + 1):
            session = new_session(
                presenter,
                getattr(args, "present", "auto"),
                width=args.width,
                height=args.height,
                out_dir=out_dir,
                telemetry=True,
                protocol=protocol,
                transport=transport,
                compositor=compositor,
                skip_hidden_render=skip_hidden_render,
                debug_barcode=debug_barcode,
                request_depth=occlusion,
                near_m=getattr(args, "near_m", None),
                far_m=getattr(args, "far_m", None),
                scene_variant=str(getattr(args, "scene_variant", "")),
                exit_clip=bool(getattr(args, "exit_clip", False)),
                **pair,
            )
            world_ids = session.world_ids
            try:
                if presenter is not None and session.presenter is None:
                    presenter, compositor, window = None, "cpu", _cpu_window()
                if presenter is not None and run_id == 1:
                    print(f"[relay] Presenting from the GPU: {presenter.describe()}")
                    if args.uncapped and presenter.swap_interval != 0:
                        print(
                            "[relay] WARNING: vsync may be in effect, so --uncapped times may be capped",
                            file=sys.stderr,
                        )
                notes = ("uncapped;" if args.uncapped else "") + (
                    f"present={'cpu' if presenter is None else 'gpu'}"
                )
                if run_id == 1:
                    _report_occlusion_off(session)
                session.launch(args.godot, command_vars=_command_vars(args))
                if presenter is not None:
                    presenter.show()
                detected_kind, _ = detect_renderer_kind(out_dir, args.renderer_kind, session.world_ids)

                # Build full deterministic frame sequence: warmup + 3 regimes
                schedule: list[tuple[str, int, Player]] = []
                for i in range(warmup_frames):
                    schedule.append(("partial", 1, Player(x=0.0, z=4.3, yaw=0.0, side=0)))
                for seg in ("hidden", "partial", "fullscreen"):
                    for pose in _bench_segment_poses(seg, seg_frames):
                        schedule.append((seg, 0, pose))

                for idx, (segment, is_warmup, at) in enumerate(schedule):
                    pose = session.new_player(session.world_ids[at.side], x=at.x, z=at.z, yaw=at.yaw)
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

                    hud = f"RUN {run_id}/{runs}  {segment.upper()}  {resolution}  [{detected_kind}]"
                    # Ends when the GPU is done, so a frame cannot hide its cost in the next one.
                    show_frame(
                        session, surf, window, render_label, [((16, 16), hud)], wait_complete=True
                    )
                    t_end = time.perf_counter_ns()

                    upload_scale_ms = m["surf_ms"] + m["scale_ms"]
                    present_ms = m["present_ms"] + m["gpu_wait_ms"]
                    e2e_frame_ms = (t_end - m["t_frame_start_ns"]) / 1e6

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
                            "release_wait_ms": f"{m['release_wait_ms']:.4f}",
                            "dispatch_ms": f"{m['dispatch_ms']:.4f}",
                            **{
                                f"{w}_{stage}": f"{adapter_tel.get(w, {}).get(stage, 0.0):.4f}"
                                for w in session.world_ids
                                for stage in _ADAPTER_STAGES
                            },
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
                            "notes": f"{notes};occlusion={_occlusion_note(session)}",
                        }
                    )
            finally:
                session.close()
    finally:
        if presenter is not None:
            presenter.close()
        pg.quit()

    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=bench_columns(world_ids))
        writer.writeheader()
        writer.writerows(rows)

    print(
        f"BENCH DONE: wrote {len(rows)} rows ({runs} run(s), {resolution}, renderer_kind={detected_kind}) to {csv_path}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Relay — Cross-game portal runtime")
    parser.add_argument("--godot", default=os.getenv("GODOT", "godot"))
    parser.add_argument(
        "--config",
        default=None,
        metavar="GRAPH.json",
        help="Portal graph with the two worlds and the doorway to run, instead of adapters.json "
        "(v0.2/v1.0)",
    )
    parser.add_argument(
        "--var",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="Value for a {NAME} placeholder in an adapter's command, e.g. the path of its engine (repeatable)",
    )
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--bench", action="store_true")
    parser.add_argument("--smoke", action="store_true", help="Short 10-frame-per-segment CI benchmark smoke run")
    parser.add_argument("--uncapped", action="store_true", help="Skip 60 FPS cap during --bench")
    parser.add_argument("--telemetry", action="store_true", help="Enable v0.1+telemetry reply tokens")
    parser.add_argument(
        "--protocol",
        choices=["v0.1", "v0.2", "v1.0"],
        default=None,
        help="Control wire protocol version (default: v0.2 to play, v0.1 for --check, --bench and --barcode-sweep)",
    )
    parser.add_argument("--transport", choices=["auto", "gpu", "cpu"], default="cpu", help="Frame transport selection")
    parser.add_argument(
        "--compositor",
        choices=["auto", "gpu", "cpu"],
        default=None,
        help="What puts the picture together: gpu, cpu (the reference), or auto, which is gpu and falls back "
        "to cpu with a message (default: auto to play, cpu for --check, --bench and --barcode-sweep, "
        "gpu in every mode with --transport gpu)",
    )
    parser.add_argument(
        "--present",
        choices=["auto", "gpu", "cpu"],
        default="auto",
        help="How the window gets the picture: gpu draws it from the GPU compositor without a CPU "
        "readback, cpu uses the pygame reference path, auto (default) is gpu when the compositor is "
        "on the GPU and falls back to cpu. --check and --barcode-sweep always use surfaces",
    )
    parser.add_argument(
        "--skip-hidden-render",
        action="store_true",
        help="Send skip_render=true on v0.2/v1.0 when aperture_px == 0 (simulation keeps ticking)",
    )
    parser.add_argument(
        "--occlusion",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Let foreground objects hide the doorway, using the active world's depth (v0.2/v1.0; default: "
        "on to play, off for --check, --bench and --barcode-sweep). With --transport gpu the depth stays "
        "on the GPU if the adapter can share it. Otherwise it travels through the CPU, which Relay then says; "
        "--no-occlusion saves that time",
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
        f"{DEFAULT_NEAR_M} with occlusion or --exit-clip, else each world keeps its own)",
    )
    parser.add_argument(
        "--far-m",
        type=float,
        default=None,
        help="Camera far plane of every world in metres (v0.2/v1.0; default: "
        f"{DEFAULT_FAR_M:g} with occlusion or --exit-clip, else each world keeps its own)",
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
    allow_any_text()
    _apply_mode_defaults(args)

    try:
        dump_frame = _parse_dump_frame(args.dump_frame)
    except ValueError as exc:
        parser.error(str(exc))

    if not all("=" in item for item in args.var):
        parser.error("--var takes NAME=VALUE")
    if args.barcode_frames < 0:
        parser.error("--barcode-frames must be >= 0")
    if args.barcode_sweep and args.protocol not in ("v0.2", "v1.0"):
        parser.error("--barcode-sweep requires --protocol v0.2 or v1.0")
    if args.debug_frame_barcode and args.protocol not in ("v0.2", "v1.0"):
        parser.error("--debug-frame-barcode requires --protocol v0.2 or v1.0")
    if args.config and args.protocol == "v0.1":
        parser.error("--config requires --protocol v0.2 or v1.0")
    try:
        pair = _apply_pair(args)
        worlds = {c["id"]: WorldInfo.from_config(c) for c in pair.get("adapters", ADAPTERS)}
        projection = ProjectionRange.resolve(
            args.near_m, args.far_m, args.occlusion or args.exit_clip
        )
    except (OSError, ValueError, ProtocolError) as exc:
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

    if args.present == "gpu":
        if args.compositor == "cpu":
            parser.error("--present gpu requires --compositor gpu or auto")
        if not args.bench and (args.check or args.barcode_sweep):
            parser.error("--present gpu does not apply to --check or --barcode-sweep")

    if args.bench:
        if not args.out_dir:
            args.out_dir = "artifacts/phase1"
        try:
            run_benchmark(args, pair)
        except SetupError as exc:
            parser.error(str(exc))
        except PresentError as exc:
            parser.exit(1, f"--present gpu: {exc}\n")
        except (ProtocolError, AdapterFailure) as exc:
            parser.exit(1, f"[relay] Session ended: {exc}\n")
        return

    out_dir = Path(args.out_dir) if args.out_dir else None
    debug_barcode = bool(args.debug_frame_barcode or args.barcode_sweep)
    presenter = None
    if not (args.check or args.barcode_sweep):
        try:
            # vsync smooths the 60 fps clock that play() keeps in any case.
            presenter = open_presenter(
                args.present, args.compositor, caption=play_caption(worlds), vsync=not args.uncapped
            )
        except PresentError as exc:
            parser.exit(1, f"--present gpu: {exc}\n")
    try:
        session = new_session(
            presenter,
            args.present,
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
            **pair,
        )
    except SetupError as exc:
        if presenter is not None:
            presenter.close()
        parser.error(str(exc))
    except PresentError as exc:
        parser.exit(1, f"--present gpu: {exc}\n")
    presenter = session.presenter
    if presenter is not None:
        print(f"[relay] Presenting from the GPU: {presenter.describe()}")
    _report_occlusion_off(session)
    failure = ""
    try:
        session.launch(args.godot, command_vars=_command_vars(args))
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
    except (ProtocolError, AdapterFailure, PresentError) as exc:
        # An adapter or the window failed, not this program: the message helps, a traceback does not.
        failure = f"[relay] Session ended: {exc}\n"
    finally:
        session.close()
        if presenter is not None:
            presenter.close()
        pg.quit()
    if failure:
        parser.exit(1, failure)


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
    "bench_columns",
    "detect_renderer_kind",
    "load_pair",
    "write_host_metadata",
    "label_font",
    "open_presenter",
    "show_frame",
    "play",
    "check",
    "run_barcode_sweep",
    "run_benchmark",
    "main",
]


if __name__ == "__main__":
    main()
