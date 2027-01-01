"""Phase 4A: what a stranger gets (template, basis helpers, C header), and that it needs no host edits.

The zero-edit proof makes an adapter at test time, with a random id, and pairs it with both reference worlds.
It needs Godot (the GODOT variable or .tools/) and Panda3D. The rest runs everywhere.
"""

from __future__ import annotations

import ast
import contextlib
import functools
import io
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import numpy as np

import relay as app
from relay.graph import load_portal_graph
from relay.portal.transforms import CameraPose
from relay.session.discovery import discover_adapters, find_manifest
from relay.session.handshake import apply_gpu_args, join_variants, load_adapter_manifest, resolve_adapter_command
from relay.transport import framing
from relay.transport.gpu_win32 import _format_luid
from sdk.adapter_template.basis import BASES
from tests.test_phase3_occlusion import _find_godot, running
from tests.test_phase3_side_doorway import _MOCK_SCENE
import tools.relay_conformance as tool
from tools._phase3_checks import PICTURE_VARIANTS, check_exit_clip, check_occlusion, check_walk, reference_scenes
from tools.analytic_depth import (
    AXIS_MARKERS, BACKDROP, EXIT_MARKER, MARKERS_VARIANT, PILLAR, PILLAR_VARIANT, WALL, WALL_VARIANT,
)

_ROOT = Path(__file__).resolve().parents[1]
_SDK = _ROOT / "sdk" / "adapter_template"
_HEADER = _SDK / "relay_interop.h"
_COMPILERS = [(lang, found) for lang, names in (("c", ("cc", "gcc", "clang")), ("c++", ("c++", "g++", "clang++")))
              if (found := next(filter(None, map(shutil.which, names)), None))]
_POSES = [(0.0, 0.0), (0.7, 0.0), (0.0, 0.4), (-2.1, -0.6), (3.0, 1.1)]


def _matrix(q: Any) -> np.ndarray:
    """Rotation matrix of a quaternion. The algebra is the same in left- and right-handed axes."""
    x, y, z, w = q
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])


def _about(axis: int, angle: float) -> np.ndarray:
    """Rotation about one axis by ``angle``, positive from the next axis to the one after it."""
    q = [0.0, 0.0, 0.0, math.cos(angle / 2)]
    q[axis] = math.sin(angle / 2)
    return _matrix(q)


