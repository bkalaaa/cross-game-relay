"""Phase 3 W3.5: the doorway in a side wall, and the picture and walk checks at both doorways.

The mock pair runs everywhere. The live tests need Godot (the GODOT variable or .tools/) and Panda3D.
"""

from __future__ import annotations

import copy
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest import mock

import numpy as np

import relay as app
from relay.compositor.gpu_compositor import GpuShaderCompositor
from relay.compositor.gpu_compositor import is_available as gpu_is_available
from relay.compositor.registry import select_compositor
from relay.portal.transforms import PortalFrame, PortalLink, RoomBounds
from relay.session import session as session_module
from relay.session.handshake import join_variants
from tests.test_phase3_occlusion import _find_godot, mock_pair, running
from tools._phase3_checks import (
    PICTURE_VARIANTS,
    REDRAW_MAX_PIXELS,
    SIM_TIME_S,
    SceneGeometry,
    check_exit_clip,
    check_occlusion,
    check_seam,
    check_walk,
    reference_scenes,
)
from tools.analytic_depth import Box

_ROOT = Path(__file__).resolve().parents[1]
CONFIG = _ROOT / "configs" / "doorway_90.json"
_LAVAPIPE = sorted(Path("/usr/share/vulkan/icd.d").glob("lvp_icd*.json"))

# The scene that the template and the left-handed mock share, at the moment of all pictures.
_MOCK_SCENE = SceneGeometry(
    [
        Box((1.2, 1.6, 2.0), (0.5, 0.5, 0.5)),
        Box((0.0, 2.5, 2.0), (0.5, 0.5, 0.5)),
        Box((0.0, 1.6, 1.5), (0.5, 0.7, 0.5)),
        Box(
            (-1.25 + 0.22 * math.sin(2 * SIM_TIME_S), 0.75 + 0.14 * math.cos(2 * SIM_TIME_S), 2.8),
            (0.28, 0.28, 0.28),
        ),
    ]
)
# Like the configuration, but the second doorway stands where no marker of the mock scene straddles it.
_MOCK_SIDE: dict[str, Any] = {
    "link": PortalLink(
        "side",
        PortalFrame("world_rh", "a", 2.0, 0.0, 1.5, math.pi / 2),
        PortalFrame("world_lh", "b", -1.0, 0.0, 1.0, 0.0),
    ),
    "bounds": {"world_rh": RoomBounds(-3, 1.999, -2, 11), "world_lh": RoomBounds(-3, 3, 1.001, 11)},
}


class ConfigTests(unittest.TestCase):
    """The configuration says what the roadmap asks for, in the repository's sign convention."""

    def setUp(self) -> None:
        self.pair = app.load_pair(CONFIG)
        self.link: PortalLink = self.pair["link"]

    def test_places_and_directions(self) -> None:
        a, b = self.link.portal_a, self.link.portal_b
        self.assertEqual([c["id"] for c in self.pair["adapters"]], ["sun", "moon"])
        self.assertEqual((a.x, a.y, a.z), (2.0, 0.0, 1.5))
        self.assertEqual((b.x, b.y, b.z), (-1.0, 0.0, 2.0))
        # "Facing" is the room side, where the player stands. Yaw +90 degrees faces -X.
        np.testing.assert_allclose(a.normal(), (-1, 0, 0), atol=1e-12)
        np.testing.assert_allclose(b.normal(), (0, 0, 1), atol=1e-12)
        self.assertAlmostEqual(a.yaw, math.pi / 2)
        # Relay's yaw turns right: seen from above it is clockwise, a turn by -90 degrees about +Y.
        c, s = math.cos(-math.pi / 2), math.sin(-math.pi / 2)
        about_y = np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])
        np.testing.assert_allclose(a.local_to_world()[:3, :3], about_y, atol=1e-12)
        self.assertEqual(self.pair["scene_variant"], "clear_doorway")

    def test_walking_plus_x_leads_out_along_plus_z(self) -> None:
        p = app.Player.in_front_of(self.link, "sun", self.pair["bounds"])
        np.testing.assert_allclose((p.x, p.y, p.z), (-2.3, 1.6, 1.5), atol=1e-12)
        np.testing.assert_allclose(p.camera.forward(), (1, 0, 0), atol=1e-12)
        for _ in range(200):
            p.walk(1, 0, 4.0)
            p.move(1 / 60)
            if p.world_id == "moon":
                break
        self.assertEqual(p.world_id, "moon")
        np.testing.assert_allclose(p.camera.forward(), (0, 0, 1), atol=1e-12)
        np.testing.assert_allclose((p.x, p.vx, p.vz), (-1.0, 0.0, 4.0), atol=1e-9)
        # What was on the player's right is on their right still: -Z became -X.
        left_behind = app.Player.in_front_of(self.link, "sun", self.pair["bounds"], x=0.5, z=1.0)
        self.assertGreater(left_behind.z, 1.5)
        beyond = left_behind.camera_in("moon")
        self.assertAlmostEqual(beyond.x, -1.5)

    def test_variants_are_joined(self) -> None:
        self.assertEqual(join_variants("", "a", "b+a", ""), "a+b")
        args = mock.Mock(config=str(CONFIG), near_m=None, far_m=None, scene_variant="exit_wall")
        pair = sys.modules[app.Session.__module__]._apply_pair(args)
        self.assertEqual(args.scene_variant, "clear_doorway+exit_wall")
        self.assertNotIn("scene_variant", pair)
        with tempfile.TemporaryDirectory() as tmp:
            raw = json.loads(CONFIG.read_text(encoding="utf-8"))
            raw["scene_variant"] = 3
            path = Path(tmp) / "bad.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "scene_variant"):
                app.load_pair(path)


