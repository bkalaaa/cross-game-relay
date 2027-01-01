"""Phase 4A (W4A.3): the Unity adapter, as far as it can be tested without Unity.

The adapter's engine-independent C# runs here under plain .NET with a software renderer in Unity's place
(tests/unity_headless). That covers its protocol client, scene, axes, projection, clip plane and depth conversion.
It does not cover Unity: shaders, render targets, readback, batch mode and the player build need the Windows runner.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from tests.test_phase3_occlusion import _find_godot
from tools import verify_unity_win32 as verify
from tools.check_adapters import find_adapters
from tools.relay_conformance import asked_but_not_run, run_conformance

_ROOT = Path(__file__).resolve().parents[1]
_UNITY = _ROOT / "adapters" / "unity"
_HEADLESS = _ROOT / "tests" / "unity_headless"
_DOTNET = shutil.which("dotnet")
_POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")


def _manifest() -> dict[str, Any]:
    return json.loads((_UNITY / "adapter.json").read_text(encoding="utf-8"))


def _source(name: str) -> str:
    return (_UNITY / "Assets" / "Relay" / name).read_text(encoding="utf-8")


def _project_files() -> list[Path]:
    """The adapter's files without what a build or an opened Editor leaves behind."""
    made = {"build", "Library", "Temp", "Logs", "obj", "UserSettings"}
    return [
        path
        for path in sorted(_UNITY.rglob("*"))
        if path.is_file() and path.relative_to(_UNITY).parts[0] not in made and "Generated.unity" not in path.name
    ]


class ProjectTests(unittest.TestCase):
    def test_only_small_text_files(self) -> None:
        for path in _project_files():
            if path.parent.name == "ProjectSettings" and path.name != "ProjectVersion.txt":
                continue  # Written by an Editor that opened the project here; ignored by git.
            with self.subTest(path.name):
                self.assertLess(path.stat().st_size, 64 * 1024)
                path.read_text(encoding="utf-8")

    def test_every_asset_has_a_meta_file_with_its_own_guid(self) -> None:
        guids = []
        for path in sorted((_UNITY / "Assets").rglob("*")):
            if path.suffix == ".meta":
                self.assertTrue(path.with_suffix("").exists(), f"{path.name} belongs to nothing")
            elif "Generated.unity" not in path.name:
                meta = Path(f"{path}.meta").read_text(encoding="utf-8")
                guids.append(re.search(r"^guid: ([0-9a-f]{32})$", meta, re.MULTILINE).group(1))
        self.assertGreater(len(guids), 15)
        self.assertEqual(len(set(guids)), len(guids))

    def test_needs_nothing_from_a_package_server(self) -> None:
        packages = json.loads((_UNITY / "Packages" / "manifest.json").read_text(encoding="utf-8"))
        for name, version in packages["dependencies"].items():
            self.assertRegex(name, r"^com\.unity\.modules\.")  # Parts of every Editor.
            self.assertEqual(version, "1.0.0")

    def test_core_needs_no_engine(self) -> None:
        for path in (_UNITY / "Assets" / "Relay" / "Core").glob("*.cs"):
            self.assertNotIn("UnityEngine", path.read_text(encoding="utf-8"), path.name)

    def test_declares_the_platforms_of_its_manifest(self) -> None:
        # The conformance check compares the rest of the capabilities, which come from the shared C#.
        self.assertEqual(_manifest()["platforms"], ["windows"])
        self.assertIn('Platforms { get; } = { "windows" };', _source("Player/UnityRenderer.cs"))

    def test_build_finds_every_shader(self) -> None:
        shaders = {path.stem for path in (_UNITY / "Assets" / "Relay" / "Resources" / "Relay").glob("*.shader")}
        used = set(re.findall(r'FindShader\("(\w+)"\)', _source("Player/SceneView.cs") + _source("Player/UnityRenderer.cs")))
        self.assertEqual(used, shaders)
        self.assertIn(f"shaders.Length != {len(shaders)}", _source("Editor/RelayBuild.cs"))

    def test_skipped_where_it_is_not_built(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "environments").mkdir()
            (root / "environments" / "engines.json").write_text("{}", encoding="utf-8")
            (root / "adapters" / "unity").mkdir(parents=True)
            shutil.copy(_UNITY / "adapter.json", root / "adapters" / "unity")
            for platform, reason in (("linux", "windows only"), ("windows", "not built")):
                (adapter,) = find_adapters(root, platform)
                self.assertEqual(adapter.id, "vespera")
                self.assertIn(reason, adapter.skip)
            player = root / "adapters" / "unity" / "build" / "win64" / "Vespera.exe"
            player.parent.mkdir(parents=True)
            player.touch()
            self.assertEqual(find_adapters(root, "windows")[0].skip, "")

    def test_host_and_other_worlds_do_not_know_it(self) -> None:
        files = [_ROOT / "relay.py", _ROOT / "moon.py", _ROOT / "adapters.json"]
        files += [p for folder in ("relay", "sun") for p in (_ROOT / folder).rglob("*") if p.suffix in (".py", ".gd", ".frag", ".vert")]
        for path in files:
            self.assertNotRegex(path.read_text(encoding="utf-8"), re.compile("vespera|unity", re.IGNORECASE), path.name)

    def test_graphs(self) -> None:
        for name, other in (("sol", "sun"), ("lune", "moon")):
            graph = json.loads((_ROOT / "configs" / f"pair_{name}_vespera.json").read_text(encoding="utf-8"))
            self.assertEqual([world["world_id"] for world in graph["worlds"]], [other, "vespera"])


