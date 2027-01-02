"""Phase 3 foreground occlusion (W3.1): near/far agreement, depth negotiation and pillar silhouettes.

The mock tests run two adapters that are not the reference worlds: the SDK template and the left-handed
mock. The live tests need Godot (the GODOT variable or .tools/) and Panda3D.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import math
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator
from unittest import mock

import numpy as np
import pygame as pg

from relay.compositor.gpu_compositor import is_available as gpu_is_available
from relay.graph import load_portal_graph
from relay.portal.depth import ProjectionRange, depth_without_background
from relay.portal.geometry import Player, count_aperture_pixels, make_grid, mask
from relay.portal.transforms import CameraPose, PortalFrame, PortalProjector
from relay.session import session as session_module
from relay.session.handshake import negotiate_hello, resolve_adapter_command
from relay.session.session import Session
from tests.analytic_scene import edge_distance_ok, godot_world, panda_world
from tests.verifier_stubs import load_root_cli
from tools.analytic_depth import PILLAR, PILLAR_VARIANT, Box, interior, render_depth
from tools.relay_conformance import DEPTH_MAX_ERROR_M, check_depth_plane

_ROOT = Path(__file__).resolve().parents[1]
_TEMPLATE = _ROOT / "sdk" / "adapter_template" / "adapter.py"
_MOCK_LH = _ROOT / "tests" / "mock_lh_adapter.py"
_EPS_M = 0.005

# Boxes of the SDK template and the left-handed mock; both show the same scene. The animated box is left
# out, so views must not show it in front of the doorway plane.
_MARKERS = [
    Box((1.2, 1.6, 2.0), (0.5, 0.5, 0.5)),
    Box((0.0, 2.5, 2.0), (0.5, 0.5, 0.5)),
    Box((0.0, 1.6, 1.5), (0.5, 0.7, 0.5)),
]


# Strafes past the pillar, so it covers the doorway, its trim and the wall, then turns and tilts.
VIEWS = [
    (-0.6, 4.3, 0.0, 0.0),
    (0.4, 4.3, 0.0, 0.0),
    (1.4, 4.3, 0.0, 0.0),
    (2.4, 4.0, -0.35, 0.0),
    (0.5, 3.4, 0.1, 0.25),
    (-0.8, 3.8, 0.3, -0.3),
]


def door_plane(cam: CameraPose, width: int, height: int) -> tuple[np.ndarray, np.ndarray]:
    """Return the planar depth of the doorway plane z=0 and where the host draws on it (y >= 0)."""
    focal = height / 2 / math.tan(math.pi / 6)
    u = (np.arange(width) + 0.5 - width / 2) / focal
    v = (height / 2 - np.arange(height) - 0.5) / focal
    rays = cam.forward() + u[None, :, None] * cam.right() + v[:, None, None] * cam.up()
    with np.errstate(divide="ignore"):
        t = np.where(rays[..., 2] < 0, -cam.z / rays[..., 2], np.inf)
    return t, np.isfinite(t) & (cam.y + np.where(np.isfinite(t), t, 0) * rays[..., 1] >= 0)


def surface_rgb(surf: Any) -> np.ndarray:
    import pygame as pg

    w, h = surf.get_size()
    return np.frombuffer(pg.image.tobytes(surf, "RGB"), np.uint8).reshape(h, w, 3).copy()


def local_rgb(session: Session, side: int) -> np.ndarray:
    """Return the active world's own image of the last frame, top row first."""
    raw = np.frombuffer(session._last_raw_frames[side], np.uint8)
    img = raw.reshape(session.height, session.width, 3)
    bottom_up = session.negotiated[side]["selected_features"]["origin"] == "bottom_left"
    return img[::-1].copy() if bottom_up else img.copy()


def mock_pair(tmp: Path, edits: dict[int, dict[str, str]] | None = None) -> list[dict[str, Any]]:
    """Return manifests of the template and the left-handed mock, with text edits to break one."""
    out = []
    for side, (name, src) in enumerate((("world_rh", _TEMPLATE), ("world_lh", _MOCK_LH))):
        text = src.read_text(encoding="utf-8")
        for old, new in (edits or {}).get(side, {}).items():
            if old not in text:
                raise AssertionError(f"{src.name} does not contain {old!r}")
            text = text.replace(old, new)
        path = tmp / f"{name}.py"
        path.write_text(text, encoding="utf-8")
        cmd = ["{python}", str(path)]
        out.append(
            {"id": name, "platforms": ["windows", "linux"], "command": {"windows": cmd, "linux": cmd}}
        )
    return out


