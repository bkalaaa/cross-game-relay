"""Phase 3 tests: rigid SE(3) doorways, Lengyel oblique clipping, depth linearization, and occlusion parity."""

from __future__ import annotations

import math
import unittest

import numpy as np

from relay.compositor.cpu_rgb import CpuRgbCompositor
from relay.compositor.gpu_compositor import GpuShaderCompositor, is_available as gpu_is_available
from relay.portal import (
    CameraPose,
    PortalFrame,
    PortalLink,
    PortalProjector,
    Player,
    compute_visible_aperture,
    frustum_straddle_distance,
    linearize_depth,
    linearize_depth_rev_finite,
    linearize_depth_rev_inf,
    linearize_depth_std,
    mask,
    oblique_projection,
    perspective_gl,
    perspective_rev_z,
    perspective_vk_d3d_std,
    should_disable_oblique_clip,
    swept_portal_crossing,
    view_space_portal_plane,
)
from relay.portal.geometry import H, U, V, W
from tests.diff_frames import compare_arrays


def _angle_diff(a: float, b: float) -> float:
    return abs(math.remainder(a - b, math.tau))


class RigidSE3PortalTests(unittest.TestCase):
    def _make_links(self) -> list[PortalLink]:
        identity = PortalLink(
            link_id="identity",
            portal_a=PortalFrame("world_a", "a0", 0.0, 0.0, 0.0, 0.0),
            portal_b=PortalFrame("world_b", "b0", 0.0, 0.0, 0.0, 0.0),
        )
        rotated_90 = PortalLink(
            link_id="w3_5_doorway",
            portal_a=PortalFrame("world_a", "a90", 2.0, 0.0, 1.5, math.pi / 2.0),
            portal_b=PortalFrame("world_b", "b0", -1.0, 0.0, 2.0, 0.0),
        )
        arbitrary = PortalLink(
            link_id="arbitrary",
            portal_a=PortalFrame("world_a", "a_arb", -3.4, 1.2, 5.1, -0.73, width_m=2.8, height_m=3.1),
            portal_b=PortalFrame("world_b", "b_arb", 7.8, -0.5, -2.3, 2.11, width_m=2.8, height_m=3.1),
        )
        return [identity, rotated_90, arbitrary]

    def test_portal_frame_basis_orientation(self) -> None:
        p0 = PortalFrame("world_a", "p0", 0.0, 0.0, 0.0, 0.0)
        np.testing.assert_allclose(p0.right(), [1.0, 0.0, 0.0], atol=1e-12)
        np.testing.assert_allclose(p0.up(), [0.0, 1.0, 0.0], atol=1e-12)
        np.testing.assert_allclose(p0.normal(), [0.0, 0.0, 1.0], atol=1e-12)

        # W3.5: rotated +90 deg faces -X with +X right along +Z.
        p90 = PortalFrame("world_a", "p90", 2.0, 0.0, 1.5, math.pi / 2.0)
        np.testing.assert_allclose(p90.normal(), [-1.0, 0.0, 0.0], atol=1e-12)
        np.testing.assert_allclose(p90.right(), [0.0, 0.0, 1.0], atol=1e-12)
        np.testing.assert_allclose(p90.up(), [0.0, 1.0, 0.0], atol=1e-12)
        np.testing.assert_allclose(np.cross(p90.right(), p90.up()), p90.normal(), atol=1e-12)

        np.testing.assert_allclose(p90.local_to_world() @ p90.world_to_local(), np.eye(4), atol=1e-12)

    def test_camera_pose_matrices_and_basis(self) -> None:
        cam = CameraPose(1.2, 1.6, 4.3, yaw=0.42, pitch=math.radians(35.0), world_id="world_a")
        np.testing.assert_allclose(np.linalg.norm(cam.forward()), 1.0, atol=1e-12)
        np.testing.assert_allclose(np.linalg.norm(cam.right()), 1.0, atol=1e-12)
        np.testing.assert_allclose(np.linalg.norm(cam.up()), 1.0, atol=1e-12)
        np.testing.assert_allclose(np.dot(cam.forward(), cam.right()), 0.0, atol=1e-12)
        np.testing.assert_allclose(np.dot(cam.forward(), cam.up()), 0.0, atol=1e-12)
        np.testing.assert_allclose(np.dot(cam.right(), cam.up()), 0.0, atol=1e-12)
        np.testing.assert_allclose(cam.view_matrix() @ cam.world_matrix(), np.eye(4), atol=1e-12)
        np.testing.assert_allclose(cam.view_matrix(), np.linalg.inv(cam.world_matrix()), atol=1e-12)

        recovered = CameraPose.from_world_matrix(cam.world_matrix(), world_id="world_a")
        np.testing.assert_allclose(recovered.pos(), cam.pos(), atol=1e-12)
        self.assertLess(_angle_diff(recovered.yaw, cam.yaw), 1e-12)
        self.assertLess(abs(recovered.pitch - cam.pitch), 1e-12)

    def test_round_trip_se3_pose_velocity_and_angular_velocity(self) -> None:
        poses = [
            CameraPose(0.5, 1.6, 3.2, yaw=0.23, pitch=0.0, world_id="world_a"),
            CameraPose(-1.3, 2.1, 0.8, yaw=-1.92, pitch=math.radians(35.0), world_id="world_a"),
            CameraPose(2.7, 0.4, -0.6, yaw=2.75, pitch=math.radians(-42.0), world_id="world_a"),
        ]
        vel = np.array([1.7, -0.4, -3.5], dtype=np.float64)
        omega = np.array([0.2, 1.1, -0.35], dtype=np.float64)

        for link in self._make_links():
            np.testing.assert_allclose(
                link.transform_matrix(reverse=True) @ link.transform_matrix(reverse=False),
                np.eye(4),
                atol=1e-12,
            )
            for pose in poses:
                mapped = link.transform_pose(pose, reverse=False)
                self.assertEqual(mapped.world_id, "world_b")
                self.assertLess(abs(mapped.pitch - pose.pitch), 1e-5)

                rt = link.transform_pose(mapped, reverse=True)
                self.assertEqual(rt.world_id, "world_a")
                self.assertLess(float(np.linalg.norm(rt.pos() - pose.pos())), 1e-5)
                self.assertLess(_angle_diff(rt.yaw, pose.yaw), 1e-5)
                self.assertLess(abs(rt.pitch - pose.pitch), 1e-5)

                # Rotation error between full 4x4 matrices.
                rot_err = np.linalg.norm(rt.world_matrix()[:3, :3] - pose.world_matrix()[:3, :3])
                self.assertLess(float(rot_err), 1e-5)

            v_b = link.transform_velocity(vel, reverse=False)
            self.assertAlmostEqual(float(np.linalg.norm(v_b)), float(np.linalg.norm(vel)), delta=1e-5)
            v_rt = link.transform_velocity(v_b, reverse=True)
            self.assertLess(float(np.linalg.norm(v_rt - vel)), 1e-5)

            w_b = link.transform_angular_velocity(omega, reverse=False)
            self.assertAlmostEqual(float(np.linalg.norm(w_b)), float(np.linalg.norm(omega)), delta=1e-5)
            w_rt = link.transform_angular_velocity(w_b, reverse=True)
            self.assertLess(float(np.linalg.norm(w_rt - omega)), 1e-5)

    def test_90deg_pitch_diagonal_strafe_backward_crossing_and_hysteresis(self) -> None:
        link = PortalLink(
            link_id="w3_5_doorway",
            portal_a=PortalFrame("world_a", "a90", 2.0, 0.0, 1.5, math.pi / 2.0),
            portal_b=PortalFrame("world_b", "b0", -1.0, 0.0, 2.0, 0.0),
        )
        pitch_35 = math.radians(35.0)

        # Forward diagonal strafe across 90-degree doorway while pitched +35 deg.
        prev_pos = np.array([1.92, 1.6, 1.25], dtype=np.float64)
        next_pos = np.array([2.005, 1.6, 1.65], dtype=np.float64)  # barely past x=2.0 -> tests hysteresis
        vel = np.array([1.7, 0.0, 8.0], dtype=np.float64)
        yaw_in = math.pi / 2.0 + 0.12
        res = swept_portal_crossing(prev_pos, next_pos, vel, yaw_in, pitch_35, link, reverse=False)
        self.assertTrue(res["crossed"])
        self.assertEqual(res["world_id"], "world_b")
        self.assertAlmostEqual(res["pitch"], pitch_35, delta=1e-6)
        self.assertAlmostEqual(float(np.linalg.norm(res["vel"])), float(np.linalg.norm(vel)), delta=1e-5)
        # Destination local +Z clearance must be >= 0.05 m (hysteresis).
        self.assertGreaterEqual(link.portal_b.signed_distance(res["pos"]), 0.05 - 1e-12)

        # Return crossing in reverse with the exact resulting pose (no seam bounce).
        back_res = swept_portal_crossing(
            res["pos"],
            res["pos"] + np.array([0.0, 0.0, -0.25]),
            np.array([0.0, 0.0, -5.0]),
            res["yaw"],
            res["pitch"],
            link,
            reverse=True,
        )
        self.assertTrue(back_res["crossed"])
        self.assertEqual(back_res["world_id"], "world_a")
        self.assertAlmostEqual(back_res["pitch"], pitch_35, delta=1e-6)
        self.assertGreaterEqual(link.portal_a.signed_distance(back_res["pos"]), 0.05 - 1e-12)

        # Backward traversal (INV-06): facing AWAY from doorway (-X), moving INTO doorway (+X).
        cam_yaw_away = -math.pi / 2.0
        backward_vel = np.array([4.0, 0.0, 0.0], dtype=np.float64)
        bw = swept_portal_crossing(
            np.array([1.85, 1.6, 1.5]),
            np.array([2.15, 1.6, 1.5]),
            backward_vel,
            cam_yaw_away,
            pitch_35,
            link,
            reverse=False,
        )
        self.assertTrue(bw["crossed"])
        self.assertEqual(bw["world_id"], "world_b")
        # Emerges facing -Z (toward destination portal, i.e., back at world_a) moving +Z at same speed.
        cam_out = CameraPose(
            float(bw["pos"][0]),
            float(bw["pos"][1]),
            float(bw["pos"][2]),
            bw["yaw"],
            bw["pitch"],
            bw["world_id"],
        )
        np.testing.assert_allclose(cam_out.forward()[:3:2], [0.0, -math.cos(pitch_35)], atol=1e-6)
        np.testing.assert_allclose(bw["vel"], [0.0, 0.0, 4.0], atol=1e-6)
        self.assertAlmostEqual(float(np.linalg.norm(bw["vel"])), 4.0, delta=1e-6)

        # Swept jamb rejection (hits outside half_width - player_radius).
        jamb = swept_portal_crossing(
            np.array([1.9, 1.6, 3.05]),  # local x = +1.55 > 1.65 - 0.14 = 1.51
            np.array([2.1, 1.6, 3.05]),
            np.array([3.5, 0.0, 1.2]),
            math.pi / 2.0,
            0.0,
            link,
            reverse=False,
        )
        self.assertFalse(jamb["crossed"])
        self.assertEqual(jamb["world_id"], "world_a")
        self.assertAlmostEqual(link.portal_a.signed_distance(jamb["pos"]), 0.015, delta=1e-12)
        # Inward normal (+X) velocity zeroed, tangential (+Z) velocity preserved for sliding.
        np.testing.assert_allclose(jamb["vel"], [0.0, 0.0, 1.2], atol=1e-12)

        # Swept lintel rejection (hit_y > height_m).
        lintel = swept_portal_crossing(
            np.array([1.9, 3.6, 1.5]),
            np.array([2.1, 3.6, 1.5]),
            np.array([2.0, 0.5, -1.0]),
            math.pi / 2.0,
            0.0,
            link,
            reverse=False,
        )
        self.assertFalse(lintel["crossed"])
        self.assertAlmostEqual(link.portal_a.signed_distance(lintel["pos"]), 0.015, delta=1e-12)
        np.testing.assert_allclose(lintel["vel"], [0.0, 0.5, -1.0], atol=1e-12)


