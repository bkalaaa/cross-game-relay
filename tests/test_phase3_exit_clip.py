"""Phase 3 exit-side clipping (W3.2): plane, session requests, conformance check and the exit criterion.

The mock tests run two adapters that are not the reference worlds: the SDK template and the left-handed
mock. The live tests need Godot (the GODOT variable or .tools/) and Panda3D.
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
from typing import Any
from unittest import mock

import numpy as np

import relay.graph as graph_module
from relay.compositor.gpu_compositor import is_available as gpu_is_available
from relay.graph import MultiWorldSession, PortalGraph, WorldNode
from relay.portal.depth import ProjectionRange
from relay.portal.geometry import DEFAULT_LINK, HALF, Player, mask
from relay.portal.oblique import exit_clip_plane, frustum_straddle_distance
from relay.portal.transforms import CameraPose, PortalFrame, PortalLink
from relay.session.handshake import resolve_adapter_command
from relay.session.session import Session
from tests.test_phase3_occlusion import (
    _find_godot,
    local_rgb,
    mock_pair,
    recorded_depth,
    running,
    surface_rgb,
)
from tools.analytic_depth import (
    BACKDROP,
    EXIT_MARKER,
    PILLAR_VARIANT,
    WALL,
    WALL_VARIANT,
    interior,
    render_depth,
)
from tools.relay_conformance import check_exit_clip

_ROOT = Path(__file__).resolve().parents[1]
_TOOL = _ROOT / "tools" / "relay_conformance.py"
_LAVAPIPE = sorted(Path("/usr/share/vulkan/icd.d").glob("lvp_icd*.json"))
MAGENTA, YELLOW, CYAN, BLUE = (255, 0, 255), (255, 255, 0), (0, 255, 255), (0, 0, 255)
_FOV_Y = math.pi / 3
_FOV_X = 2 * math.atan(16 / 9 * math.tan(_FOV_Y / 2))
DOORWAY = DEFAULT_LINK.portal_b
_STRADDLE_M = frustum_straddle_distance(0.025, _FOV_X, _FOV_Y)

# Straight on, strafed, oblique from both sides, looking up (sky) and down.
VIEWS = [
    (0.0, 4.3, 0.0, 0.0),
    (1.2, 2.5, 0.0, 0.0),
    (1.6, 3.0, -0.45, 0.0),
    (-2.4, 1.8, 0.8, 0.0),
    (0.0, 3.0, 0.0, 0.35),
    (0.4, 2.0, -0.1, -0.35),
]


def link_plane(p: Any) -> list[float] | None:
    """Return the plane for a player from the general portal model instead of Player.view()."""
    link = PortalLink("l", PortalFrame("a", "p", 0, 0, 0, 0), PortalFrame("b", "p", 0, 0, 0, 0))
    cam = link.transform_pose(CameraPose(p.x, 1.6, p.z, p.yaw, getattr(p, "pitch", 0.0)), reverse=p.side == 1)
    return exit_clip_plane(link.portal_b, cam, ProjectionRange(), _FOV_X, _FOV_Y)


def count(rgb: np.ndarray, color: tuple[int, int, int]) -> int:
    return int((rgb == color).all(axis=-1).sum())


class ExitClipPlaneTests(unittest.TestCase):
    def plane(self, cam: CameraPose, portal: PortalFrame = DOORWAY) -> list[float] | None:
        return exit_clip_plane(portal, cam, ProjectionRange(), _FOV_X, _FOV_Y)

    def test_doorway_is_the_same_in_both_portal_models(self) -> None:
        # The compositor's aperture and the PortalFrame describe one opening.
        self.assertEqual((DOORWAY.width_m, DOORWAY.height_m), (2 * HALF, 3.5))
        rng = np.random.default_rng(5)
        checked = 0
        for _ in range(300):
            side = int(rng.integers(2))
            p = Player(
                rng.uniform(-3, 3), rng.uniform(0.001, 8), rng.uniform(-1.5, 1.5), side,
                pitch=rng.uniform(-0.6, 0.6),
            )
            view = p.view(1 - side)
            got = self.plane(CameraPose(view["x"], 1.6, view["z"], view["yaw"], p.pitch))
            want = link_plane(p)
            self.assertEqual(got is None, want is None)
            if got is not None and want is not None:
                np.testing.assert_allclose(got, want, atol=1e-9)
                checked += 1
        self.assertGreater(checked, 200)

    def test_splits_the_world_at_the_doorway(self) -> None:
        for portal in (DOORWAY, PortalFrame("w", "p", 3.0, 0.5, -7.0, 2.1)):
            to_world = portal.local_to_world()
            for x, z, yaw, pitch in VIEWS:
                pose = to_world @ CameraPose(-x, 1.6, -z, yaw + math.pi, pitch).world_matrix()
                cam = CameraPose.from_world_matrix(pose, world_id="w")
                plane = self.plane(cam, portal)
                self.assertIsNotNone(plane)
                to_view = np.linalg.inv(cam.world_matrix())
                for local_z, visible in ((-0.8, False), (-0.006, False), (-0.004, True), (0.01, True), (9, True)):
                    point = to_view @ to_world @ np.array([0.7, 2.2, local_z, 1.0])
                    self.assertEqual(float(np.dot(plane, point)) >= 0, visible, (x, z, yaw, pitch, local_z))

    def test_off_where_it_would_break_the_image(self) -> None:
        for z in (-_STRADDLE_M + 1e-4, -0.001):
            self.assertIsNone(self.plane(CameraPose(0, 1.6, z, math.pi)))
        self.assertIsNotNone(self.plane(CameraPose(0, 1.6, -_STRADDLE_M - 1e-4, math.pi)))
        # In front of the doorway the plane would remove the world, not what hides it.
        self.assertIsNone(self.plane(CameraPose(0, 1.6, 2.0, math.pi)))
        # Nothing beyond the doorway is in view.
        self.assertIsNone(self.plane(CameraPose(0, 1.6, -2.0, 0.0)))


class SessionRequestTests(unittest.TestCase):
    """Which requests carry a plane, checked on the wire."""

    def check_requests(self, sent: list[dict[str, Any]], players: list[Any]) -> int:
        """Compare the two requests of every frame with the plane its own camera needs."""
        reqs = [m for m in sent if m["type"] == "frame_req"]
        self.assertEqual(len(reqs), 2 * len(players))
        planes = 0
        for i, p in enumerate(players):
            for req in reqs[2 * i : 2 * i + 2]:
                got = req.get("oblique_clip_plane")
                want = None if req["active"] or req["skip_render"] else link_plane(p)
                self.assertEqual(got is None, want is None, (i, p, req))
                if got is not None:
                    np.testing.assert_allclose(got, want, atol=1e-9)
                    self.assertNotIn("request_depth", req)
                    planes += 1
        return planes

    def test_only_the_world_behind_the_doorway_is_clipped(self) -> None:
        walk = [Player(0.3, z, 0.1, side, pitch=0.1) for side in (0, 1) for z in (3.0, 0.5, 0.03)]
        # Facing away: nothing to see through the doorway, so the other world skips its render.
        walk += [Player(0.3, 3.0, math.pi, 0), Player(0.3, 3.0, 0.0, 0)]
        with tempfile.TemporaryDirectory() as tmp, running(
            mock_pair(Path(tmp)), width=320, height=180, exit_clip=True, request_depth=True,
            skip_hidden_render=True,
        ) as (s, err, sent):
            for p in walk:
                s.frame(p, 0.0)
            self.assertEqual(s.clip_frames_tx, {"world_rh": 2, "world_lh": 3})
            self.assertIn("Exit clipping: on in world_rh, world_lh\n", err.getvalue())
        self.assertEqual(self.check_requests(sent, walk), 5)
        self.assertEqual(sum(bool(m.get("skip_render")) for m in sent), 1)
        for ack in (m for m in sent if m["type"] == "hello_ack"):
            self.assertEqual(ack["projection"], {"near_m": 0.025, "far_m": 200.0})

    def test_off_by_default_and_refused_by_v01(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, running(mock_pair(Path(tmp)), width=160, height=90) as (
            s, err, sent,
        ):
            s.frame(Player(), 0.0)
        self.assertEqual(err.getvalue(), "")
        for msg in sent:
            self.assertNotIn("oblique_clip_plane", msg)
            self.assertNotIn("projection", msg)
        with self.assertRaisesRegex(ValueError, "exit_clip"):
            Session(protocol="v0.1", exit_clip=True)
        done = subprocess.run(
            [sys.executable, str(_ROOT / "relay.py"), "--protocol", "v0.1", "--exit-clip", "--check"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("--exit-clip", done.stderr)

    def test_adapter_without_a_clip_mode_works_unclipped(self) -> None:
        no_clip = {'"oblique_clip": ["shader_discard"]': '"oblique_clip": []'}
        with tempfile.TemporaryDirectory() as tmp, running(
            mock_pair(Path(tmp), {1: no_clip}), width=320, height=180, exit_clip=True,
            scene_variant=WALL_VARIANT,
        ) as (s, err, sent):
            self.assertIn("Exit clipping: on in world_rh; off in world_lh (adapter has no clip", err.getvalue())
            into_lh = surface_rgb(s.frame(Player(side=0), 0.0))
            into_rh = surface_rgb(s.frame(Player(side=1), 0.0))
        self.assertGreater(count(into_lh, MAGENTA), 1000)
        self.assertEqual(count(into_rh, MAGENTA), 0)
        self.assertEqual(sum("oblique_clip_plane" in m for m in sent), 1)

    def test_explicit_planes_take_precedence(self) -> None:
        own = [0.0, 0.0, -1.0, -10.0]
        with tempfile.TemporaryDirectory() as tmp, running(
            mock_pair(Path(tmp)), width=160, height=90, exit_clip=True
        ) as (s, _, sent):
            s.frame(Player(), 0.0, oblique_clip_planes={1: own})
            s.frame(Player(), 0.0)
        got = [m["oblique_clip_plane"] for m in sent if "oblique_clip_plane" in m]
        self.assertEqual(got[0], own)
        self.assertEqual(len(got), 2)
        self.assertNotEqual(got[1], own)

    def test_combined_variants_report_only_what_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, running(
            mock_pair(Path(tmp)), width=320, height=180, exit_clip=True, request_depth=True,
            scene_variant=f"{PILLAR_VARIANT}+nope+{WALL_VARIANT}",
        ) as (s, err, _):
            image = surface_rgb(s.frame(Player(), 0.0))
        self.assertEqual(err.getvalue().count("does not have the scene variant 'nope'"), 2)
        self.assertGreater(count(image, (225, 205, 150)), 500)  # The pillar hides part of the doorway.
        self.assertEqual(count(image, MAGENTA), 0)
        self.assertGreater(count(image, YELLOW), 100)


class MultiWorldTests(unittest.TestCase):
    def test_each_exit_doorway_gets_its_own_plane(self) -> None:
        """b's second doorway stands at another place and angle, and its wall stands behind that one."""
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            nodes = {}
            for name, src in (
                ("a", "sdk/adapter_template/adapter"),
                ("b", "sdk/adapter_template/adapter"),
                ("c", "tests/mock_lh_adapter"),
            ):
                manifest = json.loads((_ROOT / f"{src}.json").read_text(encoding="utf-8"))
                manifest["id"] = name
                command = ["{python}", str(_ROOT / f"{src}.py")]
                manifest["command"] = {"linux": command, "windows": command}
                path = tmp / f"{name}.json"
                path.write_text(json.dumps(manifest), encoding="utf-8")
                nodes[name] = WorldNode(name, str(path))
            links = [
                PortalLink("ab", PortalFrame("a", "ab", 5, 0, 2, 1.2), PortalFrame("b", "ba", 0, 0, 0, 0)),
                PortalLink("bc", PortalFrame("b", "bc", 0, 0, 9, math.pi), PortalFrame("c", "cb", 0, 0, 0, 0)),
            ]
            for clip in (False, True):
                sent: list[dict[str, Any]] = []
                send = graph_module.FrameChannel.send_frame

                def spy(channel: Any, msg: dict[str, Any], *a: Any, **k: Any) -> Any:
                    sent.append(msg)
                    return send(channel, msg, *a, **k)

                err = io.StringIO()
                with contextlib.redirect_stderr(err), mock.patch.object(
                    graph_module.FrameChannel, "send_frame", spy
                ):
                    session = MultiWorldSession(
                        PortalGraph(nodes, links), width=320, height=180, exit_clip=clip,
                        scene_variant=WALL_VARIANT,
                    )
                    try:
                        session.launch()
                        views = [
                            ("a", links[0].portal_a, "b"),
                            ("b", links[0].portal_b, "a"),
                            ("b", links[1].portal_a, "c"),
                            ("c", links[1].portal_b, "b"),
                        ]
                        for active, portal, remote in views:
                            pose = portal.local_to_world() @ CameraPose(0.2, 1.6, 3, 0.1, 0.1).world_matrix()
                            cam = CameraPose.from_world_matrix(pose, world_id=active)
                            sent.clear()
                            result = session.frame(active, cam, 0.0)
                            planes = [m for m in sent if "oblique_clip_plane" in m]
                            self.assertEqual(len(planes), int(clip), (active, remote))
                            for req in planes:
                                self.assertFalse(req["active"] or req["skip_render"])
                            # These exits stand in front of the wall; the others look elsewhere.
                            if (active, remote) in (("a", "b"), ("b", "c")):
                                image = np.frombuffer(result["frames"][remote], np.uint8)
                                wall = count(image.reshape(180, 320, 3), MAGENTA)
                                (self.assertEqual if clip else self.assertGreater)(wall, 0)
                    finally:
                        session.close()
                self.assertEqual("Exit clipping: on in a, b, c" in err.getvalue(), clip)