class BasisTests(unittest.TestCase):
    # name -> (handedness, right, up, forward, rotation from (yaw, pitch) as the engine's own API defines it)
    ENGINES = {
        "rh_y_up_minus_z_forward_m": (1, (1, 0, 0), (0, 1, 0), (0, 0, -1), lambda y, p: _about(1, -y) @ _about(0, p)),
        "rh_z_up_y_forward_m": (1, (1, 0, 0), (0, 0, 1), (0, 1, 0), lambda y, p: _about(2, -y) @ _about(0, p)),
        "lh_y_up_z_forward_m": (-1, (1, 0, 0), (0, 1, 0), (0, 0, 1), lambda y, p: _about(1, y) @ _about(0, -p)),
        "lh_z_up_x_forward_cm": (-1, (0, 1, 0), (0, 0, 1), (1, 0, 0), lambda y, p: _about(2, y) @ _about(1, -p)),
    }

    def test_axes(self) -> None:
        self.assertEqual(set(BASES), set(self.ENGINES))
        for name, (hand, right, up, forward, _) in self.ENGINES.items():
            basis = BASES[name]
            self.assertEqual(basis.handedness, hand, name)
            self.assertEqual(basis.direction(1, 0, 0), right)
            self.assertEqual(basis.direction(0, 1, 0), up)
            self.assertEqual(basis.direction(0, 0, -1), forward)
            self.assertEqual(basis.units_per_m, 100 if name.endswith("_cm") else 1)
            self.assertEqual(basis.position(0, 2, 0), tuple(2 * basis.units_per_m * v for v in up))

    def test_rotation_velocity_and_plane(self) -> None:
        for name, (*_, forward, from_angles) in self.ENGINES.items():
            basis = BASES[name]
            for yaw, pitch in _POSES:
                with self.subTest(name, yaw=yaw, pitch=pitch):
                    pose = CameraPose(0.5, 1.6, 4.0, yaw, pitch, yaw_rate=0.3, pitch_rate=-0.2)
                    wire = pose.to_wire(60.0)
                    turn = _matrix(basis.quaternion(*wire["rot_quat"]))
                    np.testing.assert_allclose(turn @ forward, basis.direction(*pose.forward()), atol=1e-12)
                    np.testing.assert_allclose(turn, from_angles(yaw, pitch), atol=1e-12)
                    # A small turn by the angular velocity leads to the pose a moment later.
                    dt = 1e-5
                    later = CameraPose(0, 0, 0, yaw + 0.3 * dt, pitch - 0.2 * dt)
                    wx, wy, wz = basis.angular_velocity(*wire["ang_vel"])
                    skew = np.array([[0, -wz, wy], [wz, 0, -wx], [-wy, wx, 0]])
                    np.testing.assert_allclose(
                        (np.eye(3) + dt * skew) @ turn,
                        _matrix(basis.quaternion(*later.to_wire(60.0)["rot_quat"])), atol=1e-9,
                    )
                    # The side of a plane that a point is on does not depend on the axes.
                    plane, point = (0.6, 0.0, -0.8, 1.7), (1.0, -2.0, -3.0)
                    *normal, d = basis.plane(*plane)
                    self.assertAlmostEqual(
                        float(np.dot(normal, basis.position(*point))) + d,
                        (float(np.dot(plane[:3], point)) + plane[3]) * basis.units_per_m,
                    )

    def test_the_documents_tables_agree(self) -> None:
        """The formulas printed for each engine in the documents give what the helpers give."""
        rows = {"Panda3D": "rh_z_up_y_forward_m", "Unity": "lh_y_up_z_forward_m", "Unreal": "lh_z_up_x_forward_cm"}
        values = {"x": 2.0, "y": 3.0, "z": 5.0, "qx": 0.1, "qy": 0.2, "qz": 0.3, "qw": 0.9}
        for doc in ("docs/SYSTEM_DESIGN_AGENTS.md", "docs/protocol-v1.0.md"):
            text = (_ROOT / doc).read_text(encoding="utf-8")
            for engine, name in rows.items():
                with self.subTest(doc=doc, engine=engine):
                    line = re.search(rf"^\| \*\*{engine}\*\*.*$", text, re.MULTILINE)
                    self.assertIsNotNone(line)
                    found = [
                        [_evaluate(part, values) for part in formula.split(",")]
                        for formula in re.findall(r"\(([^()]*)\)", line[0].replace("·", "*"))
                        if re.fullmatch(r"[-*\d, xyzqw]+", formula)
                    ]
                    self.assertIn(list(BASES[name].position(2.0, 3.0, 5.0)), found)
                    self.assertIn(list(BASES[name].quaternion(0.1, 0.2, 0.3, 0.9)), found)


def _evaluate(formula: str, values: dict[str, float]) -> float:
    return eval(compile(ast.parse(formula.strip(), mode="eval"), "formula", "eval"), {"__builtins__": {}}, values)


_PROGRAM = r"""
#include <stdio.h>
#include "relay_interop.h"
int main(int argc, char **argv) {
    uint64_t handle = 7, last = 0, release = 0;
    int32_t high = 0;
    uint32_t low = 0;
    char text[22];
    int i;
    for (i = 1; i < argc; i++) {
        int is_handle = relay_parse_handle(argv[i], &handle);
        int is_luid = relay_parse_luid(argv[i], &high, &low);
        printf("%d %llu %d", is_handle, is_handle ? (unsigned long long)handle : 0ull, is_luid);
        if (is_luid) { relay_format_luid(high, low, text); printf(" %s", text); }
        printf("\n");
    }
    for (i = 0; i < 4; i++) {
        last = relay_next_fence_value(last, release);
        printf("%llu\n", (unsigned long long)last);
        if (i) release = last + 1;
    }
    for (i = 0; i < 2; i++) {
        printf("%.3f %.3f %.3f\n", relay_linear_depth((float)i, 0.5f, 40.0f, i), relay_linear_depth(0.5f, 0.5f, 40.0f, i),
               relay_linear_depth((float)(1 - i), 0.5f, 40.0f, i));
    }
    return 0;
}
"""