def _checks(session: Any, scenes: dict[str, SceneGeometry], *, walk: bool = True) -> dict[str, Any]:
    checks: dict[str, Any] = {
        "occlusion": lambda: check_occlusion(session, scenes),
        "exit clip": lambda: check_exit_clip(session, scenes),
        "seam": lambda: check_seam(session),
    }
    return {**checks, "walk": lambda: check_walk(session, every=8)} if walk else checks


class _PaintedWorlds:
    """Session double whose two worlds are one endless painted room, so that pictures cost next to nothing.

    A picture depends only on the pose, and runs on smoothly through the doorway. ``fault`` changes the
    first ``fault_frames`` pictures after every change of world, like a fault inside an adapter or the host.
    """

    world_ids = ["a", "b"]

    def __init__(self, link: PortalLink, bounds: dict[str, RoomBounds] | None = None) -> None:
        self.link, self.bounds = link, bounds or {}
        self.fault: Callable[[Any], Any] | None = None
        self.fault_frames = 0
        self._last: Any = None
        self._world = ""
        self._since = 10**6

    def new_player(self, world_id: str, **pose: float) -> Any:
        return app.Player.in_front_of(self.link, world_id, self.bounds, **pose)

    def paint(self, p: Any) -> Any:
        import pygame as pg

        cam = p.camera if p.world_id == "a" else p.camera_in("a")
        u, v = np.meshgrid(np.linspace(-1, 1, 64), np.linspace(0.56, -0.56, 36))
        ray = cam.forward() + u[..., None] * cam.right() + v[..., None] * cam.up()
        # On the inside of a ball with a radius of 12 m.
        at = cam.pos() + ray * (12.0 / np.linalg.norm(ray, axis=-1, keepdims=True))
        rgb = (127 + 120 * np.sin(at * (0.9, 1.3, 1.1) + at[..., [1, 2, 0]])).astype(np.uint8)
        return pg.image.frombuffer(rgb.tobytes(), (64, 36), "RGB")

    def frame(self, p: Any, t: float) -> Any:
        assert t == SIM_TIME_S
        self._since = self._since + 1 if p.world_id == self._world else 0
        self._world = p.world_id
        if self.fault is None or self._since >= self.fault_frames or self._last is None:
            self._last = self.paint(p)
            return self._last
        return self.fault(p)


