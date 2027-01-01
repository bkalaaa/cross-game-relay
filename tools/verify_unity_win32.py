"""Verify the Unity world Vespera on a Windows GPU (ROADMAP W4A.3) and write report.json and report.md.

Run it through ``.\\run-local-windows.bat -VerifyUnity`` after ``-BuildUnity``. It runs every conformance check
on the built player, then round trips with Sol and with Lune with occlusion and exit clipping, and then measures
frame times with the GPU compositor, because the CPU one takes most of a frame and hides everything else. Nothing in
the reports identifies the computer's user.

``--rehearse MANIFEST`` runs the same steps on any system with another adapter in Vespera's place. That tests this
program, and is no evidence about Unity.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from relay.console import allow_any_text
from tools._verify_common import git_label, git_state, percentile, quick_edit_off
from tools.relay_conformance import _print_table, asked_but_not_run, run_conformance

PROJECT = REPO_ROOT / "adapters" / "unity"
MANIFEST = PROJECT / "adapter.json"
PAIRS = {"sol": ("sun", "Sol"), "lune": ("moon", "Lune")}
ROUND_TRIP = ["--protocol", "v1.0", "--occlusion", "--exit-clip"]
SOFTWARE_RENDERERS = ("llvmpipe", "swiftshader", "basic render", "softpipe", "warp", "gdi generic")
RUN_TIMEOUT_S = 600


def without_names(text: str) -> str:
    """Replace the user's home folder, whose name is usually the user's own. JSON doubles its backslashes."""
    parts = [re.escape(part) for part in re.split(r"[\\/]", str(Path.home()))]
    return re.sub(r"[\\/]+".join(parts) + r"(?![\w-])", "~", text, flags=re.IGNORECASE)


def source_hash(project: Path) -> str:
    """A hash of everything that goes into the player, the same as Get-SourceHash of build_win64.ps1."""
    files = {"build_win64.ps1", "Packages/manifest.json", "ProjectSettings/ProjectVersion.txt"}
    files |= {
        path.relative_to(project).as_posix()
        for path in (project / "Assets").rglob("*")
        if path.is_file() and not path.name.startswith("Generated.unity")
    }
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


def frame_stats(path: Path) -> dict[str, Any]:
    """Percentiles in milliseconds over the measured rows of a bench_frames.csv made with the GPU compositor."""
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = [row for row in csv.DictReader(file) if row["is_warmup"] == "0"]
    if not rows:
        raise ValueError(f"{path.name} has no measured frames")
    # Only the GPU compositor can present from the GPU.
    if any("present=gpu" not in row["notes"].split(";") for row in rows):
        raise ValueError(f"{path.name} was not measured with the GPU compositor")
    wanted = {
        "frame": "e2e_frame_ms", "vespera_render": "vespera_render_ms", "vespera_readback": "vespera_readback_ms",
    }
    stats: dict[str, Any] = {"frames": len(rows)}
    for name, column in wanted.items():
        values = [float(row[column]) for row in rows if row.get(column)]
        stats[name] = {f"p{p}": round(percentile(values, p), 2) for p in (50, 95, 99)} if values else None
    return stats


class Runner:
    def __init__(self, args: argparse.Namespace, manifest: Path, graphs: Path) -> None:
        self.args, self.manifest, self.out = args, manifest, args.out_dir
        self.graphs = graphs

    def graph(self, pair: str) -> Path:
        """The pair's graph; a rehearsal needs a copy that names the other adapter."""
        source = REPO_ROOT / "configs" / f"pair_{pair}_vespera.json"
        if self.manifest == MANIFEST:
            return source
        graph = json.loads(source.read_text(encoding="utf-8"))
        next(w for w in graph["worlds"] if w["world_id"] == "vespera")["manifest_path"] = str(self.manifest)
        target = self.graphs / source.name
        target.write_text(json.dumps(graph), encoding="utf-8")
        return target

    def relay(self, pair: str, folder: str, *options: str) -> str:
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
        open_ones = report["unverified"] + asked_but_not_run(report, all_checks=True)
        if bad or open_ones:
            detail = "; ".join(f"{name}: {checks[name]['detail']}" for name in bad)
            raise RuntimeError(f"failed: {detail or 'none'}; not verified: {', '.join(open_ones) or 'none'}")
        idle = report["not_run"]  # Shared depth, which needs a GPU path.
        summary = f"{len(set(checks) - set(idle))} checks passed and verified"
        return {"summary": summary + (f"; not run: {', '.join(idle)}" if idle else "")}

    def round_trip(self, pair: str) -> dict[str, Any]:
        lines = self.relay(pair, f"check_{pair}", "--check").splitlines()
        passed = next((line for line in lines if line.startswith("PASS")), "")
        # Both must name Vespera, or the run passed without the feature.
        used = [line for line in lines if line.startswith(("Foreground occlusion", "Exit clipping"))]
        if not passed or len(used) != 2 or not all("'vespera'" in line for line in used):
            raise RuntimeError(f"occlusion or exit clipping was not used in vespera: {' / '.join(lines[-4:])}")
        return {"summary": "; ".join([passed, *used])}

    def frame_times(self) -> dict[str, Any]:
        per_part = max(1, self.args.bench_frames // 3)
        results = {}
        window = ""
        for size in self.args.resolutions:
            width, height = size.split("x")
            folder = f"bench_{size}"
            (self.out / folder / "bench_frames.csv").unlink(missing_ok=True)  # Never read an earlier run.
            output = self.relay(
                "sol", folder, "--compositor", "gpu", "--present", "gpu", "--bench", "--uncapped", "--runs", "1",
                "--warmup", "50", "--frames-per-segment", str(per_part), "--width", width, "--height", height,
            )
            results[size] = frame_stats(self.out / folder / "bench_frames.csv")
            shown = "[relay] Presenting from the GPU: "
            window = next(line.removeprefix(shown) for line in output.splitlines() if line.startswith(shown))
        parts = [
            f"{size}: frame p50 {s['frame']['p50']} ms, p99 {s['frame']['p99']} ms" for size, s in results.items()
        ]
        return {
            "summary": "; ".join(["GPU compositor", *parts]), "compositor": "gpu", "window": window,
            "resolutions": results,
        }


def markdown(report: dict[str, Any]) -> str:
    unity, build = report["unity"], report["build"]
    lines = [
        f"# Relay Unity verification {report['provenance']}", "",
        f"**Overall: {'PASS' if report['passed'] else 'FAIL'}**", "",
        f"- Commit: {git_label(report['git'])}",
        f"- Build: {build.get('built_with', 'unknown')}; sources {build.get('source', 'unknown')[:12]}",
        f"- Engine: {unity.get('engine', 'unknown')} {unity.get('engine_version', '')}".rstrip(),
        f"- Graphics API: {unity.get('graphics_api', 'unknown')} ({unity.get('video_adapter_api_version', 'unknown')})",
        f"- Renderer: {unity.get('video_adapter_name', 'unknown')}",
        f"- Colour space {unity.get('color_space', 'unknown')}, batch mode {unity.get('batch_mode', 'unknown')}, "
        f"threading {unity.get('graphics_jobs', 'unknown')}, readback {unity.get('readback', 'unknown')}",
        "- Transport: CPU (RGB8 over TCP), depth over TCP", "",
        "| Gate | Result | Detail |", "| :--- | :--- | :--- |",
    ]
    for gate in report["gates"]:
        detail = gate["summary"].replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {gate['name']} | {'PASS' if gate['passed'] else 'FAIL'} | {detail} |")
    for gate in report["gates"]:
        if not gate.get("resolutions"):
            continue
        lines += [
            "", "## Frame times with Sol (ms, information only)", "",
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
    return "\n".join(lines) + "\n"


def write_reports(out_dir: Path, report: dict[str, Any]) -> None:
    (out_dir / "report.json").write_text(without_names(json.dumps(report, indent=2)) + "\n", encoding="utf-8")
    (out_dir / "report.md").write_text(without_names(markdown(report)), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    default_godot = REPO_ROOT / ".tools" / "windows" / "Godot_v4.8-stable_win64.exe"
    parser = argparse.ArgumentParser(description="Verify the Unity world Vespera on a Windows GPU")
    parser.add_argument("--godot", default=os.environ.get("GODOT", str(default_godot)), help="Path to Godot 4.8")
    parser.add_argument("--out-dir", type=Path, default=Path(tempfile.gettempdir()) / "relay-unity")
    parser.add_argument("--resolutions", default="640x360,1920x1080", help="Comma-separated WxH for the frame times")
    parser.add_argument("--bench-frames", type=int, default=300, help="Measured frames per resolution")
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
    for old in args.out_dir.rglob("env_*.json"):  # So that no renderer of an earlier run is reported.
        old.unlink()

    report: dict[str, Any] = {
        "provenance": "", "git": git_state(REPO_ROOT), "passed": False, "build": build, "unity": {}, "gates": [],
    }
    print(f"Commit: {git_label(report['git'])}", flush=True)
    with quick_edit_off(), tempfile.TemporaryDirectory() as graphs:
        runner = Runner(args, (args.rehearse or MANIFEST).resolve(), Path(graphs))
        gates = [("Conformance, all checks", runner.conformance)]
        for pair, (_world, name) in PAIRS.items():
            gates.append(
                (f"Round trip with {name}, occlusion and exit clipping", lambda pair=pair: runner.round_trip(pair))
            )
        gates.append(("Frame times with Sol", runner.frame_times))
        try:
            for name, gate in gates:
                start = time.perf_counter()
                print(f"[....] {name}", flush=True)
                try:
                    result = {"passed": True, **gate()}
                except Exception as exc:  # One failed gate must not hide the results of the others.
                    result = {"passed": False, "summary": f"{type(exc).__name__}: {exc}"}
                result = {"name": name, **result, "seconds": round(time.perf_counter() - start, 1)}
                report["gates"].append(result)
                print(without_names(f"[{'PASS' if result['passed'] else 'FAIL'}] {name}: {result['summary']}"), flush=True)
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
            report["passed"] = len(report["gates"]) == len(gates) and all(g["passed"] for g in report["gates"])
            write_reports(args.out_dir, report)
    print(without_names(f"Reports: {args.out_dir / 'report.md'} and report.json in the same folder"))
    print(f"OVERALL: {'PASS' if report['passed'] else 'FAIL'} {report['provenance']}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
