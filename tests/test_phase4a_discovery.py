"""Phase 4A: CI finds adapters by their manifests, and no engine or game is named in the host."""

from __future__ import annotations

import contextlib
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
from typing import Any
from unittest import mock

from tools.check_adapters import find_adapters, main
from tools.relay_conformance import _CHECK_NAMES

_ROOT = Path(__file__).resolve().parents[1]
_SDK = _ROOT / "sdk" / "adapter_template"
_WORKFLOWS = {name: _ROOT / ".github" / "workflows" / f"test-{name}.yml" for name in ("linux", "windows")}


class DiscoveryTests(unittest.TestCase):
    """In a copy of a repository that has only adapters."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "environments").mkdir()
        self._engines([])

    def _engines(self, conformance: list[dict[str, Any]]) -> None:
        text = json.dumps({"conformance": conformance})
        (self.root / "environments" / "engines.json").write_text(text, encoding="utf-8")

    def _add(self, name: str, platforms: tuple[str, ...] = ("windows", "linux"), **fields: Any) -> Path:
        folder = self.root / "adapters" / name
        shutil.copytree(_SDK, folder, ignore=shutil.ignore_patterns("__pycache__"))
        manifest = json.loads((folder / "adapter.json").read_text(encoding="utf-8"))
        manifest.update(id=name, platforms=list(platforms), **fields)
        manifest["capabilities"]["platforms"] = list(platforms)
        manifest["command"] = {name: manifest["command"][name] for name in platforms}
        (folder / "adapter.json").write_text(json.dumps(manifest), encoding="utf-8")
        return folder

    def _run(self, *args: str) -> tuple[int, str]:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = main(list(args), root=self.root)
        return code, out.getvalue()

    def _listed(self, *args: str) -> dict[str, str]:
        return {a["id"]: a["skip"] for a in json.loads(self._run("--list", *args)[1])}

    def test_platforms_and_scopes(self) -> None:
        self._add("both")
        self._add("win_only", ("windows",))
        self._add("linux_only", ("linux",))
        self._add("no_ci", conformance={"platforms": ["windows"]})
        linux, windows = self._listed("--platform", "linux"), self._listed("--platform", "windows")
        self.assertEqual({a for a, skip in linux.items() if not skip}, {"both", "linux_only"})
        self.assertEqual({a for a, skip in windows.items() if not skip}, {"both", "win_only", "no_ci"})
        self.assertEqual(linux["win_only"], "runs on windows only")
        self.assertEqual(linux["no_ci"], "its checks cannot run on linux in CI")
        self.assertEqual(set(self._listed("--platform", "windows", "--scope", "shared")), {"both", "no_ci"})
        self.assertEqual(set(self._listed("--platform", "windows", "--scope", "single")), {"win_only", "linux_only"})

    def test_an_adapter_that_is_not_built_is_skipped_aloud(self) -> None:
        needs = {"windows": "{adapter_dir}/build/game.exe", "linux": "{adapter_dir}/build/game"}
        folder = self._add("unbuilt", conformance={"requires_file": needs})
        code, text = self._run("--platform", "linux")
        self.assertEqual(code, 0)
        self.assertRegex(text, r"SKIP unbuilt .*not built: .*game is missing")
        (folder / "build").mkdir()
        (folder / "build" / "game").touch()
        self.assertEqual(self._listed("--platform", "linux"), {"unbuilt": ""})

    def test_an_adapter_whose_program_is_missing_is_skipped_aloud(self) -> None:
        self._add("odd", conformance={"requires_program": "no-such-program-here"})
        self._add("fine", conformance={"requires_program": Path(sys.executable).name})
        with mock.patch.dict(os.environ, PATH=str(Path(sys.executable).parent)):
            listed = self._listed()
        self.assertEqual(listed, {"odd": "no-such-program-here is not on the PATH", "fine": ""})

    def test_runs_what_it_finds_and_fails_with_it(self) -> None:
        self._add("good", conformance={"checks": ["heartbeat", "rejection"]})
        code, text = self._run()
        self.assertEqual(code, 0, text)
        self.assertIn("rejection", text)
        self.assertNotIn("axis_markers", text)
        folder = self._add("broken", conformance={"checks": ["heartbeat"]})
        script = folder / "adapter.py"
        source = script.read_text(encoding="utf-8")
        script.write_text(source.replace('"heartbeat_ack"', '"pong"'), encoding="utf-8")
        code, text = self._run()
        self.assertEqual(code, 1, text)
        self.assertIn("passed ['good'], failed ['broken']", text)

    def test_named_checks_must_verify_something(self) -> None:
        folder = self._add("flat", conformance={"checks": ["depth_plane"]})
        for name in ("adapter.json", "adapter.py"):
            text = (folder / name).read_text(encoding="utf-8")
            text = text.replace('"depth_plane": true', '"depth_plane": false').replace('"depth_plane": True', '"depth_plane": False')
            (folder / name).write_text(text, encoding="utf-8")
        code, text = self._run()
        self.assertEqual(code, 1, text)
        self.assertIn("verified nothing: depth_plane", text)

    def test_all_checks_do_not_insist_on_shared_depth(self) -> None:
        """Most computers that run "all" have no GPU, and the template has no shared depth."""
        report = {"passed": True, "unverified": [], "not_run": ["shared_depth"], "checks": {}}
        for name, checks, want in (("every", ["all"], 0), ("named", ["shared_depth"], 1)):
            self._add(name, conformance={"checks": checks})
            with mock.patch("tools.check_adapters.run_conformance", return_value=report), mock.patch(
                "tools.check_adapters._print_table"
            ):
                code, text = self._run()
            self.assertEqual(code, want, text)

    def test_two_adapters_with_one_id_are_refused(self) -> None:
        self._add("same")
        self._engines([{"manifest": "adapters/same/adapter.json"}])
        with self.assertRaisesRegex(ValueError, "same id"):
            find_adapters(self.root, "linux")


class RepositoryTests(unittest.TestCase):
    def test_what_runs_where(self) -> None:
        runs = {p: {a.id for a in find_adapters(_ROOT, p) if not a.skip} for p in ("linux", "windows")}
        self.assertLessEqual({"template_world", "mock_lh", "sun", "moon"}, runs["linux"])
        self.assertLessEqual({"template_world", "mock_lh"}, runs["windows"])
        if os.environ.get("CI"):  # Both images have Node.js, and a silent skip would hide that this changed.
            self.assertIn("node_world", runs["linux"] & runs["windows"])

    def test_ci_runs_every_check_for_every_adapter(self) -> None:
        for adapter in find_adapters(_ROOT, "linux"):
            self.assertEqual(adapter.checks, list(_CHECK_NAMES), adapter.id)

    @unittest.skipUnless(shutil.which("node"), "Node.js is not on the PATH")
    def test_an_adapter_in_another_language_plays_with_the_template(self) -> None:
        door = {"portal_id": "door", "x": 0, "z": 0, "yaw": 0}
        graph = {
            "worlds": [
                {"world_id": "a", "manifest_path": str(_ROOT / "tests" / "node_adapter" / "adapter.json")},
                {"world_id": "b", "manifest_path": str(_SDK / "adapter.json")},
            ],
            "links": [{"link_id": "l", "portal_a": {"world_id": "a", **door}, "portal_b": {"world_id": "b", **door}}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "pair.json"
            file.write_text(json.dumps(graph), encoding="utf-8")
            done = subprocess.run(
                [
                    sys.executable, str(_ROOT / "relay.py"), "--config", str(file), "--protocol", "v1.0", "--occlusion",
                    "--exit-clip", "--check", "--compositor", "cpu", "--out-dir", tmp,
                ],
                capture_output=True, text=True, timeout=300, check=False,
                env={**os.environ, "SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy"},
            )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("two crossings", done.stdout)

    def test_workflows_use_the_discovery_and_name_no_manifest(self) -> None:
        for name, path in _WORKFLOWS.items():
            text = path.read_text(encoding="utf-8")
            self.assertIn(f"tools/check_adapters.py --platform {name}", text)
            self.assertNotIn("relay_conformance.py", text)
            self.assertNotRegex(text, r"adapter\.json|mock_lh_adapter")
        windows = _WORKFLOWS["windows"].read_text(encoding="utf-8")
        for scope in ("shared", "single"):
            self.assertIn(f"--scope {scope}", windows)

    def test_every_test_file_runs_in_both_workflows(self) -> None:
        for path in _WORKFLOWS.values():
            text = path.read_text(encoding="utf-8")
            for test in sorted((_ROOT / "tests").glob("test_*.py")):
                self.assertIn(f"tests/{test.name}", text, path.name)

    def test_the_host_names_no_engine_or_game(self) -> None:
        """INV-02. The names come from the manifests and engines.json, so new ones are covered too."""
        names = {
            "sun", "moon", "sol", "lune", "vespera", "godot", "panda", "unity", "unreal", "blender", "minecraft",
            "engine_type",
        }
        engines = json.loads((_ROOT / "environments" / "engines.json").read_text(encoding="utf-8"))
        names |= {engine["id"] for engine in engines["engines"]}
        names |= {a.id for a in find_adapters(_ROOT, "linux")}
        names |= {path.parent.name for path in _ROOT.glob("adapters/*/adapter.json")}
        pattern = re.compile(rf"(?<![a-z])({'|'.join(sorted(map(re.escape, names)))})(?![a-z])")

        def named(line: str) -> set[str]:
            # Words of a compound such as GodotAdapter or HTTPMoonServer count one by one.
            words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", line.replace("SOL_SOCKET", ""))
            return set(pattern.findall(words.lower()))

        for line, want in (
            ('if world == "sun":', {"sun"}), ("_godot_args = 1", {"godot"}), ("class GodotAdapter:", {"godot"}),
            ("SunWorld()", {"sun"}), ("MoonAdapter, Panda3dHost", {"moon", "panda"}), ("HTTPMoonServer", {"moon"}),
            ("PandaRenderer", {"panda"}), ("SUN_ID", {"sun"}), ("moonlight, Sunday, unsung, solve, lunette", set()),
            ("setsockopt(SOL_SOCKET)", set()),
        ):
            self.assertEqual(named(line), want, line)

        found = []
        files = [*sorted((_ROOT / "relay").rglob("*.py")), _ROOT / "relay.py"]
        for path in files:
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                # The command line has --godot for the reference world, and benchmarks record the versions.
                known = {"godot", "panda"} if path.name == "relay.py" and path.parent == _ROOT else set()
                if named(line) - known:
                    found.append(f"{path.relative_to(_ROOT)}:{number}: {line.strip()}")
                elif named(line) and re.search(r"\b(if|elif|match|case|in|class)\b|==", line.split("#")[0].split('"""')[0]):
                    found.append(f"{path.relative_to(_ROOT)}:{number}: decides by an engine: {line.strip()}")
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
