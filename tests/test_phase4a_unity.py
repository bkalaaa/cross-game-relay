"""Phase 4A (W4A.3): the Unity adapter, as far as it can be tested without Unity.

The adapter's engine-independent C# runs here under plain .NET with a software renderer in Unity's place
(tests/unity_headless). That covers its protocol client, scene, axes, projection, clip plane and depth conversion.
It does not cover Unity: shaders, render targets, readback, batch mode and the player build need the Windows runner.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import functools
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import numpy as np

from relay.portal.geometry import Player
from tests import test_phase3_shared_depth as doubles
from tests.diff_frames import compare_arrays
from tests.test_phase3_occlusion import _find_godot
from tests.verifier_stubs import fake_process_metrics
from tools._phase3_checks import check_shared_depth, check_walk, picture
from tools.analytic_depth import PILLAR_VARIANT
from tools import _verify_common as common, verify_phase2_step2b_win32 as verify_phase2, verify_unity_win32 as verify
from tools.check_adapters import find_adapters
from tools.relay_conformance import asked_but_not_run, run_conformance

_ROOT = Path(__file__).resolve().parents[1]
_UNITY = _ROOT / "adapters" / "unity"
_HEADLESS = _ROOT / "tests" / "unity_headless"
_HEADER = "../../sdk/adapter_template/relay_interop.h"  # As seen from adapters/unity.
_DOTNET = shutil.which("dotnet")
_POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")


def _copy_sources(project: Path) -> None:
    """Copy all that goes into the player. ``project`` must lie as deep as ``adapters/unity``."""
    shutil.copytree(_UNITY, project, ignore=shutil.ignore_patterns("build", "Library"))
    (project / _HEADER).parent.mkdir(parents=True)
    shutil.copy(_UNITY / _HEADER, project / _HEADER)


def _manifest() -> dict[str, Any]:
    return json.loads((_UNITY / "adapter.json").read_text(encoding="utf-8"))


def build_headless(folder: Path) -> Path:
    """Compile the adapter's C# with the test renderer. Returns the program for ``dotnet``."""
    dll = folder / "bin" / "unity_headless.dll"
    build = subprocess.run(
        [
            _DOTNET, "build", str(_HEADLESS / "unity_headless.csproj"), "-c", "Release", "-o", str(dll.parent),
            f"-p:BaseIntermediateOutputPath={folder.as_posix()}/obj/", "-nodeReuse:false", "-p:UseSharedCompilation=false",
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240,
        env={**os.environ, "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1"},
    )
    if build.returncode:
        raise RuntimeError(f"dotnet build failed:\n{build.stdout}{build.stderr}")
    return dll


def _short_walk() -> contextlib.AbstractContextManager[Any]:
    """The walk gate with fewer pixels and frames; software renderers are slow.

    Not for the picture gates: with fewer pixels, rounding decides whether the gap of a few millimetres between the
    ground of Sol or Lune and the doorway's wall shows the sky, and the analytic picture may round the other way.
    """
    return mock.patch.multiple(verify, SIZE=(320, 180), check_walk=functools.partial(check_walk, every=8))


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

    def test_plugin_and_player_agree(self) -> None:
        native = (_UNITY / "native" / "relay_unity_interop.cpp").read_text(encoding="utf-8")
        player = _source("Player/PluginGpuPath.cs")
        exported = set(re.findall(r"^RELAY_EXPORT .*?(relay_unity_\w+)\(", native, re.MULTILINE))
        self.assertEqual(set(re.findall(r"static extern \S+ (relay_unity_\w+)\(", player)), exported)
        self.assertEqual(
            re.search(r"kInteropVersion = (\d+);", native).group(1), re.search(r"const int Version = (\d+);", player).group(1)
        )
        script = (_UNITY / "native" / "build_plugin.ps1").read_text(encoding="utf-8")
        self.assertIn('"/MT"', script)  # Else the player needs the Visual C++ runtime.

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


class _Headless(unittest.TestCase):
    """Builds the adapter's own C# with a software renderer instead of Unity."""

    @classmethod
    def setUpClass(cls) -> None:
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        cls.dll = build_headless(cls.folder)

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


@unittest.skipUnless(_DOTNET, "the .NET SDK is not installed")
class HeadlessTests(_Headless):
    def test_parts(self) -> None:
        run = subprocess.run(
            [_DOTNET, str(self.dll), "--unit"], capture_output=True, text=True, timeout=60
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
        runner = verify.Runner(args, self.manifest, self.folder, verify.load_relay(), False)
        for pair in verify.PAIRS:
            with self.subTest(pair):  # It raises if occlusion or exit clipping was not used.
                self.assertIn("persistent scores [3, 3]", runner.round_trip(pair)["summary"])


@unittest.skipUnless(_DOTNET, "the .NET SDK is not installed")
@unittest.skipIf(sys.platform == "win32", "needs a software GL renderer, which Windows runners lack")
@unittest.skipUnless(_find_godot(), "Godot not found: set GODOT")
class PictureGateTests(_Headless):
    """The verifier's picture and walk gates on the CPU transport, as for a player without the plugin.

    [SW]. The real Sol and Lune, and the adapter's own C# with a software renderer in Unity's place.
    """

    def _runner(self) -> Any:
        args = argparse.Namespace(out_dir=self.folder / self._testMethodName, godot=_find_godot())
        return verify.Runner(args, self.manifest, self.folder, verify.load_relay(), False)

    def _pass(self, pair: str) -> None:
        runner = self._runner()
        pictures = runner.pictures(pair)
        with _short_walk():
            walk = runner.walk(pair)
        self.assertEqual(pictures["problems"] + walk["problems"], [])
        self.assertIn("CPU transport; occlusion: views=10", pictures["summary"])
        self.assertEqual(walk["metrics"]["walk"]["crossings"], 4)
        self.assertEqual(list(runner.out.rglob(f"{verify.WRONG_PICTURE}*")), [])

    def test_with_sol(self) -> None:
        self._pass("sol")

    def test_with_lune(self) -> None:
        self._pass("lune")

    def test_doorway_in_a_side_wall(self) -> None:
        graph = json.loads(self._runner().graph(verify.SIDE).read_text(encoding="utf-8"))
        self.assertEqual([world["world_id"] for world in graph["worlds"]], ["vespera", "moon"])
        self.assertAlmostEqual(graph["links"][0]["portal_a"]["yaw"], np.pi / 2)
        self._pass(verify.SIDE)

    def test_sol_with_lune(self) -> None:
        runner = self._runner()
        self.assertEqual(runner.graph(verify.SOL_LUNE), _ROOT / "configs" / "pair_sol_lune.json")
        self.assertIn("CPU transport; PASS 78 paired frames, two crossings, persistent scores [3, 3]", runner.sol_lune()["summary"])
        with (
            mock.patch.object(verify, "ROUND_TRIP", [o for o in verify.ROUND_TRIP if o != "--exit-clip"]),
            self.assertRaisesRegex(RuntimeError, "not used in moon"),
        ):
            runner.sol_lune()

    def test_find_wrong_pictures(self) -> None:
        turned = ["env", "RELAY_SCENE_DOORWAY=[0, 0, 0, 3.14159265]", _DOTNET, str(self.dll)]
        cases = [
            ("mirror", "pictures", "exit clipping: .*the sky's outline is off"),
            ("turned doorway", "pictures", "occlusion: in 'vespera'.*outline is off"),
            ("turned doorway", "pictures", "exit clipping: in 'moon'.*marker's outline is off"),
            ("behind", "pictures", "exit clipping: in 'moon'.*backdrop's outline is off"),
            ("late", "walk", "walk: .*was not the picture that its pose gives"),
            ("behind", "walk", "seam: .*changes at the doorway"),
        ]
        results: dict[tuple[str, str], dict[str, Any]] = {}
        for fault, gate, message in cases:
            with self.subTest(fault, gate=gate, message=message):
                if (fault, gate) not in results:
                    manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
                    if fault == "turned doorway":
                        manifest["command"]["linux"] = turned
                    runner = self._runner()
                    runner.manifest = self.manifest.with_name("faulty.json")
                    runner.manifest.write_text(json.dumps(manifest), encoding="utf-8")
                    picture_fault = "" if fault == "turned doorway" else fault
                    small = _short_walk() if gate == "walk" else contextlib.nullcontext()
                    with small, mock.patch.dict(os.environ, {"RELAY_TEST_PICTURE_FAULT": picture_fault}):
                        results[fault, gate] = getattr(runner, gate)("lune")
                    self.assertTrue(list(runner.out.rglob(f"{verify.WRONG_PICTURE}*")) or "seam" in message)
                result = results[fault, gate]
                self.assertFalse(result["passed"])
                self.assertTrue(any(re.search(message, problem) for problem in result["problems"]), result["problems"])
                self.assertIn("FAILED ", result["summary"])


@unittest.skipUnless(_DOTNET, "the .NET SDK is not installed")
@unittest.skipIf(sys.platform == "win32", "the doubles replace Windows, and need a software GL renderer")
@unittest.skipUnless(doubles.gpu_is_available(), "needs an OpenGL 3.3 context")
class GpuPathTests(unittest.TestCase):
    """The session's side of the GPU path against the real host and Lune, with files in place of shared textures.

    [SW]. The plugin itself is tested on WARP in the Windows workflow (native/test_interop_warp.cpp).
    """

    @classmethod
    def setUpClass(cls) -> None:
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.command = [_DOTNET, str(build_headless(Path(folder.name)))]

    def _live(self, fault: str = "", **kwargs: Any) -> Any:
        fault_set = mock.patch.dict(os.environ, {"RELAY_TEST_GPU_FAULT": fault})
        fault_set.start()
        self.addCleanup(fault_set.stop)
        return doubles.live("moon", "vespera", commands={"vespera": self.command}, **kwargs)

    def test_conformance_of_shared_depth(self) -> None:
        entry = doubles._conformance("vespera", "", self.command)
        self.assertTrue(entry["passed"] and entry["verified"], entry)
        self.assertIn("of the pillar right in 4 views", entry["detail"])
        with mock.patch.dict(os.environ, {"RELAY_TEST_GPU_FAULT": "depth"}):
            entry = doubles._conformance("vespera", "", self.command)
        self.assertFalse(entry["passed"])
        self.assertIn("refused for a test", entry["detail"])

    def test_shared_planes_equal_inline_planes(self) -> None:
        poses = [(side, yaw) for side in (0, 1) for yaw in (0.0, 0.3)]

        def pictures(session: Any) -> list[np.ndarray]:
            return [
                picture(session.frame(Player(z=3.0, side=side, yaw=yaw), 1.0)) for side, yaw in poses for _ in range(2)
            ]

        with doubles.recorded() as log, self._live(scene_variant=PILLAR_VARIANT, exit_clip=True) as run:
            session = run.session
            self.assertEqual(session.shared_depth_worlds, {"moon", "vespera"})
            problems, metrics = check_shared_depth(session, frames=28)
            self.assertEqual(problems, [], metrics)
            self.assertEqual(session.shared_depth_worlds, {"moon", "vespera"})
            session.frame(Player(z=3.0, side=1), 1.0)
            self.assertEqual((session.last_metrics["depth_transport"], session.last_metrics["bytes_rx_total"]), ("shared", 0))
            shared = pictures(session)
        doubles.assert_every_handle_closed_once(self, run)
        for sender, msg in log:
            self.assertEqual(doubles.message_problems(msg, documented_only=True), [], f"{sender} sent {msg}")
        with self._live(scene_variant=PILLAR_VARIANT, exit_clip=True, transport="cpu") as run:
            inline = pictures(run.session)
        for a, b in zip(shared, inline):
            self.assertTrue(compare_arrays(a, b)["passed"])

    def test_without_the_plugin_or_after_a_refusal_it_uses_the_cpu(self) -> None:
        for fault in ("plugin", "color"):
            with self.subTest(fault), self._live(fault, transport="auto") as run:
                session = run.session
                session.frame(Player(z=3.0, side=1), 1.0)
                self.assertEqual(session.last_metrics["depth_transport"], "inline")
                self.assertEqual(session.negotiated["vespera"]["selected_transport"], "cpu_rgb8_tcp")
                self.assertEqual(session.peer_states["vespera"], session.peer_states["moon"])
        with self.assertRaisesRegex(Exception, "refused for a test"), self._live("color"):
            pass

    def test_a_refused_depth_ring_leaves_the_colour_ring(self) -> None:
        with self._live("depth") as run:
            session = run.session
            session.frame(Player(z=3.0, side=1), 1.0)
            self.assertEqual(session.last_metrics["depth_transport"], "inline")
            self.assertEqual(session.last_metrics["bytes_rx_total"], doubles.W * doubles.H * 4, "only the depth")
            self.assertRegex(run.err.getvalue(), "refused for a test")
        self.assertEqual(len(run.closed), len(set(run.closed)))

    def test_a_failed_copy_closes_the_doorway_and_says_why(self) -> None:
        with self._live("copy") as run:
            session = run.session
            for _ in range(6):
                session.frame(Player(z=3.0, side=0), 1.0)
            self.assertEqual(session.peer_states["vespera"], "SEALED_FALLBACK")
            self.assertIn("HRESULT 0x887A0005", run.err.getvalue())
            self.assertEqual(session.last_metrics["depth_transport"], "shared", "the other world goes on")

    @contextlib.contextmanager
    def _gates(self, fault: str = "", picture_fault: str = "") -> Any:
        """The verifier's gates with files in place of shared textures. Needs Godot and Vulkan for Sol."""
        relay = verify.load_relay()
        real_session = relay.Session
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(
            os.environ, {"RELAY_TEST_SHARED_DIR": folder, "RELAY_TEST_GPU_FAULT": fault, "RELAY_TEST_PICTURE_FAULT": ""}
        ):
            def session(**kwargs: Any) -> Any:
                for world in kwargs["adapters"]:
                    if world["id"] == "vespera":
                        world["command"] = self.command
                    elif world["id"] == "sun" and kwargs["transport"] == "cpu":  # Sol itself, as the gate starts it.
                        world["command"] = [arg.replace("d3d12", "vulkan") for arg in world["command"]]
                    else:
                        world["command"] = doubles._command(world["id"], Path(folder))
                if kwargs["transport"] == "gpu":
                    os.environ["RELAY_TEST_PICTURE_FAULT"] = picture_fault  # Not in the pictures to compare with.
                    kwargs.update(
                        platform_name="windows", gpu_ring_factory=lambda *size: doubles.FileD3D12Ring(Path(folder), *size),
                        host_gl_ring_factory=lambda: doubles.Win32GLSharedRing(
                            doubles.FileGL(Path(folder)), close_fn=lambda _handle: None
                        ),
                    )
                return real_session(**kwargs)

            args = SimpleNamespace(out_dir=Path(folder) / "out", godot=_find_godot() or "", resolutions=["320x180"], soak_frames=20)
            with mock.patch.object(relay, "Session", session):
                yield verify.Runner(args, verify.MANIFEST, Path(folder), relay, True)

    def test_the_gpu_gates_of_the_verifier(self) -> None:
        with self._gates() as gates:
            self.assertRegex(gates.gpu_round_trip("lune")["summary"], r"PASS 78 paired frames.*'vespera': \{'shared': \d+\}")
            result = gates.parity()
            self.assertTrue(result["passed"], result)
        if _find_godot() and doubles._vulkan():
            fewer = functools.partial(check_shared_depth, frames=14)
            with self._gates() as gates, mock.patch.object(verify, "check_shared_depth", fewer), doubles.PATIENT:
                result = gates.late_or_torn()
                self.assertTrue(result["passed"], result)
                self.assertIn("judged_frames=4", result["summary"])
                # The worlds are real processes here, which the double of the video memory counter does not know.
                every_process = lambda: {int(pid): 50 << 20 for pid in os.listdir("/proc") if pid.isdigit()}
                with fake_process_metrics(verify_phase2), mock.patch.object(common, "dedicated_vram_by_pid", every_process):
                    result = gates.soak()
                self.assertTrue(result["passed"], result)
                self.assertIn("readbacks=0", result["summary"])
        for fault, reason in (("color", "refused for a test"), ("depth", "No shared depth plane in vespera"), ("copy", "0x887A0005")):
            with self.subTest(fault), self._gates(fault) as gates, self.assertRaisesRegex(Exception, reason):
                gates.gpu_round_trip("lune")

    def test_picture_and_walk_gates_on_the_gpu_transport(self) -> None:
        with self._gates() as gates:
            result = gates.pictures("lune")
            self.assertEqual(result["problems"], [])
            self.assertIn("GPU transport; occlusion: views=10", result["summary"])
            with _short_walk():
                self.assertEqual(gates.walk(verify.SIDE)["problems"], [])

    @unittest.skipUnless(_find_godot() and doubles._vulkan(), "needs Godot and lavapipe")
    def test_gates_with_sol_on_the_gpu_transport(self) -> None:
        with self._gates() as gates, doubles.PATIENT:
            self.assertRegex(gates.sol_lune()["summary"], r"GPU transport; PASS 78 paired.*'sun': \{'shared': \d+\}, 'moon': \{'shared'")
            for gate in (gates.parity, gates.pictures):
                result = gate("sol")
                self.assertTrue(result["passed"], result)
            with (
                mock.patch.object(verify, "_adapters_with_windows_gpu_args", lambda adapters: adapters),
                self.assertRaisesRegex(RuntimeError, "not use the same renderer.*gl_compatibility.*forward_plus"),
            ):
                gates.parity("sol")
        with self._gates(picture_fault="late") as gates, doubles.PATIENT:
            result = gates.parity("sol")
            self.assertFalse(result["passed"])
            self.assertIn("different in ", result["summary"])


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
            "provenance": "[HW: X]", "complete": True, "git": {"commit": "abc", "dirty": False},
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
            project = Path(folder) / "adapters" / "unity"
            _copy_sources(project)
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
            plugin = "native/relay_unity_interop.cpp"
            for changed in ("Assets/Relay/Core/Session.cs", "Packages/manifest.json", "build_win64.ps1", plugin, _HEADER):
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

    def test_bench_frames_over_tcp_are_no_gpu_result(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bench_frames.csv"
            for received in (0, 4):
                with path.open("w", newline="", encoding="utf-8") as file:
                    writer = csv.writer(file)
                    writer.writerow(["is_warmup", "e2e_frame_ms", "vespera_render_ms", "bytes_rx_total", "notes"])
                    writer.writerows([[1, 9, 9, 99, "present=gpu"], [0, 5, 2, 0, "present=gpu"], [0, 5, 2, received, "present=gpu"]])
                if received:
                    with self.assertRaisesRegex(ValueError, "not shared on the GPU"):
                        verify.frame_stats(path, "gpu")
                else:
                    self.assertEqual(verify.frame_stats(path, "gpu")["frames"], 2)

    def test_a_player_without_the_plugin_is_never_a_full_pass(self) -> None:
        def run(build: dict[str, Any], failing: str = "") -> tuple[int, str, str]:
            done: list[str] = []

            def gate(name: str) -> Any:
                def call(*_args: Any) -> dict[str, Any]:
                    if name == failing:
                        raise RuntimeError("broken")
                    done.append(name)
                    return {"summary": "fine"}

                return call

            names = ("conformance", "round_trip", "frame_times", "gpu_round_trip", "parity", "late_or_torn", "soak", "sol_lune", "pictures", "walk")
            shown = io.StringIO()
            with (
                tempfile.TemporaryDirectory() as folder,
                mock.patch.multiple(verify.Runner, **{name: gate(name) for name in names}),
                mock.patch.object(verify, "read_build", return_value=build),
                mock.patch.object(verify.sys, "platform", "win32"),
                mock.patch.object(verify, "quick_edit_off", contextlib.nullcontext),
                mock.patch.object(verify, "load_relay"),
                contextlib.redirect_stdout(shown),
            ):
                code = verify.main(["--out-dir", folder])
                report = (Path(folder) / "report.md").read_text(encoding="utf-8")
            self.assertEqual("soak" in done, bool(build.get("gpu_plugin")) and failing != "soak")
            return code, shown.getvalue().splitlines()[-1], report

        code, last, report = run({"gpu_plugin": False})
        self.assertEqual(code, 0)
        self.assertRegex(last, "^OVERALL: CPU ONLY, the GPU path was not checked")
        self.assertIn("**Overall: CPU ONLY", report)
        self.assertEqual(report.count("| NOT RUN |"), 7)
        self.assertEqual(report.count("| Walk with "), 3, "these gates need no plugin")
        code, last, report = run({"gpu_plugin": True})
        self.assertEqual((code, "NOT RUN" in report), (0, False))
        self.assertRegex(last, "^OVERALL: PASS")
        for build, failing in (({"gpu_plugin": True}, "soak"), ({}, "round_trip")):
            code, last, report = run(build, failing)
            self.assertEqual(code, 1)
            self.assertRegex(last, "^OVERALL: FAIL")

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
        for name in ("run-local-windows.ps1", "adapters/unity/build_win64.ps1", "adapters/unity/native/build_plugin.ps1"):
            (_ROOT / name).read_bytes().decode("ascii")  # Windows PowerShell 5.1 misreads UTF-8 without a BOM.
            out = self._run(
                "$e = $null; $null = [System.Management.Automation.Language.Parser]::ParseFile("
                f"(Resolve-Path '{name}').ProviderPath, [ref]$null, [ref]$e); $e | ForEach-Object {{ $_.Message }}"
            )
            self.assertEqual(out.strip(), "", name)

    def test_local_script_plays_with_the_gpu_compositor_where_it_works(self) -> None:
        source = (_ROOT / "run-local-windows.ps1").read_text(encoding="utf-8")
        default = re.search(r"\[string\]\$Compositor = \"\w+\"", source).group(0)
        block = re.search(r"^\$PathArgs = @\(\).*?^\$PathArgs \+= @\([^\n]*\)", source, re.MULTILINE | re.DOTALL).group(0)
        cases = {
            "-Play": "auto", "-Play -Transport auto": "auto", "-Play -Transport gpu": "gpu",
            "-Play -Compositor cpu": "cpu", "-Play -Transport gpu -Compositor auto": "auto",
            "-Bench": "cpu", "-Bench -Transport auto": "gpu", "-Bench -Transport gpu": "gpu", "-Bench -Compositor gpu": "gpu",
        }
        out = self._run(
            f"function Get-PathArgs {{ param([switch]$Play, [switch]$Bench, {default}, [string]$Transport = 'cpu',"
            f" [string]$Present = 'auto')\n{block}\n\"$PathArgs\" }}\n" + "\n".join(f"Get-PathArgs {c}" for c in cases)
        )
        for (case, compositor), line in zip(cases.items(), out.splitlines(), strict=True):
            with self.subTest(case=case):
                self.assertIn(f"--compositor {compositor} ", line)
                self.assertEqual("--protocol v0.2" in line, "-Transport" in case)

    @staticmethod
    def _function(name: str) -> str:
        source = (_UNITY / "build_win64.ps1").read_text(encoding="utf-8")
        return re.search(rf"^function {name}\b.*?^}}", source, re.MULTILINE | re.DOTALL).group(0)

    def test_source_hash_is_the_one_of_the_verifier(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / "a b" / "adapters" / "unity"
            _copy_sources(project)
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