class WalkCheckTests(unittest.TestCase):
    """``check_walk`` must find wrong pictures after a crossing, however many there are in a row."""

    def setUp(self) -> None:
        side = PortalLink("l", PortalFrame("a", "p", 2, 0, 1.5, math.pi / 2), PortalFrame("b", "p", -1, 0, 2, 0))
        room = {"a": RoomBounds(-3, 1.999, -2, 11), "b": RoomBounds(-3, 3, 2.001, 11)}
        self.worlds = _PaintedWorlds(side, room)

    def _wrong(self, kind: str, p: Any) -> Any:
        import pygame as pg

        if kind == "black":
            return pg.Surface((64, 36))
        if kind == "frozen":
            return self.worlds._last
        moved = copy.copy(p)
        moved.yaw += 0.05
        return self.worlds.paint(moved)

    def test_right_pictures_pass(self) -> None:
        for every in (1, 8):
            problems, metrics = check_walk(self.worlds, every=every)
            self.assertEqual(problems, [])
            self.assertEqual((metrics["crossings"], metrics["frames_redrawn"]), (4, 32))
            self.assertEqual(metrics["most_pixels_off_when_redrawn"], 0)

    def test_finds_wrong_pictures_of_any_number(self) -> None:
        for kind in ("black", "misplaced", "frozen"):
            for count in (1, 2, 3, 4):
                with self.subTest(kind, count=count):
                    self.worlds.fault = lambda p, kind=kind: self._wrong(kind, p)
                    self.worlds.fault_frames = count
                    wrong: dict[str, np.ndarray] = {}
                    problems, _ = check_walk(self.worlds, wrong=wrong, every=8)
                    found = [p for p in problems if "was not the picture that its pose gives" in p]
                    self.assertEqual(len(found), 4 * count, problems)
                    for i in range(count):
                        self.assertEqual(sum(f"frame {i + 1} after the crossing" in p for p in found), 4)
                    self.assertRegex(found[0], r"\d+ pixels differ by up to \d+ levels, within x=\d+-\d+ y=\d+-\d+")
                    self.assertEqual(len(wrong), 2 * len(found))

    def test_single_pixels_may_vary_but_no_more(self) -> None:
        import pygame as pg

        def spotted(pixels: int) -> Callable[[Any], Any]:
            def draw(p: Any) -> Any:
                surface = self.worlds.paint(p)
                for x in range(pixels):
                    surface.set_at((x, 3), pg.Color(*(c ^ 128 for c in surface.get_at((x, 3))[:3])))
                return surface

            return draw

        self.worlds.fault_frames = 2
        for pixels in (REDRAW_MAX_PIXELS, REDRAW_MAX_PIXELS + 1):
            self.worlds.fault = spotted(pixels)
            problems, metrics = check_walk(self.worlds, every=8)
            self.assertEqual(metrics["most_pixels_off_when_redrawn"], pixels)
            self.assertEqual(bool(problems), pixels > REDRAW_MAX_PIXELS, problems)

    def test_says_when_the_renderer_itself_varies(self) -> None:
        rng = np.random.default_rng(0)

        def noisy(p: Any, _t: float) -> Any:
            moved = copy.copy(p)
            moved.yaw += rng.uniform(-0.05, 0.05)
            return self.worlds.paint(moved)

        with mock.patch.object(self.worlds, "frame", noisy):
            problems, _ = check_walk(self.worlds, every=8)
        self.assertTrue(any("the renderer itself varies" in p for p in problems), problems)

    def test_finds_wrong_motion(self) -> None:
        def unseen(_p: Any) -> None:
            return None

        self.assertEqual(check_walk(self.worlds, unseen)[0], [])
        carry = PortalLink.carry

        def crooked(link: PortalLink, *a: Any, **k: Any) -> Any:
            x, y, z, yaw = carry(link, *a, **k)
            return x, y, z, yaw + 0.01

        faults: list[tuple[str, Callable[..., Any], str]] = [
            ("transform_velocity", lambda self, vel, reverse=False: np.asarray(vel, float), "instead of"),
            ("carry", crooked, "the view turned"),
        ]
        for name, fault, message in faults:
            with self.subTest(name), mock.patch.object(PortalLink, name, fault):
                problems, _ = check_walk(self.worlds, unseen)
                self.assertTrue(any(message in p for p in problems), problems)