class PortalProjectorTests(unittest.TestCase):
    def test_matches_legacy_mask_and_computes_exact_planar_neg_z(self) -> None:
        projector = PortalProjector(W, H, fov_y_deg=60.0)
        portal = PortalFrame("world_a", "p0", 0.0, 0.0, 0.0, 0.0, width_m=3.3, height_m=3.5)

        for x, z, yaw in [(0.0, 4.3, 0.0), (0.6, 3.0, 0.14), (-1.0, 2.0, -0.64), (0.2, 0.5, 1.1)]:
            legacy_ap, legacy_tr = mask(Player(x=x, z=z, yaw=yaw), U, V)
            cam = CameraPose(x, 1.6, z, yaw=yaw, pitch=0.0, world_id="world_a")
            ap, tr, z_hit = projector.project(cam, portal, trim_m=0.12)
            np.testing.assert_array_equal(ap, legacy_ap)
            np.testing.assert_array_equal(tr, legacy_tr)
            self.assertTrue(np.all(np.isinf(z_hit[~(ap | tr)])))
            self.assertTrue(np.all(np.isfinite(z_hit[ap | tr])))

        # Straight-on planar -z check: MUST equal p.z across ALL columns/rows, not Euclidean ray length.
        cam_straight = CameraPose(0.0, 1.6, 4.3, yaw=0.0, pitch=0.0, world_id="world_a")
        ap, tr, z_hit = projector.project(cam_straight, portal, trim_m=0.12)
        self.assertTrue(ap.any())
        np.testing.assert_allclose(z_hit[ap | tr], 4.3, atol=1e-12)
        # Confirm off-axis corners have strictly larger Euclidean distance than planar -z.
        u_grid = np.broadcast_to(projector.u[None, :], (H, W))
        v_grid = np.broadcast_to(projector.v[:, None], (H, W))
        euclid = 4.3 * np.sqrt(1.0 + u_grid**2 + v_grid**2)
        self.assertGreater(float(np.max(euclid[ap] - z_hit[ap])), 0.5)

    def test_arbitrary_portal_and_pitch_planar_depth(self) -> None:
        projector = PortalProjector(320, 180, fov_y_deg=60.0)
        portal = PortalFrame("world_a", "a90", 2.0, 0.0, 1.5, math.pi / 2.0)
        cam = CameraPose(-1.2, 1.6, 1.1, yaw=math.pi / 2.0 + 0.15, pitch=math.radians(20.0), world_id="world_a")
        ap, tr, z_hit = projector.project(cam, portal)
        self.assertTrue(ap.any())

        # Independently verify z_hit == dot(hit_world - cam_pos, cam_forward).
        rows, cols = np.nonzero(ap | tr)
        fwd = cam.forward()
        right = cam.right()
        up = cam.up()
        n = portal.normal()
        o = portal.origin()
        for r, c in zip(rows[::97], cols[::97]):
            ray = fwd + projector.u[c] * right + projector.v[r] * up
            t = float(np.dot(o - cam.pos(), n) / np.dot(ray, n))
            hit_world = cam.pos() + t * ray
            planar_z = float(np.dot(hit_world - cam.pos(), fwd))
            self.assertAlmostEqual(float(z_hit[r, c]), planar_z, delta=1e-10)