@unittest.skipUnless(_DOTNET, "the .NET SDK is not installed")
class HeadlessTests(unittest.TestCase):
    """The adapter's own C# with a software renderer instead of Unity."""

    @classmethod
    def setUpClass(cls) -> None:
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        cls.dll = cls.folder / "bin" / "unity_headless.dll"
        cls.env = {**os.environ, "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1"}
        build = subprocess.run(
            [
                _DOTNET, "build", str(_HEADLESS / "unity_headless.csproj"), "-c", "Release", "-o", str(cls.dll.parent),
                f"-p:BaseIntermediateOutputPath={cls.folder.as_posix()}/obj/", "-nodeReuse:false", "-p:UseSharedCompilation=false",
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=cls.env, timeout=240,
        )
        if build.returncode:
            raise RuntimeError(f"dotnet build failed:\n{build.stdout}{build.stderr}")

        # The adapter's own manifest; only the program and the platforms differ.
        manifest = _manifest()
        for key in ("$schema", "conformance"):
            manifest.pop(key, None)
        manifest["platforms"] = manifest["capabilities"]["platforms"] = ["windows", "linux"]
        manifest["command"] = {name: [_DOTNET, str(cls.dll)] for name in ("windows", "linux")}
        place = cls.folder / "headless"
        place.mkdir()
        cls.manifest = place / "adapter.json"
        cls.manifest.write_text(json.dumps(manifest), encoding="utf-8")

    def test_parts(self) -> None:
        run = subprocess.run(
            [_DOTNET, str(self.dll), "--unit"], capture_output=True, text=True, env=self.env, timeout=60
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("ok   clip plane", run.stdout)

    def test_all_conformance_checks(self) -> None:
        report = run_conformance(self.manifest)
        failed = {name: entry["detail"] for name, entry in report["checks"].items() if not entry["passed"]}
        self.assertEqual(failed, {})
        self.assertEqual(report["unverified"] + asked_but_not_run(report, all_checks=True), [])

    @unittest.skipIf(sys.platform == "win32", "needs a software GL renderer, which Windows runners lack")
    @unittest.skipUnless(_find_godot(), "Godot not found: set GODOT")
    def test_round_trips_with_sol_and_lune(self) -> None:
        args = argparse.Namespace(out_dir=self.folder / "round_trips", godot=_find_godot())
        runner = verify.Runner(args, self.manifest, self.folder)
        for pair in verify.PAIRS:
            with self.subTest(pair):  # It raises if occlusion or exit clipping was not used.
                self.assertIn("persistent scores [3, 3]", runner.round_trip(pair)["summary"])


class VerifierTests(unittest.TestCase):
    def test_labels(self) -> None:
        self.assertEqual(verify.renderer_label({"a": "RTX 3060 Ti", "b": "RTX 3060 Ti"}), "[HW: RTX 3060 Ti]")
        self.assertTrue(verify.renderer_label({"a": "RTX", "b": "llvmpipe (LLVM)"}).startswith("[SW: "))
        for software in ("Microsoft Basic Render Driver", "GDI Generic"):
            self.assertTrue(verify.renderer_label({"a": software}).startswith("[SW: "))
        for unknown in ({}, {"a": "RTX", "b": "unknown"}):
            self.assertNotRegex(verify.renderer_label(unknown), r"^\[HW")

    def test_reports_do_not_name_the_user(self) -> None:
        home = str(Path.home())
        report = {
            "provenance": "[HW: X]", "passed": False, "git": {"commit": "abc", "dirty": False},
            "unity": {"engine": "unity", "engine_version": "6000.7.1f1"}, "build": {"source": "12345"},
            "gates": [{"name": "A", "passed": False, "summary": f"no file {home}{os.sep}x"}],
        }
        with tempfile.TemporaryDirectory() as folder:
            verify.write_reports(Path(folder), report)
            for name in ("report.json", "report.md"):
                text = (Path(folder) / name).read_text(encoding="utf-8")
                self.assertIn("no file ~", text)
                self.assertIn("6000.7.1f1", text)

        for shown in (home.upper(), home.replace("\\", "/"), home.replace("\\", "\\\\")):
            self.assertEqual(verify.without_names(f"in {shown}, {shown}{os.sep}x"), f"in ~, ~{os.sep}x")

    def test_accepts_only_the_player_of_these_sources(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / "unity"
            shutil.copytree(_UNITY, project, ignore=shutil.ignore_patterns("build", "Library"))
            build = project / "build"

            def refused(reason: str) -> None:
                with self.assertRaisesRegex(ValueError, reason):
                    verify.read_build(project)

            refused("is not built")
            (build / "win64").mkdir(parents=True)
            (build / "win64" / "Vespera.exe").touch()
            refused("did not finish.*Build again")
            stamp = {"source": verify.source_hash(project), "unity": "6000.7.1f1"}
            (build / "build.json").write_text(json.dumps(stamp), encoding="utf-8")
            self.assertEqual(verify.read_build(project), stamp)
            source = project / "Assets" / "Relay" / "Core" / "Session.cs"
            text = source.read_bytes().replace(b"\r\n", b"\n")
            source.write_bytes(text.replace(b"\n", b"\r\n"))  # Another checkout of the same commit.
            self.assertEqual(verify.read_build(project), stamp)
            for changed in ("Assets/Relay/Core/Session.cs", "Packages/manifest.json", "build_win64.ps1"):
                path = project / changed
                before = path.read_bytes()
                path.write_bytes(before + b" ")
                refused("changed after it was built.*Build again")
                path.write_bytes(before)
            (project / "Assets" / "new.txt").touch()
            refused("changed after")

    def test_frame_stats_leave_out_the_warmup_and_need_the_gpu_compositor(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bench_frames.csv"

            def write(present: str) -> None:
                notes = f"uncapped;present={present};occlusion=on"
                with path.open("w", newline="", encoding="utf-8") as file:
                    writer = csv.writer(file)
                    writer.writerow(["is_warmup", "e2e_frame_ms", "vespera_render_ms", "vespera_readback_ms", "notes"])
                    writer.writerows([[1, 900, 900, 900, notes]] + [[0, 5, 2, 1, notes]] * 10)

            write("cpu")
            with self.assertRaisesRegex(ValueError, "not measured with the GPU compositor"):
                verify.frame_stats(path)
            write("gpu")
            stats = verify.frame_stats(path)
        self.assertEqual((stats["frames"], stats["frame"]["p99"], stats["vespera_readback"]["p50"]), (10, 5.0, 1.0))

    @unittest.skipIf(sys.platform == "win32", "says something else on Windows")
    def test_refuses_to_run_without_windows(self) -> None:
        self.assertEqual(verify.main([]), 2)


@unittest.skipUnless(_POWERSHELL, "PowerShell is not installed")
class PowerShellTests(unittest.TestCase):
    def _run(self, script: str) -> str:
        run = subprocess.run(
            [_POWERSHELL, "-NoProfile", "-Command", script], cwd=_ROOT, capture_output=True, text=True, timeout=120
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run.stdout

    def test_scripts_parse(self) -> None:
        for name in ("run-local-windows.ps1", "adapters/unity/build_win64.ps1"):
            (_ROOT / name).read_bytes().decode("ascii")  # Windows PowerShell 5.1 misreads UTF-8 without a BOM.
            out = self._run(
                "$e = $null; $null = [System.Management.Automation.Language.Parser]::ParseFile("
                f"(Resolve-Path '{name}').ProviderPath, [ref]$null, [ref]$e); $e | ForEach-Object {{ $_.Message }}"
            )
            self.assertEqual(out.strip(), "", name)

    @staticmethod
    def _function(name: str) -> str:
        source = (_UNITY / "build_win64.ps1").read_text(encoding="utf-8")
        return re.search(rf"^function {name}\b.*?^}}", source, re.MULTILINE | re.DOTALL).group(0)

    def test_source_hash_is_the_one_of_the_verifier(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / "a b" / "unity"
            shutil.copytree(_UNITY, project, ignore=shutil.ignore_patterns("build", "Library"))
            (project / "Assets" / "Generated.unity").touch()
            (project / "Assets" / "crlf.txt").write_bytes(b"\xff\r\n\r\x80\n")
            out = self._run(f"{self._function('Get-SourceHash')}\n$ProjectDir = '{project}'\nGet-SourceHash")
            self.assertEqual(out.strip(), verify.source_hash(project))

    def test_never_uses_a_folder_of_someone_else(self) -> None:
        functions = self._function("Stop-Build") + "\n" + self._function("Initialize-OwnFolder")
        with tempfile.TemporaryDirectory() as folder:
            new, mine = Path(folder) / "new" / "one", Path(folder) / "mine"
            self._run(f"{functions}\nInitialize-OwnFolder '{new}'")
            (new / "made.txt").touch()
            self._run(f"{functions}\nInitialize-OwnFolder '{new}'")  # Its own folder, used again.
            mine.mkdir()
            (mine / "photo.jpg").touch()
            run = subprocess.run(
                [_POWERSHELL, "-NoProfile", "-Command", f"{functions}\nInitialize-OwnFolder '{mine}'"],
                capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(run.returncode, 1)
            self.assertIn("is not empty and was not made by this script", run.stdout)
            self.assertEqual([path.name for path in mine.iterdir()], ["photo.jpg"])

    def test_log_lines_are_cleaned(self) -> None:
        out = self._run(
            f"{self._function('Protect-Line')}\n$env:USERPROFILE = 'C:\\Users\\someone'\n"
            "Protect-Line 'C:\\Users\\someone\\a.cs(1,2): error CS1002: x'\n"
            "Protect-Line 'C:/Users/someone/b.cs name.x@example.com AB-1234-ABCD-1234-ABCD-1234'\n"
            "Protect-Line 'License serial 123'\n"
            "Protect-Line 'c:\\users\\Someone\\d.cs(1,2): error CS1519: Invalid token ''}'' in class'\n"
            "Protect-Line 'Shader error in ''Relay/Sky'': unexpected token ''x'' at D:/Users/someone/e (on d3d11)'\n"
            "Protect-Line '[relay-build] logged Error: no account name.x@example.com AB-1234-ABCD-1234-ABCD-1234'\n"
        )
        for useful in ("error CS1519: Invalid token '}' in class", "Shader error in 'Relay/Sky': unexpected token 'x' at", "(on d3d11)", "no account <e-mail> <serial>"):
            self.assertIn(useful, out)
        self.assertIn("%USERPROFILE%\\a.cs(1,2): error CS1002", out)
        for private in ("someone", "example.com", "1234-abcd", "serial 123"):
            self.assertNotIn(private, out.lower().replace("(1,2)", ""))


if __name__ == "__main__":
    unittest.main()