class ConformanceTests(unittest.TestCase):
    """The check must reject each kind of wrong clipping and accept every correct adapter."""

    PLANE = 'clip_plane=msg.get("oblique_clip_plane")'
    HIDE = "t_hit, 0.0) * slope + d < 0.0"
    NO_WALL = {'"RELAY_SCENE_VARIANT", ""': '"OTHER", ""'}
    DISCARD = "            t_hit[np.where(np.isfinite(t_hit), t_hit, 0.0) * slope + d < 0.0] = np.inf\n"
    END = "    color_bytes = np.asc"
    # Filmic tone mapping (ACES), so bright that cyan becomes (212, 244, 243).
    BRIGHT = {
        END: "    c = (img / 255.0) ** 2.2 @ np.array([[.597, .076, .028], [.355, .908, .134], [.048, .016, .838]]) * 4\n"
        "    c = (c * (c + .0246) - .00009) / (c * (.9837 * c + .433) + .2381)\n"
        "    c = c @ np.array([[1.605, -.102, -.003], [-.531, 1.108, -.073], [-.074, -.006, 1.076]])\n"
        "    img = (np.clip(c, 0, 1) ** (1 / 2.2) * 255).astype(np.uint8)\n    color_bytes = np.asc"
    }

    @classmethod
    def matrix(cls, sx: int, sy: int) -> dict[str, str]:
        """Clip as an oblique OpenGL projection does: near and far plane follow from its third row.

        ``sx`` and ``sy`` are 1 for the correct far corner Q; -1 mirrors it and 0 puts it at the centre.
        """
        return {
            cls.DISCARD: "            t = np.where(np.isfinite(t_hit), t_hit, 0.0)\n"
            f"            q = abs(nx) * {sx} * width / 2 / focal + abs(ny) * {sy} * height / 2 / focal\n"
            "            z_clip = 2 / (q - nz + d / far_m) * (t * slope + d) - t\n"
            "            t_hit[(z_clip < -t) | (z_clip > t)] = np.inf\n"
        }

    def _check(self, side: int, edits: dict[str, str], **size: int) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as tmp:
            manifest = mock_pair(Path(tmp), {side: edits})[side]
            return check_exit_clip(manifest, resolve_adapter_command(manifest), **size)

    def test_accepts_correct_adapters(self) -> None:
        jitter = {
            f"(np.arange({n}, dtype=np.float32) + 0.5)": f"(np.arange({n}, dtype=np.float32) + 0.5 + {d})"
            for n, d in (("width", 0.5), ("height", -0.5))
        }
        # Tone mapping that takes the colours far from the pure ones, and a little dither.
        toned = {
            "    color_bytes = np.asc": "    noise = np.arange(img.size).reshape(img.shape) % 5\n"
            "    img = (img * 0.62 + 50 + noise).astype(np.uint8)\n    color_bytes = np.asc"
        }
        # The part of it behind the doorway is clipped, so it must not be taken for the sky.
        blue_ground = {
            "    if FOREGROUND_PILLAR in variants:\n": "    boxes.append((np.array([0, -0.5, 0], np.float32), "
            "np.array([30, 0.5, 30], np.float32), np.array([20, 20, 230], np.uint8)))\n    if FOREGROUND_PILLAR in variants:\n"
        }
        for name, side, edits, size in (
            ("right-handed", 0, {}, (160, 90)), ("left-handed", 1, {}, (160, 90)),
            ("jitter", 0, jitter, (160, 90)), ("jitter, large", 0, jitter, (640, 360)),
            ("tone mapping", 0, toned, (160, 90)), ("4:3", 1, {}, (320, 240)),
            ("overexposed", 0, self.BRIGHT, (160, 90)), ("blue ground", 0, blue_ground, (160, 90)),
            ("matrix", 0, self.matrix(1, 1), (160, 90)),
        ):
            with self.subTest(name):
                result = self._check(side, edits, width=size[0], height=size[1])
                self.assertTrue(result["verified"], result)

    def test_rejects_wrong_clipping(self) -> None:
        late = {
            "    sim_ticks = 0\n": "    sim_ticks = 0\n    last = [None]\n",
            self.PLANE: 'clip_plane=(last.append(msg.get("oblique_clip_plane")), last[-2])[1]',
        }
        sticky = {
            "    sim_ticks = 0\n": "    sim_ticks = 0\n    last = [None]\n",
            self.PLANE: 'clip_plane=(last.append(msg.get("oblique_clip_plane") or last[-1]), last[-1])[1]',
        }
        clipped_sky = {
            "    color_bytes = np.asc": "    if clip_plane is not None:\n"
            "        img[(img == SKY_COLOR).all(axis=-1)] = 0\n    color_bytes = np.asc"
        }
        still = "pixels still show the wall behind it"
        for name, message, edits in (
            ("ignored", still, {self.PLANE: "clip_plane=None"}),
            ("wrong side", still, {self.HIDE: "t_hit, 0.0) * slope + d > 0.0"}),
            ("offset sign", still, {self.HIDE: "t_hit, 0.0) * slope - d < 0.0"}),
            ("forward sign", "wall|marker", {"v[:, None] - nz": "v[:, None] + nz"}),
            ("up sign", "pitch=", {"+ ny * v[:, None]": "- ny * v[:, None]"}),
            ("right sign", "yaw=", {"slope = nx * u": "slope = -nx * u"}),
            ("centimetres", "wall|marker", {self.HIDE: "t_hit, 0.0) * slope + d * 0.01 < 0.0"}),
            ("world space", "wall|marker", {"nx, ny, nz, d = clip_plane": "nx, ny, nz, d = 0.0, 0.0, 1.0, 0.0"}),
            ("2 cm too far in", "yellow marker", {self.HIDE: "t_hit, 0.0) * slope + d - 0.02 < 0.0"}),
            ("12 cm too far back", still, {self.HIDE: "t_hit, 0.0) * slope + d + 0.12 < 0.0"}),
            ("a frame late", still, late),
            ("never cleared", "without a plane", sticky),
            ("sky clipped", "clipping changed the sky", clipped_sky),
        ):
            with self.subTest(name), self.assertRaisesRegex(AssertionError, message):
                self._check(0, edits)

    def test_rejects_missing_far_scenery(self) -> None:
        far = "far scenery is missing or changed: the cyan backdrop"
        short = {"(t_hit > far_m)": "(t_hit > (8.0 if clip_plane is not None else far_m))"}
        cases = {
            "nothing beyond 8 m": short,
            "Q mirrored": self.matrix(-1, -1),
            "Q mirrored in x": self.matrix(-1, 1),
            "Q mirrored in y": self.matrix(1, -1),
            "Q at the centre": self.matrix(0, 0),
            "Q mirrored in y, overexposed": {**self.matrix(1, -1), **self.BRIGHT},
        }
        for name, edits in cases.items():
            with self.subTest(name), self.assertRaisesRegex(AssertionError, far):
                self._check(0, edits)

    def test_message_does_not_blame_the_clipping_for_screen_effects(self) -> None:
        vignette = {
            self.END: "    y, x = np.mgrid[-1:1:height * 1j, -1:1:width * 1j]\n"
            "    img = (img * (1 - 0.3 * (x * x + y * y))[..., None]).astype(np.uint8)\n    color_bytes = np.asc"
        }
        with self.assertRaisesRegex(AssertionError, "If the clipping is right, .*must be off .bloom, vignette"):
            self._check(0, vignette)

    def test_unverifiable_is_not_wrong(self) -> None:
        no_sky = {"sky = SKY_COLOR if EXIT_WALL in variants else BG_COLOR": "sky = BG_COLOR"}
        for message, edits, size in (
            ("does not have the scene variant 'exit_wall'", self.NO_WALL, (160, 90)),
            ("90x160 is unsuitable", {}, (90, 160)),
            ("no view shows the blue sky", no_sky, (160, 90)),
        ):
            with self.subTest(message):
                result = self._check(0, edits, width=size[0], height=size[1])
                self.assertEqual((result["passed"], result["verified"]), (True, False), result)
                self.assertIn(message, result["detail"])

    def test_require_verified_turns_partial_into_failure(self) -> None:
        def run(manifest: Path, *args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, str(_TOOL), "--manifest", str(manifest), *args],
                capture_output=True, text=True, timeout=60,
            )

        checks = ("--checks", "depth_plane,exit_clip")
        with tempfile.TemporaryDirectory() as tmp:
            pair = mock_pair(Path(tmp), {0: self.NO_WALL})
            worlds = Path(tmp) / "worlds.json"
            worlds.write_text(json.dumps(pair), encoding="utf-8")
            partial = run(worlds, "--id", "world_rh", *checks)
            self.assertEqual(partial.returncode, 0, partial.stdout + partial.stderr)
            self.assertIn("exit_clip              PARTIAL", partial.stdout)
            strict = run(worlds, "--id", "world_rh", *checks, "--require-verified")
            self.assertEqual(strict.returncode, 1, strict.stdout)
            self.assertIn("--require-verified", strict.stdout)
            good = run(worlds, "--id", "world_lh", *checks, "--require-verified")
            self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
            self.assertNotIn("axis_markers", good.stdout)
            # "all" is what a stranger's CI runs, mostly without a GPU. Shared depth must be named to count.
            everything = run(worlds, "--id", "world_lh", "--checks", "all", "--require-verified")
            self.assertEqual(everything.returncode, 0, everything.stdout + everything.stderr)
            self.assertIn("shared_depth", everything.stdout)
            named = run(worlds, "--id", "world_lh", "--checks", "shared_depth", "--require-verified")
            self.assertEqual(named.returncode, 1, named.stdout)
            self.assertIn("verified nothing: shared_depth", named.stdout)
            # A feature that is not advertised may be missing, but not if its check was asked for.
            no_clip = {'"oblique_clip": ["shader_discard"]': '"oblique_clip": []'}
            worlds.write_text(json.dumps(mock_pair(Path(tmp), {1: no_clip})), encoding="utf-8")
            for args, code in (
                ((*checks, "--require-verified"), 1),
                (("--checks", "all", "--require-verified"), 1),
                (("--require-verified",), 0),
                (checks, 0),
            ):
                done = run(worlds, "--id", "world_lh", *args)
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)
                self.assertEqual("verified nothing: exit_clip" in done.stdout, code == 1)
            self.assertIn("choose one with --id", run(worlds, *checks).stdout)
            self.assertEqual(run(worlds, "--checks", "nope").returncode, 2)


