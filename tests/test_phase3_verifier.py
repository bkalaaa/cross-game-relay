"""Logic of the Phase 3 hardware runner. Nothing here is hardware evidence.

Most tests use doubles and run everywhere; the rehearsal needs Godot, Panda3D and OpenGL.
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator
from unittest import mock

import numpy as np

from relay.compositor.gpu_compositor import is_available as gpu_is_available
from tests.test_phase3_occlusion import _find_godot
from tests.verifier_stubs import (
    StubPresenter,
    StubVerifySession,
    assert_runner_guards_the_console,
    load_root_cli,
    stub_label,
)
from tools import verify_phase3_win32 as verify_mod

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "verify_phase3_win32.py"
GATES = [
    "first_crossing",
    "occlusion_default", "exit_clip_default", "walk_default", "present_default",
    "occlusion_side", "exit_clip_side", "walk_side", "present_side",
    "shared_depth", "shared_depth_soak", "check_v01", "check_v02", "frame_times",
]
READY_PROBE = {
    "step2a_ready": True, "gl_renderer": "NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2", "gl_vendor": "NVIDIA",
    "gl_version": "4.6.0 NVIDIA 595.71", "platform": "win32",
}


def _args(out_dir: Path, **changes: Any) -> SimpleNamespace:
    return SimpleNamespace(
        **{
            "godot": "godot", "out_dir": out_dir, "transport": "gpu", "bench_frames": 6,
            "soak_frames": 12, "watchdog_timeout_ms": 100.0, **changes,
        }
    )


class _Session(StubVerifySession):
    """Records the arguments of every session."""

    made: list[dict[str, Any]] = []
    check_frames = verify_mod.V01_CHECK_FRAMES
    never_crosses = False

    def __init__(self, **kwargs: Any) -> None:
        type(self).made.append(kwargs)
        super().__init__(**{k: v for k, v in kwargs.items() if k != "adapters"})

    def new_player(self, world_id: str | None = None, **pose: float) -> Any:
        from relay.portal.geometry import Player, default_link

        link = default_link(*self.world_ids)
        player = Player.in_front_of(link, world_id or self.world_ids[0], **pose)
        if type(self).never_crosses:
            player.move = lambda _dt: None  # type: ignore[method-assign]
        return player


@contextlib.contextmanager
def _runner(**changes: Any) -> Iterator[verify_mod.Runner]:
    _Session.made.clear()
    root = load_root_cli()

    def check(session: Any, out_dir: Path) -> None:
        del out_dir
        session.serial = _Session.check_frames

    relay_mod = SimpleNamespace(
        Session=_Session, load_pair=root.load_pair, open_presenter=StubPresenter.open, check=check,
        label_font=lambda _size: stub_label,
    )
    with tempfile.TemporaryDirectory() as tmp:
        yield verify_mod.Runner(relay_mod, _args(Path(tmp), **changes), [(64, 36)], "software")


def _spec(gate_id: str) -> dict[str, Any]:
    plan = verify_mod._build_plan(_args(Path("x")), [(64, 36)])
    return next(gate for gate in plan["gates"] if gate["id"] == gate_id)


class CommandLineTests(unittest.TestCase):
    def test_dry_run_lists_the_gates(self) -> None:
        done = subprocess.run([sys.executable, str(TOOL), "--dry-run"], capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        payload = json.loads(done.stdout)
        self.assertEqual((payload["mode"], payload["plan"]["transport"]), ("dry_run", "gpu"))
        self.assertEqual([g["id"] for g in payload["plan"]["gates"]], GATES)
        information = [g["id"] for g in payload["plan"]["gates"] if g.get("information")]
        self.assertEqual(information, ["first_crossing", "frame_times"])
        for gate in payload["plan"]["gates"]:
            self.assertEqual("thresholds" in gate, gate["id"] not in information, gate)

    def test_refuses_to_run_without_windows_or_the_dll(self) -> None:
        with mock.patch.object(verify_mod, "_run_hardware_gates") as gates:
            err = io.StringIO()
            with mock.patch.object(verify_mod.sys, "platform", "linux"), contextlib.redirect_stderr(err):
                self.assertEqual(verify_mod.main([]), 2)
            self.assertIn("--transport cpu", err.getvalue())
            with (
                mock.patch.object(verify_mod.sys, "platform", "win32"),
                mock.patch.object(verify_mod, "_default_gdext_dll", lambda: Path("missing.dll")),
                contextlib.redirect_stderr(err),
            ):
                self.assertEqual(verify_mod.main([]), 1)
            self.assertIn("-BuildGdext", err.getvalue())
            gates.assert_not_called()

    def test_console_guard(self) -> None:
        with mock.patch.object(verify_mod, "_default_gdext_dll", lambda: TOOL):
            assert_runner_guards_the_console(self, verify_mod, [])

    def test_local_script_starts_the_runner(self) -> None:
        script = (ROOT / "run-local-windows.ps1").read_text(encoding="utf-8")
        self.assertIn("[switch]$VerifyPhase3", script)
        block = script.split("if ($VerifyPhase3) {")[1].split("\n}")[0]
        self.assertIn("tools\\verify_phase3_win32.py", block)
        self.assertIn("exit $LASTEXITCODE", block)
        self.assertIn('run-local-windows.ps1" %*', (ROOT / "run-local-windows.bat").read_text(encoding="utf-8"))


class ReportTests(unittest.TestCase):
    """Exit code, console and reports for given gate results."""

    def _run(
        self, result: Callable[[dict[str, Any]], dict[str, Any]], transport: str = "gpu",
        probe: dict[str, Any] | None = None, raises: type[BaseException] | None = None,
    ) -> tuple[int | None, str, dict[str, Any], str]:
        with tempfile.TemporaryDirectory() as tmp:
            self._out = Path(tmp)
            args = _args(self._out, transport=transport)
            plan = verify_mod._build_plan(args, [(64, 36)])
            out, code = io.StringIO(), None
            with (
                mock.patch("tools.probe_win32_gl_interop.run_probe", lambda: probe or READY_PROBE),
                mock.patch.object(verify_mod.Runner, "run", lambda _self, spec: result(spec)),
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(raises) if raises else contextlib.nullcontext(),
            ):
                code = verify_mod._run_hardware_gates(args, plan, [(64, 36)])
            report = json.loads((Path(tmp) / "report.json").read_text(encoding="utf-8"))
            return code, out.getvalue(), report, (Path(tmp) / "report.md").read_text(encoding="utf-8")

    def test_pass(self) -> None:
        code, out, report, markdown = self._run(lambda spec: verify_mod._result(spec, [], {"n": 1}))
        self.assertEqual((code, report["passed"]), (0, True))
        lines = [line for line in out.splitlines() if line.startswith("[")]
        self.assertEqual([line[:6] for line in lines], ["[INFO]"] + ["[PASS]"] * 12 + ["[INFO]"])
        self.assertIn("OVERALL: PASS [HW: NVIDIA GeForce RTX 3060 Ti", out)
        self.assertRegex(report["git"]["commit"], r"^[0-9a-f]{40,64}$")
        self.assertIn(f"Commit: {report['git']['commit']}", out)
        self.assertIn("**Overall Result:** `PASS`", markdown)
        self.assertIn(report["git"]["commit"], markdown)

    def test_one_failed_or_crashed_gate_fails_the_run(self) -> None:
        def failing(gate_id: str, crash: bool) -> Callable[[dict[str, Any]], dict[str, Any]]:
            def result(spec: dict[str, Any]) -> dict[str, Any]:
                if spec["id"] == gate_id and crash:
                    raise RuntimeError("the adapter died")
                return verify_mod._result(spec, ["a", "b", "c", "d"] if spec["id"] == gate_id else [], {})

            return result

        for gate_id, crash, message in (
            ("exit_clip_side", False, "FAILED a; FAILED b; FAILED c; FAILED 1 more in report.json"),
            ("walk_default", True, "the adapter died"),
            ("frame_times", True, "the adapter died"),
        ):
            with self.subTest(gate_id, crash=crash):
                code, out, report, markdown = self._run(failing(gate_id, crash))
                self.assertEqual((code, report["passed"]), (1, False))
                self.assertEqual(len(report["gates"]), len(GATES), "the other gates must still run")
                failed = [line for line in out.splitlines() if line.startswith("[FAIL]")]
                self.assertEqual(len(failed), 1, out)
                self.assertIn(message, failed[0])
                self.assertIn("OVERALL: FAIL", out)
                self.assertIn("**FAIL**", markdown)

    def test_ctrl_c_leaves_a_failed_report(self) -> None:
        def result(spec: dict[str, Any]) -> dict[str, Any]:
            if spec["id"] == "walk_default":
                raise KeyboardInterrupt
            return verify_mod._result(spec, [], {})

        _, _, report, _ = self._run(result, raises=KeyboardInterrupt)
        self.assertEqual((report["passed"], len(report["gates"])), (False, 3))

    def test_a_truncated_metadata_file_does_not_cost_the_report(self) -> None:
        def result(spec: dict[str, Any]) -> dict[str, Any]:
            folder = self._out / spec["id"]
            folder.mkdir()
            (folder / "env_sun.json").write_text('{"video_adapter_na', encoding="utf-8")
            (folder / "env_moon.json").write_text('{"driver_renderer": "R"}', encoding="utf-8")
            return verify_mod._result(spec, [], {})

        code, _, report, markdown = self._run(result)
        self.assertEqual((code, len(report["gates"])), (0, len(GATES)))
        self.assertIn("unreadable", report["renderers"]["sun"])
        self.assertEqual(report["renderers"]["moon"], "R")
        self.assertIn("unreadable", markdown)

    def test_no_interop_means_no_gates(self) -> None:
        code, _, report, _ = self._run(
            lambda spec: self.fail("must not run"), probe={**READY_PROBE, "step2a_ready": False}
        )
        self.assertEqual((code, report["passed"], [g["id"] for g in report["gates"]]), (1, False, ["probe"]))

    def test_rehearsal_is_never_a_hardware_result(self) -> None:
        code, out, report, markdown = self._run(lambda spec: verify_mod._result(spec, [], {}), transport="cpu")
        self.assertEqual(code, 0)
        self.assertIn("OVERALL: REHEARSAL PASS, not a hardware result", out)
        for text in (out, markdown, json.dumps(report)):
            self.assertNotIn("[HW", text)
        self.assertIn("REHEARSAL", markdown)


class GateTests(unittest.TestCase):
    """Each gate with a stub session."""

    def test_picture_gates_need_both_worlds_on_the_gpu(self) -> None:
        ok: Any = lambda _session, _scenes, wrong: ([], {"views": 1})
        with (
            _runner() as runner, mock.patch.object(verify_mod, "reference_scenes", lambda _s: {}),
            mock.patch.object(verify_mod, "check_occlusion", ok),
        ):
            for layout in ("default", "side"):
                self.assertTrue(runner.run(_spec(f"occlusion_{layout}"))["passed"])
            default, side = _Session.made
            for made in (default, side):
                self.assertEqual(
                    [made[k] for k in ("transport", "compositor", "request_depth", "exit_clip")],
                    ["gpu", "gpu", True, True],
                )
            self.assertEqual(default["scene_variant"], "foreground_pillar+exit_wall")
            self.assertEqual(side["scene_variant"], "clear_doorway+foreground_pillar+exit_wall")
            self.assertAlmostEqual(side["link"].portal_a.yaw, math.pi / 2)
            self.assertNotIn("link", default)

            def sealed(session: Any, _scenes: Any, wrong: Any) -> Any:
                session._seal(0, "no fence")
                return [], {}

            with mock.patch.object(verify_mod, "check_occlusion", sealed), self.assertRaises(RuntimeError):
                runner.run(_spec("occlusion_default"))
            one_gpu = {0: {"selected_transport": "cpu_rgb8_tcp"}, 1: {"selected_transport": "gpu_win32_nt"}}
            with (
                mock.patch.object(_Session, "launch", lambda self, godot="": setattr(self, "negotiated", one_gpu)),
                self.assertRaisesRegex(RuntimeError, "sun"),
            ):
                runner.run(_spec("occlusion_default"))

    def test_failed_picture_gate_says_why_and_keeps_the_picture(self) -> None:
        def bad(_session: Any, _scenes: Any, wrong: dict[str, Any]) -> Any:
            wrong["exit_clip_sun_(1, 2)"] = np.zeros((4, 6, 3), np.uint8)
            return ["3 pixels show the wall"], {"views": 1}

        with (
            _runner() as runner, mock.patch.object(verify_mod, "reference_scenes", lambda _s: {}),
            mock.patch.object(verify_mod, "check_exit_clip", bad),
        ):
            folder = runner.args.out_dir / "exit_clip_side"
            folder.mkdir()
            old = folder / f"{verify_mod.WRONG_PICTURE}old.png"
            other = folder / "mine.png"
            for path in (old, other):
                path.write_bytes(b"")
            result = runner.run(_spec("exit_clip_side"))
            self.assertFalse(result["passed"])
            self.assertIn("3 pixels show the wall", result["summary"])
            self.assertFalse(old.exists(), "a picture of an earlier run would be mistaken for this one's")
            self.assertTrue(other.exists(), "the runner may delete only its own files")
            self.assertEqual(len(list(folder.glob(f"{verify_mod.WRONG_PICTURE}*.png"))), 1)

    def test_walk_gate_includes_the_seam(self) -> None:
        for walk, seam in ((["fell"], []), ([], ["bent"]), ([], [])):
            with (
                _runner() as runner,
                mock.patch.object(
                    verify_mod, "check_walk", lambda _s, wrong, w=walk: (w, {"crossings": 4})
                ),
                mock.patch.object(verify_mod, "check_seam", lambda _s, w=seam: (w, {})),
            ):
                result = runner.run(_spec("walk_side"))
                self.assertEqual(result["passed"], not (walk or seam))

    def test_present_gate_compares_the_window(self) -> None:
        for error in (0, 3):
            with _runner() as runner, mock.patch.object(_Session, "window_error", error):
                result = runner.run(_spec("present_side"))
                self.assertEqual(result["passed"], not error, result)
                self.assertTrue(_Session.made[0]["request_depth"] and _Session.made[0]["exit_clip"])

    def test_v01_check_counts_the_frames(self) -> None:
        for frames in (verify_mod.V01_CHECK_FRAMES, 70):
            with _runner() as runner, mock.patch.object(_Session, "check_frames", frames):
                result = runner.run(_spec("check_v01"))
                self.assertEqual(result["passed"], frames == 78, result)
                made = _Session.made[0]
                self.assertEqual((made["protocol"], made["transport"]), ("v0.1", "cpu"))
                self.assertFalse(made["request_depth"] or made["exit_clip"])

    def test_measurements(self) -> None:
        with _runner() as runner:
            result = runner.run(_spec("frame_times") | {"frames": 6})
            self.assertTrue(result["passed"])
            self.assertEqual(
                [
                    (m.get("request_depth", False), m.get("shared_depth", True), m.get("exit_clip", False))
                    for m in _Session.made
                ],
                [(False, True, False), (True, False, False), (True, True, False), (True, True, True)],
            )
            for mode in ("inline depth", "shared depth"):
                self.assertRegex(result["summary"], rf"; {mode} costs p50 [-+][0-9.]+ ms \(p95 [-+][0-9.]+ ms\)")
            with mock.patch.object(StubPresenter, "swap_interval", 1), self.assertRaisesRegex(RuntimeError, "vsync"):
                runner.run(_spec("frame_times") | {"frames": 6})

            _Session.made.clear()
            result = runner.run(_spec("first_crossing"))
            # With everything on first, because that meets the coldest shader caches.
            self.assertEqual([bool(m.get("exit_clip")) for m in _Session.made], [True, False])
            self.assertIn("may be warm", result["name"])
            for crossings in result["metrics"]["modes"].values():
                self.assertEqual([c["into"] for c in crossings], ["moon", "sun"])
                for c in crossings:
                    lead = len(c["frame_ms"]) - 1 - verify_mod.CROSSING_FRAMES_AFTER
                    self.assertEqual(c["first_frame_ms"], c["frame_ms"][lead])
                    self.assertAlmostEqual(lead, verify_mod.CROSSING_LEAD_FRAMES, delta=2)
            with mock.patch.object(_Session, "never_crosses", True), self.assertRaisesRegex(RuntimeError, "reach"):
                runner.run(_spec("first_crossing"))

    def test_every_gate_with_depth_needs_the_shared_plane(self) -> None:
        nothing: Any = lambda *_a, **_k: ([], {"views": 1})
        with (
            _runner() as runner, mock.patch.object(verify_mod, "reference_scenes", lambda _s: {}),
            mock.patch.multiple(
                verify_mod, check_occlusion=nothing, check_exit_clip=nothing, check_walk=nothing,
                check_seam=nothing, check_shared_depth=nothing, run_soak=lambda *_a, **_k: {"passed": True},
            ),
        ):
            for gate_id in GATES:
                result = runner.run(_spec(gate_id) | {"frames": 6})
                self.assertTrue(result["passed"], gate_id)
                with mock.patch.object(_Session, "no_shared_depth", {"sun"}):
                    if gate_id == "check_v01":
                        self.assertTrue(runner.run(_spec(gate_id))["passed"])
                        continue
                    with self.assertRaisesRegex(RuntimeError, "No shared depth plane in sun.*-BuildGdext"):
                        runner.run(_spec(gate_id) | {"frames": 6})
                for fault, text in (("silent_depth", "moon did not send the depth"), ("rejected_depth", "depth of moon was rejected")):
                    with mock.patch.object(_Session, fault, {"moon"}), self.assertRaisesRegex(RuntimeError, text):
                        runner.run(_spec(gate_id) | {"frames": 6})

    def test_shared_depth_gate_restarts_at_every_size(self) -> None:
        sizes = []

        def check(session: Any, step: Any) -> Any:
            step(session.new_player(), 0)
            sizes.append((session.width, session.height))
            return (["late"] if len(sizes) == 3 else []), {"judged_frames": 1}

        with _runner() as runner, mock.patch.object(verify_mod, "check_shared_depth", check):
            runner.resolutions = [(64, 36), (128, 72)]
            result = runner.run(_spec("shared_depth"))
        self.assertEqual(sizes, [(64, 36), (128, 72), (64, 36)])
        self.assertFalse(result["passed"])
        self.assertIn("FAILED 64x36 again: late", result["summary"])

    def test_poses_are_measured_from_the_doorway(self) -> None:
        from relay.session.session import Session

        pair = load_root_cli().load_pair(verify_mod.SIDE_DOORWAY)
        pair.pop("scene_variant")
        make = verify_mod.player_at_doorway(Session(**pair))
        p = make(x=0.5, z=2.0, yaw=0.0, side=0, vz=-4.0)
        np.testing.assert_allclose((p.x, p.z, p.vx, p.vz), (0.0, 2.0, 4.0, 0.0), atol=1e-9)
        p = make(x=0.5, z=2.0, side=1, vx=1.0, vz=-4.0)
        np.testing.assert_allclose((p.x, p.z, p.vx, p.vz), (-0.5, 4.0, 1.0, -4.0), atol=1e-9)


@unittest.skipIf(sys.platform == "win32", "needs a software GL renderer, which Windows runners lack")
@unittest.skipUnless(_find_godot() and gpu_is_available(), "needs Godot and an OpenGL 3.3 context")
class RehearsalTests(unittest.TestCase):
    """The gates that other suites do not already cover, in the real worlds on the CPU transport."""

    def test_gates_run_in_the_real_worlds(self) -> None:
        import pygame as pg

        pg.init()
        self.addCleanup(pg.quit)
        with tempfile.TemporaryDirectory() as tmp:
            args = _args(
                Path(tmp), transport="cpu", godot=_find_godot(), bench_frames=6, watchdog_timeout_ms=2000.0
            )
            runner = verify_mod.Runner(load_root_cli(), args, [(320, 180)], "software")
            for gate_id in ("present_side", "check_v01", "check_v02", "frame_times", "first_crossing"):
                with self.subTest(gate_id), contextlib.redirect_stdout(io.StringIO()):
                    spec = next(
                        g for g in verify_mod._build_plan(args, [(320, 180)])["gates"] if g["id"] == gate_id
                    )
                    result = runner.run(spec)
                    self.assertTrue(result["passed"], result)
                    if gate_id == "frame_times":
                        # One float per pixel and world. Without the GPU transport there is no shared plane.
                        cost = result["metrics"]["resolutions"]["320x180"]["cost_over_off"]
                        self.assertEqual(list(cost), ["inline depth"])
                        size = cost["inline depth"]["bytes"]
                        self.assertIn(size, (320 * 180 * 4, 2 * 320 * 180 * 4))


if __name__ == "__main__":
    unittest.main()