class ObliqueAndDepthTests(unittest.TestCase):
    def test_all_three_lengyel_oblique_matrices_algebraic(self) -> None:
        rng = np.random.default_rng(42)
        fov_y = math.radians(60.0)
        aspect = 16.0 / 9.0
        near_m = 0.025
        far_m = 200.0

        portal = PortalFrame("world_b", "exit", 1.2, 0.0, 2.0, 0.35)
        # Virtual camera sits behind destination portal looking into destination room (+Z_local).
        cam_local = np.array([0.4, 1.7, -3.5, 1.0], dtype=np.float64)
        cam_world = portal.local_to_world() @ cam_local
        cam = CameraPose(
            float(cam_world[0]),
            float(cam_world[1]),
            float(cam_world[2]),
            yaw=portal.yaw + 0.18,
            pitch=math.radians(8.0),
            world_id="world_b",
        )
        c_view = view_space_portal_plane(portal, cam, clip_bias_m=-0.005)
        view = cam.view_matrix()

        # Construct 20 random points lying strictly on the biased exit plane C . P_view = 0.
        plane_pts_view = []
        n_w = portal.normal()
        o_w = portal.origin() - 0.005 * n_w
        r_w = portal.right()
        u_w = portal.up()
        for _ in range(20):
            s_x = float(rng.uniform(-4.0, 4.0))
            s_y = float(rng.uniform(-2.0, 5.0))
            p_w = o_w + s_x * r_w + s_y * u_w
            p_v = view @ np.array([p_w[0], p_w[1], p_w[2], 1.0], dtype=np.float64)
            self.assertAlmostEqual(float(np.dot(c_view, p_v)), 0.0, delta=1e-10)
            plane_pts_view.append(p_v)

        specs = [
            ("opengl", perspective_gl(fov_y, aspect, near_m, far_m), -1.0, 1.0, 1.0),
            ("vk_d3d_std", perspective_vk_d3d_std(fov_y, aspect, near_m, far_m), 0.0, 1.0, 1.0),
            ("rev_z", perspective_rev_z(fov_y, aspect, near_m, far_m, infinite_far=False), 1.0, 0.0, 0.0),
            ("rev_z", perspective_rev_z(fov_y, aspect, near_m, far_m, infinite_far=True), 1.0, 0.0, 0.0),
        ]
        for conv, proj, expected_plane_ndc, expected_q_ndc, far_z_clip in specs:
            with self.subTest(convention=conv, proj_far=far_z_clip):
                oblique = oblique_projection(proj, c_view, conv)
                # Exit plane points must map to exact near-plane NDC.
                for p_v in plane_pts_view:
                    clip = oblique @ p_v
                    z_ndc = float(clip[2] / clip[3])
                    self.assertAlmostEqual(z_ndc, expected_plane_ndc, delta=1e-5)

                # Far corner Q_view must map to exact far-plane NDC.
                c_clip = np.linalg.inv(proj).T @ c_view
                q_clip = np.array(
                    [
                        1.0 if c_clip[0] > 0 else (-1.0 if c_clip[0] < 0 else 0.0),
                        1.0 if c_clip[1] > 0 else (-1.0 if c_clip[1] < 0 else 0.0),
                        far_z_clip,
                        1.0,
                    ],
                    dtype=np.float64,
                )
                q_view = np.linalg.inv(proj) @ q_clip
                q_out = oblique @ q_view
                self.assertAlmostEqual(float(q_out[2] / q_out[3]), expected_q_ndc, delta=1e-5)

    def test_frustum_corner_straddle_guard(self) -> None:
        near_m = 0.2
        fov_y_rad = math.radians(60.0)
        fov_x_rad = 2.0 * math.atan((16.0 / 9.0) * math.tan(fov_y_rad * 0.5))
        threshold = frustum_straddle_distance(near_m, fov_x_rad, fov_y_rad)
        self.assertGreater(threshold, near_m * 1.5)

        portal = PortalFrame("world_a", "p0", 0.0, 0.0, 0.0, 0.0)
        # Camera sits between naive near_m * 1.5 and true frustum-corner threshold.
        mid_dist = 0.5 * (near_m * 1.5 + threshold)
        cam_inside = CameraPose(0.0, 1.6, mid_dist, yaw=0.0)
        cam_outside = CameraPose(0.0, 1.6, threshold + 0.01, yaw=0.0)

        self.assertTrue(should_disable_oblique_clip(cam_inside, portal, near_m, fov_x_rad, fov_y_rad, denom=1.0))
        self.assertFalse(should_disable_oblique_clip(cam_outside, portal, near_m, fov_x_rad, fov_y_rad, denom=1.0))
        self.assertTrue(should_disable_oblique_clip(cam_outside, portal, near_m, fov_x_rad, fov_y_rad, denom=1e-5))

    def test_all_three_depth_linearizers_round_trip(self) -> None:
        fov_y = math.radians(60.0)
        aspect = 16.0 / 9.0
        near_m = 0.025
        far_m = 200.0
        depths_m = np.array([0.025, 0.1, 1.0, 4.3, 19.7, 85.0, 200.0], dtype=np.float64)

        p_gl = perspective_gl(fov_y, aspect, near_m, far_m)
        p_vk = perspective_vk_d3d_std(fov_y, aspect, near_m, far_m)
        p_rev_fin = perspective_rev_z(fov_y, aspect, near_m, far_m, infinite_far=False)
        p_rev_inf = perspective_rev_z(fov_y, aspect, near_m, far_m, infinite_far=True)

        for z_m in depths_m:
            v = np.array([0.1, -0.2, -z_m, 1.0], dtype=np.float64)

            # OpenGL sampled depth texture is ALREADY [0, 1] (window-space 0.5*z_ndc + 0.5).
            gl_clip = p_gl @ v
            gl_z_ndc = gl_clip[2] / gl_clip[3]
            gl_tex_d = 0.5 * gl_z_ndc + 0.5
            np.testing.assert_allclose(linearize_depth_std(gl_tex_d, near_m, far_m), z_m, rtol=1e-6, atol=1e-6)
            np.testing.assert_allclose(linearize_depth(gl_tex_d, near_m, far_m), z_m, rtol=1e-6, atol=1e-6)
            # Applying an erroneous extra d * 0.5 + 0.5 remap breaks linearization completely.
            wrong_d = gl_tex_d * 0.5 + 0.5
            if abs(z_m - 4.3) < 1e-9:
                self.assertGreater(abs(float(linearize_depth_std(wrong_d, near_m, far_m)) - z_m), 0.1)

            vk_clip = p_vk @ v
            vk_d = vk_clip[2] / vk_clip[3]
            np.testing.assert_allclose(linearize_depth_std(vk_d, near_m, far_m), z_m, rtol=1e-6, atol=1e-6)

            rf_clip = p_rev_fin @ v
            rf_d = rf_clip[2] / rf_clip[3]
            np.testing.assert_allclose(linearize_depth_rev_finite(rf_d, near_m, far_m), z_m, rtol=1e-6, atol=1e-6)
            np.testing.assert_allclose(
                linearize_depth(rf_d, near_m, far_m, reversed_z=True, infinite_far=False),
                z_m,
                rtol=1e-6,
                atol=1e-6,
            )

            ri_clip = p_rev_inf @ v
            ri_d = ri_clip[2] / ri_clip[3]
            np.testing.assert_allclose(linearize_depth_rev_inf(ri_d, near_m), z_m, rtol=1e-6, atol=1e-6)
            np.testing.assert_allclose(
                linearize_depth(ri_d, near_m, far_m, reversed_z=True, infinite_far=True),
                z_m,
                rtol=1e-6,
                atol=1e-6,
            )

        ap = np.array([[True, True], [True, False]])
        z_local = np.array([[2.0, 4.297], [10.0, 0.5]], dtype=np.float32)
        z_portal = np.array([[4.3, 4.3], [4.3, np.inf]], dtype=np.float32)
        vis = compute_visible_aperture(ap, z_local, z_portal, depth_epsilon_m=0.005)
        # (0,0): 2.005 < 4.3 -> occluded; (0,1): 4.302 < 4.3 False -> visible; (1,0): visible; (1,1): non-aperture.
        np.testing.assert_array_equal(vis, np.array([[False, True], [True, False]]))


