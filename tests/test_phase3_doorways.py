"""Phase 3 W3.3: worlds and doorways by id, one projector, swept crossing with wall sliding.

``_Old`` and the ray caster below are second, independent versions of the math. No world here is one of
the reference worlds, apart from the last class, which needs Godot (the GODOT variable or .tools/).
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np

import relay as app
from analyze_bench import main as analyze_main
from relay.compositor.cpu_rgb import CpuRgbCompositor
from relay.compositor.gpu_compositor import GpuShaderCompositor, is_available as gpu_is_available
from relay.graph import PortalGraph, WorldNode
from relay.portal.depth import ProjectionRange
from relay.portal.geometry import Player, default_link, make_grid
from relay.portal.oblique import exit_clip_plane, frustum_straddle_distance
from relay.portal.theme import PortalTheme
from relay.portal.transforms import (
    EXIT_HYSTERESIS_M,
    PLAYER_RADIUS_M,
    WALL_GAP_M,
    CameraPose,
    DoorView,
    PortalFrame,
    PortalLink,
    PortalProjector,
    RoomBounds,
    move_through_doorways,
)
from relay.session import session as session_module
from relay.session.session import Session
from relay.session.worlds import WorldGoal, WorldInfo, WorldMap
from tests.test_phase3_occlusion import (
    _find_godot,
    mock_pair,
    running,
    surface_rgb,
)
from tools.analytic_depth import PILLAR, PILLAR_VARIANT, interior, render_depth
from validate_bench import validate_csv

_ROOT = Path(__file__).resolve().parents[1]
_PAIR = _ROOT / "tests" / "pair_template_mock.json"
_EYE = 1.6
_THEMES = {
    "world_a": PortalTheme((79, 32, 49), (126, 50, 49), (251, 156, 78), (101, 255, 240)),
    "world_b": PortalTheme((19, 24, 67), (37, 45, 106), (80, 151, 215), (255, 247, 178)),
}


class _Old:
    """The two-world doorway as it was before W3.3: z = 0 in both worlds, half a turn between them."""

    def __init__(self, x: float, z: float, yaw: float, side: int, vx: float = 0.0, vz: float = 0.0) -> None:
        self.x, self.z, self.yaw, self.side, self.vx, self.vz = x, z, yaw, side, vx, vz

    def view(self, side: int) -> dict[str, Any]:
        if side == self.side:
            return dict(x=self.x, z=self.z, yaw=self.yaw, active=True)
        return dict(x=-self.x, z=-self.z, yaw=self.yaw + math.pi, active=False)

    def move(self, dt: float) -> None:
        nx, nz = self.x + self.vx * dt, self.z + self.vz * dt
        if nz <= 0 and self.z > 0:
            at = self.x + (nx - self.x) * self.z / (self.z - nz)
            if abs(at) < 1.65 - 0.14:
                nx, nz = -nx, -nz
                self.yaw = math.remainder(self.yaw + math.pi, math.tau)
                self.vx, self.vz = -self.vx, -self.vz
                self.side ^= 1
            else:
                nz, self.vz = 0.015, 0.0
        self.x = max(-3.0, min(3.0, nx))
        self.z = max(0.001, min(11.0, nz))

    def draw(self, local: np.ndarray, remote: np.ndarray, u: np.ndarray, v: np.ndarray) -> np.ndarray:
        c, s = math.cos(self.yaw), math.sin(self.yaw)
        ray = c - u * s
        d = self.z / np.maximum(ray, 1e-9)
        x, y = abs(self.x + d * (s + u * c)), 1.6 + v[:, None] * d
        aperture = (ray > 0) & (x < 1.65) & (y >= 0) & (y < 3.5)
        trim = (ray > 0) & (x < 1.65 + 0.12) & (y >= 0) & (y < 3.62) & ~aperture
        wall = (ray > 0) & (y >= 0) & ((x > 1.65) | (y >= 3.5))
        ribs, emblem = np.maximum(x - 1.65, y - 3.5), abs(x - 2.52) + abs(y - 1.72)
        theme = _THEMES["world_a" if self.side == 0 else "world_b"]
        out = local.copy()
        out[aperture] = remote[aperture]
        out[wall] = theme.base
        out[wall & ((ribs % 0.46) < 0.22)] = theme.line
        out[wall & (((ribs % 0.92) < 0.023) | (abs(y - 0.14) < 0.018))] = theme.light
        out[wall & ((emblem < 0.14) | (abs(emblem - 0.34) < 0.027))] = theme.light
        out[trim] = theme.trim
        return out


class DefaultPairUnchangedTests(unittest.TestCase):
    """The default doorway draws and sends exactly what it did when it was hardcoded."""

    def test_v01_requests_are_byte_identical_on_a_random_walk(self) -> None:
        rng = np.random.default_rng(33)
        pushed = crossed = 0
        for _ in range(20000):
            x, z, yaw, vx, vz = (float(q) for q in rng.uniform((-3, 0.001, -4, -5, -6), (3, 2, 4, 5, 3)))
            if rng.random() < 0.2:
                x, vx = 0.0, 0.0  # The sign of a zero is part of the bytes.
            side, dt = int(rng.integers(2)), float(rng.choice([1 / 60, 0.08, 0.5, 3.0]))
            old, new = _Old(x, z, yaw, side, vx, vz), Player(x, z, yaw, side, vx, vz)
            for _ in range(2):
                old.move(dt)
                new.move(dt)
                crossed += old.side != side
                if old.side != side and old.z < EXIT_HYSTERESIS_M:
                    pushed += 1
                    old.x, old.z = old.x + 0.0, EXIT_HYSTERESIS_M  # The one intended difference (ADR-023).
                self.assertEqual(new.side, old.side)
                for s in (0, 1):
                    self.assertEqual(json.dumps(new.view(s)), json.dumps(old.view(s)))
        self.assertGreater(crossed, 5000)
        self.assertGreater(pushed, 20)

    def test_cpu_images_are_byte_identical(self) -> None:
        rng = np.random.default_rng(34)
        for w, h in ((640, 360), (320, 180)):
            _, u, v = make_grid(w, h)
            comp = CpuRgbCompositor(w, h)
            comp.themes = _THEMES
            images = [rng.integers(0, 256, (h, w, 3), dtype=np.uint8) for _ in range(2)]
            poses = [(0.0, 4.3, 0.0), (0.5, 4.3, -0.17), (0.0, 0.05, math.pi), (0.0, 4.3, math.pi)]
            poses += [tuple(float(q) for q in rng.uniform((-3, 0.001, -4), (3, 11, 4))) for _ in range(40)]
            for i, pose in enumerate(poses):
                side = i % 2
                with self.subTest(w=w, pose=pose, side=side):
                    want = _Old(*pose, side).draw(images[side], images[1 - side], u, v)
                    got, _ = comp.composite({0: images[0], 1: images[1]}, Player(*pose, side))
                    np.testing.assert_array_equal(got, want)


def _random_doorway(rng: np.random.Generator, world: str, size: tuple[float, float]) -> PortalFrame:
    yaw = float(rng.choice([0.0, math.pi / 2, -math.pi / 2, math.pi, rng.uniform(-math.pi, math.pi)]))
    x, y, z = (float(q) for q in rng.uniform((-9, -2, -9), (9, 3, 9)))
    return PortalFrame(world, f"{world}_door", x, y, z, yaw, *size, trim_m=float(rng.uniform(0, 0.3)))


def _random_link(rng: np.random.Generator) -> PortalLink:
    size = float(rng.uniform(0.9, 4.0)), float(rng.uniform(1.9, 4.0))
    return PortalLink("l", _random_doorway(rng, "p", size), _random_doorway(rng, "q", size))


def _cast(cam: CameraPose, door: PortalFrame, w: int, h: int, grow: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """Return (hit, planar depth) of a rectangle in 3D, from its corners and the camera matrix alone."""
    bl, br, _, tl = door.aperture_corners_world()
    ex, ey = br - bl, tl - bl
    bl, ex = bl - grow * ex / door.width_m, ex * (1 + 2 * grow / door.width_m)
    ey = ey * (1 + grow / door.height_m)
    focal = h / 2 / math.tan(math.pi / 6)
    px, py = np.meshgrid(np.arange(w) + 0.5 - w / 2, h / 2 - np.arange(h) - 0.5)
    rays = np.stack([px / focal, py / focal, -np.ones_like(px)], -1) @ cam.world_matrix()[:3, :3].T
    n = np.cross(ex, ey)  # Points into the room.
    with np.errstate(divide="ignore", invalid="ignore"):
        t = np.dot(bl - cam.pos(), n) / (rays @ n)
        at = cam.pos() + rays * t[..., None] - bl
        a, b = at @ ex / (ex @ ex), at @ ey / (ey @ ey)
        front = (rays @ n < 0) & (t > 0)
        return front & (a > 0) & (a < 1) & (b >= 0) & (b < 1), t


class ProjectorTests(unittest.TestCase):
    """One doorway description for the CPU images, the shader, the pixel count and the hit depth."""

    W, H = 320, 180

    def _views(self, seed: int, count: int) -> Any:
        """Yield (doorway, camera): cameras within 8 m in front of doorways anywhere."""
        rng = np.random.default_rng(seed)
        for i in range(count):
            door = _random_link(rng).portal_a
            local = (float(q) for q in rng.uniform((-3, 0.3, 0.05), (3, 2.8, 8)))
            pitch = float(rng.uniform(-0.6, 0.6)) if i % 2 else 0.0
            yield door, CameraPose(*door.to_world(*local), door.yaw + float(rng.uniform(-1.2, 1.2)), pitch)

    def test_masks_depth_and_count_match_a_ray_caster(self) -> None:
        projector = PortalProjector(self.W, self.H)
        visible = 0
        for door, cam in self._views(1, 120):
            with self.subTest(door=door, cam=cam):
                aperture, trim, depth = projector.project(cam, door)
                want, t = _cast(cam, door, self.W, self.H)
                outer, _ = _cast(cam, door, self.W, self.H, grow=door.trim_m)
                # A pixel centre on an edge can round either way.
                self.assertLessEqual(int(np.count_nonzero(aperture ^ want)), 1)
                self.assertLessEqual(int(np.count_nonzero(trim ^ (outer & ~want))), 1)
                seen = aperture & want
                np.testing.assert_allclose(depth[seen], t[seen], rtol=1e-6)
                self.assertTrue(np.isinf(depth[~(aperture | trim)]).all())
                count = projector.count_aperture(DoorView.of(cam, door))
                self.assertEqual(count, int(np.count_nonzero(aperture)))
                visible += count > 500
        self.assertGreater(visible, 60)

    def test_hidden_from_behind(self) -> None:
        for door, cam in self._views(2, 20):
            behind = CameraPose(*door.to_world(0.2, 1.6, -1.0), door.yaw)
            for pose in (behind, CameraPose(*door.to_world(0.2, 1.6, -1.0), door.yaw + math.pi)):
                aperture, trim, _ = PortalProjector(self.W, self.H).project(pose, door)
                self.assertFalse((aperture | trim).any())
                self.assertEqual(PortalProjector(self.W, self.H).count_aperture(DoorView.of(pose, door)), 0)

    def _player(self, door: PortalFrame, cam: CameraPose) -> Player:
        far = PortalFrame("q", "far", 1.0, 0.0, 2.0, 0.7, door.width_m, door.height_m)
        return Player(
            cam.x, cam.z, cam.yaw, y=cam.y, link=PortalLink("l", door, far), world_id="p", pitch=cam.pitch
        )

    def test_both_compositors_draw_what_the_projector_says(self) -> None:
        """Local, remote, wall and trim get plain colours; depth hides the lower half of the image."""
        theme = PortalTheme((10, 10, 10), (20, 20, 20), (30, 30, 30), (0, 255, 0))
        images = {
            "p": np.full((self.H, self.W, 3), (255, 0, 0), np.uint8),
            "q": np.full((self.H, self.W, 3), (0, 0, 255), np.uint8),
        }
        near = np.full((self.H, self.W), np.inf, np.float32)
        near[self.H // 2 :] = 0.01
        projector = PortalProjector(self.W, self.H)
        comps = [CpuRgbCompositor(self.W, self.H)]
        if gpu_is_available():
            comps.append(GpuShaderCompositor(self.W, self.H))
            self.addCleanup(comps[1].close)
        for door, cam in self._views(3, 40):
            aperture, trim, _ = projector.project(cam, door)
            for comp in comps:
                comp.themes = {"p": theme}
                for z in (None, near):
                    with self.subTest(door=door, cam=cam, comp=type(comp).__name__, depth=z is not None):
                        draw = getattr(comp, "composite_with_stats", comp.composite)
                        got, stats = draw(images, self._player(door, cam), z_local_m=z)
                        shown = np.ones_like(aperture) if z is None else np.isinf(z)
                        for color, want in (((0, 0, 255), aperture), ((0, 255, 0), trim)):
                            differ = (got == color).all(-1) ^ (want & shown)
                            self.assertLessEqual(int(np.count_nonzero(differ)), 2)
                        if z is not None:
                            self.assertTrue((got[self.H // 2 :] == (255, 0, 0)).all())
                        else:
                            self.assertLessEqual(abs(stats["aperture_px"] - np.count_nonzero(aperture)), 2)

    def test_a_moved_doorway_looks_the_same_as_the_default_one(self) -> None:
        """Move doorway and camera together: the image must not change, on either compositor."""
        rng = np.random.default_rng(4)
        link = default_link("p", "q")
        images = {w: rng.integers(0, 256, (self.H, self.W, 3), dtype=np.uint8) for w in ("p", "q")}
        comps = [CpuRgbCompositor(self.W, self.H)]
        if gpu_is_available():
            comps.append(GpuShaderCompositor(self.W, self.H))
            self.addCleanup(comps[1].close)
        for i in range(30):
            door = _random_doorway(rng, "p", (3.3, 3.5))
            door = PortalFrame("p", "door", door.x, door.y, door.z, math.pi / 2 if i < 8 else door.yaw)
            x, z, yaw = (float(q) for q in rng.uniform((-2, 0.05, -1), (2, 7, 1)))
            pitch = 0.0 if i % 2 else 0.3
            at_origin = Player(x, z, yaw, link=link, world_id="p", pitch=pitch)
            moved = self._player(door, CameraPose(*door.to_world(x, _EYE, z), yaw + door.yaw, pitch))
            for comp in comps:
                with self.subTest(i=i, comp=type(comp).__name__):
                    comp.themes = {"p": _THEMES["world_a"]}
                    draw = getattr(comp, "composite_with_stats", comp.composite)
                    want, got = draw(images, at_origin)[0].copy(), draw(images, moved)[0]
                    self.assertLessEqual(int((want != got).any(-1).sum()), 4)

    def test_shader_matches_the_cpu_for_any_doorway(self) -> None:
        if not gpu_is_available():
            self.skipTest("needs an OpenGL context")
        rng = np.random.default_rng(6)
        images = {w: rng.integers(0, 256, (self.H, self.W, 3), dtype=np.uint8) for w in ("p", "q")}
        cpu, gpu = CpuRgbCompositor(self.W, self.H), GpuShaderCompositor(self.W, self.H)
        self.addCleanup(gpu.close)
        cpu.themes = gpu.themes = {"p": _THEMES["world_a"]}
        for door, cam in self._views(5, 60):
            with self.subTest(door=door, cam=cam):
                p = self._player(door, cam)
                a, b = cpu.composite(images, p)[0], gpu.composite_with_stats(images, p)[0]
                differ = np.abs(a.astype(int) - b).max(-1) > 2
                hits = PortalProjector(self.W, self.H).hits(DoorView.of(cam, door))
                # Towards the horizon the ribs are far narrower than a pixel. Nearer, single-precision
                # shader math can put the pixels of one column on the other side of an edge.
                near = np.broadcast_to(~hits.ahead | (hits.depth < 50), differ.shape)
                self.assertLessEqual(int((differ & near).sum()), self.H)
                self.assertLess(int(differ.sum()), 0.005 * differ.size)


def _go(link: PortalLink, start: np.ndarray, vel: np.ndarray, dt: float, **kw: Any) -> dict[str, Any]:
    """Move from ``start`` in world p of a pair with one doorway and no room bounds."""
    return move_through_doorways(
        "p", start, start + vel * dt, vel, 0.3, 0.1, lambda w: [(link, link.leaves_from(w))], **kw
    )


class CrossingTests(unittest.TestCase):
    """The swept crossing (INV-06), at any doorway pose, speed, direction and step length."""

    def test_random_steps_match_an_independent_derivation(self) -> None:
        rng = np.random.default_rng(10)
        crossed = blocked = free = 0
        for i in range(6000):
            link = _random_link(rng)
            door, out = link.portal_a, link.portal_b
            to_local = np.linalg.inv(door.local_to_world())
            a = np.append(rng.uniform((-3, 1.6, 0.0005), (3, 1.6, 3)), 1.0)
            dt = float(rng.choice([1 / 240, 1 / 60, 0.1, 0.5, 5.0]))
            local_v = np.append(rng.uniform((-6, 0, -9), (6, 0, 4)) * (1.0, 0.0, 1.0), 0.0)
            v = (door.local_to_world() @ local_v)[:3]
            start = (door.local_to_world() @ a)[:3]
            b = a + local_v * dt
            res = _go(link, start, v, dt)
            meets = b[2] <= 0
            at = a + (b - a) * (a[2] / (a[2] - b[2])) if meets else None
            fits = meets and abs(at[0]) < door.width_m / 2 - 0.14 and 1.6 <= door.height_m - 0.14
            with self.subTest(i=i, link=link, a=a, v=local_v, dt=dt):
                self.assertEqual(res["crossed"], bool(fits))
                self.assertEqual(res["world_id"], "q" if fits else "p")
                if fits:
                    crossed += 1
                    # What lay behind the entrance now lies in front of the exit, after half a turn.
                    z = max(-b[2], EXIT_HYSTERESIS_M)
                    want = out.local_to_world() @ (-b[0], b[1], z, 1.0)
                    np.testing.assert_allclose(res["pos"], want[:3], atol=1e-9)
                    want_v = out.local_to_world() @ (-local_v[0], 0.0, -local_v[2], 0.0)
                    np.testing.assert_allclose(res["vel"], want_v[:3], atol=1e-9)
                    cam = link.transform_pose(CameraPose(*start, 0.3, 0.1))
                    self.assertAlmostEqual(math.remainder(res["yaw"] - cam.yaw, math.tau), 0.0, places=9)
                    self.assertEqual(res["pitch"], 0.1)
                    continue
                here = to_local @ np.append(res["pos"], 1.0)
                here_v = to_local[:3, :3] @ res["vel"]
                self.assertEqual(res["yaw"], 0.3)
                self.assertAlmostEqual(here[0], b[0], places=9)  # Slides: sideways motion is kept.
                self.assertAlmostEqual(here_v[0], local_v[0], places=9)
                if meets:
                    blocked += 1
                    self.assertAlmostEqual(here[2], WALL_GAP_M, places=9)
                    self.assertAlmostEqual(here_v[2], 0.0, places=9)
                else:
                    free += 1
                    self.assertAlmostEqual(here[2], b[2], places=9)
        for n in (crossed, blocked, free):
            self.assertGreater(n, 400)

    def test_step_length_changes_nothing(self) -> None:
        """The same walk in one step or in thousands ends in the same place."""
        rng = np.random.default_rng(11)
        worlds = {"p": 0, "q": 0}
        for i in range(150):
            link = _random_link(rng)
            door = link.portal_a
            a = rng.uniform((-2, _EYE, 0.3), (2, _EYE, 2))
            v = rng.uniform((-2, 0, -5), (2, 0, -1)) * (1.0, 0.0, 1.0)
            start = np.array(door.to_world(*a))
            vel = np.array(door.to_world(*v)) - door.origin()
            ends = []
            for n in (1, 7, 400):
                world, pos, vv, yaw = "p", start, vel, 0.0
                for _ in range(n):
                    r = move_through_doorways(
                        world, pos, pos + vv * (1.0 / n), vv, yaw, 0.0, lambda w: [(link, link.leaves_from(w))]
                    )
                    world, pos, vv, yaw = r["world_id"], r["pos"], r["vel"], r["yaw"]
                ends.append((world, pos))
            at = a[0] - v[0] * a[2] / v[2]
            if abs(abs(at) - (door.width_m / 2 - 0.14)) < 0.01 or a[2] + v[2] > -0.1:
                continue  # Too close to a jamb, or it hardly arrives.
            with self.subTest(i=i):
                for world, pos in ends[1:]:
                    self.assertEqual(world, ends[0][0])
                    if world == "q":
                        # Small steps are pushed out to 0.05 m once and keep that lead.
                        gap = float(np.linalg.norm(pos - ends[0][1]))
                        self.assertLessEqual(gap, EXIT_HYSTERESIS_M + 1e-6)
                worlds[ends[0][0]] += 1
        self.assertGreater(min(worlds.values()), 15, worlds)

    def test_sliding_along_the_wall_finds_the_opening(self) -> None:
        """Pressing against the wall on either side, a player slides to the doorway and then goes through."""
        rng = np.random.default_rng(12)
        for i in range(60):
            link = _random_link(rng)
            door, sign = link.portal_a, 1 if i % 2 else -1
            half = door.width_m / 2
            if door.height_m < _EYE + PLAYER_RADIUS_M:
                continue
            world, pos = "p", np.array(door.to_world(sign * (half + 1.0), _EYE, 0.4))
            speed = np.array(door.to_world(-sign * 1.0, 0, -2.0)) - np.array(door.to_world(0, 0, 0))
            dt = float(rng.choice([1 / 120, 1 / 30, 0.1]))
            for _ in range(int(4 / dt)):
                # The player keeps pushing the same way: the wall takes away only the part into it.
                r = move_through_doorways(
                    world, pos, pos + speed * dt, speed, 0.0, 0.0, lambda w: [(link, link.leaves_from(w))]
                )
                if r["crossed"]:
                    break
                here = door.to_local(*r["pos"])
                self.assertGreater(here[2], 0.0)
                self.assertLess(abs(here[0]), half + 1.0)
                pos = r["pos"]
            self.assertTrue(r["crossed"], (i, door, dt))

    def test_lintel(self) -> None:
        for height, crosses in ((1.75, True), (1.73, False), (1.5, False)):
            link = PortalLink(
                "l", PortalFrame("p", "a", 0, 0, 0, 0, 2, height), PortalFrame("q", "b", 0, 0, 0, 0, 2, height)
            )
            res = _go(link, np.array([0, _EYE, 1.0]), np.array([0, 0, -4.0]), 0.5)
            self.assertEqual(res["crossed"], crosses, height)
        raised = PortalLink("l", PortalFrame("p", "a", 0, 1.7, 0, 0), PortalFrame("q", "b", 0, 0, 0, 0))
        self.assertFalse(_go(raised, np.array([0, _EYE, 1.0]), np.array([0, 0, -4.0]), 0.5)["crossed"])

    def test_forwards_backwards_and_strafing(self) -> None:
        """The direction of the face must not matter, and speed and heading relative to it are kept."""
        rng = np.random.default_rng(13)
        for _ in range(50):
            link = _random_link(rng)
            if link.portal_a.height_m < 1.8:
                continue
            n = link.portal_a.normal()
            for turn in (0.0, math.pi, math.pi / 2, -math.pi / 2):
                yaw = link.portal_a.yaw + turn
                p = Player(
                    *(np.array(link.portal_a.to_world(0, _EYE, 0.3))[[0, 2]]), yaw, y=_EYE + link.portal_a.y,
                    vx=-3 * n[0], vz=-3 * n[2], link=link, world_id="p",
                    bounds={w: RoomBounds(-99, 99, -99, 99) for w in "pq"},
                )
                before = p.camera.world_matrix()[:3, :3].T @ (p.vx, 0, p.vz)
                p.move(0.2)
                self.assertEqual(p.world_id, "q")
                np.testing.assert_allclose(p.camera.world_matrix()[:3, :3].T @ (p.vx, 0, p.vz), before, atol=1e-9)
                self.assertAlmostEqual(math.hypot(p.vx, p.vz), 3.0)
                self.assertAlmostEqual(p.portal.to_local(p.x, p.y, p.z)[2], 0.3)

    def test_no_bounce_but_the_way_back_is_open_at_once(self) -> None:
        for link in (default_link("p", "q"), _random_link(np.random.default_rng(3))):
            bounds = {w: RoomBounds(-99, 99, -99, 99) for w in "pq"}
            for dt in (1 / 240, 1 / 60, 0.1):
                p = Player.in_front_of(link, "p", bounds, z=0.02)
                for turn in range(40):
                    world, n = p.world_id, p.portal.normal()
                    p.vx, p.vz = -2 * n[0], -2 * n[2]
                    steps = 0
                    while p.world_id == world:
                        p.move(dt)
                        steps += 1
                        self.assertLess(steps, 40)
                    out = p.portal.to_local(p.x, p.y, p.z)[2]
                    self.assertGreaterEqual(out, EXIT_HYSTERESIS_M - 1e-12)
                    if turn:
                        # Coming back takes the whole hysteresis distance, not one stray step.
                        self.assertGreaterEqual(steps, math.floor(EXIT_HYSTERESIS_M / (2 * dt)))
                    # Standing still and jittering by less than that stay in the new world.
                    n = p.portal.normal()
                    for wobble in (0.0, -0.02, 0.02, -0.045, 0.045):
                        p.vx, p.vz = wobble / dt * n[0], wobble / dt * n[2]
                        p.move(dt)
                        self.assertNotEqual(p.world_id, world)

    def test_corner_between_two_doorways(self) -> None:
        """Two walls at 90 degrees: no way through either wall, no sticking, one crossing per step."""
        def far(name: str) -> PortalFrame:
            return PortalFrame(name, "d", 0, 0, 0, 0, 2, 3)

        graph = PortalGraph(
            {w: WorldNode(w) for w in ("hub", "north", "west")},
            [
                PortalLink("n", PortalFrame("hub", "n", 3, 0, 0, 0, 2, 3), far("north")),
                PortalLink("w", PortalFrame("hub", "w", 0, 0, 3, -math.pi / 2, 2, 3), far("west")),
            ],
        )
        rng = np.random.default_rng(15)
        seen = {"hub": 0, "north": 0, "west": 0}
        for _ in range(3000):
            pos = rng.uniform((0.001, _EYE, 0.001), (5, _EYE, 5))
            vel = rng.uniform((-9, 0, -9), (3, 0, 3)) * (1.0, 0.0, 1.0)
            res = graph.step_crossing("hub", pos, pos + vel * float(rng.choice([1 / 60, 0.3, 2.0])), vel, 0, 0)
            seen[res["world_id"]] += 1
            if res["world_id"] == "hub":
                self.assertGreater(min(res["pos"][0], res["pos"][2]), 0)
            else:
                self.assertGreaterEqual(res["pos"][2], EXIT_HYSTERESIS_M - 1e-9)
                self.assertEqual(res["link_id"], res["world_id"][0])
        self.assertGreater(min(seen.values()), 150, seen)
        # Pressed into the corner, then away from it.
        pos = np.array([0.3, _EYE, 0.3])
        for vel in ([-4.0, 0, -4.0],) * 30 + ([1.0, 0, 1.0],) * 30:
            pos = graph.step_crossing("hub", pos, pos + np.array(vel) / 60, vel, 0, 0)["pos"]
        self.assertGreater(min(pos[0], pos[2]), 0.4)
        # Along one wall while pressed against the other.
        pos = np.array([0.02, _EYE, 0.02])
        for _ in range(60):
            pos = graph.step_crossing("hub", pos, pos + np.array([-4.0, 0, 1.0]) / 60, [-4.0, 0, 1.0], 0, 0)["pos"]
        self.assertGreater(pos[2], 0.9)

    def test_sharp_corner_ends_in_front_of_both_walls(self) -> None:
        """Two walls at 45 or 30 degrees: pressed into the corner, a player ends close to it, not behind a wall."""
        for degrees, start, step in (
            # The first contact leaves the player slightly behind the other wall's plane.
            (45, (0.58, 0.43), (-1.6, -1.2)),
            (45, (0.15, 0.1), (-3.0, -2.1)),
            # Sliding along one wall leads into the other again and again.
            (30, (1.27, 0.32), (-1.8, -1.4)),
            (30, (1.48, 0.37), (-2.8, -2.1)),
        ):
            a = math.radians(degrees)
            doors = (
                PortalFrame("hub", "1", 3, 0, 0, 0, 1, 3),
                PortalFrame("hub", "2", 2.5 * math.cos(a), 0, 2.5 * math.sin(a), a + math.pi, 1, 3),
            )
            far = PortalFrame("far", "d", 0, 0, 0, 0, 1, 3)
            links = [PortalLink(door.portal_id, door, far) for door in doors]
            pos = np.array([start[0], _EYE, start[1]])
            vel = np.array([step[0], 0.0, step[1]])
            with self.subTest(degrees=degrees, start=start):
                for _ in range(3):
                    res = move_through_doorways(
                        "hub", pos, pos + vel, vel, 0, 0, lambda w: [(link, link.leaves_from(w)) for link in links]
                    )
                    pos = res["pos"]
                    self.assertEqual(res["world_id"], "hub")
                    for door in doors:
                        self.assertGreater(door.to_local(*pos)[2], 0)
                    self.assertLess(math.hypot(pos[0], pos[2]), 0.05)
                # A room that ends before the corner keeps the player inside.
                room = {"hub": RoomBounds(0.1, 9, -9, 9)}
                pos = np.array([start[0], _EYE, start[1]])
                res = move_through_doorways(
                    "hub", pos, pos + vel, vel, 0, 0, lambda w: [(link, link.leaves_from(w)) for link in links],
                    bounds=room,
                )
                self.assertGreaterEqual(res["pos"][0], 0.1)
                for door in doors:
                    self.assertGreater(door.to_local(*res["pos"])[2], 0)

    def test_second_doorway_in_one_step_stops_it(self) -> None:
        """The step ends where it meets the second doorway, and the next one goes through."""
        link = default_link("p", "q")
        back = PortalLink("2", PortalFrame("q", "2", 0, 0, 2, math.pi, 3, 3), PortalFrame("r", "d", 0, 0, 0, 0, 3, 3))
        doors = {"p": [(link, False)], "q": [(link, True), (back, False)], "r": [(back, True)]}
        vel = np.array([1.0, 0.0, -4.0])
        res = move_through_doorways("p", (0, _EYE, 1), (1, _EYE, -3), vel, 0, 0, doors.__getitem__)
        self.assertEqual((res["world_id"], res["link"]), ("q", link))
        # Slope 1 : 4, so 3 m of depth are 0.75 m sideways; half a turn changes its sign.
        np.testing.assert_allclose(res["pos"], (-0.75, _EYE, 2 - WALL_GAP_M), atol=0.01)
        pos, vel = res["pos"], res["vel"]
        res = move_through_doorways("q", pos, pos + vel * 0.1, vel, 0, 0, doors.__getitem__)
        self.assertEqual(res["world_id"], "r")

    def test_nothing_pushes_a_crossing_back_to_the_exit(self) -> None:
        """Another wall or the bounds stop the step: it still ends 0.05 m in front, inside the room."""
        link = default_link("p", "q")
        # The other wall leans over the exit doorway and leads the player back towards it.
        lean = PortalFrame("q", "2", 2.0, 0, 0.6, math.radians(-165), 0.5, 3)
        other = PortalLink("2", lean, PortalFrame("r", "d", 0, 0, 0, 0, 0.5, 3))
        doors = {"p": [(link, False)], "q": [(link, True), (other, False)], "r": [(other, True)]}
        room = {"q": RoomBounds(-3, 3, 0.001, 2)}
        rng = np.random.default_rng(17)
        crossed = stopped = 0
        for _ in range(4000):
            x, z = (float(q) for q in rng.uniform((-1.6, 0.01), (1.6, 0.5)))
            vel = rng.uniform((-9, 0, -4), (9, 0, -0.1)) * (1.0, 0.0, 1.0)
            res = move_through_doorways(
                "p", (x, _EYE, z), np.array((x, _EYE, z)) + vel, vel, 0, 0, doors.__getitem__, bounds=room
            )
            entry = (-x + vel[0] * z / vel[2], _EYE, EXIT_HYSTERESIS_M)
            if res["crossed"] and lean.to_local(*entry)[2] > 0:
                crossed += 1
                self.assertGreaterEqual(res["pos"][2], EXIT_HYSTERESIS_M - 1e-9)
                self.assertEqual(room["q"].clamp(res["pos"][0], res["pos"][2]), (res["pos"][0], res["pos"][2]))
                gap = lean.to_local(*res["pos"])[2]
                self.assertGreater(gap, 0)
                stopped += gap < 0.05
        self.assertGreater(crossed, 1000)
        self.assertGreater(stopped, 300)

    def test_room_bounds(self) -> None:
        link = default_link("p", "q")
        bounds = {"p": RoomBounds(-2, 5, 0.01, 6), "q": RoomBounds(-2, 2, 0.001, 0.8)}
        p = Player(0, 2, link=link, bounds=bounds, world_id="p", vx=-9, vz=9)
        p.move(1.0)
        self.assertEqual((p.x, p.z), (-2, 6))
        p = Player(0, 0.6, link=link, bounds=bounds, world_id="p", vz=-9)
        p.move(1.0)
        self.assertEqual((p.world_id, p.z), ("q", 0.8))
        # Two-world and multi-world sessions move players with the same function and the same bounds.
        graph = PortalGraph({w: WorldNode(w, bounds=bounds[w]) for w in "pq"}, [link])
        res = graph.step_crossing("p", (0, _EYE, 0.6), (0, _EYE, -8.4), (0, 0, -9), 0, 0)
        self.assertEqual((res["world_id"], res["pos"][2]), ("q", 0.8))
        for bad in (RoomBounds(-1, 1, 0.001, 11), RoomBounds(-3, 3, 0.2, 11)):
            with self.assertRaisesRegex(ValueError, "not inside its room"):
                bad.require_doorway(link.portal_a)
        for kwargs in ({"min_x": 4.0}, {"max_z": math.nan}):
            with self.assertRaises(ValueError):
                RoomBounds(**kwargs)

    def test_exit_clipping_is_on_in_the_first_frame_after_a_crossing(self) -> None:
        """The hysteresis is larger than the straddle zone, so a crossing never ends inside it."""
        rng = np.random.default_rng(16)
        for w, h in ((640, 360), (1920, 1080), (2560, 1080)):
            fov_y = math.pi / 3
            fov_x = 2 * math.atan(w / h * math.tan(fov_y / 2))
            self.assertLess(frustum_straddle_distance(0.025, fov_x, fov_y), EXIT_HYSTERESIS_M)
            for _ in range(100):
                link = _random_link(rng)
                if link.portal_a.height_m < 1.8:
                    continue
                door = link.portal_a
                start = np.array(door.to_world(0, _EYE, 0.01))
                res = _go(link, start, -door.normal() * 0.02, 1.0)
                self.assertTrue(res["crossed"])
                # Looking back through the doorway: the other camera stands behind its own doorway.
                back = CameraPose(*res["pos"], link.portal_b.yaw + float(rng.uniform(-0.5, 0.5)), 0.1, "q")
                through = link.transform_pose(back, reverse=True)
                self.assertIsNotNone(exit_clip_plane(door, through, ProjectionRange(), fov_x, fov_y))


class NamedWorldTests(unittest.TestCase):
    """Sessions of worlds that are not the reference pair, addressed by id."""

    WALK = [("world_rh", 3.0), ("world_rh", 0.4), ("world_lh", 0.3), ("world_lh", 2.0)]

    def _frames(self, adapters: list[dict[str, Any]], compositor: str) -> list[Any]:
        out = []
        with running(adapters, width=320, height=180, compositor=compositor, skip_hidden_render=True) as (s, _, sent):
            for i, (world, z) in enumerate(self.WALK):
                img = surface_rgb(s.frame(s.new_player(world, x=0.2, z=z, yaw=0.1), i / 10))
                m = s.last_metrics
                self.assertEqual((m["world_id"], m["link_id"], m["portal_id"]), (world, "link", "doorway"))
                self.assertEqual(m["side"], [a["id"] for a in adapters].index(world))
                self.assertEqual(set(s.hud_kv), {"world_rh", "world_lh"})
                out.append(img)
            back = s.new_player("world_rh", z=0.05)
            back.vz = 2.0
            back.move(0.1)
            self.assertEqual(back.world_id, "world_rh")
        self.assertFalse(any("side" in m for m in sent))
        return out

    def test_the_order_of_the_worlds_does_not_matter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pair = mock_pair(Path(tmp))
            pair[0]["theme"] = {"trim": [200, 0, 0]}
            for compositor in ("cpu", *(["gpu"] if gpu_is_available() else [])):
                a, b = self._frames(pair, compositor), self._frames(pair[::-1], compositor)
                for i, (x, y) in enumerate(zip(a, b)):
                    with self.subTest(compositor=compositor, i=i):
                        np.testing.assert_array_equal(x, y)
                # Each world has its own colours, and an unknown one gets the neutral ones.
                self.assertTrue((a[0] == (200, 0, 0)).all(-1).any())
                self.assertFalse((a[3] == (200, 0, 0)).all(-1).any())
                self.assertTrue((a[3] == PortalTheme().trim).all(-1).any())

    def test_link_and_players_must_fit_the_session(self) -> None:
        pair = [{"id": "a"}, {"id": "b"}]
        s = Session(adapters=pair, protocol="v0.2", link=default_link("b", "a"))
        self.assertEqual(s.link.world_ids, ("a", "b"))
        self.assertEqual(s.new_player().world_id, "a")
        for link in (default_link("a", "c"), default_link("b", "b")):
            with self.assertRaises(ValueError):
                Session(adapters=pair, protocol="v0.2", link=link)
        with self.assertRaisesRegex(ValueError, "unknown world"):
            Session(adapters=pair, protocol="v0.2", bounds={"c": RoomBounds()})
        with self.assertRaisesRegex(ValueError, "different ids"):
            Session(adapters=[{"id": "a"}, {"id": "a"}], protocol="v0.2")
        # Players made without a link number the worlds; their pitch counts, also when it is set later.
        for side, world in enumerate("ab"):
            p = Player(0.2, 3.0, side=side)
            p.pitch = 0.3
            own = s._adopt(p)
            self.assertEqual((own.world_id, own.side, own.x, own.camera.pitch), (world, side, 0.2, 0.3))
        turned = PortalLink("t", PortalFrame("a", "p", 1, 0, 1, 1), PortalFrame("b", "p", 0, 0, 0, 0))
        with self.assertRaisesRegex(ValueError, "not this session's"):
            s.frame(Player(link=turned), 0.0)
        with self.assertRaisesRegex(ValueError, "different sizes"):
            PortalLink("t", PortalFrame("a", "p", 0, 0, 0, 0), PortalFrame("b", "p", 0, 0, 0, 0, 2.0))
        step = PortalLink("t", PortalFrame("a", "p", 0, 0.5, 0, 0), PortalFrame("b", "p", 0, 0, 0, 0))
        with self.assertRaisesRegex(ValueError, "v0.2"):
            Session(adapters=pair, protocol="v0.1", link=step)

    def test_requests_carry_the_height_of_the_other_doorway(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            link = PortalLink(
                "l", PortalFrame("world_rh", "a", 2, 0.5, 1.5, math.pi / 2), PortalFrame("world_lh", "b", -1, -1, 2, 0)
            )
            wide = {w: RoomBounds(-9, 9, -9, 9) for w in link.world_ids}
            with running(mock_pair(Path(tmp)), width=160, height=90, link=link, bounds=wide) as (s, _, sent):
                p = s.new_player()
                self.assertAlmostEqual(p.y, 2.1)
                s.frame(p, 0.0)
                want = link.transform_pose(p.camera)
        cams = {m["active"]: m["camera"] for m in sent if m["type"] == "frame_req"}
        self.assertAlmostEqual(cams[True]["y"], 2.1)
        for key in ("x", "y", "z", "pitch"):
            self.assertAlmostEqual(cams[False][key], getattr(want, key))
        self.assertAlmostEqual(math.remainder(cams[False]["yaw"] - want.yaw, math.tau), 0.0)

    def test_world_map(self) -> None:
        m: WorldMap[int] = WorldMap(["b", "a"])
        m[0] = 5
        m["a"] = 6
        self.assertEqual(dict(m), {"b": 5, "a": 6})
        self.assertEqual((m["b"], m[1], m.get(2), m.pop(0), 0 in m), (5, 6, None, 5, False))
        m.update({0: 7, "a": 8})
        m |= {1: 9}
        self.assertEqual(dict(m), {"b": 7, "a": 9})
        for change in (lambda: m.__setitem__("c", 1), lambda: m.update(c=1), lambda: m.__ior__({2: 1})):
            with self.assertRaises(KeyError):
                change()

    def test_presentation_fields(self) -> None:
        plain = WorldInfo.from_config({"id": "w"})
        self.assertEqual((plain.title, plain.name, plain.theme, plain.goal), ("w", "w", PortalTheme(), None))
        for color in vars(PortalTheme()).values():
            self.assertLess(max(color) - min(color), 20, "the default colours are neutral")
        for bad in (
            {"name": ""}, {"title": 3}, {"theme": []}, {"theme": {"base": [1, 2, 300]}},
            {"goal": {"label": "x"}}, {"goal": {"label": "x", "target": 0}},
            {"goal": {"label": "x", "target": 1, "points": [[1]]}},
        ):
            with self.subTest(**bad), self.assertRaises(ValueError):
                WorldInfo.from_config({"id": "w", **bad})
        # What a later version added to a manifest is ignored.
        newer = {"theme": {"walls": [1, 2, 3]}, "goal": {"label": "x", "target": 1, "icon": "gem"}}
        info = WorldInfo.from_config({"id": "w", **newer})
        self.assertEqual((info.theme, info.goal), (PortalTheme(), WorldGoal("x", 1, ())))

    def test_goal_and_caption(self) -> None:
        adapters = json.loads((_ROOT / "adapters.json").read_text(encoding="utf-8"))
        s = Session(adapters=adapters, protocol="v0.2")
        facade = sys.modules[app.Session.__module__]
        self.assertEqual(facade.play_caption(s.worlds), "RELAY    /    Sol + Lune")
        s.scores["sun"] = 2
        s.hud_kv["moon"] = {"score": 1}
        self.assertEqual(facade._goal_label(s), "  SHARDS   3 / 6  ")
        s.scores["sun"], s.hud_kv["moon"] = 3, {"score": 3}
        self.assertEqual(facade._goal_label(s), "  LINK COMPLETE  ")
        self.assertIsNone(facade._goal_label(Session(adapters=[{"id": "a"}, {"id": "b"}], protocol="v0.2")))


class AppPathTests(unittest.TestCase):
    """relay.py itself with a pair of worlds that the host does not know."""

    def _run(self, *args: str, config: Path = _PAIR) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(_ROOT / "relay.py"), "--config", str(config), *args],
            capture_output=True, text=True, timeout=300, check=False,
            env={**os.environ, "SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy", "PYTHONPATH": str(_ROOT)},
        )

    def _config(self, tmp: Path, **portal_a: float) -> Path:
        raw = json.loads(_PAIR.read_text(encoding="utf-8"))
        raw["links"][0]["portal_a"].update(portal_a)
        for world in raw["worlds"]:
            world["manifest_path"] = str((_PAIR.parent / world["manifest_path"]).resolve())
        path = tmp / "pair.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        return path

    def test_check_crosses_there_and_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            turned = self._config(Path(tmp), x=-2.0, y=0.4, z=5.0, yaw=-math.pi / 2)
            for name, config in (("default doorway", _PAIR), ("turned doorway", turned)):
                with self.subTest(name):
                    out = Path(tmp) / name.split()[0]
                    done = self._run(
                        "--protocol", "v0.2", "--compositor", "cpu", "--occlusion", "--exit-clip", "--check",
                        "--out-dir", str(out), config=config,
                    )
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertIn("two crossings", done.stdout)
                    self.assertEqual({p.name for p in out.glob("*.png")}, {"studio.png", "angle.png", "annex.png"})

    def test_bench_columns_follow_the_worlds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            done = self._run(
                "--protocol", "v0.2", "--bench", "--smoke", "--uncapped", "--width", "320", "--height", "180",
                "--compositor", "cpu", "--out-dir", tmp,
            )
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            path = Path(tmp) / "bench_frames.csv"
            with path.open(newline="", encoding="utf-8") as fh:
                columns = csv.DictReader(fh).fieldnames
            self.assertEqual(columns, app.bench_columns(["studio", "annex"]))
            self.assertEqual(validate_csv(path)[0], [])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(analyze_main([str(path), "--out", str(Path(tmp) / "s.md")]), 0)
            text = (Path(tmp) / "s.md").read_text(encoding="utf-8")
            self.assertIn("`annex_render_ms`", text)
            self.assertNotRegex(text, r"\b(sun|moon)_")

    def test_warns_about_a_doorway_that_nobody_fits_through(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for size, warns in (((0.28, 3.0), True), ((0.3, 1.75), False), ((2.0, 1.73), True)):
                raw = json.loads(self._config(Path(tmp)).read_text(encoding="utf-8"))
                for end in ("portal_a", "portal_b"):
                    raw["links"][0][end].update(width_m=size[0], height_m=size[1])
                path = Path(tmp) / "pair.json"
                path.write_text(json.dumps(raw), encoding="utf-8")
                with self.subTest(size=size), contextlib.redirect_stderr(io.StringIO()) as err:
                    app.load_pair(path)
                    self.assertEqual("nobody can walk through" in err.getvalue(), warns)

    def test_a_doorway_in_a_side_wall_works_with_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(Path(tmp), x=2.0, z=1.5, yaw=math.pi / 2)
            raw = json.loads(config.read_text(encoding="utf-8"))
            raw["worlds"][0]["bounds"] = {"min_x": -6.0, "max_x": 2.0, "min_z": -2.0, "max_z": 5.0}
            config.write_text(json.dumps(raw), encoding="utf-8")
            done = self._run("--protocol", "v0.2", "--compositor", "cpu", "--check", "--out-dir", tmp, config=config)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_unusable_configs_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            done = self._run("--protocol", "v0.1", "--check")
            self.assertEqual(done.returncode, 2)
            self.assertIn("--config requires --protocol v0.2", done.stderr)
            outside = self._config(Path(tmp), z=-4.0)
            raw = json.loads(outside.read_text(encoding="utf-8"))
            raw["worlds"][0]["bounds"] = {"min_z": 0.0}
            outside.write_text(json.dumps(raw), encoding="utf-8")
            done = self._run("--protocol", "v0.2", "--check", config=outside)
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertIn("not inside its room bounds", done.stderr)
            # Without bounds a world has the default room, which the doorway of this scene leaves.
            sideways = self._config(Path(tmp), x=2.0, z=1.5, yaw=math.pi / 2)
            for mode in ("--check", "--bench"):
                done = self._run("--protocol", "v0.2", mode, "--smoke", "--out-dir", tmp, config=sideways)
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertIn("set `bounds` for world 'studio'", done.stderr)
                self.assertNotIn("Traceback", done.stderr)
            themed = json.loads(_PAIR.read_text(encoding="utf-8"))
            themed["worlds"][0]["config"]["theme"] = {"base": 3}
            for world in themed["worlds"]:
                world["manifest_path"] = str((_PAIR.parent / world["manifest_path"]).resolve())
            sideways.write_text(json.dumps(themed), encoding="utf-8")
            done = self._run("--protocol", "v0.2", "--check", config=sideways)
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertIn("theme of world 'studio'", done.stderr)
            self.assertNotIn("Traceback", done.stderr)
            raw["links"] = []
            outside.write_text(json.dumps(raw), encoding="utf-8")
            self.assertIn("two worlds and the one link", self._run("--protocol", "v0.2", config=outside).stderr)


@unittest.skipIf(sys.platform == "win32", "needs a software GL renderer, which Windows runners lack")
@unittest.skipUnless(_find_godot(), "Godot not found: set GODOT")
class LiveCameraHeightTests(unittest.TestCase):
    """Doorways at other heights need worlds that use camera.y."""

    def test_both_reference_worlds_use_it(self) -> None:
        adapters = json.loads((_ROOT / "adapters.json").read_text(encoding="utf-8"))
        size = {"width": 320, "height": 180, "request_depth": True, "scene_variant": PILLAR_VARIANT}
        depth: list[np.ndarray] = []
        keep = session_module.depth_without_background

        def spy(z: np.ndarray, far_m: float) -> np.ndarray:
            depth.append(np.array(z, np.float64))
            return keep(z, far_m)

        self.enterContext(mock.patch.object(session_module, "depth_without_background", spy))
        with running(adapters, _find_godot(), **size) as (s, _, _):
            for world in s.world_ids:
                for y in (1.6, 2.4, 0.9):
                    with self.subTest(world=world, y=y):
                        p = s.new_player(world, x=0.4)
                        p.y = y
                        s.frame(p, 0.5)
                        want, index = render_depth([PILLAR], CameraPose(p.x, y, p.z, 0.0), 320, 180)
                        inside = interior(index)
                        # Other objects can stand in front of the pillar, but only a few pixels of it.
                        right = np.abs(depth[-1][inside] - want[inside]) < 0.02
                        self.assertGreater(inside.sum(), 500)
                        self.assertGreater(right.mean(), 0.95)


if __name__ == "__main__":
    unittest.main()
