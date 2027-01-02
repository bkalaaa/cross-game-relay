"""Verify the Unity world Vespera on a Windows GPU (ROADMAP W4A.3) and write report.json and report.md.

Run it through ``.\\run-local-windows.bat -VerifyUnity`` after ``-BuildUnity``. It runs every conformance check
on the built player, then round trips with Sol and with Lune with occlusion and exit clipping, and then measures
frame times with the GPU compositor, because the CPU one takes most of a frame and hides everything else.

If the player was built with the GPU plugin, the same follows with ``--transport gpu``, where both worlds must share
colour and depth in every frame. So do a comparison with the pictures of the CPU path, a search for late and torn
frames under a moving camera, and a soak of handles, memory and video memory. Sol needs its own extension for this
(``-BuildGdext``). Without the plugin these gates do not run, and the result says so.

Last come the round trip of Sol with Lune from its own file, and for each Unity pair the picture checks of
``-VerifyPhase3`` and a walk through the doorway in both directions, also with Vespera's doorway in a side wall.
They use the GPU transport if the player has the plugin, and else the CPU transport.

Nothing in the reports identifies the computer's user.

``--rehearse MANIFEST`` runs the same steps on any system with another adapter in Vespera's place. That tests this
program, and is no evidence about Unity.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Iterator

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from relay.console import allow_any_text
from relay.session.handshake import join_variants
from tools._phase3_checks import (
    PICTURE_VARIANTS, SIM_TIME_S, check_exit_clip, check_occlusion, check_seam, check_shared_depth, check_walk, picture,
    reference_scenes,
)
from tools._verify_common import (
    git_label, git_state, open_window, parity_poses, percentile, present_step, quick_edit_off, require_peers_active,
    run_soak, soak_markdown,
)
from tools.analytic_depth import PILLAR_VARIANT
from tools.relay_conformance import _print_table, asked_but_not_run, run_conformance
from tools.verify_phase2_step2b_win32 import _adapters_with_windows_gpu_args, _default_gdext_dll, _force_cpu_env
from tools.verify_phase3_win32 import (
    MAX_PROBLEMS_SHOWN, WRONG_PICTURE, _require_shared_depth, player_at_doorway, save_wrong_pictures,
)

PROJECT = REPO_ROOT / "adapters" / "unity"
MANIFEST = PROJECT / "adapter.json"
PAIRS = {"sol": ("sun", "Sol"), "lune": ("moon", "Lune")}
SOL_LUNE, SIDE = "sol_lune", "side"
GRAPHS = {
    "sol": "pair_sol_vespera.json", "lune": "pair_lune_vespera.json", SOL_LUNE: "pair_sol_lune.json",
    SIDE: "doorway_90.json",  # With Vespera in Sol's place.
}
# The pairs of the picture and walk gates.
PICTURE_PAIRS = {"sol": "with Sol", "lune": "with Lune", SIDE: "with Lune, doorway in a side wall"}
ROUND_TRIP = ["--protocol", "v1.0", "--occlusion", "--exit-clip"]
SOFTWARE_RENDERERS = ("llvmpipe", "swiftshader", "basic render", "softpipe", "warp", "gdi generic")
RUN_TIMEOUT_S = 600
SIZE = (640, 360)
BUILD_GDEXT = "Build Sol's extension with .\\run-local-windows.bat -BuildGdext"


Gate = tuple[str, Callable[[], dict[str, Any]]]


def without_names(text: str) -> str:
    """Replace the user's home folder, whose name is usually the user's own. JSON doubles its backslashes."""
    parts = [re.escape(part) for part in re.split(r"[\\/]", str(Path.home()))]
    return re.sub(r"[\\/]+".join(parts) + r"(?![\w-])", "~", text, flags=re.IGNORECASE)


def source_hash(project: Path) -> str:
    """A hash of everything that goes into the player, the same as Get-SourceHash of build_win64.ps1."""
    files = {"build_win64.ps1", "Packages/manifest.json", "ProjectSettings/ProjectVersion.txt"}
    files.add("../../sdk/adapter_template/relay_interop.h")  # The plugin includes it.
    files |= {
        path.relative_to(project).as_posix()
        for path in (project / "Assets").rglob("*")
        if path.is_file() and not path.name.startswith("Generated.unity")
    }
    files |= {f"native/{path.name}" for path in (project / "native").iterdir() if path.is_file()}
    lines = ""
    for name in sorted(files):
        content = (project / name).read_bytes().replace(b"\r\n", b"\n")
        lines += f"{name} {hashlib.sha256(content).digest().hex('-').upper()}\n"
    return hashlib.sha256(lines.encode()).hexdigest()


def read_build(project: Path) -> dict[str, Any]:
    """What build_win64.ps1 wrote about the finished player. Raises ValueError if that is not the one of these sources."""
    command = ".\\run-local-windows.bat -BuildUnity"
    if not (project / "build" / "win64" / "Vespera.exe").is_file():
        raise ValueError(f"Vespera is not built. Run {command} first.")
    try:
        build = json.loads((project / "build" / "build.json").read_text(encoding="utf-8-sig"))
        source = build["source"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"The last build of Vespera did not finish. Build again with {command}") from exc
    if source != source_hash(project):
        raise ValueError(f"The sources of Vespera changed after it was built. Build again with {command}")
    return build


def renderer_label(names: dict[str, str]) -> str:
    """[HW: ...] only if every world named a renderer and none of them is a software renderer."""
    shown = ", ".join(sorted(set(names.values()))) or "unknown"
    if not names or "unknown" in names.values():
        return f"[UNKNOWN RENDERER: {shown}]"
    software = any(word in name.lower() for name in names.values() for word in SOFTWARE_RENDERERS)
    return f"[{'SW' if software else 'HW'}: {shown}]"


def read_meta(out_dir: Path) -> dict[str, dict[str, Any]]:
    """What each world wrote about its engine and renderer, newest first."""
    found: dict[str, dict[str, Any]] = {}
    for path in sorted(out_dir.rglob("env_*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        world = path.stem[len("env_") :]
        if world != "host" and world not in found:
            with contextlib.suppress(OSError, ValueError):
                found[world] = json.loads(path.read_text(encoding="utf-8-sig"))
    return found


def outcome(problems: list[str], metrics: dict[str, dict[str, Any]], note: str) -> dict[str, Any]:
    """The result of a gate that made several checks, with the first problems in its summary."""
    shown = [f"FAILED {problem}" for problem in problems[:MAX_PROBLEMS_SHOWN]]
    if len(problems) > len(shown):
        shown.append(f"{len(problems) - len(shown)} more in report.json")
    parts = [
        f"{check}: " + ", ".join(f"{k}={v:.4g}" if isinstance(v, float) else f"{k}={v}" for k, v in found.items())
        for check, found in metrics.items()
    ]
    return {
        "passed": not problems, "summary": "; ".join([*shown, note, *parts]), "metrics": metrics, "problems": problems,
    }


def frame_stats(path: Path, transport: str = "cpu") -> dict[str, Any]:
    """Percentiles in milliseconds over the measured rows of a bench_frames.csv made with the GPU compositor.

    On the GPU transport no picture and no depth may have come over the socket.
    """
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = [row for row in csv.DictReader(file) if row["is_warmup"] == "0"]
    if not rows:
        raise ValueError(f"{path.name} has no measured frames")
    # Only the GPU compositor can present from the GPU.
    if any("present=gpu" not in row["notes"].split(";") for row in rows):
        raise ValueError(f"{path.name} was not measured with the GPU compositor")
    if transport == "gpu" and any(int(row["bytes_rx_total"]) for row in rows):
        raise ValueError(f"{path.name} has frames whose picture or depth was not shared on the GPU")
    wanted = {
        "frame": "e2e_frame_ms", "vespera_render": "vespera_render_ms", "vespera_readback": "vespera_readback_ms",
    }
    stats: dict[str, Any] = {"frames": len(rows)}
    for name, column in wanted.items():
        values = [float(row[column]) for row in rows if row.get(column)]
        stats[name] = {f"p{p}": round(percentile(values, p), 2) for p in (50, 95, 99)} if values else None
    return stats


class Runner:
    """The gates. ``relay`` is relay.py as a module, and ``gpu`` whether the player has the plugin."""

    def __init__(self, args: argparse.Namespace, manifest: Path, graphs: Path, relay: Any, gpu: bool) -> None:
        self.args, self.manifest, self.out = args, manifest, args.out_dir
        self.graphs, self.relay, self.gpu = graphs, relay, gpu
        self.transport = "gpu" if gpu else "cpu"  # Of the gates that run with and without the plugin.

    def graph(self, pair: str) -> Path:
        """The pair's graph; a rehearsal needs a copy that names the other adapter."""
        source = REPO_ROOT / "configs" / GRAPHS[pair]
        if pair == SOL_LUNE or (pair != SIDE and self.manifest == MANIFEST):
            return source
        text = source.read_text(encoding="utf-8")
        graph = json.loads(text.replace('"sun"', '"vespera"') if pair == SIDE else text)
        for world in graph["worlds"]:
            world.pop("manifest_path", None)  # A copy lies elsewhere; the host finds its own worlds by name.
        next(w for w in graph["worlds"] if w["world_id"] == "vespera")["manifest_path"] = str(self.manifest)
        target = self.graphs / source.name
        target.write_text(json.dumps(graph), encoding="utf-8")
        return target

    def run_relay(self, pair: str, folder: str, *options: str) -> str:
        command = [
            sys.executable, str(REPO_ROOT / "relay.py"), "--config", str(self.graph(pair)), *ROUND_TRIP, *options,
            "--godot", self.args.godot, "--out-dir", str(self.out / folder),
        ]
        run = subprocess.run(
            command, cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=RUN_TIMEOUT_S,
        )
        (self.out / folder).mkdir(parents=True, exist_ok=True)
        (self.out / folder / "output.txt").write_text(without_names(run.stdout + run.stderr), encoding="utf-8")
        if run.returncode:
            last = [line for line in (run.stdout + run.stderr).splitlines() if line.strip()][-4:]
            raise RuntimeError(f"relay.py ended with code {run.returncode}: {' / '.join(last) or 'no output'}")
        return run.stdout

    def conformance(self) -> dict[str, Any]:
        report = run_conformance(self.manifest, out_dir=(self.out / "conformance").resolve())
        table = io.StringIO()
        with contextlib.redirect_stdout(table):
            _print_table(report)
        print(without_names(table.getvalue()), end="", flush=True)
        checks = report["checks"]
        bad = [name for name, entry in checks.items() if not entry["passed"]]
        # With the plugin shared depth must have been checked too.
        open_ones = report["unverified"] + asked_but_not_run(report, all_checks=not self.gpu)
        if bad or open_ones:
            detail = "; ".join(f"{name}: {checks[name]['detail']}" for name in [*bad, *open_ones])
            raise RuntimeError(f"failed: {detail or 'none'}; not verified: {', '.join(open_ones) or 'none'}")
        idle = report["not_run"]  # Shared depth, which needs a GPU path.
        summary = f"{len(set(checks) - set(idle))} checks passed and verified"
        return {"summary": summary + (f"; not run: {', '.join(idle)}" if idle else "")}

    def round_trip(self, pair: str) -> dict[str, Any]:
        lines = self.run_relay(pair, f"check_{pair}", "--check").splitlines()
        passed = next((line for line in lines if line.startswith("PASS")), "")
        # Both must name the second world, or the run passed without the feature.
        used = [line for line in lines if line.startswith(("Foreground occlusion", "Exit clipping"))]
        world = "moon" if pair == SOL_LUNE else "vespera"
        if not passed or len(used) != 2 or not all(f"'{world}'" in line for line in used):
            raise RuntimeError(f"occlusion or exit clipping was not used in {world}: {' / '.join(lines[-4:])}")
        return {"summary": "; ".join([passed, *used])}

    def frame_times(self, transport: str) -> dict[str, Any]:
        per_part = max(1, self.args.bench_frames // 3)
        results = {}
        window = ""
        for size in self.args.resolutions:
            width, height = size.split("x")
            folder = f"bench_{transport}_{size}"
            (self.out / folder / "bench_frames.csv").unlink(missing_ok=True)  # Never read an earlier run.
            output = self.run_relay(
                "sol", folder, "--transport", transport, "--compositor", "gpu", "--present", "gpu", "--bench",
                "--uncapped", "--runs", "1", "--warmup", "50", "--frames-per-segment", str(per_part),
                "--width", width, "--height", height,
            )
            results[size] = frame_stats(self.out / folder / "bench_frames.csv", transport)
            shown = "[relay] Presenting from the GPU: "
            window = next(line.removeprefix(shown) for line in output.splitlines() if line.startswith(shown))
        parts = [
            f"{size}: frame p50 {s['frame']['p50']} ms, p99 {s['frame']['p99']} ms" for size, s in results.items()
        ]
        return {
            "summary": "; ".join(["GPU compositor", *parts]), "compositor": "gpu", "transport": transport,
            "window": window, "resolutions": results,
        }

    @contextlib.contextmanager
    def session(
        self, pair: str, folder: str, size: tuple[int, int] = SIZE, *, transport: str = "gpu", window: bool = False,
        variant: str = "", gpu_args: bool = False,
    ) -> Iterator[Any]:
        """A session with occlusion and exit clipping. On the GPU transport both worlds must share every frame.

        ``gpu_args`` gives the worlds the arguments of their GPU path on the CPU transport too, as -VerifyPhase2 does.
        """
        needs_gdext = pair in ("sol", SOL_LUNE) and transport == "gpu"
        if needs_gdext and sys.platform == "win32" and not _default_gdext_dll().is_file():
            raise RuntimeError(f"Sol cannot share textures. {BUILD_GDEXT}")
        graph = self.relay.load_pair(self.graph(pair))
        graph["scene_variant"] = join_variants(graph["scene_variant"], variant)
        force_cpu = gpu_args and transport == "cpu"
        if force_cpu:
            graph["adapters"] = _adapters_with_windows_gpu_args(graph["adapters"])
        said = io.StringIO()
        try:
            with (
                contextlib.redirect_stderr(said),
                _force_cpu_env(force_cpu),
                open_window(self.relay) if window else contextlib.nullcontext() as presenter,
            ):
                session = self.relay.Session(
                    width=size[0], height=size[1], out_dir=self.out / folder, telemetry=True, protocol="v1.0",
                    transport=transport, compositor="gpu", request_depth=True, exit_clip=True, presenter=presenter,
                    **graph,
                )
                try:
                    session.launch(godot=self.args.godot)
                    if presenter is not None:
                        presenter.show()
                    if transport == "gpu":
                        _require_shared_depth(session, folder, {"request_depth": True})
                    yield session
                    require_peers_active(session, folder)
                    if transport == "gpu":
                        _require_shared_depth(session, folder, {"request_depth": True}, used=True)
                finally:
                    session.close()
        except Exception as exc:
            # The reasons that the worlds gave are in the host's messages and in what Vespera wrote about its engine.
            notes = [line for line in said.getvalue().splitlines() if line.strip()][-4:]
            if pair != SOL_LUNE:
                vespera = read_meta(self.out / folder).get("vespera", {}).get("gpu_path", "unknown")
                notes.append(f"GPU path of vespera: {vespera}")
            exc.args = (" / ".join([str(exc), *notes]),)
            if needs_gdext:
                exc.args = (f"{exc}. If Sol did not share its textures: {BUILD_GDEXT}",)
            raise
        finally:
            (self.out / folder).mkdir(parents=True, exist_ok=True)
            (self.out / folder / "errors.txt").write_text(without_names(said.getvalue()), encoding="utf-8")

    def gpu_round_trip(self, pair: str) -> dict[str, Any]:
        import pygame as pg

        folder = f"gpu_check_{pair}"
        pg.display.init()
        pg.font.init()
        said = io.StringIO()
        try:
            with self.session(pair, folder) as session, contextlib.redirect_stdout(said):
                self.relay.check(session, out_dir=self.out / folder)
                answers = {
                    world: {how: n for (w, how), n in session.depth_answers.items() if w == world}
                    for world in session.world_ids
                }
                received = session.last_metrics["bytes_rx_total"]
        finally:
            pg.display.quit()  # Nobody handles this window's events any more, so it would hang.
        if received or any(set(how) != {"shared"} for how in answers.values()):
            raise RuntimeError(f"not every frame was shared on the GPU: depth {answers}, {received} bytes over TCP")
        passed = next(line for line in said.getvalue().splitlines() if line.startswith("PASS"))
        return {"summary": f"{passed}; frames with shared colour and depth {answers}"}

    def parity(self, pair: str = "lune") -> dict[str, Any]:
        """The same views on both transports. Lune draws them with the same renderer on both, and so does Vespera.

        Sol would use another one on the CPU transport, so it gets the arguments of its GPU path there too.
        """
        import pygame as pg

        from tests.diff_frames import compare_arrays

        shots: dict[str, dict[str, Any]] = {}
        backends: dict[str, str] = {}
        for transport in ("cpu", "gpu"):
            folder = f"parity_{pair}_{transport}"
            with self.session(pair, folder, transport=transport, gpu_args=pair == "sol") as session:
                player = player_at_doorway(session)
                poses = [*parity_poses(player), ("vespera_room", player(z=3.0, yaw=2.6, side=1))]
                for _ in range(2):
                    session.frame(poses[0][1], 0.5)
                shots[transport] = {}
                for name, pose in poses:
                    shown = session.frame(pose, 1.0)
                    pg.image.save(shown, str(self.out / folder / f"{name}.png"))
                    shots[transport][name] = picture(shown)
            if pair == "sol":
                backends[transport] = read_meta(self.out / folder).get("sun", {}).get("rendering_method", "unknown")
        if len(set(backends.values())) > 1 or "unknown" in backends.values():
            raise RuntimeError(f"Sol did not use the same renderer on both transports: {backends}")
        diffs = {name: compare_arrays(want, shots["gpu"][name]) for name, want in shots["cpu"].items()}
        bad = [name for name, diff in diffs.items() if not diff["passed"]]
        return {
            "passed": not bad,
            "summary": (
                (f"different in {', '.join(bad)}; " if bad else "")
                + f"{len(diffs)} views, worst mean difference {max(d['mae'] for d in diffs.values()):.3f} of 255, "
                f"worst p99 {max(d['p99'] for d in diffs.values()):.3f}"
            ),
        }

    def late_or_torn(self) -> dict[str, Any]:
        problems, parts = [], []
        for size in self.args.resolutions:
            width, height = map(int, size.split("x"))
            with self.session("sol", f"gpu_frames_{size}", (width, height), window=True, variant=PILLAR_VARIANT) as session:
                found, metrics = check_shared_depth(
                    session, step=lambda p, i, session=session: present_step(session, p, SIM_TIME_S, i)
                )
            problems += [f"{size}: {problem}" for problem in found]
            parts.append(f"{size}: " + ", ".join(f"{k}={v:.4g}" for k, v in metrics.items()))
        return {"passed": not problems, "summary": "; ".join([*problems[:3], *parts])}

    def soak(self) -> dict[str, Any]:
        with self.session("sol", "gpu_soak", window=True) as session:
            return run_soak(
                session, player_at_doorway(session), spec_id="gpu_soak", name="GPU soak", frames=self.args.soak_frames
            )

    def sol_lune(self) -> dict[str, Any]:
        result = self.gpu_round_trip(SOL_LUNE) if self.gpu else self.round_trip(SOL_LUNE)
        return {**result, "summary": f"{self.transport.upper()} transport; {result['summary']}"}

    def _pictures(self, pair: str, folder: str, checks: dict[str, Callable[[Any, dict[str, Any]], Any]]) -> dict[str, Any]:
        """Run checks that return (problems, metrics) in one session with both test variants."""
        problems, metrics, wrong = [], {}, {}
        with self.session(pair, folder, SIZE, transport=self.transport, variant=PICTURE_VARIANTS) as session:
            for name, check in checks.items():
                found, metrics[name] = check(session, wrong)
                problems += [f"{name}: {problem}" for problem in found]
        save_wrong_pictures(self.out / folder, wrong)
        return outcome(problems, metrics, f"{self.transport.upper()} transport")

    def pictures(self, pair: str) -> dict[str, Any]:
        """Seen from both worlds: what hides the doorway, and what shows through it."""
        return self._pictures(pair, f"pictures_{pair}", {
            "occlusion": lambda session, wrong: check_occlusion(session, reference_scenes(session), wrong=wrong),
            "exit clipping": lambda session, wrong: check_exit_clip(session, reference_scenes(session), wrong=wrong),
        })

    def walk(self, pair: str) -> dict[str, Any]:
        """Through the doorway and back again, and no seam in it."""
        return self._pictures(pair, f"walk_{pair}", {
            "walk": lambda session, wrong: check_walk(session, wrong=wrong),
            "seam": lambda session, _wrong: check_seam(session),
        })

    def gates(self) -> tuple[list[Gate], list[Gate], list[Gate]]:
        """The gates of the CPU path, those that need the plugin, and those that use it if it is there."""
        cpu = [("Conformance, all checks", self.conformance)]
        gpu = []
        for pair, (_world, name) in PAIRS.items():
            title = f"Round trip with {name}, occlusion and exit clipping"
            cpu.append((title, lambda pair=pair: self.round_trip(pair)))
            gpu.append((f"GPU path: {title}", lambda pair=pair: self.gpu_round_trip(pair)))
        cpu.append(("Frame times with Sol", lambda: self.frame_times("cpu")))
        gpu += [
            ("GPU path: same pictures as the CPU path", self.parity),
            ("GPU path: no late or torn frames, shared depth right", self.late_or_torn),
            (f"GPU path: {self.args.soak_frames} frames without leaks", self.soak),
            ("GPU path: Frame times with Sol", lambda: self.frame_times("gpu")),
            ("GPU path: same pictures as the CPU path, with Sol", lambda: self.parity("sol")),
        ]
        either = [("Round trip of Sol with Lune, occlusion and exit clipping", self.sol_lune)]
        for pair, name in PICTURE_PAIRS.items():
            either += [
                (f"Pictures {name}: occlusion and exit clipping", lambda pair=pair: self.pictures(pair)),
                (f"Walk {name}: forwards, backwards and diagonally", lambda pair=pair: self.walk(pair)),
            ]
        return cpu, gpu, either


def overall(report: dict[str, Any]) -> str:
    """CPU ONLY means that the CPU path passed, and that nothing is known about the GPU path."""
    if not report["complete"] or not all(gate["passed"] for gate in report["gates"] if not gate.get("not_run")):
        return "FAIL"
    return "CPU ONLY, the GPU path was not checked" if any(gate.get("not_run") for gate in report["gates"]) else "PASS"


def status(gate: dict[str, Any]) -> str:
    return "NOT RUN" if gate.get("not_run") else "PASS" if gate["passed"] else "FAIL"


def markdown(report: dict[str, Any]) -> str:
    unity, build = report["unity"], report["build"]
    lines = [
        f"# Relay Unity verification {report['provenance']}", "",
        f"**Overall: {overall(report)}**", "",
        f"- Commit: {git_label(report['git'])}",
        f"- Build: {build.get('built_with', 'unknown')}; sources {build.get('source', 'unknown')[:12]}",
        f"- Engine: {unity.get('engine', 'unknown')} {unity.get('engine_version', '')}".rstrip(),
        f"- Graphics API: {unity.get('graphics_api', 'unknown')} ({unity.get('video_adapter_api_version', 'unknown')})",
        f"- Renderer: {unity.get('video_adapter_name', 'unknown')}",
        f"- Colour space {unity.get('color_space', 'unknown')}, batch mode {unity.get('batch_mode', 'unknown')}, "
        f"threading {unity.get('graphics_jobs', 'unknown')}, readback {unity.get('readback', 'unknown')}",
        f"- GPU plugin: {'built in' if build.get('gpu_plugin') else 'not built in'}; GPU path {unity.get('gpu_path', 'unknown')}",
        "- Transport: CPU (RGB8 and depth over TCP), except in the gates of the GPU path and where a gate names it", "",
        "| Gate | Result | Detail |", "| :--- | :--- | :--- |",
    ]
    for gate in report["gates"]:
        detail = gate["summary"].replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {gate['name']} | {status(gate)} | {detail} |")
    for gate in report["gates"]:
        if not gate.get("resolutions"):
            continue
        lines += [
            "", f"## Frame times with Sol, {gate['transport'].upper()} transport (ms, information only)", "",
            f"Host: GPU compositor, {gate['window']}. `frame` ends when the picture is in the window and the GPU is done.",
            "",
            "| Size | Frames | What | p50 | p95 | p99 |", "| :--- | ---: | :--- | ---: | ---: | ---: |",
        ]
        for size, stats in gate["resolutions"].items():
            for name in ("frame", "vespera_render", "vespera_readback"):
                if stats[name]:
                    p = stats[name]
                    label = name.replace("_", " ")
                    lines.append(f"| {size} | {stats['frames']} | {label} | {p['p50']} | {p['p95']} | {p['p99']} |")
    lines += ["", *soak_markdown(report["gates"])]
    return "\n".join(lines).rstrip() + "\n"


def write_reports(out_dir: Path, report: dict[str, Any]) -> None:
    (out_dir / "report.json").write_text(without_names(json.dumps(report, indent=2)) + "\n", encoding="utf-8")
    (out_dir / "report.md").write_text(without_names(markdown(report)), encoding="utf-8")


def load_relay() -> Any:
    """relay.py as a module. The package ``relay`` has the same name."""
    spec = importlib.util.spec_from_file_location("relay_root_cli", REPO_ROOT / "relay.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv: list[str] | None = None) -> int:
    default_godot = REPO_ROOT / ".tools" / "windows" / "Godot_v4.8-stable_win64.exe"
    parser = argparse.ArgumentParser(description="Verify the Unity world Vespera on a Windows GPU")
    parser.add_argument("--godot", default=os.environ.get("GODOT", str(default_godot)), help="Path to Godot 4.8")
    parser.add_argument("--out-dir", type=Path, default=Path(tempfile.gettempdir()) / "relay-unity")
    parser.add_argument("--resolutions", default="640x360,1920x1080", help="Comma-separated WxH for the frame times")
    parser.add_argument("--bench-frames", type=int, default=300, help="Measured frames per resolution")
    parser.add_argument("--soak-frames", type=int, default=3000, help="Frames of the GPU path's soak")
    parser.add_argument("--rehearse", type=Path, metavar="MANIFEST", help="Test this program with another adapter")
    args = parser.parse_args(argv)
    build: dict[str, Any] = {}
    args.resolutions = [size.strip().lower() for size in args.resolutions.split(",")]
    for size in args.resolutions:
        if [part.isdigit() and int(part) > 0 for part in size.split("x")] != [True, True]:
            parser.error(f"--resolutions: {size!r} is not WxH")
    if not args.rehearse:
        if sys.platform != "win32":
            print("The Unity verification needs Windows; see --rehearse.", file=sys.stderr)
            return 2
        try:
            build = read_build(PROJECT)
        except ValueError as exc:
            print(f"FAIL: {exc}", file=sys.stderr)
            return 1
    allow_any_text()
    args.out_dir = args.out_dir.resolve()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    # So that nothing of an earlier run is taken for this one's. The pictures only in the folders of the gates.
    wrong = [args.out_dir.glob(f"{gate}_*/{WRONG_PICTURE}*.png") for gate in ("pictures", "walk")]
    for old in [path for found in (args.out_dir.rglob("env_*.json"), *wrong) for path in found]:
        old.unlink()

    report: dict[str, Any] = {
        "provenance": "", "git": git_state(REPO_ROOT), "complete": False, "build": build, "unity": {}, "gates": [],
    }
    print(f"Commit: {git_label(report['git'])}", flush=True)
    has_plugin = bool(build.get("gpu_plugin"))
    with quick_edit_off(), tempfile.TemporaryDirectory() as graphs:
        runner = Runner(args, (args.rehearse or MANIFEST).resolve(), Path(graphs), load_relay(), has_plugin)
        gates, gpu_gates, either = runner.gates()
        skipped = [] if has_plugin else [name for name, _gate in gpu_gates]
        if has_plugin:
            gates += gpu_gates
        gates += either
        try:
            for name, gate in gates:
                start = time.perf_counter()
                print(f"[....] {name}", flush=True)
                try:
                    result = {"passed": True, **gate()}
                except Exception as exc:  # One failed gate must not hide the results of the others.
                    result = {"passed": False, "summary": f"{type(exc).__name__}: {exc}"}
                result = {**result, "name": name, "seconds": round(time.perf_counter() - start, 1)}
                report["gates"].append(result)
                print(without_names(f"[{status(result)}] {name}: {result['summary']}"), flush=True)
            for name in skipped:
                why = "the player was built without the GPU plugin; -BuildUnity says why"
                report["gates"].append({"name": name, "passed": False, "not_run": True, "summary": why})
                print(f"[NOT RUN] {name}: {why}", flush=True)
            report["complete"] = True
        finally:
            # Ctrl+C leaves a report too; it cannot pass without all gates.
            meta = read_meta(args.out_dir)
            report["unity"] = meta.get("vespera", {})
            names = {
                world: str(meta.get(world, {}).get("video_adapter_name") or meta.get(world, {}).get("driver_renderer") or "unknown")
                for world in ("vespera", *(world for world, _name in PAIRS.values()))
            }
            report["renderers"] = names
            report["provenance"] = "[REHEARSAL without Unity]" if args.rehearse else renderer_label(names)
            report["overall"] = overall(report)
            write_reports(args.out_dir, report)
    print(without_names(f"Reports: {args.out_dir / 'report.md'} and report.json in the same folder"))
    print(f"OVERALL: {report['overall']} {report['provenance']}")
    return 1 if report["overall"] == "FAIL" else 0


if __name__ == "__main__":
    raise SystemExit(main())