class SyntheticOcclusionParityTests(unittest.TestCase):
    def test_foreground_pillar_cpu_and_gpu_parity(self) -> None:
        if not gpu_is_available():
            self.skipTest("OpenGL 3.3 context unavailable")

        width, height = W, H
        player = Player(x=0.0, z=4.3, yaw=0.0, side=0)
        cam = CameraPose(0.0, 1.6, 4.3, yaw=0.0, pitch=0.0, world_id="world_a")
        portal = PortalFrame("world_a", "p0", 0.0, 0.0, 0.0, 0.0)
        projector = PortalProjector(width, height, fov_y_deg=60.0)
        ap_mask, trim_mask, z_portal_hit_m = projector.project(cam, portal, trim_m=0.12)

        # Synthetic local room at z = 10 m with a foreground pillar at z = 2.0 m overlapping aperture, trim, and wall.
        local_img = np.full((height, width, 3), (30, 50, 90), dtype=np.uint8)
        remote_img = np.full((height, width, 3), (240, 170, 40), dtype=np.uint8)
        z_local_m = np.full((height, width), 10.0, dtype=np.float32)

        pillar_color = (220, 40, 180)
        pillar_mask = np.zeros((height, width), dtype=bool)
        pillar_mask[20:340, 290:350] = True  # cuts vertically through center of doorway, top lintel trim, and facade
        pillar_mask[140:200, 140:240] = True  # overlaps left jamb trim and facade wall
        local_img[pillar_mask] = pillar_color
        z_local_m[pillar_mask] = 2.0

        images = {0: local_img, 1: remote_img}

        cpu_comp = CpuRgbCompositor(width=width, height=height)
        cpu_out, cpu_stats = cpu_comp.composite(
            images,
            player,
            z_local_m=z_local_m,
            z_portal_hit_m=z_portal_hit_m,
            depth_epsilon_m=0.005,
        )

        # Verify pillar occludes aperture, trim, and facade wall while non-occluded aperture shows remote world.
        expected_pillar_px = pillar_mask & (ap_mask | trim_mask)
        self.assertTrue(expected_pillar_px.any())
        self.assertTrue(np.all(cpu_out[pillar_mask] == pillar_color))
        visible_ap = ap_mask & ~pillar_mask
        self.assertTrue(visible_ap.any())
        self.assertTrue(np.all(cpu_out[visible_ap] == (240, 170, 40)))
        self.assertEqual(cpu_stats["aperture_px"], int(np.count_nonzero(visible_ap)))

        with GpuShaderCompositor(width=width, height=height) as gpu_comp:
            gpu_out, gpu_stats = gpu_comp.composite_with_stats(
                images,
                player,
                z_local_m=z_local_m,
                z_portal_hit_m=z_portal_hit_m,
                depth_epsilon_m=0.005,
            )

        self.assertEqual(gpu_stats["aperture_px"], cpu_stats["aperture_px"])
        self.assertTrue(np.all(gpu_out[pillar_mask] == pillar_color))
        self.assertTrue(np.all(gpu_out[visible_ap] == (240, 170, 40)))

        metrics = compare_arrays(cpu_out, gpu_out)
        self.assertTrue(metrics["passed"], f"CPU vs GPU depth-occlusion parity failed: {metrics}")


if __name__ == "__main__":
    unittest.main()
