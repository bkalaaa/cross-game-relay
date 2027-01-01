"""Phase 3 W3.4: the camera pose and its motion, looking up and down in the app, and pitch in adapters."""

from __future__ import annotations

import contextlib
import io
import json
import math
import os
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

import numpy as np

import relay as app
from relay import graph as graph_module
from relay.controls import KEY_RAD_PER_S, MOUSE_RAD_PER_PX, QUIT, RECENTER, PlayerControls
from relay.graph import MultiWorldSession, load_portal_graph
from relay.portal.geometry import MAX_PITCH_RAD, Player, default_link
from relay.portal.transforms import (
    CameraPose,
    DoorView,
    PlaneHits,
    PortalFrame,
    PortalLink,
    count_aperture,
    rotation_quaternion,
)
from relay.session.session import Session
from sdk.adapter_template.adapter import render_scene
from tests.mock_lh_adapter import render_scene_lh
from tests.test_phase3_occlusion import mock_pair, running
from tools.relay_conformance import _check_camera_rotation, run_conformance
from tools.relay_conformance import main as conformance_main

_ROOT = Path(__file__).resolve().parents[1]
_TEMPLATE_MANIFEST = _ROOT / "sdk" / "adapter_template" / "adapter.json"
_ANGLES = [(0.0, 0.0), (0.7, 0.4), (-2.9, -0.6), (math.pi / 2, math.radians(80)), (5.0, -math.radians(80))]


def matrix(q: Any) -> np.ndarray:
    """The textbook rotation matrix of a unit quaternion (x, y, z, w)."""
    x, y, z, w = q
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ]
    )


def about(axis: int, angle: float) -> np.ndarray:
    """The rotation by ``angle`` about a coordinate axis, by the same formula in any handedness."""
    q = [0.0, 0.0, 0.0, math.cos(angle / 2)]
    q[axis] = math.sin(angle / 2)
    return matrix(q)