class NativeHeaderTests(unittest.TestCase):
    def test_constants_equal_the_hosts(self) -> None:
        text = _HEADER.read_text(encoding="utf-8")
        defined = {k: int(v) for k, v in re.findall(r"#define RELAY_(\w+) (\d+)u?\b", text)}
        codes = {k: v for k, v in vars(framing).items() if k.startswith("ERR_")}
        self.assertEqual({k: v for k, v in defined.items() if k.startswith("ERR_")}, codes)
        for name in ("MAX_CONTROL_MSG", "MAX_INLINE_BYTES"):
            self.assertEqual(defined[name], getattr(framing, name))
        self.assertIn(f'#define RELAY_PROTOCOL_VERSION "{framing.PROTOCOL_VERSION_V10}"', text)
        self.assertGreaterEqual(defined["MAX_SLOTS"], 3)  # slots of the host's rings

    def test_compiles_as_c_and_cpp_and_works(self) -> None:
        if {lang for lang, _ in _COMPILERS} != {"c", "c++"}:
            self.skipTest("no C and C++ compiler found")
        luid = _format_luid(-1, 0xABCD)
        words = ["0x00001A2C", "0xffffffffffffffff", "0x", "1A2C", "0x12G4", "0x12345678901234567", luid, luid[:-1],
                 luid + "0", luid.replace("_", "-")]
        want = ["1 6700 0", f"1 {2**64 - 1} 0", *["0 0 0"] * 4, f"0 0 1 {luid}", *["0 0 0"] * 3]
        want += ["1", "3", "5", "7", *["0.500 0.988 40.000"] * 2]
        for lang, compiler in _COMPILERS:
            with self.subTest(lang), tempfile.TemporaryDirectory() as tmp:
                source = Path(tmp) / ("main.c" if lang == "c" else "main.cpp")
                source.write_text(_PROGRAM, encoding="utf-8")
                program = Path(tmp) / "program.exe"
                standard = "-std=c99" if lang == "c" else "-std=c++11"
                flags = [standard, "-Wall", "-Wextra", "-Wpedantic", "-Wconversion", "-Werror", f"-I{_SDK}"]
                if lang == "c++":
                    flags.remove("-Wpedantic")  # printf's %llu with long long is fine in C++11 everywhere.
                built = subprocess.run(
                    [compiler, *flags, str(source), "-o", str(program)], capture_output=True, text=True, timeout=120,
                )
                self.assertEqual(built.returncode, 0, built.stderr)
                ran = subprocess.run([str(program), *words], capture_output=True, text=True, timeout=30)
                self.assertEqual(ran.stdout.splitlines(), want)


