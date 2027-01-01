"""Phase 4B tests: N-world portal graph, depth-1 culling, INV-06 multi-hop & 3-process live trip."""

from __future__ import annotations

import contextlib
import io
import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np

from relay.graph import (
    MultiWorldSession,
    PortalGraph,
    WorldNode,
    load_portal_graph,
)
from relay.portal.transforms import CameraPose, PortalFrame, PortalLink

ROOT = Path(__file__).resolve().parent.parent
SDK_MANIFEST = ROOT / "sdk" / "adapter_template" / "adapter.json"
MOCK_LH_MANIFEST = ROOT / "tests" / "mock_lh_adapter.json"


def _make_three_world_chain(
    *,
    manifest_a: str | None = None,
    manifest_b: str | None = None,
    manifest_c: str | None = None,
) -> PortalGraph:
    """Build linear chain world_a <-> world_b <-> world_c.

    - world_a: p_ab at (0, 0, 0), yaw=0 (room z > 0, look -Z into world_b)
    - world_b: p_ba at (0, 0, 0), yaw=0 (room 0 < z < 8); p_bc at (0, 0, 8), yaw=pi (look +Z into world_c)
    - world_c: p_cb at (0, 0, 0), yaw=0 (room z > 0, look -Z into world_b)
    """
    worlds = {
        "world_a": WorldNode("world_a", manifest_path=manifest_a),
        "world_b": WorldNode("world_b", manifest_path=manifest_b),
        "world_c": WorldNode("world_c", manifest_path=manifest_c),
    }
    link_ab = PortalLink(
        link_id="link_ab",
        portal_a=PortalFrame("world_a", "p_ab", x=0.0, y=0.0, z=0.0, yaw=0.0),
        portal_b=PortalFrame("world_b", "p_ba", x=0.0, y=0.0, z=0.0, yaw=0.0),
    )
    link_bc = PortalLink(
        link_id="link_bc",
        portal_a=PortalFrame("world_b", "p_bc", x=0.0, y=0.0, z=8.0, yaw=math.pi),
        portal_b=PortalFrame("world_c", "p_cb", x=0.0, y=0.0, z=0.0, yaw=0.0),
    )
    return PortalGraph(worlds, [link_ab, link_bc])