@unittest.skipIf(sys.platform == "win32", "needs a software GL renderer, which Windows runners lack")
@unittest.skipUnless(_find_godot(), "Godot not found: set GODOT")
class LiveExitClipTests(unittest.TestCase):
    """The Phase 3 "Exit-plane & skybox test" exit criterion, in both reference worlds.

    Neither world has anything at z < 0. So the clipped image of a world with the wall must equal the
    unclipped image of its normal scene, except for the marker, the backdrop and the colour of the sky.
    """

    # The background colours of the normal scenes, as the worlds send them.
    BACKGROUND = {0: (255, 210, 160), 1: (11, 13, 41)}

    def _walk(self) -> list[Any]:
        """Cross into world 1, turn round, and cross back into world 0 walking backwards."""
        steps = []
        p = Player(0.25, 0.30, 0.2, 0, pitch=0.05)
        for target, vz in ((1, -0.6), (0, -0.6)):
            for _ in range(200):
                p.vx, p.vz = 0.0, vz
                near = p.z < _STRADDLE_M + 0.02
                p.move(0.01 if near else 0.05)
                steps.append(Player(p.x, p.z, p.yaw, p.side, pitch=p.pitch))
                if p.side == target:
                    break
            self.assertEqual(p.side, target)
            # Look back through the doorway from inside the straddle zone, then step away and return.
            for z in (0.01, 0.03, 0.05, 0.3):
                steps.append(Player(p.x, z, 0.2, p.side, pitch=0.05))
            p = Player(0.25, 0.30, math.pi - 0.3, p.side, pitch=0.05)
        return steps

    def _run(self, compositor: str, width: int, height: int) -> None:
        adapters = json.loads((_ROOT / "adapters.json").read_text(encoding="utf-8"))
        views = [Player(x, z, yaw, side, pitch=pitch) for side in (0, 1) for x, z, yaw, pitch in VIEWS]
        walk = self._walk()
        zones = [p.z < _STRADDLE_M for p in walk]
        self.assertGreaterEqual(sum(zones), 6)
        self.assertGreaterEqual(zones.count(False), 6)
        size = {"width": width, "height": height, "compositor": compositor, "request_depth": True}
        depth: list[np.ndarray] = []
        self.enterContext(recorded_depth(depth))
        with running(adapters, _find_godot(), **size) as (s, _, _):
            normal = []
            for p in views + walk:
                s.frame(p, 0.5)
                normal.append([local_rgb(s, side) for side in (0, 1)])
        normal_depth = depth[:]
        self.assertEqual(len(normal_depth), len(normal))
        with running(
            adapters, _find_godot(), **size, exit_clip=True, scene_variant=WALL_VARIANT
        ) as (s, err, sent):
            self.assertIn("Exit clipping: on in sun, moon\n", err.getvalue())
            u, v = s.compositor.u, s.compositor.v
            for i, p in enumerate(views + walk):
                with self.subTest(i=i, player=p, size=(width, height)):
                    remote = 1 - p.side
                    image = surface_rgb(s.frame(p, 0.5))
                    self.assertEqual(count(image, MAGENTA), 0)
                    self.check_active_depth(depth[-1], normal_depth[i], p)
                    aperture = mask(p, u, v)[0]
                    if aperture.any():  # Else the doorway is behind the player and nobody sees the image.
                        self.check_remote(local_rgb(s, remote), normal[i][remote], p, remote)
                    if i < len(views):
                        # Control: the same view without clipping, right after a clipped one.
                        clip_worlds, s.clip_worlds = s.clip_worlds, set()
                        control = surface_rgb(s.frame(p, 0.5))
                        s.clip_worlds = clip_worlds
                        view = p.view(remote)
                        cam = CameraPose(view["x"], 1.6, view["z"], view["yaw"], p.pitch)
                        wall = aperture & interior(render_depth([WALL], cam, width, height)[1])
                        # The player's own world has a marker too. It stands in front of the doorway.
                        local = CameraPose(p.x, 1.6, p.z, p.yaw, p.pitch)
                        own = render_depth([EXIT_MARKER], local, width, height)[1] == 0
                        wall &= ~own & ~edge(own)
                        self.assertGreater(int(wall.sum()), 0.05 * width * height)
                        # Its floor tiles rise 1 cm and hide a few pixels of the doorway's lower edge.
                        self.assertGreater(count(control[wall], MAGENTA), 0.995 * wall.sum())
            self.assertNotIn("rejected", err.getvalue())
        reqs = [m for m in sent if m["type"] == "frame_req"][-2 * len(walk) :]
        SessionRequestTests.check_requests(self, reqs, walk)

    def check_active_depth(self, got: np.ndarray, normal: np.ndarray, p: Any) -> None:
        """The world the player is in was the clipped one until the crossing. Its depth must be whole."""
        height, width = got.shape
        cam = CameraPose(p.x, 1.6, p.z, p.yaw, p.pitch)
        added, index = render_depth([EXIT_MARKER, WALL, BACKDROP], cam, width, height)
        inside = (index < 0) & ~edge(index >= 0) | interior(index)
        want = np.minimum(normal, added)
        wrong = (np.abs(got - want) > 0.005 + 0.001 * want) & inside
        self.assertLessEqual(int(wrong.sum()), 0.0005 * width * height)

    def check_remote(self, got: np.ndarray, normal: np.ndarray, p: Any, side: int) -> None:
        """Compare a clipped image of the wall variant with the normal scene."""
        height, width = got.shape[:2]
        view = p.view(side)
        cam = CameraPose(view["x"], 1.6, view["z"], view["yaw"], p.pitch)
        index = render_depth([EXIT_MARKER, WALL], cam, width, height)[1]
        want = normal.copy()
        sky = (normal == self.BACKGROUND[side]).all(axis=-1)
        want[sky] = BLUE
        added = render_depth([EXIT_MARKER, BACKDROP], cam, width, height)[1]
        want[added == 0] = YELLOW
        want[(added == 1) & sky] = CYAN  # Everything else in both worlds stands nearer.
        judge = (added < 0) | interior(added)
        judge &= ~edge(added == 0) & ~edge(added == 1)
        if p.z < _STRADDLE_M:
            # Not clipped here. The wall can show, but only outside the doorway.
            judge &= index != 1
            judge &= ~edge(index == 1)
        wrong = (got != want).any(axis=-1) & judge
        # Rasterisation of a differently clipped triangle may move single edge pixels.
        self.assertLessEqual(int(wrong.sum()), 0.0005 * width * height)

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

    @unittest.skipUnless(_LAVAPIPE, "no Vulkan software renderer (lavapipe)")
    def test_godot_forward_plus(self) -> None:
        """The other Godot renderer has its own projection and sky code."""
        world = json.loads((_ROOT / "adapters.json").read_text(encoding="utf-8"))[0]
        world["command"].insert(world["command"].index("--"), "--rendering-method")
        world["command"].insert(world["command"].index("--"), "forward_plus")
        cmd = resolve_adapter_command(world, template_vars={"root": _ROOT, "godot": _find_godot()})
        with mock.patch.dict("os.environ", {"VK_ICD_FILENAMES": str(_LAVAPIPE[0])}):
            result = check_exit_clip(world, cmd, width=640, height=360, connect_timeout_s=60.0)
        self.assertTrue(result["verified"], result)


def edge(area: np.ndarray) -> np.ndarray:
    """Return the pixels with both kinds of neighbour."""
    pad = np.pad(area, 1, mode="edge")
    around = np.lib.stride_tricks.sliding_window_view(pad, (3, 3))
    return around.any(axis=(2, 3)) & ~around.all(axis=(2, 3))


if __name__ == "__main__":
    unittest.main()