@contextlib.contextmanager
def running(adapters: list[dict[str, Any]], godot: str = "godot", **kwargs: Any):
    """Yield (session, stderr buffer, list of every frame_req sent)."""
    err = io.StringIO()
    sent: list[dict[str, Any]] = []
    session = Session(adapters=adapters, protocol="v0.2", transport="cpu", **kwargs)
    send = session_module.FrameChannel.send_frame

    def spy(channel: Any, msg: dict[str, Any], *args: Any, **kw: Any) -> Any:
        if msg.get("type") in ("frame_req", "hello_ack"):
            sent.append(msg)
        return send(channel, msg, *args, **kw)

    with contextlib.redirect_stderr(err), mock.patch.object(
        session_module.FrameChannel, "send_frame", spy
    ):
        try:
            session.launch(connect_timeout_s=60.0, command_vars={"godot": godot})
            yield session, err, sent
        finally:
            session.close()


class ProjectionRangeTests(unittest.TestCase):
    def test_rejects_unusable_ranges(self) -> None:
        for near, far in ((0, 1), (-1, 1), (1, 1), (2, 1), (0.1, math.inf), (math.nan, 1), (True, 5), ("1", 5)):
            with self.subTest(near=near, far=far), self.assertRaises(ValueError):
                ProjectionRange(near, far)

    def test_mismatch_allows_float32_only(self) -> None:
        want = ProjectionRange(0.025, 200.0)
        self.assertEqual(want.mismatch({"near_m": float(np.float32(0.025)), "far_m": 200.0}), "")
        self.assertIn("far_m", want.mismatch({"near_m": 0.025, "far_m": 4000.0}))
        self.assertIn("near_m", want.mismatch({"near_m": 0.0251, "far_m": 200.0}))
        for bad in (None, [], {}, {"near_m": 0.025}, {"near_m": "0.025", "far_m": 200.0}):
            self.assertTrue(want.mismatch(bad), bad)

    def test_sent_only_with_depth_or_when_set(self) -> None:
        self.assertIsNone(ProjectionRange.resolve(None, None, needed=False))
        self.assertEqual(ProjectionRange.resolve(None, None, needed=True), ProjectionRange())
        self.assertEqual(ProjectionRange.resolve(None, 50, needed=False), ProjectionRange(far_m=50))

    def test_v01_rejects_what_it_cannot_carry(self) -> None:
        for kwargs in ({"request_depth": True}, {"scene_variant": "x"}, {"far_m": 50.0}):
            with self.subTest(**kwargs), self.assertRaises(ValueError):
                Session(protocol="v0.1", adapters=[{"id": "a"}, {"id": "b"}], **kwargs)

    def test_ack_needs_the_r32f_format(self) -> None:
        def features(**caps: Any) -> dict[str, Any]:
            hello = {
                "type": "hello", "protocol_version": "1.0.0", "adapter_id": "a", "token": "t", "pid": 1,
                "engine": {"name": "n", "version": "1"}, "theme": {"title": "T"},
                "capabilities": {"transports": ["cpu_rgb8_tcp"], **caps},
            }
            ack = negotiate_hello(hello, expected_token="t", connected_ids=set(), allowed_ids={"a"})
            self.assertTrue(ack["accepted"], ack)
            return ack["selected_features"]

        self.assertTrue(features(depth_plane=True, depth_formats=["R32_SFLOAT"])["depth_plane"])
        self.assertFalse(features(depth_plane=True, depth_formats=["R16_UNORM"])["depth_plane"])
        self.assertFalse(features(depth_plane=False)["depth_plane"])

    def test_portal_graph_carries_the_range(self) -> None:
        raw = {"worlds": [{"world_id": "a"}], "links": [], "projection": {"far_m": 60}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "graph.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            self.assertEqual(load_portal_graph(path).projection, ProjectionRange(far_m=60.0))


class PitchGeometryTests(unittest.TestCase):
    def test_doorway_mask_matches_projector(self) -> None:
        for w, h in ((640, 360), (320, 180)):
            _, u, v = make_grid(w, h)
            projector = PortalProjector(w, h)
            for x, z, yaw, pitch in VIEWS + [(1.0, 0.4, 0.5, 0.6), (0.0, 4.3, 3.0, 0.2)]:
                with self.subTest(w=w, x=x, z=z, yaw=yaw, pitch=pitch):
                    p = Player(x, z, yaw, pitch=pitch)
                    want, _, _ = projector.project(
                        CameraPose(x, 1.6, z, yaw, pitch), PortalFrame("a", "p", 0, 0, 0, 0)
                    )
                    got = mask(p, u, v)[0]
                    self.assertLessEqual(int(np.count_nonzero(got ^ want)), 2)
                    self.assertEqual(count_aperture_pixels(p, w, h), int(np.count_nonzero(got)))

    def test_background_never_hides_a_far_doorway(self) -> None:
        z = depth_without_background(np.array([1.0, 39.9, 39.97, 40.0], np.float32), 40.0)
        np.testing.assert_array_equal(np.isinf(z), [False, False, True, True])


class _SilhouetteMixin(unittest.TestCase):
    def check_silhouettes(self, session: Session, side: int, boxes: list[Box], views: list[Any]) -> None:
        """Compare the drawn occlusion mask with the analytic one, for each view.

        A pixel is occluded if the composite shows the active world's own image where the same frame
        without depth shows the doorway, trim or wall. Pixels where both have the same colour are skipped.
        """
        w, h = session.width, session.height
        worlds = set(session.depth_worlds)
        in_doorway = 0
        for x, z, yaw, pitch in views:
            with self.subTest(side=side, size=(w, h), x=x, z=z, yaw=yaw, pitch=pitch):
                p = Player(x, z, yaw, side, pitch=pitch)
                session.depth_worlds = set()
                without = surface_rgb(session.frame(p, 0.5))
                plain = local_rgb(session, side)
                session.depth_worlds = set(worlds)
                with_depth = surface_rgb(session.frame(p, 0.5))
                local = local_rgb(session, side)
                np.testing.assert_array_equal(plain, local, "asking for depth changed the image")
                self.assertTrue(session.last_metrics["has_depth"])

                cam = CameraPose(x, 1.6, z, yaw, pitch)
                scene, index = render_depth([PILLAR, *boxes], cam, w, h)
                plane, drawn = door_plane(cam, w, h)
                want = drawn & (scene < plane - _EPS_M)
                same = (local == without).all(axis=-1)
                got = (with_depth == local).all(axis=-1) & ~same
                shown = (with_depth == without).all(axis=-1)
                self.assertTrue((got | shown).all(), "a pixel shows neither the world nor the doorway")
                ok, differing = edge_distance_ok(got, want, ignore=same)
                self.assertTrue(ok, f"the silhouette is off by more than 1 px ({differing} px differ)")

                pillar = want & (index == 0)
                self.assertGreater(int(np.count_nonzero(pillar & ~same)), 0.01 * w * h)
                in_doorway += int(np.count_nonzero(pillar & mask(p, session.compositor.u, session.compositor.v)[0]))
        self.assertGreater(in_doorway, 0.02 * w * h, "the pillar never covered the doorway")


class MockPairOcclusionTests(_SilhouetteMixin):
    """Occlusion between two engines the host does not know."""

    def test_silhouettes_in_both_worlds(self) -> None:
        for compositor in ("cpu", "gpu"):
            if compositor == "gpu" and not gpu_is_available():
                continue
            with self.subTest(compositor=compositor), tempfile.TemporaryDirectory() as tmp:
                with running(
                    mock_pair(Path(tmp)), width=320, height=180, compositor=compositor,
                    request_depth=True, scene_variant=PILLAR_VARIANT,
                ) as (session, err, _):
                    for side in (0, 1):
                        self.check_silhouettes(session, side, _MARKERS, VIEWS[1:4])
                    self.assertNotIn("rejected", err.getvalue())
                    self.assertNotIn("not checked", err.getvalue())

    def test_only_the_active_world_sends_depth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with running(mock_pair(Path(tmp)), width=160, height=90, request_depth=True) as (s, _, sent):
                for side in (0, 1):
                    s.frame(Player(side=side), 0.0)
        acks = [m for m in sent if m["type"] == "hello_ack"]
        self.assertEqual([a["projection"] for a in acks], [{"near_m": 0.025, "far_m": 200.0}] * 2)
        reqs = [m for m in sent if m["type"] == "frame_req"]
        self.assertEqual(len(reqs), 4)
        for req in reqs:
            self.assertEqual(req.get("request_depth", False), req["active"])

    def test_default_session_asks_for_nothing_new(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            os.environ, {"RELAY_SCENE_VARIANT": PILLAR_VARIANT}
        ):
            with running(mock_pair(Path(tmp)), width=160, height=90) as (s, err, sent):
                p = Player(0.4)
                s.frame(p, 0.0)
                self.assertFalse(s.last_metrics["has_depth"])
                self.assertEqual(s.last_metrics["bytes_rx_total"], 2 * 160 * 90 * 3)
                # A variant left over in the environment must not reach the worlds.
                _, index = render_depth([PILLAR, *_MARKERS], CameraPose(0.4, 1.6, 4.3, 0, 0), 160, 90)
                self.assertFalse((local_rgb(s, 0)[interior(index) & (index == 0)] == (225, 205, 150)).all(axis=-1).any())
        self.assertEqual(err.getvalue(), "")
        for msg in sent:
            self.assertNotIn("projection", msg)
            self.assertNotIn("request_depth", msg)

    def test_near_far_mismatch_switches_occlusion_off(self) -> None:
        ignores = {"far_m = float(projection.get(\"far_m\", FAR_M))": "far_m = 500.0"}
        with tempfile.TemporaryDirectory() as tmp:
            with running(
                mock_pair(Path(tmp), {0: ignores}), width=160, height=90,
                request_depth=True, scene_variant=PILLAR_VARIANT,
            ) as (s, err, sent):
                for _ in range(3):
                    s.frame(Player(0.4), 0.0)
                    self.assertFalse(s.last_metrics["has_depth"])
                self.assertEqual(s.depth_worlds, {"world_lh"})
                text = err.getvalue()
                self.assertEqual(text.count("depth rejected"), 1, text)
                self.assertIn("'world_rh'", text)
                self.assertIn("far_m is 500 m, expected 200 m", text)
                # The other world is not affected.
                s.frame(Player(0.4, side=1), 0.0)
                self.assertTrue(s.last_metrics["has_depth"])
        self.assertEqual(sum(bool(m.get("request_depth")) for m in sent), 2)

    def test_pair_with_one_depthless_adapter(self) -> None:
        no_depth = {'"depth_plane": True': '"depth_plane": False'}
        with tempfile.TemporaryDirectory() as tmp:
            with running(
                mock_pair(Path(tmp), {1: no_depth}), width=320, height=180,
                request_depth=True, scene_variant=PILLAR_VARIANT,
            ) as (s, err, sent):
                self.assertIn("on in world_rh; off in world_lh", err.getvalue())
                self.check_silhouettes(s, 0, _MARKERS, VIEWS[1:3])
                s.frame(Player(0.4, side=1), 0.0)
                self.assertFalse(s.last_metrics["has_depth"])
        # The host never asks the world without depth, not even while it is active.
        self.assertEqual(sum(bool(m.get("request_depth")) for m in sent), 2)

    def test_unknown_variant_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with running(mock_pair(Path(tmp)), width=160, height=90, scene_variant="nope") as (s, err, _):
                s.frame(Player(), 0.0)
        self.assertEqual(err.getvalue().count("does not have the scene variant 'nope'"), 2)


class CommandLineDefaultTests(unittest.TestCase):
    """What relay.py does without --protocol, --occlusion (ADR-026) or --compositor (ADR-030), in every mode."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.cli = load_root_cli()

    def _main(self, *args: str, **patches: Any) -> tuple[int, str]:
        """Run relay.py in this process; return its exit code and its stderr."""
        with (
            mock.patch.object(sys, "argv", ["relay.py", *args]),
            mock.patch.multiple(self.cli, **{"play": self.cli.play, **patches}),
            mock.patch.dict(os.environ, {"SDL_VIDEODRIVER": "dummy"}),
            contextlib.redirect_stderr(io.StringIO()) as err,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            try:
                self.cli.main()
            except SystemExit as exc:
                return int(exc.code), err.getvalue()
        return 0, err.getvalue()

    def test_the_record_names_only_worlds_with_depth(self) -> None:
        for depth_worlds, note in (({"b"}, "b"), ({"b", "a"}, "a+b"), (set(), "off")):
            session = SimpleNamespace(world_ids=("a", "b"), depth_worlds=depth_worlds)
            self.assertEqual(self.cli._occlusion_note(session), note)

    def test_the_old_protocol_says_why_occlusion_is_off(self) -> None:
        for protocol, asked, said in (
            ("v0.1", False, "off (protocol v0.1 cannot carry depth)\n"), ("v0.2", False, "off\n"), ("v0.2", True, "")
        ):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.cli._report_occlusion_off(SimpleNamespace(protocol=protocol, request_depth=asked))
            self.assertEqual(err.getvalue(), said and f"[relay] Foreground occlusion: {said}")

    def test_protocol_and_occlusion_in_every_mode(self) -> None:
        class Created(Exception):
            pass

        def session(**kwargs: Any) -> Any:
            raise Created(kwargs["protocol"], kwargs["request_depth"])

        pair = ("--config", str(_ROOT / "tests" / "pair_template_mock.json"))
        v1, v2 = ("--protocol", "v0.1"), ("--protocol", "v0.2")
        with tempfile.TemporaryDirectory() as tmp:
            bench = ("--bench", "--smoke", "--out-dir", tmp)
            for args, want in (
                # Playing.
                ((), ("v0.2", True)),
                (pair, ("v0.2", True)),
                (v2, ("v0.2", True)),
                (("--protocol", "v1.0"), ("v1.0", True)),
                (("--no-occlusion",), ("v0.2", False)),
                (v1, ("v0.1", False)),
                ((*v1, "--no-occlusion"), ("v0.1", False)),
                # Scripted runs stay comparable with earlier ones.
                (("--check",), ("v0.1", False)),
                (("--check", *v2), ("v0.2", False)),
                (("--check", *v2, *pair), ("v0.2", False)),
                (("--check", *v2, "--occlusion"), ("v0.2", True)),
                (bench, ("v0.1", False)),
                ((*bench, *v2), ("v0.2", False)),
                ((*bench, *v2, "--occlusion"), ("v0.2", True)),
                (("--barcode-sweep", *v2), ("v0.2", False)),
                (("--barcode-sweep", *v2, "--occlusion"), ("v0.2", True)),
            ):
                with self.subTest(args=args), self.assertRaises(Created) as made:
                    self._main(*args, Session=session)
                with self.subTest(args=args):
                    self.assertEqual(made.exception.args, want)
            # Only an explicit --occlusion is an error on v0.1.
            for args in (v1, ("--check",), bench):
                with self.subTest(args=args):
                    code, err = self._main(*args, "--occlusion", Session=session)
                    self.assertEqual(code, 2)
                    self.assertIn("--occlusion requires --protocol v0.2", err)
            for args in (("--barcode-sweep",), ("--check", *pair)):
                with self.subTest(args=args):
                    self.assertEqual(self._main(*args, Session=session)[0], 2)

    def test_compositor_in_every_mode(self) -> None:
        class Created(Exception):
            pass

        def session(**kwargs: Any) -> Any:
            raise Created(kwargs["compositor"], kwargs["transport"])

        pair = ("--config", str(_ROOT / "tests" / "pair_template_mock.json"))
        v2 = ("--protocol", "v0.2")
        with tempfile.TemporaryDirectory() as tmp:
            bench = ("--bench", "--smoke", "--out-dir", tmp)
            for args, want in (
                # Playing.
                ((), ("auto", "cpu")),
                (pair, ("auto", "cpu")),
                (("--protocol", "v0.1"), ("auto", "cpu")),
                (("--present", "cpu"), ("auto", "cpu")),
                (("--transport", "auto"), ("auto", "auto")),
                (("--transport", "gpu"), ("gpu", "gpu")),
                # Scripted runs stay comparable with earlier ones.
                (("--check",), ("cpu", "cpu")),
                (bench, ("cpu", "cpu")),
                (("--barcode-sweep", *v2), ("cpu", "cpu")),
                (("--check", "--transport", "auto"), ("cpu", "auto")),
                (("--check", "--transport", "gpu"), ("gpu", "gpu")),
                ((*bench, "--transport", "gpu"), ("gpu", "gpu")),
                (("--barcode-sweep", *v2, "--transport", "gpu"), ("gpu", "gpu")),
            ):
                # An explicit --compositor always wins.
                for extra, compositor in (((), want[0]), *((("--compositor", c), c) for c in ("cpu", "gpu", "auto"))):
                    with self.subTest(args=args, extra=extra):
                        with self.assertRaises(Created) as made:
                            self._main(*args, *extra, Session=session)
                        self.assertEqual(made.exception.args, (compositor, want[1]))
        # Possible now without --compositor, so only the missing OpenGL of this display ends it.
        code, err = self._main("--present", "gpu", Session=session)
        self.assertEqual(code, 1)
        self.assertIn("no OpenGL 3.3 window", err)

    def test_playing_without_opengl_uses_the_cpu_compositor_and_says_why(self) -> None:
        seen: list[Any] = []

        def play(session: Any, dump_frame: Any) -> None:
            real_play(session, 2)
            picture = pg.surfarray.array3d(pg.display.get_surface())
            seen.append((type(session.compositor).__name__, session.presenter, picture.std() > 10.0))

        real_play = self.cli.play
        no_gl = mock.patch("moderngl.create_standalone_context", side_effect=RuntimeError("no GL: test"))
        no_module = mock.patch.dict(sys.modules, {"moderngl": None})
        for broken, why in ((no_gl, "no GL: test"), (no_module, "import of moderngl halted")):
            for args, said in (((), 1), (("--present", "cpu"), 1), (("--compositor", "cpu"), 0)):
                with self.subTest(why=why, args=args), tempfile.TemporaryDirectory() as tmp, broken:
                    adapters = mock_pair(Path(tmp))
                    code, err = self._main(
                        "--width", "160", "--height", "90", *args, play=play,
                        Session=lambda _real=self.cli.Session, **kw: _real(**{**kw, "adapters": adapters}),
                    )
                    self.assertEqual(code, 0, err)
                    self.assertEqual(seen.pop(), ("CpuRgbCompositor", None, True))
                    lines = [line for line in err.splitlines() if "using the CPU compositor instead" in line]
                    self.assertEqual(len(lines), said, err)
                    self.assertTrue(all(why in line for line in lines), err)

    def test_playing_says_where_occlusion_is_on(self) -> None:
        no_depth = {'"depth_plane": True': '"depth_plane": False'}
        frames: list[bool] = []

        def play(session: Any, dump_frame: Any) -> None:
            real_play(session, 2)
            frames.append(session.last_metrics["has_depth"])

        real_play = self.cli.play
        for args, edits, line, has_depth in (
            ((), {}, "on in world_rh, world_lh\n", True),
            ((), {1: no_depth}, "on in world_rh; off in world_lh (adapter has no depth plane", True),
            ((), {0: no_depth, 1: no_depth}, "on in no world; off in world_rh, world_lh", False),
            (("--no-occlusion",), {}, "off\n", False),
        ):
            with self.subTest(args=args, edits=sorted(edits)), tempfile.TemporaryDirectory() as tmp:
                adapters = mock_pair(Path(tmp), edits)
                code, err = self._main(
                    "--width", "160", "--height", "90", *args, play=play,
                    Session=lambda _real=self.cli.Session, **kw: _real(**{**kw, "adapters": adapters}),
                )
                self.assertEqual(code, 0, err)
                self.assertEqual(err.count("Foreground occlusion"), 1, err)
                self.assertIn(f"Foreground occlusion: {line}", err)
                self.assertEqual(frames.pop(), has_depth)

    def test_scripted_results_record_whether_it_was_on(self) -> None:
        pair = ("--config", str(_ROOT / "tests" / "pair_template_mock.json"), "--protocol", "v0.2")
        size = ("--smoke", "--uncapped", "--width", "160", "--height", "90", "--barcode-frames", "4")
        for extra, note in (((), "off"), (("--occlusion",), "studio+annex")):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as tmp:
                code, err = self._main("--bench", *pair, *size, "--out-dir", tmp, *extra)
                self.assertEqual(code, 0, err)
                self.assertEqual(err.count("Foreground occlusion: off\n"), int(note == "off"))
                # These worlds draw no barcode, so the sweep fails, but it writes its report first.
                with self.assertRaisesRegex(AssertionError, "BARCODE SWEEP FAIL"):
                    self._main("--barcode-sweep", *pair, *size, "--out-dir", tmp, *extra)
                with open(Path(tmp) / "bench_frames.csv", newline="", encoding="utf-8") as fh:
                    notes = {row["notes"] for row in csv.DictReader(fh)}
                self.assertEqual(notes, {f"uncapped;present=cpu;occlusion={note}"})
                host = json.loads((Path(tmp) / "env_host.json").read_text(encoding="utf-8"))
                self.assertEqual(host["occlusion_requested"], note != "off")
                report = json.loads((Path(tmp) / "barcode_report.json").read_text(encoding="utf-8"))
                self.assertEqual(report["occlusion"], note)


class DepthConformanceTests(unittest.TestCase):
    """The depth check must reject each kind of wrong depth and accept every correct adapter."""

    OUT = "        depth_bytes = depth.tobytes()\n"
    NO_PILLAR = {'"RELAY_SCENE_VARIANT", ""': '"OTHER", ""'}

    def _check(self, side: int, edits: dict[str, str], **size: int) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as tmp:
            manifest = mock_pair(Path(tmp), {side: edits})[side]
            return check_depth_plane(manifest, resolve_adapter_command(manifest), **size)

    def _rejects(self, cases: dict[str, tuple[str, dict[str, str]]]) -> None:
        for name, (message, edits) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(AssertionError, message):
                self._check(0, edits)

    def test_accepts_both_handedness_conventions(self) -> None:
        for side in (0, 1):
            result = self._check(side, {})
            self.assertTrue(result["verified"], result)
            self.assertIn("near/far 0.1/40 m applied", result["detail"])

    def test_rejects_wrong_depth_values(self) -> None:
        def out(expr: str) -> dict[str, str]:
            return {self.OUT: f"        depth_bytes = ({expr}).astype('<f4').tobytes()\n"}

        measured = r"of the pillar's \d+ pixels have the expected planar depth .* Error: median"
        outside = "depth must lie in"
        lengths = "np.sqrt(1 + u[None, :] ** 2 + v[:, None] ** 2)"
        self._rejects({
            "euclidean": (measured, out(f"(depth * {lengths}).clip(0, far_m)")),
            "flipped rows": (measured, out("depth[::-1]")),
            "centimetres": (outside, out("depth * 100")),
            "clamped centimetres": (measured, out("(depth * 100).clip(0, far_m)")),
            "normalised": (measured, out("depth / far_m")),
            "1% too far": (measured, out("(depth * 1.01).clip(0, far_m)")),
            "1% too near": (measured, out("depth * 0.99")),
            "infinite background": (outside, out("np.where(np.isfinite(best_t), best_t, np.inf)")),
            "yaw sign": (measured, {'camera.get("yaw", 0.0)': '0.0 - camera.get("yaw", 0.0)'}),
            "pitch sign": (measured, {'camera.get("pitch", 0.0)': '0.0 - camera.get("pitch", 0.0)'}),
        })

    def test_rejects_wrong_replies(self) -> None:
        cases = {
            "far plane ignored": ("far_m is 200 m, expected 40 m", {'projection.get("far_m", FAR_M)': "FAR_M"}),
            "range not reported": ("does not report 'projection'", {" if include_depth else {}": " if False else {}"}),
            "depth not requested": ("did not request it", {'bool(msg.get("request_depth", False))': "True"}),
        }
        self._rejects(cases)
        # A world without the pillar is not excused from any of these.
        self._rejects({f"{n}, no pillar": (m, {**e, **self.NO_PILLAR}) for n, (m, e) in cases.items()})

    def test_accepts_subpixel_jitter_and_raised_ground(self) -> None:
        def jitter(du: float, dv: float) -> dict[str, str]:
            return {
                "(np.arange(width, dtype=np.float32) + 0.5)": f"(np.arange(width, dtype=np.float32) + 0.5 + {du})",
                "(np.arange(height, dtype=np.float32) + 0.5)": f"(np.arange(height, dtype=np.float32) + 0.5 + {dv})",
            }

        ground = {
            "    if FOREGROUND_PILLAR in variants:\n": "    boxes.append((np.array([0, -0.45, 0], np.float32), np.array([30, 0.5, 30], np.float32),"
            " np.array([90, 90, 90], np.uint8)))\n    if FOREGROUND_PILLAR in variants:\n"
        }
        for name, edits in {
            "jitter 0.05 px": jitter(0.05, -0.05), "jitter 0.5 px": jitter(0.5, -0.5), "ground 5 cm up": ground,
        }.items():
            for width, height in ((160, 90), (640, 360)):
                with self.subTest(name, width=width):
                    result = self._check(0, edits, width=width, height=height)
                    self.assertTrue(result["verified"], result)

    def test_missing_pillar_is_not_wrong_depth(self) -> None:
        result = self._check(0, self.NO_PILLAR)
        self.assertEqual((result["passed"], result["verified"]), (True, False), result)
        self.assertIn("content not verified: the adapter does not have the scene variant", result["detail"])

    def test_unsuitable_size_is_not_the_adapters_fault(self) -> None:
        result = self._check(0, {}, width=90, height=160)
        self.assertEqual((result["passed"], result["verified"]), (True, False), result)
        self.assertIn("content not verified: 90x160 is unsuitable", result["detail"])


def _find_godot() -> str:
    given = os.environ.get("GODOT")
    if given:
        return given
    found = sorted((_ROOT / ".tools" / "linux").glob("Godot_v*_linux.x86_64"))
    return str(found[-1]) if found else ""


@contextlib.contextmanager
def recorded_depth(captured: list[np.ndarray]) -> Iterator[None]:
    """Append the active world's depth of every frame that any session draws."""
    draw = session_module.Session.frame

    def frame(session: Any, *args: Any, **kwargs: Any) -> Any:
        session.capture_depth = True
        out = draw(session, *args, **kwargs)
        if session.captured_depth is not None:
            captured.append(session.captured_depth.astype(np.float64))
        return out

    with mock.patch.object(session_module.Session, "frame", frame):
        yield


@unittest.skipIf(sys.platform == "win32", "needs a software GL renderer, which Windows runners lack")
@unittest.skipUnless(_find_godot(), "Godot not found: set GODOT")
class LiveWorldOcclusionTests(_SilhouetteMixin):
    """The Phase 3 foreground occlusion exit criterion, in both reference worlds."""

    def _run(self, compositor: str, width: int, height: int) -> None:
        godot = _find_godot()
        adapters = json.loads((_ROOT / "adapters.json").read_text(encoding="utf-8"))
        worlds = [godot_world(), panda_world()]
        captured: list[np.ndarray] = []

        with running(
            adapters, godot, width=width, height=height, compositor=compositor,
            request_depth=True, scene_variant=PILLAR_VARIANT,
        ) as (session, err, _):
            with recorded_depth(captured):
                for side in (0, 1):
                    captured.clear()
                    self.check_silhouettes(session, side, worlds[side], VIEWS)
                    for (x, z, yaw, pitch), depth in zip(VIEWS, captured, strict=True):
                        want, index = render_depth(
                            [PILLAR, *worlds[side]], CameraPose(x, 1.6, z, yaw, pitch), width, height
                        )
                        near = interior(index) & (want < 20)
                        error = np.abs(depth - want)[near].max()
                        self.assertLess(error, DEPTH_MAX_ERROR_M, f"side {side}, x={x}, pitch={pitch}")
                    self.assertAlmostEqual(depth.max(), 200.0, places=3)
            self.assertNotIn("rejected", err.getvalue())
            self.assertNotIn("not checked", err.getvalue())

    def test_depth_pass_is_warmed_up_before_the_first_request(self) -> None:
        """Also if hello_ack comes after the startup frame, when the render loop is already off (ADR-022)."""
        adapters = json.loads((_ROOT / "adapters.json").read_text(encoding="utf-8"))
        negotiate = session_module.negotiate_hello

        def slow(*args: Any, **kwargs: Any) -> Any:
            time.sleep(0.7)
            return negotiate(*args, **kwargs)

        # Engine frames before the first answer: the startup frame, then the warm-up if depth is on.
        for request_depth, before in ((True, 2), (False, 1)):
            with (
                self.subTest(request_depth=request_depth),
                mock.patch.object(session_module, "negotiate_hello", slow),
                running(
                    adapters, _find_godot(), width=160, height=90, request_depth=request_depth, telemetry=True
                ) as (session, _, _),
            ):
                time.sleep(1.0)
                drawn = []
                for i in range(3):
                    session.frame(session.new_player("moon", z=3.0), i / 60)
                    drawn.append(session.last_metrics["adapter_telemetry"]["sun"]["frames_drawn"])
                self.assertEqual(drawn, [before + 1, before + 2, before + 3])

    def test_depth_conformance_of_both_worlds(self) -> None:
        for manifest in json.loads((_ROOT / "adapters.json").read_text(encoding="utf-8")):
            cmd = resolve_adapter_command(
                manifest,
                template_vars={"root": _ROOT, "python": sys.executable, "godot": _find_godot()},
            )
            for width, height in ((160, 90), (1280, 720)):
                with self.subTest(manifest["id"], width=width):
                    result = check_depth_plane(
                        manifest, cmd, width=width, height=height, connect_timeout_s=60.0
                    )
                    self.assertTrue(result["verified"], result)

    def test_playing_without_options_uses_occlusion(self) -> None:
        cli = load_root_cli()
        real_play = cli.play
        seen: list[tuple[Any, ...]] = []

        def play(session: Any, dump_frame: Any) -> None:
            real_play(session, 3)
            seen.append((session.protocol, set(session.depth_worlds), session.last_metrics["has_depth"]))

        for args, want, line in (
            ((), ("v0.2", {"sun", "moon"}, True), "on in sun, moon"),
            (("--protocol", "v0.1"), ("v0.1", set(), False), "off (protocol v0.1 cannot carry depth)"),
        ):
            with (
                self.subTest(args=args),
                mock.patch.object(sys, "argv", ["relay.py", "--godot", _find_godot(), *args]),
                mock.patch.object(cli, "play", play),
                contextlib.redirect_stderr(io.StringIO()) as err,
            ):
                cli.main()
                self.assertEqual(seen.pop(), want)
                self.assertIn(f"Foreground occlusion: {line}\n", err.getvalue())

    def test_cpu_compositor_640x360(self) -> None:
        self._run("cpu", 640, 360)

    def test_cpu_compositor_320x180(self) -> None:
        self._run("cpu", 320, 180)

    @unittest.skipUnless(gpu_is_available(), "no OpenGL 3.3 context")
    def test_gpu_compositor_640x360(self) -> None:
        self._run("gpu", 640, 360)

    @unittest.skipUnless(gpu_is_available(), "no OpenGL 3.3 context")
    def test_gpu_compositor_320x180(self) -> None:
        self._run("gpu", 320, 180)


if __name__ == "__main__":
    unittest.main()