class PortalGraphValidationTests(unittest.TestCase):
    def test_rejects_empty_worlds_and_key_mismatch(self) -> None:
        with self.assertRaises(ValueError):
            PortalGraph({}, [])
        with self.assertRaises(ValueError):
            PortalGraph({"world_a": WorldNode("other")}, [])

    def test_rejects_unknown_world_duplicate_link_duplicate_portal_and_self_loop(self) -> None:
        worlds = {
            "world_a": WorldNode("world_a"),
            "world_b": WorldNode("world_b"),
        }
        p_a = PortalFrame("world_a", "p1", x=0.0, y=0.0, z=0.0, yaw=0.0)
        p_b = PortalFrame("world_b", "p1", x=0.0, y=0.0, z=0.0, yaw=0.0)
        p_unknown = PortalFrame("world_z", "p1", x=0.0, y=0.0, z=0.0, yaw=0.0)

        with self.assertRaisesRegex(ValueError, "unknown world_id"):
            PortalGraph(worlds, [PortalLink("bad_world", p_a, p_unknown)])

        with self.assertRaisesRegex(ValueError, "Duplicate link_id"):
            p_a2 = PortalFrame("world_a", "p2", x=4.0, y=0.0, z=0.0, yaw=0.0)
            p_b2 = PortalFrame("world_b", "p2", x=4.0, y=0.0, z=0.0, yaw=0.0)
            PortalGraph(
                worlds,
                [
                    PortalLink("dup", p_a, p_b),
                    PortalLink("dup", p_a2, p_b2),
                ],
            )

        with self.assertRaisesRegex(ValueError, "Duplicate portal endpoint"):
            p_b2 = PortalFrame("world_b", "p2", x=4.0, y=0.0, z=0.0, yaw=0.0)
            PortalGraph(
                worlds,
                [
                    PortalLink("l1", p_a, p_b),
                    PortalLink("l2", p_a, p_b2),
                ],
            )

        with self.assertRaisesRegex(ValueError, "self-loop"):
            PortalGraph(worlds, [PortalLink("self", p_a, p_a)])

    def test_adjacent_links_reverse_flags(self) -> None:
        graph = _make_three_world_chain()
        adj_a = graph.adjacent_links("world_a")
        self.assertEqual([(lnk.link_id, rev) for lnk, rev in adj_a], [("link_ab", False)])

        adj_b = graph.adjacent_links("world_b")
        self.assertEqual(
            [(lnk.link_id, rev) for lnk, rev in adj_b],
            [("link_ab", True), ("link_bc", False)],
        )

        adj_c = graph.adjacent_links("world_c")
        self.assertEqual([(lnk.link_id, rev) for lnk, rev in adj_c], [("link_bc", True)])

    def test_load_portal_graph_json_round_trip(self) -> None:
        payload = {
            "worlds": [
                {"world_id": "world_a", "manifest_path": "sdk/adapter_template/adapter.json", "config": {"label": "A"}},
                {"world_id": "world_b", "manifest_path": "tests/mock_lh_adapter.json"},
                {"world_id": "world_c", "manifest_path": "sdk/adapter_template/adapter.json"},
            ],
            "links": [
                {
                    "link_id": "link_ab",
                    "portal_a": {"world_id": "world_a", "portal_id": "p_ab", "x": 0.0, "y": 0.0, "z": 0.0, "yaw": 0.0, "width_m": 3.0, "height_m": 3.2},
                    "portal_b": {"world_id": "world_b", "portal_id": "p_ba", "x": 0.0, "y": 0.0, "z": 0.0, "yaw": 0.0, "width_m": 3.0, "height_m": 3.2},
                },
                {
                    "link_id": "link_bc",
                    "portal_a": {"world_id": "world_b", "portal_id": "p_bc", "x": 0.0, "y": 0.0, "z": 8.0, "yaw": math.pi},
                    "portal_b": {"world_id": "world_c", "portal_id": "p_cb", "x": 0.0, "y": 0.0, "z": 0.0, "yaw": 0.0},
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            graph_file = Path(tmp) / "graph.json"
            graph_file.write_text(json.dumps(payload), encoding="utf-8")
            graph = load_portal_graph(graph_file)

            self.assertEqual(list(graph.worlds.keys()), ["world_a", "world_b", "world_c"])
            self.assertEqual(graph.worlds["world_a"].manifest_path, "sdk/adapter_template/adapter.json")
            self.assertEqual(graph.worlds["world_a"].config, {"label": "A"})
            self.assertEqual(len(graph.links), 2)
            self.assertEqual(graph.links[0].portal_a.width_m, 3.0)
            self.assertEqual(graph.links[0].portal_a.height_m, 3.2)
            self.assertAlmostEqual(graph.links[1].portal_a.yaw, math.pi)
            self.assertEqual(graph.links[1].portal_b.width_m, 3.3)
            self.assertEqual(graph.links[1].portal_b.height_m, 3.5)

            bad_file = Path(tmp) / "bad_graph.json"
            bad_payload = dict(payload, worlds=[{"world_id": "dup"}, {"world_id": "dup"}])
            bad_file.write_text(json.dumps(bad_payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate world_id"):
                load_portal_graph(bad_file)
            for bad_id in (["a"], {"a": 1}, 3):
                bad_payload = dict(payload, worlds=[{"world_id": bad_id}])
                bad_file.write_text(json.dumps(bad_payload), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "world_id must be a string"):
                    load_portal_graph(bad_file)


class DepthOneVisibilityTests(unittest.TestCase):
    def test_three_world_chain_depth1_culling_and_nearest_link(self) -> None:
        graph = _make_three_world_chain()

        # Standing in world_a facing world_b: world_a active, world_b depth-1 rendered, world_c depth-2 culled.
        cam_a = CameraPose(x=0.0, y=1.6, z=3.0, yaw=0.0, pitch=0.0, world_id="world_a")
        plan_a = graph.plan_frame("world_a", cam_a, width=160, height=90)
        self.assertTrue(plan_a["world_a"]["active"])
        self.assertFalse(plan_a["world_a"]["skip_render"])
        self.assertEqual(plan_a["world_a"]["depth"], 0)
        self.assertEqual(len(plan_a["world_a"]["visible_portals"]), 1)

        self.assertFalse(plan_a["world_b"]["active"])
        self.assertFalse(plan_a["world_b"]["skip_render"])
        self.assertEqual(plan_a["world_b"]["depth"], 1)
        self.assertEqual(plan_a["world_b"]["via_link_id"], "link_ab")
        self.assertGreater(plan_a["world_b"]["aperture_px"], 0)
        expected_cam_b = graph.links[0].transform_pose(cam_a, reverse=False)
        self.assertEqual(plan_a["world_b"]["camera"].world_id, "world_b")
        np.testing.assert_allclose(plan_a["world_b"]["camera"].pos(), expected_cam_b.pos(), atol=1e-9)

        # INV-10: non-adjacent world_c must ALWAYS be skip_render=True with camera=None.
        self.assertFalse(plan_a["world_c"]["active"])
        self.assertTrue(plan_a["world_c"]["skip_render"])
        self.assertIsNone(plan_a["world_c"]["camera"])
        self.assertEqual(plan_a["world_c"]["depth"], 2)

        # Standing in world_b facing world_c (yaw=pi): world_c rendered, world_a behind camera -> skipped.
        cam_b = CameraPose(x=0.0, y=1.6, z=4.0, yaw=math.pi, pitch=0.0, world_id="world_b")
        plan_b = graph.plan_frame("world_b", cam_b, width=160, height=90)
        self.assertTrue(plan_b["world_b"]["active"])
        self.assertFalse(plan_b["world_b"]["skip_render"])
        self.assertEqual(plan_b["world_b"]["depth"], 0)
        self.assertEqual([p["link_id"] for p in plan_b["world_b"]["visible_portals"]], ["link_bc"])

        self.assertFalse(plan_b["world_c"]["skip_render"])
        self.assertEqual(plan_b["world_c"]["depth"], 1)
        self.assertEqual(plan_b["world_c"]["via_link_id"], "link_bc")
        self.assertGreater(plan_b["world_c"]["aperture_px"], 0)

        self.assertTrue(plan_b["world_a"]["skip_render"])
        self.assertEqual(plan_b["world_a"]["depth"], 1)
        self.assertIsNone(plan_b["world_a"]["camera"])
        self.assertEqual(plan_b["world_a"]["aperture_px"], 0)

        # Facing away in world_a skips both world_b and world_c.
        cam_away = CameraPose(x=0.0, y=1.6, z=3.0, yaw=math.pi, pitch=0.0, world_id="world_a")
        plan_away = graph.plan_frame("world_a", cam_away, width=160, height=90)
        self.assertFalse(plan_away["world_b"]["active"])
        self.assertTrue(plan_away["world_b"]["skip_render"])
        self.assertIsNone(plan_away["world_b"]["camera"])
        self.assertTrue(plan_away["world_c"]["skip_render"])

        # Parallel links pick the nearest visible doorway.
        worlds = {"world_a": WorldNode("world_a"), "world_b": WorldNode("world_b")}
        far_link = PortalLink(
            "link_far",
            PortalFrame("world_a", "p_far", x=0.0, y=0.0, z=0.0, yaw=0.0),
            PortalFrame("world_b", "pb_far", x=0.0, y=0.0, z=0.0, yaw=0.0),
        )
        near_link = PortalLink(
            "link_near",
            PortalFrame("world_a", "p_near", x=0.0, y=0.0, z=2.0, yaw=0.0),
            PortalFrame("world_b", "pb_near", x=10.0, y=0.0, z=0.0, yaw=0.0),
        )
        parallel_graph = PortalGraph(worlds, [far_link, near_link])
        p_cam = CameraPose(x=0.0, y=1.6, z=5.0, yaw=0.0, pitch=0.0, world_id="world_a")
        p_plan = parallel_graph.plan_frame("world_a", p_cam, width=160, height=90)
        self.assertEqual(p_plan["world_b"]["via_link_id"], "link_near")
        self.assertEqual(
            [item["link_id"] for item in p_plan["world_a"]["visible_portals"]],
            ["link_near", "link_far"],
        )


class MultiHopTraversalTests(unittest.TestCase):
    def test_forward_and_backward_round_trip_a_b_c_b_a(self) -> None:
        graph = _make_three_world_chain()
        speed = 3.0
        pitch = 0.12

        # Forward hop 1: world_a -> world_b
        step1 = graph.step_crossing(
            "world_a",
            prev_pos=[0.0, 1.6, 0.1],
            next_pos=[0.0, 1.6, -0.1],
            vel=[0.0, 0.0, -speed],
            yaw=0.0,
            pitch=pitch,
        )
        self.assertTrue(step1["crossed"])
        self.assertEqual(step1["world_id"], "world_b")
        self.assertEqual(step1["link_id"], "link_ab")
        self.assertAlmostEqual(float(np.linalg.norm(step1["vel"])), speed, places=9)
        self.assertAlmostEqual(math.remainder(step1["yaw"] - math.pi, math.tau), 0.0, places=9)
        self.assertAlmostEqual(step1["pitch"], pitch, places=9)
        self.assertGreaterEqual(step1["pos"][2], 0.05 - 1e-9)

        # Forward hop 2: world_b -> world_c (walking toward +Z at z=8)
        step2 = graph.step_crossing(
            step1["world_id"],
            prev_pos=[0.0, 1.6, 7.9],
            next_pos=[0.0, 1.6, 8.1],
            vel=step1["vel"],
            yaw=step1["yaw"],
            pitch=step1["pitch"],
        )
        self.assertTrue(step2["crossed"])
        self.assertEqual(step2["world_id"], "world_c")
        self.assertEqual(step2["link_id"], "link_bc")
        self.assertAlmostEqual(float(np.linalg.norm(step2["vel"])), speed, places=9)
        self.assertAlmostEqual(math.remainder(step2["yaw"] - math.pi, math.tau), 0.0, places=9)
        self.assertAlmostEqual(step2["pitch"], pitch, places=9)
        self.assertGreaterEqual(step2["pos"][2], 0.05 - 1e-9)

        # Backward hop 1 (INV-06): keep yaw=pi, reverse velocity toward -Z, NO turn!
        back_vel = -step2["vel"]
        back1 = graph.step_crossing(
            step2["world_id"],
            prev_pos=[0.0, 1.6, 0.1],
            next_pos=[0.0, 1.6, -0.1],
            vel=back_vel,
            yaw=step2["yaw"],
            pitch=step2["pitch"],
        )
        self.assertTrue(back1["crossed"])
        self.assertEqual(back1["world_id"], "world_b")
        self.assertEqual(back1["link_id"], "link_bc")
        self.assertTrue(back1["reverse"])
        self.assertAlmostEqual(float(np.linalg.norm(back1["vel"])), speed, places=9)
        self.assertAlmostEqual(math.remainder(back1["yaw"] - math.pi, math.tau), 0.0, places=9)
        self.assertAlmostEqual(back1["pitch"], pitch, places=9)
        self.assertLessEqual(back1["pos"][2], 8.0 - 0.05 + 1e-9)

        # Backward hop 2 (INV-06): walk backward across world_b -> world_a without turning.
        back2 = graph.step_crossing(
            back1["world_id"],
            prev_pos=[0.0, 1.6, 0.1],
            next_pos=[0.0, 1.6, -0.1],
            vel=back1["vel"],
            yaw=back1["yaw"],
            pitch=back1["pitch"],
        )
        self.assertTrue(back2["crossed"])
        self.assertEqual(back2["world_id"], "world_a")
        self.assertEqual(back2["link_id"], "link_ab")
        self.assertTrue(back2["reverse"])
        self.assertAlmostEqual(float(np.linalg.norm(back2["vel"])), speed, places=9)
        self.assertAlmostEqual(math.remainder(back2["yaw"], math.tau), 0.0, places=9)
        self.assertAlmostEqual(back2["pitch"], pitch, places=9)
        np.testing.assert_allclose(back2["vel"], [0.0, 0.0, speed], atol=1e-9)
        self.assertGreaterEqual(back2["pos"][2], 0.05 - 1e-9)

        # Jamb hit clamps instead of crossing.
        blocked = graph.step_crossing(
            "world_a",
            prev_pos=[2.5, 1.6, 0.1],
            next_pos=[2.5, 1.6, -0.1],
            vel=[0.0, 0.0, -speed],
            yaw=0.0,
            pitch=0.0,
        )
        self.assertFalse(blocked["crossed"])
        self.assertEqual(blocked["world_id"], "world_a")
        self.assertGreater(blocked["pos"][2], 0.0)
        self.assertEqual(blocked["vel"][2], 0.0)


class LiveThreeProcessTripTests(unittest.TestCase):
    def test_live_three_process_trip_rh_lh_rh_with_culling_and_backward_return(self) -> None:
        width, height = 64, 36
        expected_color_bytes = width * height * 3

        graph = _make_three_world_chain(
            manifest_a=str(SDK_MANIFEST),
            manifest_b=str(MOCK_LH_MANIFEST),
            manifest_c=str(SDK_MANIFEST),
        )

        with tempfile.TemporaryDirectory() as tmp:
            session = MultiWorldSession(
                graph,
                width=width,
                height=height,
                out_dir=Path(tmp),
                transport="cpu",
            )
            spawned_procs = []
            try:
                session.launch(connect_timeout_s=15.0)
                spawned_procs = list(session.supervisor.children)

                # INV-01: 3 distinct, simultaneously alive OS processes (2 RH template + 1 LH mock).
                self.assertEqual(len(session.pids), 3)
                self.assertEqual(len(set(session.pids.values())), 3)
                self.assertEqual(session.reported_pids, session.pids)
                for proc in spawned_procs:
                    self.assertIsNone(proc.poll())
                for wid in ("world_a", "world_b", "world_c"):
                    self.assertEqual(session.negotiated[wid]["protocol_version"], "1.0.0")
                    self.assertEqual(session.negotiated[wid]["selected_transport"], "cpu_rgb8_tcp")

                sim_ticks_seen = 0

                def _tick(active_wid: str, cam: CameraPose) -> dict:
                    nonlocal sim_ticks_seen
                    sim_ticks_seen += 1
                    res = session.frame(active_wid, cam, sim_time_s=sim_ticks_seen / 60.0)
                    # INV-01: EVERY world ticks simulation on EVERY frame, even when skip_render=True.
                    for wid in ("world_a", "world_b", "world_c"):
                        self.assertEqual(res["hud_kv"][wid]["sim_ticks"], sim_ticks_seen)
                    return res

                # Phase 1: In world_a facing world_b -> world_c is depth-2 (0 image bytes!).
                r1 = _tick("world_a", CameraPose(0.0, 1.6, 3.0, yaw=0.0, pitch=0.0, world_id="world_a"))
                self.assertEqual(r1["bytes_rx_by_world"]["world_a"], expected_color_bytes)
                self.assertEqual(r1["bytes_rx_by_world"]["world_b"], expected_color_bytes)
                self.assertEqual(r1["bytes_rx_by_world"]["world_c"], 0)
                self.assertIn("world_c", r1["skipped_worlds"])
                self.assertEqual(r1["hud_kv"]["world_b"]["basis"], "LH")

                # Forward crossing world_a -> world_b (LH).
                c1 = graph.step_crossing("world_a", [0.0, 1.6, 0.1], [0.0, 1.6, -0.1], [0.0, 0.0, -3.0], 0.0, 0.0)
                self.assertTrue(c1["crossed"])
                self.assertEqual(c1["world_id"], "world_b")

                # Phase 2: In world_b facing world_c (yaw=pi) -> world_a is behind camera (0 image bytes!).
                cam_b = CameraPose(0.0, 1.6, 4.0, yaw=c1["yaw"], pitch=c1["pitch"], world_id="world_b")
                r2 = _tick("world_b", cam_b)
                self.assertEqual(r2["bytes_rx_by_world"]["world_a"], 0)
                self.assertEqual(r2["bytes_rx_by_world"]["world_b"], expected_color_bytes)
                self.assertEqual(r2["bytes_rx_by_world"]["world_c"], expected_color_bytes)
                self.assertIn("world_a", r2["skipped_worlds"])

                # Forward crossing world_b -> world_c.
                c2 = graph.step_crossing("world_b", [0.0, 1.6, 7.9], [0.0, 1.6, 8.1], c1["vel"], c1["yaw"], c1["pitch"])
                self.assertTrue(c2["crossed"])
                self.assertEqual(c2["world_id"], "world_c")

                # Phase 3: In world_c facing deeper into world_c (yaw=pi) -> world_a & world_b send 0 bytes!
                cam_c = CameraPose(c2["pos"][0], c2["pos"][1], c2["pos"][2], yaw=c2["yaw"], pitch=c2["pitch"], world_id="world_c")
                r3 = _tick("world_c", cam_c)
                self.assertEqual(r3["bytes_rx_by_world"]["world_a"], 0)
                self.assertEqual(r3["bytes_rx_by_world"]["world_b"], 0)
                self.assertEqual(r3["bytes_rx_by_world"]["world_c"], expected_color_bytes)
                self.assertEqual(r3["skipped_worlds"], {"world_a", "world_b"})

                # Backward crossing world_c -> world_b (INV-06: keep yaw=pi, reverse velocity).
                c3 = graph.step_crossing("world_c", [0.0, 1.6, 0.1], [0.0, 1.6, -0.1], -c2["vel"], c2["yaw"], c2["pitch"])
                self.assertTrue(c3["crossed"])
                self.assertEqual(c3["world_id"], "world_b")
                self.assertAlmostEqual(math.remainder(c3["yaw"] - math.pi, math.tau), 0.0, places=9)

                # Phase 4: Back in world_b still facing world_c -> world_a sends 0 bytes, world_c rendered.
                cam_b_back = CameraPose(0.0, 1.6, 4.0, yaw=c3["yaw"], pitch=c3["pitch"], world_id="world_b")
                r4 = _tick("world_b", cam_b_back)
                self.assertEqual(r4["bytes_rx_by_world"]["world_a"], 0)
                self.assertEqual(r4["bytes_rx_by_world"]["world_b"], expected_color_bytes)
                self.assertEqual(r4["bytes_rx_by_world"]["world_c"], expected_color_bytes)

                # Backward crossing world_b -> world_a (INV-06).
                c4 = graph.step_crossing("world_b", [0.0, 1.6, 0.1], [0.0, 1.6, -0.1], c3["vel"], c3["yaw"], c3["pitch"])
                self.assertTrue(c4["crossed"])
                self.assertEqual(c4["world_id"], "world_a")
                self.assertAlmostEqual(math.remainder(c4["yaw"], math.tau), 0.0, places=9)
                self.assertAlmostEqual(float(np.linalg.norm(c4["vel"])), 3.0, places=9)

                # Phase 5: Back in world_a facing world_b -> world_c sends 0 bytes again.
                cam_a_back = CameraPose(0.0, 1.6, 2.0, yaw=c4["yaw"], pitch=c4["pitch"], world_id="world_a")
                r5 = _tick("world_a", cam_a_back)
                self.assertEqual(r5["bytes_rx_by_world"]["world_a"], expected_color_bytes)
                self.assertEqual(r5["bytes_rx_by_world"]["world_b"], expected_color_bytes)
                self.assertEqual(r5["bytes_rx_by_world"]["world_c"], 0)
                self.assertIn("world_c", r5["skipped_worlds"])
                self.assertEqual(sim_ticks_seen, 5)
            finally:
                session.close()

            # Zero orphaned processes after clean shutdown.
            self.assertEqual(len(session.supervisor.children), 0)
            self.assertEqual(len(session.channels), 0)
            self.assertEqual(len(spawned_procs), 3)
            for proc in spawned_procs:
                self.assertIsNotNone(proc.poll())
                self.assertEqual(proc.returncode, 0)

    def test_only_the_active_world_sends_depth(self) -> None:
        color, depth = 64 * 36 * 3, 64 * 36 * 4
        with tempfile.TemporaryDirectory() as tmp:
            # world_a sends depth without reporting its camera planes.
            silent = Path(tmp) / "silent"
            shutil.copytree(SDK_MANIFEST.parent, silent)
            script = silent / "adapter.py"
            source = script.read_text(encoding="utf-8")
            self.assertEqual(source.count(" if include_depth else {}"), 1)
            script.write_text(source.replace(" if include_depth else {}", " if False else {}"), encoding="utf-8")
            graph = _make_three_world_chain(
                manifest_a=str(silent / "adapter.json"),
                manifest_b=str(MOCK_LH_MANIFEST),
                manifest_c=str(SDK_MANIFEST),
            )
            session = MultiWorldSession(graph, width=64, height=36, transport="cpu", request_depth=True)
            err = io.StringIO()
            try:
                session.launch(connect_timeout_s=15.0)
                with contextlib.redirect_stderr(err):
                    for active, neighbour, yaw in (("world_a", "world_b", 0.0), ("world_b", "world_c", math.pi)) * 2:
                        cam = CameraPose(0.0, 1.6, 4.0, yaw=yaw, pitch=0.0, world_id=active)
                        res = session.frame(active, cam, sim_time_s=0.0)
                        self.assertEqual(set(res["depth_frames"]), {active})
                        self.assertEqual(res["bytes_rx_by_world"][active], color + depth)
                        self.assertEqual(res["bytes_rx_by_world"][neighbour], color)
            finally:
                session.close()
        self.assertEqual(err.getvalue().count("they were not checked"), 1, err.getvalue())
        self.assertIn("'world_a'", err.getvalue())


if __name__ == "__main__":
    unittest.main()