class MockPairTests(unittest.TestCase):
    """Both doorways between two adapters that the host does not know."""

    def _session(self, tmp: str, side: bool, edits: dict[int, dict[str, str]] | None = None, **kwargs: Any) -> Any:
        return running(
            mock_pair(Path(tmp), edits), width=320, height=180, request_depth=True, exit_clip=True,
            scene_variant=PICTURE_VARIANTS, **(_MOCK_SIDE if side else {}), **kwargs,
        )

    def test_pictures_and_walk_at_both_doorways(self) -> None:
        scenes = {"world_rh": _MOCK_SCENE, "world_lh": _MOCK_SCENE}
        for compositor, side in (("cpu", False), ("cpu", True), ("gpu", True)):
            if compositor == "gpu" and not gpu_is_available():
                continue
            with tempfile.TemporaryDirectory() as tmp, self._session(tmp, side, compositor=compositor) as (
                s, _, sent,
            ):
                for name, check in _checks(s, scenes, walk=compositor == "cpu").items():
                    with self.subTest(name, compositor=compositor, side=side):
                        self.assertEqual(check()[0], [])
                self.assertTrue(any("oblique_clip_plane" in m for m in sent))

    def test_checks_find_broken_adapters(self) -> None:
        scenes = {"world_rh": _MOCK_SCENE, "world_lh": _MOCK_SCENE}
        no_pitch = {'_lh_basis_from_quaternion(camera["rot_quat"])': "_lh_camera_basis(yaw_lh, 0.0)"}
        # Applies the clip plane one request late.
        late = {
            'clip_plane=msg.get("oblique_clip_plane")': (
                'clip_plane=[globals().get("held"), globals().update(held=msg.get("oblique_clip_plane"))][0]'
            )
        }
        origin = {'os.environ.get("RELAY_SCENE_DOORWAY")': 'os.environ.get("NO_DOORWAY")'}
        euclidean = {
            'depth = np.where(np.isfinite(best_t), best_t, far_m)': (
                "depth = np.where(np.isfinite(best_t), best_t * np.linalg.norm(dirs_lh, axis=-1), far_m)"
            )
        }
        for name, edits, check, message in (
            ("pitch ignored", no_pitch, lambda s: check_exit_clip(s, scenes), "outline is off"),
            ("pitch ignored at the seam", no_pitch, check_seam, "changes at the doorway"),
            ("late clip plane", late, lambda s: check_exit_clip(s, scenes), "show the wall"),
            ("Euclidean depth", euclidean, lambda s: check_occlusion(s, scenes), "outline is off"),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                with self._session(tmp, side=True, edits={1: edits}) as (s, _, _):
                    problems, _ = check(s)
                self.assertTrue(any(message in p for p in problems), problems)
        with self.subTest("test objects not at the doorway"), tempfile.TemporaryDirectory() as tmp:
            with self._session(tmp, side=True, edits={0: origin}) as (s, _, _):
                problems, _ = check_exit_clip(s, scenes)
            self.assertTrue(any("the marker's outline is off" in p for p in problems), problems)

    def test_occlusion_check_finds_late_depth(self) -> None:
        """Depth of the frame before is right again when nothing moves, so the check must move the camera."""
        scenes = {"world_rh": _MOCK_SCENE, "world_lh": _MOCK_SCENE}
        right = session_module.depth_without_background
        held: list[np.ndarray] = []

        def late(depth: np.ndarray, far_m: float) -> np.ndarray:
            held.append(right(depth, far_m).copy())
            return held[max(0, len(held) - 2)]

        with tempfile.TemporaryDirectory() as tmp, self._session(tmp, side=True) as (s, _, _):
            with mock.patch.object(session_module, "depth_without_background", late):
                problems, _ = check_occlusion(s, scenes)
        self.assertTrue(any("outline is off" in p for p in problems), problems)



@unittest.skipIf(sys.platform == "win32", "needs a software GL renderer, which Windows runners lack")
@unittest.skipUnless(_find_godot(), "Godot not found: set GODOT")
class LiveWorldTests(unittest.TestCase):
    """The exit criteria of Phase 3 in both reference worlds, at the default and the side doorway."""

    def _run(self, config: Path | None, compositors: dict[str, bool], edit: Any = None) -> None:
        """Run the checks with each compositor, and the walk where its value is True, in one session."""
        kwargs: dict[str, Any] = app.load_pair(config) if config else {}
        adapters = kwargs.pop("adapters", None) or json.loads((_ROOT / "adapters.json").read_text("utf-8"))
        if edit is not None:
            edit(adapters)
        variants = join_variants(kwargs.pop("scene_variant", ""), PICTURE_VARIANTS)
        with running(
            adapters, _find_godot(), compositor="cpu", request_depth=True, exit_clip=True,
            scene_variant=variants, **kwargs,
        ) as (s, err, _):
            own = s.compositor
            for name, walk in compositors.items():
                if name == "gpu":
                    if not gpu_is_available():
                        with self.subTest(compositor=name):
                            self.skipTest("no OpenGL 3.3 context")
                        continue
                    s.compositor = select_compositor("cpu_rgb8_tcp", s.width, s.height, compositor_mode="gpu")
                    self.assertIsInstance(s.compositor, GpuShaderCompositor)
                    s.compositor.themes = own.themes
                try:
                    for check_name, check in _checks(s, reference_scenes(s), walk=walk).items():
                        with self.subTest(check_name, compositor=name):
                            self.assertEqual(check()[0], [])
                finally:
                    if s.compositor is not own:
                        s.compositor.close()
                        s.compositor = own
            self.assertNotIn("does not have the scene variant", err.getvalue())
            self.assertNotIn("rejected", err.getvalue())

    def test_default_doorway(self) -> None:
        self._run(None, {"cpu": True, "gpu": False})

    def test_side_doorway(self) -> None:
        self._run(CONFIG, {"cpu": True, "gpu": True})

    @unittest.skipUnless(_LAVAPIPE, "no Vulkan software renderer (lavapipe)")
    def test_side_doorway_godot_forward_plus(self) -> None:
        def forward_plus(adapters: list[dict[str, Any]]) -> None:
            at = adapters[0]["command"].index("--")
            adapters[0]["command"][at:at] = ["--rendering-method", "forward_plus"]

        with mock.patch.dict("os.environ", {"VK_ICD_FILENAMES": str(_LAVAPIPE[0])}):
            self._run(CONFIG, {"cpu": False}, edit=forward_plus)


if __name__ == "__main__":
    unittest.main()