def _run_app(config: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """relay.py from an unrelated folder, without PYTHONPATH."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return subprocess.run(
        [sys.executable, str(_ROOT / "relay.py"), "--config", str(config), "--compositor", "cpu", *args],
        capture_output=True, text=True, timeout=300, check=False, cwd=config.parent,
        env={**env, "SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy"},
    )


def _graph(path: Path, first: str, second: str) -> Path:
    door = {"portal_id": "door", "x": 0.0, "z": 0.0, "yaw": 0.0}
    path.write_text(json.dumps({
        "worlds": [{"world_id": first}, {"world_id": second}],
        "links": [{
            "link_id": "door", "portal_a": {"world_id": first, **door}, "portal_b": {"world_id": second, **door},
        }],
    }), encoding="utf-8")
    return path


class TemplateAloneTests(unittest.TestCase):
    def test_imports_nothing_of_the_repository(self) -> None:
        for name in ("adapter.py", "basis.py"):
            tree = ast.parse((_SDK / name).read_text(encoding="utf-8"))
            used = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
            used |= {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
            self.assertLessEqual(used, {*sys.stdlib_module_names, "numpy"}, name)

    def test_copies_in_an_empty_folder_make_a_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for world_id in ("one", "two"):
                copy = Path(tmp) / "adapters" / f"my_{world_id}"
                shutil.copytree(_SDK, copy, ignore=shutil.ignore_patterns("__pycache__"))
                manifest = json.loads((copy / "adapter.json").read_text(encoding="utf-8"))
                (copy / "adapter.json").write_text(json.dumps({**manifest, "id": world_id}), encoding="utf-8")
            config = _graph(Path(tmp) / "pair.json", "one", "two")
            done = _run_app(
                config, "--protocol", "v1.0", "--occlusion", "--exit-clip", "--check", "--out-dir", str(Path(tmp) / "out"),
            )
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("two crossings", done.stdout)


class ChecksAreDescribedTests(unittest.TestCase):
    """An adapter author reads the SDK README, not the tool. So it must say what the tool really does."""

    def setUp(self) -> None:
        self.text = (_SDK / "README.md").read_text(encoding="utf-8")
        self.rows = dict(re.findall(r"(?m)^\| `(\w+)` \| (.*) \|$", self.text.split("## The checks in detail")[1]))

    def _says(self, check: str, *parts: Any) -> None:
        for part in parts:
            if isinstance(part, tuple):
                part = f"`({', '.join(f'{round(v, 3):g}' for v in part)})`"
            self.assertIn(part, self.rows[check], check)

    def test_every_check_has_a_row(self) -> None:
        self.assertEqual(tuple(self.rows), tool._CHECK_NAMES)

    def test_scenes(self) -> None:
        named = {
            "red": AXIS_MARKERS["red"], "green": AXIS_MARKERS["green"], "blue": AXIS_MARKERS["blue"],
            "pillar": PILLAR, "wall": WALL, "marker": EXIT_MARKER, "backdrop": BACKDROP,
        }
        for name, box in named.items():
            place, size = (f"`({', '.join(f'{v:g}' for v in values)})`" for values in (box.center, box.size))
            self.assertRegex(self.text, rf"\| {name} \| {re.escape(place)} \| {re.escape(size)} \|")
        for name in (MARKERS_VARIANT, PILLAR_VARIANT, WALL_VARIANT):
            self.assertIn(f"| `{name}` |", self.text)

    def test_cameras_and_limits(self) -> None:
        percent = "{:.0%}".format
        self._says("handshake_and_auth", f"within {tool.CONNECT_TIMEOUT_S:g} s")
        self._says(
            "axis_markers", *tool.MARKER_CHECK_VIEWS, percent(tool.MARKER_MIN_SHARE), f"at least {tool.MARKER_MIN_LEVEL}"
        )
        self._says("render_on_request", f"{tool.RENDER_CHECK_IDLE_S:g} s")
        self._says("camera_rotation", *tool.ROTATION_SPOTS, *tool.ROTATION_LOOKS)
        self._says(
            "memory_growth", f"{tool.MEMORY_WARMUP_FRAMES} frames", f"{tool.MEMORY_WINDOW_FRAMES} frames",
            f"{tool.MEMORY_MAX_WINDOW_GROWTH_MB:g} MB", f"none of {tool.MEMORY_MAX_WINDOWS} ",
        )
        self._says("clean_shutdown", f"within {tool.SHUTDOWN_TIMEOUT_S:g} s")
        planes = tool.DEPTH_CHECK_PROJECTION
        self._says(
            "depth_plane", *tool.DEPTH_CHECK_VIEWS, f"{planes.near_m:g} m and {planes.far_m:g} m",
            percent(tool.DEPTH_MIN_SHARE), f"{tool.DEPTH_MAX_ERROR_M * 1000:g} mm",
        )
        self._says(
            "exit_clip", *tool.CLIP_CHECK_VIEWS, f"`z` {tool.CLIP_BEHIND_WALL_Z:g}", f"at {tool.CLIP_BEFORE_WALL_Z:g}",
            percent(tool.CLIP_MIN_SHARE), f"within {tool.CLIP_COLOR_TOLERANCE} ", f"at least {tool.CLIP_MIN_HUE} ",
            f"{tool.CLIP_MIN_PIXELS} pixels of sky",
        )
        self._says("shared_depth", f"within {tool.DEFAULT_FRAME_TIMEOUT_MS / 1000:g} s")
        for check in ("rejection", "disconnect"):
            self._says(check, f"within {tool.EXIT_TIMEOUT_S:g} s")
        for value in (
            f"at least {tool.ROTATION_MISTAKE_RATIO:g} times", f"at most {tool.ROTATION_MISTAKE_REST:g} of the difference",
            f"at most {tool.ROTATION_MAX_ERROR_RATIO:g} of what each",
        ):
            self.assertIn(value, self.text)


class GraphExampleTests(unittest.TestCase):
    """The portal graphs in the documents work as they are written, saved in Relay's folder."""

    def test_their_worlds_are_found(self) -> None:
        for path in (_SDK / "README.md", _ROOT / "docs" / "protocol-v1.0.md"):
            blocks = [
                data for block in re.findall(r"```json\n(.*?)```", path.read_text(encoding="utf-8"), re.DOTALL)
                if "worlds" in (data := json.loads(block))
            ]
            self.assertEqual(len(blocks), 1, path)
            with self.subTest(path.name), tempfile.TemporaryDirectory() as tmp:
                file = Path(tmp) / "pair.json"
                file.write_text(json.dumps(blocks[0]), encoding="utf-8")
                graph = load_portal_graph(file)
                graph._base_dir = _ROOT
                self.assertEqual(len(graph.worlds), 2)
                for world_id in graph.worlds:
                    command = resolve_adapter_command(
                        graph.world_config(world_id), template_vars={"root": str(_ROOT), "godot": "godot"}
                    )
                    self.assertTrue(command)


class LaunchFailureTests(unittest.TestCase):
    """What goes wrong with the user's paths and programs ends with one clear message, not with a traceback."""

    def _run(self, command: list[str], *args: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            manifest = json.loads((_SDK / "adapter.json").read_text(encoding="utf-8"))
            for name in ("a", "b"):
                folder = Path(tmp) / "adapters" / name
                folder.mkdir(parents=True)
                data = {**manifest, "id": name, "command": {"windows": command, "linux": command}}
                (folder / "adapter.json").write_text(json.dumps(data), encoding="utf-8")
            done = _run_app(
                _graph(Path(tmp) / "pair.json", "a", "b"), "--protocol", "v1.0",
                *(arg.replace("TMP", tmp) for arg in args),
            )
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn("Traceback", done.stdout + done.stderr)
        return done.stderr

    def test_a_program_that_does_not_exist(self) -> None:
        for args in (["--check"], ["--barcode-sweep"]):
            self.assertRegex(self._run(["no/such/engine"], *args), r"Cannot start adapter 'a': .*no/such/engine")

    def test_an_adapter_that_ends_at_once(self) -> None:
        command = ["{python}", "-c", "raise SystemExit('no licence \u65e5\u672c')"]
        said = self._run(command, "--check", "--out-dir", "TMP")
        self.assertRegex(said, r"Adapter '[ab]' exited early during launch with code 1")
        self.assertIn("| no licence", said)
        self.assertIn("--out-dir DIR", self._run(command, "--check"))

    def test_placeholders_that_cannot_be_filled_in(self) -> None:
        config = {"id": "a", "command": ["{python[a]}"], "_adapter_dir": "/x"}
        for command in ("{python[a]}", "{root[0]}", "{0}", "{unknown}", "{", "{python.nothing}"):
            with self.subTest(command), self.assertRaisesRegex(framing.ProtocolError, "'a': cannot fill in its command"):
                resolve_adapter_command({**config, "command": [command]}, template_vars={"root": _ROOT})
        gpu = {**config, "gpu_args": {"windows": ["--dll", "{adapter_dir}/gpu.dll", "{python}"]}}
        apply = functools.partial(apply_gpu_args, ["game"], requested_transport="gpu", platform_name="windows")
        self.assertEqual(apply(gpu), ["game", "--dll", "/x/gpu.dll", sys.executable])
        for field, value in (("gpu_args", ["{unknown}"]), ("gpu_requires_file", "{unknown}/x")):
            with self.subTest(field), self.assertRaisesRegex(framing.ProtocolError, f"cannot fill in its {field}"):
                apply({**gpu, field: {"windows": value}})


class DiscoveryTests(unittest.TestCase):
    def _add(self, base: Path, folder: str, text: str) -> Path:
        path = base / "adapters" / folder / "adapter.json"
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
        return path.resolve()

    def test_order_duplicates_and_damaged_manifests(self) -> None:
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            first = self._add(Path(a), "x", '{"id": "x"}')
            self._add(Path(b), "x", '{"id": "x"}')
            other = self._add(Path(b), "y", '{"id": "y"}')
            for i, text in enumerate(("{", "[]", "{}", '{"id": 3}')):
                self._add(Path(a), f"bad{i}", text)
            (Path(b) / "adapters.json").write_text('[{"id": "z"}, {"id": "y"}]', encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(discover_adapters([Path(a), Path(b)]), {"x": first, "y": other})
                self.assertEqual(find_manifest("y", [Path(a), Path(b)]), other)
                self.assertEqual(find_manifest("z", [Path(a), Path(b)]).name, "adapters.json")
                with self.assertRaisesRegex(ValueError, "'w'.*Found: x, y, z"):
                    find_manifest("w", [Path(a), Path(b)])
            self.assertEqual(err.getvalue().count("Ignoring"), 4 * 4)
            self._add(Path(b), "z", '{"id": "x"}')
            with self.assertRaisesRegex(ValueError, "Two adapters have the id 'x'"):
                discover_adapters([Path(b)])

    def test_files_with_a_byte_order_mark_and_errors_that_name_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manifest = self._add(Path(tmp), "x", (_SDK / "adapter.json").read_text(encoding="utf-8"))
            manifest.write_text(manifest.read_text(encoding="utf-8"), encoding="utf-8-sig")
            self.assertEqual(find_manifest("template_world", [Path(tmp)]), manifest)
            self.assertEqual(load_adapter_manifest(manifest)["id"], "template_world")
            graph = _graph(Path(tmp) / "pair.json", "template_world", "other")
            graph.write_text(graph.read_text(encoding="utf-8"), encoding="utf-8-sig")
            self.assertEqual(load_portal_graph(graph).world_config("template_world")["id"], "template_world")
            for text in ("{", '{"id": "x"}'):
                manifest.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(framing.ProtocolError, re.escape(str(manifest))):
                    load_adapter_manifest(manifest)
            graph.write_bytes(b'{"worlds": \xff}')
            with self.assertRaisesRegex(ValueError, re.escape(str(graph.resolve()))):
                load_portal_graph(graph)

    def test_a_missing_engine_path_is_explained(self) -> None:
        """A command with a placeholder that only the user can fill in."""
        with tempfile.TemporaryDirectory() as tmp:
            manifest = json.loads((_SDK / "adapter.json").read_text(encoding="utf-8"))
            for name in ("a", "b"):
                command = {"windows": ["{my_engine}", "x"], "linux": ["{my_engine}", "x"]}
                self._add(Path(tmp), name, json.dumps({**manifest, "id": name, "command": command}))
            config = _graph(Path(tmp) / "pair.json", "a", "b")
            done = _run_app(config, "--protocol", "v1.0", "--check", "--out-dir", tmp)
            self.assertEqual(done.returncode, 1, done.stderr)
            self.assertIn("my_engine", done.stderr)
            self.assertNotIn("Traceback", done.stderr)


_POINTS = [[0, 6], [-1.8, 7.8], [1.8, 7.8]]


def _make_visitor(base: Path, adapter_id: str) -> None:
    """A third engine for the test: the left-handed mock with things to collect, as a drop-in adapter."""
    folder = base / "adapters" / adapter_id
    folder.mkdir(parents=True)
    source = (_ROOT / "tests" / "mock_lh_adapter.py").read_text(encoding="utf-8")
    for old, new, count in (
        ("def main()", f"FOUND = set()\nPOINTS = {_POINTS}\n\n\ndef main()", 1),
        (
            "                sim_ticks += 1\n",
            "                sim_ticks += 1\n"
            "                at = msg['camera']\n"
            "                if msg['active']:\n"
            "                    FOUND.update(i for i, (x, z) in enumerate(POINTS)"
            " if math.hypot(at['x'] - x, at['z'] - z) < 0.7)\n",
            1,
        ),
        ('"basis": "LH"', '"basis": "LH", "score": len(FOUND)', 2),
    ):
        if source.count(old) != count:
            raise AssertionError(f"the mock contains {old!r} {source.count(old)} times")
        source = source.replace(old, new)
    (folder / "game.py").write_text(source, encoding="utf-8")
    manifest = json.loads((_ROOT / "tests" / "mock_lh_adapter.json").read_text(encoding="utf-8"))
    command = ["{python}", "{adapter_dir}/game.py"]
    (folder / "adapter.json").write_text(json.dumps({
        **manifest, "id": adapter_id, "command": {"windows": command, "linux": command},
        "goal": {"label": "THINGS", "target": len(_POINTS), "points": _POINTS},
    }), encoding="utf-8")


@unittest.skipIf(sys.platform == "win32", "needs a software GL renderer, which Windows runners lack")
@unittest.skipUnless(_find_godot(), "Godot not found: set GODOT")
class ZeroEditTests(unittest.TestCase):
    """One new adapter, the same files with both reference worlds, and a name that the host cannot know."""

    def test_one_new_adapter_with_both_reference_worlds(self) -> None:
        new = f"game_{secrets.token_hex(4)}"
        with tempfile.TemporaryDirectory() as tmp:
            _make_visitor(Path(tmp), new)
            for known in ("sun", "moon"):
                config = _graph(Path(tmp) / f"{known}.json", known, new)
                with self.subTest("relay.py", world=known):
                    done = _run_app(
                        config, "--protocol", "v1.0", "--godot", _find_godot(), "--occlusion", "--exit-clip",
                        "--check", "--out-dir", str(Path(tmp) / known),
                    )
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertRegex(done.stdout, r"two crossings, persistent scores \[3, 3\]")
                with self.subTest("pictures, backward crossing and scores", world=known):
                    self._check_pictures(config, known, new)

    def _check_pictures(self, config: Path, known: str, new: str) -> None:
        pair: dict[str, Any] = app.load_pair(config)
        variants = join_variants(pair.pop("scene_variant", ""), PICTURE_VARIANTS)
        with running(
            pair.pop("adapters"), _find_godot(), compositor="cpu", request_depth=True, exit_clip=True,
            scene_variant=variants, **pair,
        ) as (s, err, _):
            self.assertEqual(list(s.world_ids), [known, new])
            self.assertEqual(set(s.depth_worlds), {known, new})
            scenes = {**reference_scenes(s), new: _MOCK_SCENE}
            self.assertEqual(check_occlusion(s, scenes)[0], [])
            self.assertEqual(check_exit_clip(s, scenes)[0], [])
            x, z = _POINTS[1]
            s.frame(s.new_player(new, x=x, z=z), 1.0)
            score = s.hud_kv[new]["score"]
            self.assertGreaterEqual(score, 1)
            # Forwards and backwards, straight and diagonally, in both directions.
            problems, metrics = check_walk(s, every=8)
            self.assertEqual(problems, [])
            self.assertGreaterEqual(metrics["crossings"], 4)
            self.assertGreaterEqual(s.hud_kv[new]["score"], score)
            self.assertNotIn("does not have the scene variant", err.getvalue())


if __name__ == "__main__":
    unittest.main()