class PoseTests(unittest.TestCase):
    def test_quaternion_is_the_camera_rotation(self) -> None:
        for yaw, pitch in _ANGLES:
            with self.subTest(yaw=yaw, pitch=pitch):
                got = matrix(rotation_quaternion(yaw, pitch))
                np.testing.assert_allclose(got, CameraPose(0, 0, 0, yaw, pitch).world_matrix()[:3, :3], atol=1e-12)
                # By hand: +yaw turns right, +pitch looks up, and the camera's right stays level.
                cp = math.cos(pitch)
                ahead = (math.sin(yaw) * cp, math.sin(pitch), -math.cos(yaw) * cp)
                np.testing.assert_allclose(got @ (0, 0, -1), ahead, atol=1e-12)
                np.testing.assert_allclose(got @ (1, 0, 0), (math.cos(yaw), 0, math.sin(yaw)), atol=1e-12)

    def test_engine_rows_of_the_basis_table(self) -> None:
        """Quaternion and Euler angles of SYSTEM_DESIGN_AGENTS.md 2.2 describe one camera per engine."""
        for yaw, pitch in _ANGLES:
            qx, qy, qz, qw = rotation_quaternion(yaw, pitch)
            rows = {
                # Godot: rotation = (+pitch, -yaw, 0) in YXZ order.
                "godot": ((qx, qy, qz, qw), about(1, -yaw) @ about(0, pitch)),
                # Panda3D, Z up: heading about Z, then pitch about X.
                "panda3d": ((qx, -qz, qy, qw), about(2, -yaw) @ about(0, pitch)),
                # Unity, left-handed: Euler(-pitch, +yaw, 0) in YXZ order.
                "unity": ((-qx, -qy, qz, qw), about(1, yaw) @ about(0, -pitch)),
            }
            for engine, (q, want) in rows.items():
                with self.subTest(engine, yaw=yaw, pitch=pitch):
                    np.testing.assert_allclose(matrix(q), want, atol=1e-12)

    def test_angular_velocity_is_the_derivative_of_the_rotation(self) -> None:
        dt = 1e-6
        for yaw, pitch in _ANGLES:
            a = CameraPose(0, 0, 0, yaw, pitch, yaw_rate=0.8, pitch_rate=-0.5)
            b = CameraPose(0, 0, 0, yaw + 0.8 * dt, pitch - 0.5 * dt)
            ra, rb = a.world_matrix()[:3, :3], b.world_matrix()[:3, :3]
            spin = (rb - ra) @ ra.T / dt
            np.testing.assert_allclose(a.ang_vel, (spin[2, 1], spin[0, 2], spin[1, 0]), atol=1e-5)

    def test_motion_goes_through_the_doorway(self) -> None:
        for link in (
            default_link(),
            PortalLink(
                "l", PortalFrame("world_a", "p", 2, 0, 1.5, math.pi / 2), PortalFrame("world_b", "p", -1, 0, 2, 0)
            ),
        ):
            p = Player(0.3, 1.0, 0.4, link=link, pitch=0.6, vx=1.0, vz=-3.0, yaw_rate=0.7, pitch_rate=0.2)
            for got in (p.camera_in("world_b"), link.transform_pose(p.camera)):
                np.testing.assert_allclose(got.vel, link.transform_velocity((1.0, 0.0, -3.0)), atol=1e-12)
                np.testing.assert_allclose(
                    got.ang_vel, link.transform_angular_velocity(p.camera.ang_vel), atol=1e-12
                )
                self.assertEqual(got.pitch, 0.6)
                # Seen from the camera, nothing changed.
                for v_in, v_out in ((p.camera.vel, got.vel), (p.camera.ang_vel, got.ang_vel)):
                    np.testing.assert_allclose(
                        got.world_matrix()[:3, :3].T @ v_out, p.camera.world_matrix()[:3, :3].T @ v_in, atol=1e-12
                    )

    def test_pixel_count_equals_the_mask_at_any_pitch(self) -> None:
        rng = np.random.default_rng(7)
        seen = 0
        for i in range(1500):
            w, h = ((320, 180), (161, 91), (90, 160))[i % 3]
            focal = h / 2 / math.tan(math.pi / 6)
            u, v = (np.arange(w) + 0.5 - w / 2) / focal, (h / 2 - np.arange(h) - 0.5) / focal
            view = DoorView(
                0.0 if i % 5 == 0 else rng.uniform(-4, 4),
                1.6 if i % 2 else rng.uniform(0.1, 3),
                rng.choice([rng.uniform(1e-3, 0.1), rng.uniform(0.1, 6)]),
                rng.choice([0.0, math.pi / 2, rng.uniform(-3.2, 3.2), rng.uniform(-1, 1)]),
                rng.choice([0.0, rng.uniform(-MAX_PITCH_RAD, MAX_PITCH_RAD), rng.uniform(-0.7, 0.7)]),
                rng.uniform(0.2, 2), rng.uniform(0.5, 3.5), 0.12,
            )
            want = int(PlaneHits.of(view, u, v).aperture(view).sum())
            self.assertEqual(count_aperture(view, w, h, focal, v), want, view)
            seen += 0 < want < w * h
        self.assertGreater(seen, 400)


class WireTests(unittest.TestCase):
    def check_camera(self, cam: dict[str, Any], want: CameraPose, fov: float) -> None:
        for key in ("x", "y", "z", "yaw", "pitch"):
            self.assertAlmostEqual(cam[key], getattr(want, key), places=12)
        np.testing.assert_allclose(matrix(cam["rot_quat"]), want.world_matrix()[:3, :3], atol=1e-12)
        np.testing.assert_allclose(cam["vel"], want.vel, atol=1e-12)
        np.testing.assert_allclose(cam["ang_vel"], want.ang_vel, atol=1e-12)
        self.assertEqual(cam["fov_v_deg"], fov)

    def test_v02_request_carries_the_whole_pose(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, running(mock_pair(Path(tmp)), width=160, height=90) as (
            s, _, sent,
        ):
            p = s.new_player(x=0.4)
            p.look(0.2, 0.3, 0.1)
            p.walk(1, 1, 3.0)
            s.frame(p, 0.0)
        schema = json.loads(
            (_ROOT / "schemas" / "protocol-v1.0" / "frame_req.schema.json").read_text(encoding="utf-8")
        )["properties"]["camera"]
        cams = {m["active"]: m["camera"] for m in sent if m["type"] == "frame_req"}
        self.check_camera(cams[True], p.camera, 60.0)
        self.check_camera(cams[False], p.camera_in("world_lh"), 60.0)
        self.assertAlmostEqual(p.camera.yaw_rate, 2.0)
        self.assertAlmostEqual(math.hypot(*cams[False]["vel"]), 3.0)
        # The schema describes every field, and only the old ones are required.
        self.assertEqual(set(schema["properties"]), set(cams[True]))
        self.assertEqual(set(schema["required"]), {"x", "y", "z", "yaw", "pitch"})

    def test_v01_request_is_unchanged(self) -> None:
        sent: list[bytes] = []
        link = mock.Mock(send_all=sent.append)
        s = Session(adapters=[{"id": "a"}, {"id": "b"}], protocol="v0.1", width=16, height=9)
        s.links.update({"a": link, "b": link})
        p = Player(0.5, 4.3, -0.17, pitch=0.4, vx=1.0, yaw_rate=2.0, pitch_rate=3.0)
        black = {"a": bytes(16 * 9 * 3), "b": bytes(16 * 9 * 3)}
        with mock.patch.object(s, "_receive_all_frames_v01", return_value=(black, {}, 0.0, 0.0, "a")):
            s.frame(p, 0.25)
        self.assertEqual(
            sent,
            [
                b'{"id": 1, "t": 0.25, "x": 0.5, "z": 4.3, "yaw": -0.17, "active": true}\n',
                b'{"id": 1, "t": 0.25, "x": -0.5, "z": -4.3, "yaw": 2.971592653589793, "active": false}\n',
            ],
        )

    def test_multi_world_session_sends_its_own_field_of_view(self) -> None:
        graph = load_portal_graph(_ROOT / "tests" / "pair_template_mock.json")
        sent: list[dict[str, Any]] = []
        send = graph_module.FrameChannel.send_frame

        def spy(channel: Any, msg: dict[str, Any], *a: Any, **k: Any) -> Any:
            sent.append(msg)
            return send(channel, msg, *a, **k)

        cam = CameraPose(0.2, 1.6, 3.5, 0.1, 0.3, "studio")
        reds = {}
        for fov in (60.0, 90.0):
            sent.clear()
            with mock.patch.object(graph_module.FrameChannel, "send_frame", spy):
                with MultiWorldSession(graph, width=160, height=90, fov_y_deg=fov) as session:
                    session.launch()
                    frames = session.frame("studio", cam, 0.0)["frames"]
            cams = {m["active"]: m["camera"] for m in sent if m["type"] == "frame_req"}
            self.check_camera(cams[True], cam, fov)
            self.check_camera(cams[False], graph.links[0].transform_pose(cam), fov)
            for world_id, active in (("studio", True), ("annex", False)):
                render = render_scene if active else render_scene_lh
                self.assertEqual(frames[world_id], render(160, 90, cams[active], 0.0)[0])
            image = np.frombuffer(frames["studio"], np.uint8).reshape(90, 160, 3)
            reds[fov] = int((image == (235, 45, 45)).all(axis=-1).sum())
        # A cube of the same size covers a third of the area when tan(fov / 2) grows from 0.58 to 1.
        self.assertAlmostEqual(reds[90.0] / reds[60.0], 1 / 3, delta=0.08)


class PlayerTests(unittest.TestCase):
    def test_looking_is_clamped_and_reports_its_speed(self) -> None:
        p = Player()
        p.look(0.1, 0.05, 0.02)
        np.testing.assert_allclose((p.yaw, p.pitch, p.yaw_rate, p.pitch_rate), (0.1, 0.05, 5.0, 2.5))
        p.look(0.0, 9.0, 0.5)
        self.assertEqual(p.pitch, MAX_PITCH_RAD)
        self.assertAlmostEqual(p.pitch_rate, (MAX_PITCH_RAD - 0.05) / 0.5)
        p.look(0.0, -99.0, 0.5)
        self.assertEqual(p.pitch, -MAX_PITCH_RAD)
        p.look(0.0, -1.0, 0.5)
        self.assertEqual((p.pitch, p.pitch_rate), (-MAX_PITCH_RAD, 0.0))

    def test_walking_ignores_the_pitch(self) -> None:
        for pitch in (0.0, MAX_PITCH_RAD, -1.0):
            p = Player(0.0, 5.0, 0.5, pitch=pitch)
            p.walk(1, -1, 3.8)
            self.assertAlmostEqual(math.hypot(p.vx, p.vz), 3.8)
            p.walk(1, 0, 3.8)
            p.move(0.1)
            np.testing.assert_allclose(
                (p.x, p.y, p.z, p.pitch), (0.38 * math.sin(0.5), 1.6, 5 - 0.38 * math.cos(0.5), pitch), atol=1e-12
            )

    def test_pitch_goes_through_the_doorway(self) -> None:
        p = Player(0.2, 0.1, 0.1, pitch=0.6)
        p.walk(1, 0, 4.0)
        p.move(0.1)
        self.assertEqual((p.side, p.pitch), (1, 0.6))


@contextlib.contextmanager
def dummy_window() -> Iterator[tuple[Any, mock.Mock]]:
    """Yield (pygame, ``pg.mouse.set_relative_mode``). That one is replaced, because SDL's dummy driver
    does not have it on Windows."""
    import pygame as pg

    with mock.patch.dict(os.environ, {"SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy"}):
        pg.display.quit()
        pg.display.init()
        pg.display.set_mode((64, 36))
        pg.event.clear()
        try:
            with mock.patch.object(pg.mouse, "set_relative_mode") as relative:
                yield pg, relative
        finally:
            pg.display.quit()


class ControlsTests(unittest.TestCase):
    """The app's mouse and keys, with made-up events and SDL's dummy window."""

    def test_mouse_look_and_escape(self) -> None:
        with dummy_window() as (pg, relative):
            none = defaultdict(int)
            c, p = PlayerControls(tilt=True), Player()
            move = pg.event.Event(pg.MOUSEMOTION, rel=(10, -20), buttons=(0, 0, 0))
            c.handle(move)
            c.steer(p, none, 0.02)
            self.assertEqual((p.yaw, p.pitch), (0.0, 0.0), "the free mouse must not turn the view")
            self.assertIn("Exit", c.hint())

            c.handle(pg.event.Event(pg.MOUSEBUTTONDOWN, button=1, pos=(5, 5)))
            self.assertEqual(relative.mock_calls, [mock.call(True)])
            self.assertIn("Free the mouse", c.hint())
            c.handle(move)
            c.handle(move)
            c.steer(p, none, 0.02)
            np.testing.assert_allclose((p.yaw, p.pitch), (20 * MOUSE_RAD_PER_PX, 40 * MOUSE_RAD_PER_PX))
            self.assertAlmostEqual(p.yaw_rate, 1000 * MOUSE_RAD_PER_PX)
            c.steer(p, none, 0.02)
            self.assertEqual(p.yaw_rate, 0.0, "one movement counts once")

            escape = pg.event.Event(pg.KEYDOWN, key=pg.K_ESCAPE)
            self.assertIsNone(c.handle(escape))
            self.assertEqual(relative.mock_calls, [mock.call(True), mock.call(False)])
            self.assertEqual(c.handle(escape), QUIT)
            self.assertEqual(relative.call_count, 2)

            c.capture(True)
            self.assertIsNone(c.handle(pg.event.Event(pg.WINDOWFOCUSLOST)))
            self.assertFalse(c.captured)
            self.assertEqual(relative.mock_calls[2:], [mock.call(True), mock.call(False)])
            self.assertEqual(c.handle(pg.event.Event(pg.QUIT)), QUIT)
            self.assertEqual(c.handle(pg.event.Event(pg.KEYDOWN, key=pg.K_r)), RECENTER)

    def test_keys_look_and_walk(self) -> None:
        import pygame as pg

        for tilt in (True, False):
            keys = defaultdict(int, {pg.K_UP: 1, pg.K_RIGHT: 1, pg.K_w: 1})
            p = Player()
            c = PlayerControls(tilt=tilt)
            c.steer(p, keys, 0.1)
            self.assertAlmostEqual(p.yaw, 0.1 * KEY_RAD_PER_S)
            self.assertAlmostEqual(p.pitch, 0.1 * KEY_RAD_PER_S if tilt else 0.0)
            self.assertAlmostEqual(math.hypot(p.vx, p.vz), 3.8)
            self.assertLess(p.vz, -3.0)
            self.assertIn("Look" if tilt else "Turn", c.hint())

    def _play(self, pg: Any, session: Any, events: list[list[Any]], frame_limit: int = 50) -> None:
        pg.font.init()
        with mock.patch.object(pg.event, "get", side_effect=events):
            app.play(session, frame_limit=frame_limit)

    def test_play_goes_on_without_mouse_look(self) -> None:
        """Some systems cannot give the mouse away. The app says so once and keeps running."""
        with tempfile.TemporaryDirectory() as tmp, dummy_window() as (pg, relative), running(
            mock_pair(Path(tmp)), width=160, height=90
        ) as (s, err, sent):
            relative.side_effect = pg.error("No relative mode implementation available")
            click = pg.event.Event(pg.MOUSEBUTTONDOWN, button=1, pos=(5, 5))
            move = pg.event.Event(pg.MOUSEMOTION, rel=(0, -100), buttons=(0, 0, 0))
            self._play(pg, s, [[click], [click, move], [pg.event.Event(pg.KEYDOWN, key=pg.K_ESCAPE)]])
            self.assertEqual(err.getvalue().count("No mouse look here"), 1, err.getvalue())
            self.assertEqual(relative.call_count, 1)
            self.assertEqual([m["camera"]["pitch"] for m in sent if m.get("active")], [0.0, 0.0])
            c = PlayerControls(tilt=True)
            c.capture(True)
            self.assertNotIn("click", c.hint())
            self.assertIn("Exit", c.hint())

    def test_play_gives_the_mouse_back_at_its_frame_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, dummy_window() as (pg, relative), running(
            mock_pair(Path(tmp)), width=160, height=90
        ) as (s, _, _):
            self._play(pg, s, [[pg.event.Event(pg.MOUSEBUTTONDOWN, button=1, pos=(5, 5))], []], frame_limit=2)
            self.assertEqual(relative.mock_calls, [mock.call(True), mock.call(False)])

    def test_play_sends_the_pitch(self) -> None:
        """The app's loop from key and mouse events to the requests; R and the second Esc end as shown."""
        with tempfile.TemporaryDirectory() as tmp, dummy_window() as (pg, _), running(
            mock_pair(Path(tmp)), width=160, height=90
        ) as (s, _, sent):
            frames = [
                [pg.event.Event(pg.MOUSEBUTTONDOWN, button=1, pos=(5, 5))],
                [pg.event.Event(pg.MOUSEMOTION, rel=(0, -100), buttons=(0, 0, 0))],
                [pg.event.Event(pg.KEYDOWN, key=pg.K_ESCAPE)],
                [pg.event.Event(pg.KEYDOWN, key=pg.K_r)],
                [pg.event.Event(pg.KEYDOWN, key=pg.K_ESCAPE)],
            ]
            self._play(pg, s, frames)
        pitches = [m["camera"]["pitch"] for m in sent if m["type"] == "frame_req" and m["active"]]
        up = 100 * MOUSE_RAD_PER_PX
        np.testing.assert_allclose(pitches, [0.0, up, up, 0.0], atol=1e-12)


class AdapterTests(unittest.TestCase):
    def test_left_handed_mock_draws_the_same_from_quaternion_and_angles(self) -> None:
        for yaw, pitch in ((0.0, 0.0), (0.3, 0.4), (-0.4, -0.5), (0.1, 1.2)):
            cam = CameraPose(0.2, 1.6, 4.0, yaw, pitch).to_wire(60.0)
            angles = {k: v for k, v in cam.items() if k != "rot_quat"}
            pictures = [
                np.frombuffer(render(160, 90, c, 0.0)[0], np.uint8).reshape(90, 160, 3).astype(int)
                for render, c in ((render_scene_lh, cam), (render_scene_lh, angles), (render_scene, angles))
            ]
            for other in pictures[1:]:
                # The two scenes differ a little in two colours.
                changed = (np.abs(pictures[0] - other).max(axis=-1) > 16).sum()
                self.assertLessEqual(int(changed), 2, (yaw, pitch))


class RotationConformanceTests(unittest.TestCase):
    """``camera_rotation`` must accept right adapters and name what is wrong with the others."""

    BASIS = "    right, up, forward = _rh_camera_basis(yaw, pitch)\n"
    LH = '_lh_basis_from_quaternion(camera["rot_quat"])'

    def _check(self, side: int, edits: dict[str, str]) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as tmp:
            worlds = mock_pair(Path(tmp), {side: edits})
            path = Path(tmp) / "worlds.json"
            path.write_text(json.dumps(worlds), encoding="utf-8")
            report = run_conformance(path, adapter_id=worlds[side]["id"], checks=("camera_rotation",))
            # A check that was not asked for, such as axis_markers, must not decide the result.
            self.assertEqual(set(report["checks"]), {"manifest", "handshake_and_auth", "camera_rotation"})
            self.assertEqual(report["passed"], report["checks"]["camera_rotation"]["passed"])
            return report["checks"]["camera_rotation"]

    def test_accepts_right_adapters(self) -> None:
        for side in (0, 1):
            result = self._check(side, {})
            self.assertTrue(result["passed"] and result["verified"], result)

    def test_finds_wrong_rotations(self) -> None:
        def basis(code: str) -> dict[str, str]:
            return {self.BASIS: self.BASIS + code}

        roll = (
            "    right, up = math.cos({0}) * right + math.sin({0}) * up, "
            "math.cos({0}) * up - math.sin({0}) * right\n"
        )
        wrong_order = (
            "    cy, sy, cp, sp = math.cos(yaw), math.sin(yaw), math.cos(pitch), math.sin(pitch)\n"
            "    right, up, forward = (np.array(a, np.float32) for a in ((cy, -sy * sp, sy * cp), (0, cp, sp), "
            "(sy, cy * sp, -cy * cp)))\n"
        )
        cases = {
            "pitch is ignored": {self.BASIS: self.BASIS.replace("pitch", "0.0")},
            "pitch has the wrong sign": {self.BASIS: self.BASIS.replace("pitch", "-pitch")},
            "yaw has the wrong sign": {self.BASIS: self.BASIS.replace("yaw", "-yaw")},
            "wrong order": basis(wrong_order),
            "rolled to the left": basis(roll.format(0.12)),
            "rolled to the right": basis(roll.format(-0.12)),
            "too large or small": {self.BASIS: self.BASIS.replace("pitch", "1.25 * pitch")},
        }
        for message, edits in cases.items():
            with self.subTest(message):
                result = self._check(0, edits)
                self.assertFalse(result["passed"], result)
                self.assertIn(message, result["detail"])
        with self.subTest("left-handed adapter that forgets to convert the quaternion"):
            result = self._check(1, {"-rot_quat[0], -rot_quat[1], rot_quat[2]": "*rot_quat[:3]"})
            self.assertFalse(result["passed"], result)

    def _look(
        self, turned: Any = None, drawn_over: Any = None, render: Any = render_scene_lh, edit: Any = None
    ) -> tuple[str, str]:
        """Judge pictures drawn here: with another rotation than asked for, or with something drawn over."""
        count = 0

        def shot(x: float, z: float, yaw: float, pitch: float) -> np.ndarray:
            nonlocal count
            count += 1
            cam = CameraPose(x, 1.6, z, yaw, pitch).to_wire(60.0)
            if turned is not None:
                cam["rot_quat"] = turned(yaw, pitch)
            if edit is not None:
                edit(cam)
            image = np.frombuffer(render(160, 90, cam, 1.0)[0], np.uint8).reshape(90, 160, 3)
            return image if drawn_over is None else drawn_over(image.copy(), count)

        try:
            result = _check_camera_rotation(shot)
        except AssertionError as exc:
            return "FAIL", str(exc)
        return "PASS" if result["verified"] else "PARTIAL", result["detail"]

    def test_finds_wrong_rotations_in_the_left_handed_mock(self) -> None:
        def product(a: Any, b: Any) -> list[float]:
            (ax, ay, az, aw), (bx, by, bz, bw) = a, b
            return [
                aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx,
                aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz,
            ]

        quat = rotation_quaternion
        sin, cos = math.sin(0.06), math.cos(0.06)
        for message, turned in {
            "pitch is ignored": lambda yaw, pitch: quat(yaw, 0.0),
            "pitch has the wrong sign": lambda yaw, pitch: quat(yaw, -pitch),
            "yaw has the wrong sign": lambda yaw, pitch: quat(-yaw, pitch),
            "wrong order": lambda yaw, pitch: product(quat(0.0, pitch), quat(yaw, 0.0)),
            "rolled to the left": lambda yaw, pitch: product(quat(yaw, pitch), (0, 0, sin, cos)),
            "rolled to the right": lambda yaw, pitch: product(quat(yaw, pitch), (0, 0, -sin, cos)),
        }.items():
            with self.subTest(message):
                status, detail = self._look(turned)
                self.assertEqual(status, "FAIL", detail)
                self.assertIn(message, detail)

    def test_right_cameras_with_something_over_the_picture_never_fail(self) -> None:
        rows, cols = np.mgrid[:90, :160]
        radius = np.hypot((cols - 79.5) / 80, (rows - 44.5) / 45)[..., None]
        noise = np.random.default_rng(0)

        def label(image: np.ndarray, _n: int) -> np.ndarray:
            image[3:15, 4:60] = (20, 30, 50)
            image[5:13:2, 6:58:3] = 240
            return image

        def counter(image: np.ndarray, n: int) -> np.ndarray:
            image = label(image, n)
            image[4:10, 40 : 41 + n] = 255
            return image

        def weapon(image: np.ndarray, _n: int) -> np.ndarray:
            image[50:, 53:107] = (200, 180, 40)
            return image

        effects = {
            "label": ({"PASS"}, label),
            "counter": ({"PASS"}, counter),
            "vignette": ({"PASS"}, lambda image, _n: image * np.clip(1.1 - 0.5 * radius**2, 0, 1)),
            "exposure": ({"PASS"}, lambda image, _n: image * (110 / image.mean())),
            "view model": ({"PASS", "PARTIAL"}, weapon),
            "flashlight": ({"PASS", "PARTIAL"}, lambda image, _n: image / (1 + radius**2) ** 2),
            "film grain": ({"PARTIAL"}, lambda image, _n: image + noise.normal(0, 30, image.shape)),
        }
        for name, (allowed, effect) in effects.items():
            def drawn(image: np.ndarray, n: int, effect: Any = effect) -> np.ndarray:
                return np.clip(effect(image, n), 0, 255).astype(np.uint8)

            with self.subTest(name):
                status, detail = self._look(drawn_over=drawn)
                self.assertIn(status, allowed, detail)
                # They must not hide a real mistake either, except where they drown the picture.
                if name != "film grain":
                    status, detail = self._look(lambda yaw, pitch: rotation_quaternion(yaw, 0.0), drawn)
                    self.assertEqual(status, "FAIL", detail)
                    self.assertIn("pitch is ignored", detail)

    def test_an_ignored_yaw_is_found_in_a_textured_room(self) -> None:
        """The mock's scene shows too little straight ahead to tell, so this draws a room with patterned walls.

        They are far away: every spot then shows nearly the same picture if yaw is ignored.
        """
        rows, cols = np.mgrid[:90, :160]
        focal = 45 / math.tan(math.pi / 6)
        shade = np.clip(1.1 - 0.5 * np.hypot((cols - 79.5) / 80, (rows - 44.5) / 45) ** 2, 0, 1)[..., None]

        def room(_w: int, _h: int, cam: dict[str, Any], _t: float) -> tuple[bytes, None]:
            x, y, z, w = cam["rot_quat"]
            right = np.array([1 - 2 * (y * y + z * z), 2 * (x * y + w * z), 2 * (x * z - w * y)])
            up = np.array([2 * (x * y - w * z), 1 - 2 * (x * x + z * z), 2 * (y * z + w * x)])
            ray = ((cols - 79.5) / focal)[..., None] * right + ((44.5 - rows) / focal)[..., None] * up
            ray = ray - np.cross(right, up)
            eye = np.array([cam["x"], cam["y"], cam["z"]])
            with np.errstate(divide="ignore", invalid="ignore"):
                walls = (np.where(ray > 0, (90.0, 60.0, 90.0), (-90.0, -60.0, -90.0)) - eye) / ray
            hit = eye + ray * np.nanmin(np.where(walls > 0, walls, np.inf), axis=-1, keepdims=True)
            waves = np.sin(hit * (0.11, 0.17, 0.13) + np.roll(hit, 1, axis=-1) * 0.09)
            return (128 + 100 * waves).clip(0, 255).astype(np.uint8).tobytes(), None

        def vignette(image: np.ndarray, _n: int) -> np.ndarray:
            return (image * shade).astype(np.uint8)

        for name, drawn in {"clean": None, "vignette": vignette}.items():
            with self.subTest(name):
                status, detail = self._look(render=room, drawn_over=drawn)
                self.assertEqual(status, "PASS", detail)
                for message, turned in {
                    "yaw is ignored": lambda yaw, pitch: rotation_quaternion(0.0, pitch),
                    "pitch is ignored": lambda yaw, pitch: rotation_quaternion(yaw, 0.0),
                }.items():
                    status, detail = self._look(turned, drawn, room)
                    self.assertEqual(status, "FAIL", detail)
                    self.assertIn(message, detail)

    def test_a_vignette_over_an_empty_scene_is_unverified(self) -> None:
        """It stays in place like the picture of a camera that ignores its pitch."""
        rows, cols = np.mgrid[:90, :160]
        shade = np.clip(1.1 - 0.5 * np.hypot((cols - 79.5) / 80, (rows - 44.5) / 45) ** 2, 0, 1)[..., None]

        def sky(_w: int, _h: int, cam: dict[str, Any], _t: float) -> tuple[bytes, None]:
            right, up, back = CameraPose(0, 0, 0, cam["yaw"], cam["pitch"]).world_matrix()[:3, :3].T
            focal = 45 / math.tan(math.pi / 6)
            ray = -back + ((cols - 79.5) / focal)[..., None] * right + ((44.5 - rows) / focal)[..., None] * up
            height = ray[..., 1:2] / np.linalg.norm(ray, axis=-1, keepdims=True)
            return ((100 + 90 * height) * shade * (1.0, 0.8, 0.6)).astype(np.uint8).tobytes(), None

        status, detail = self._look(render=sky)
        self.assertEqual(status, "PARTIAL", detail)
        flat = (120 * shade * np.ones(3)).astype(np.uint8).tobytes()
        status, detail = self._look(render=lambda *_: (flat, None))
        self.assertEqual(status, "PARTIAL", detail)
        self.assertIn("all the same", detail)

    def test_an_unknown_fault_is_unverified_and_names_possible_causes(self) -> None:
        status, detail = self._look(edit=lambda cam: cam.update(fov_v_deg=78.0))
        self.assertEqual(status, "PARTIAL", detail)
        for cause in ("HUD", "vignette", "exposure", "field of view"):
            self.assertIn(cause, detail)
        # That is a failure where the check must verify something.
        with tempfile.TemporaryDirectory() as tmp:
            worlds = mock_pair(Path(tmp), {0: {"math.radians(float(camera": "1.3 * math.radians(float(camera"}})
            template = json.loads(_TEMPLATE_MANIFEST.read_text("utf-8"))
            worlds[0].update(title="T", capabilities=template["capabilities"])
            path = Path(tmp) / "worlds.json"
            path.write_text(json.dumps(worlds), encoding="utf-8")
            argv = ["x", "--manifest", str(path), "--id", "world_rh", "--checks", "camera_rotation"]
            for extra, code in (([], 0), (["--require-verified"], 1)):
                out = io.StringIO()
                with mock.patch("sys.argv", argv + extra), contextlib.redirect_stdout(out):
                    with contextlib.redirect_stderr(out):
                        self.assertEqual(conformance_main(), code, out.getvalue())
                self.assertIn("PARTIAL", out.getvalue())

    def test_an_empty_scene_is_unverified(self) -> None:
        result = self._check(0, {"            img[closer] = color": "            pass"})
        self.assertTrue(result["passed"], result)
        self.assertFalse(result["verified"])
        self.assertRegex(result["detail"], "shows too little|all the same")


if __name__ == "__main__":
    unittest.main()
