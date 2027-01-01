"""Fast headless unit tests for tests/verify_portals_live.py helpers and v0.2 check."""

from __future__ import annotations

import json
import math
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame as pg

from relay.compositor.cpu_rgb import CpuRgbCompositor
from relay.portal.geometry import H, W, Player, make_grid, mask
from relay.portal.theme import PortalTheme
from relay.session.session import Session
from tests.verify_portals_live import (
    LUNE_PROFILE,
    SOL_PROFILE,
    _format_provenance_tag,
    analyze_facade_and_trim,
    analyze_hidden_portal,
    analyze_parallax,
    analyze_sim_delta,
    analyze_world_signature,
    build_contact_sheet,
    erode_mask,
    floor_region_mask,
    run_v02_check,
)


def _make_textured_world(height: int, width: int, warm: bool, phase: float = 0.0) -> np.ndarray:
    """Create a deterministic textured RGB8 frame satisfying Sol or Lune visual profiles."""
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float64)
    wave = 0.5 + 0.5 * np.sin((xx + phase) * 0.11) * np.cos(yy * 0.09)
    checker = (((xx.astype(np.int32) + int(phase)) // 12 + yy.astype(np.int32) // 12) & 1).astype(
        np.float64
    )
    if warm:
        r = 160.0 + 60.0 * wave + 25.0 * checker
        g = 105.0 + 45.0 * wave + 15.0 * checker
        b = 55.0 + 25.0 * wave + 10.0 * checker
    else:
        r = 18.0 + 18.0 * wave + 12.0 * checker
        g = 32.0 + 35.0 * wave + 20.0 * checker
        b = 70.0 + 65.0 * wave + 45.0 * checker
    rgb = np.stack([r, g, b], axis=-1)
    return np.clip(rgb, 0.0, 255.0).astype(np.uint8)


def _make_textured_remote_strip(
    height: int, width: int, shift_px: float, warm: bool = False
) -> np.ndarray:
    """Render a deterministic vertical-bar + blob scene shifted horizontally by shift_px."""
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float64)
    xs = xx - shift_px
    # Rich non-periodic-within-crop pattern so 2D ZNCC has a crisp unique global peak.
    blob1 = np.exp(-((xs - 240.0) ** 2 + (yy - 165.0) ** 2) / (2.0 * 24.0 ** 2))
    blob2 = np.exp(-((xs - 340.0) ** 2 + (yy - 190.0) ** 2) / (2.0 * 18.0 ** 2))
    bar = ((xs > 280.0) & (xs < 306.0) & (yy > 90.0) & (yy < 260.0)).astype(np.float64)
    stripe = 0.5 + 0.5 * np.sin(xs * 0.055)
    sig = np.clip(0.25 * stripe + 0.9 * blob1 + 0.8 * blob2 + 0.75 * bar, 0.0, 1.0)
    if warm:
        rgb = np.stack([120.0 + 130.0 * sig, 80.0 + 120.0 * sig, 40.0 + 80.0 * sig], axis=-1)
    else:
        rgb = np.stack([20.0 + 90.0 * sig, 35.0 + 140.0 * sig, 80.0 + 170.0 * sig], axis=-1)
    return np.clip(rgb, 0.0, 255.0).astype(np.uint8)


class PureHelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.f, self.u, self.v = make_grid(W, H)

    def test_erode_mask_and_floor_guard(self) -> None:
        m = np.ones((10, 10), dtype=bool)
        e0 = erode_mask(m, radius=0)
        self.assertEqual(int(e0.sum()), 100)
        e2 = erode_mask(m, radius=2)
        self.assertEqual(int(e2.sum()), 36)
        self.assertFalse(e2[0, 5])
        self.assertTrue(e2[5, 5])

        # floor_region_mask must include foreground floor at yaw=0 and stay empty at yaw=pi.
        fl_vis = floor_region_mask(Player(x=0.0, z=4.3, yaw=0.0, side=0), self.u, self.v)
        self.assertGreater(int(fl_vis.sum()), 10000)
        fl_hid = floor_region_mask(Player(x=0.0, z=4.3, yaw=math.pi, side=0), self.u, self.v)
        self.assertEqual(int(fl_hid.sum()), 0)

    def test_world_signature_pass_and_rejections(self) -> None:
        full = np.ones((H, W), dtype=bool)
        sol_img = _make_textured_world(H, W, warm=True)
        lune_img = _make_textured_world(H, W, warm=False)

        self.assertTrue(analyze_world_signature(sol_img, full, SOL_PROFILE)["passed"])
        self.assertTrue(analyze_world_signature(lune_img, full, LUNE_PROFILE)["passed"])

        # Black frame rejection
        black = np.zeros((H, W, 3), dtype=np.uint8)
        res_black_sol = analyze_world_signature(black, full, SOL_PROFILE)
        res_black_lune = analyze_world_signature(black, full, LUNE_PROFILE)
        self.assertFalse(res_black_sol["passed"])
        self.assertFalse(res_black_lune["passed"])

        # Flat clear-color rejection (right hue & luma, zero variance)
        flat_sol = np.full((H, W, 3), (210, 140, 80), dtype=np.uint8)
        flat_lune = np.full((H, W, 3), (20, 40, 110), dtype=np.uint8)
        self.assertFalse(analyze_world_signature(flat_sol, full, SOL_PROFILE)["passed"])
        self.assertFalse(analyze_world_signature(flat_lune, full, LUNE_PROFILE)["passed"])

        # Floor std_luma tolerance (6.0 passes is_floor=True, fails is_floor=False)
        low_var = np.full((H, W, 3), (200, 130, 70), dtype=np.uint8)
        low_var[:, : W // 2, :] = (212, 142, 82)
        self.assertFalse(analyze_world_signature(low_var, full, SOL_PROFILE, is_floor=False)["passed"])
        self.assertTrue(analyze_world_signature(low_var, full, SOL_PROFILE, is_floor=True)["passed"])

        # Wrong-side swap rejection
        self.assertFalse(analyze_world_signature(lune_img, full, SOL_PROFILE)["passed"])
        self.assertFalse(analyze_world_signature(sol_img, full, LUNE_PROFILE)["passed"])

    def test_parallax_zncc_cases(self) -> None:
        p_left = Player(x=-0.8, z=4.3, yaw=0.0, side=0)
        p_right = Player(x=+0.8, z=4.3, yaw=0.0, side=0)
        ap_l, _ = mask(p_left, self.u, self.v)
        ap_r, _ = mask(p_right, self.u, self.v)
        ys_l, xs_l = np.where(ap_l)
        ys_r, xs_r = np.where(ap_r)
        # Align reference origin in the left crop center; doorway shifts by -116 px from left to right.
        # In crop coordinates: crop_right[x + lag] == crop_left[x]
        # So screen_right shift relative to screen_left is (-116 + lag).
        def build_pair(desired_lag_px: float) -> tuple[np.ndarray, np.ndarray]:
            screen_shift = -116.0 + desired_lag_px
            left = _make_textured_remote_strip(H, W, shift_px=0.0, warm=False)
            right = _make_textured_remote_strip(H, W, shift_px=screen_shift, warm=False)
            return left, right

        # Valid finite-depth shift (+65 px -> PASS)
        l_ok, r_ok = build_pair(65.0)
        res_ok = analyze_parallax(l_ok, r_ok, p_left, p_right, self.u, self.v)
        self.assertTrue(res_ok["passed"], res_ok)
        self.assertLessEqual(abs(res_ok["lag_px"] - 65), 1)
        self.assertAlmostEqual(res_ok["cx_shift"], 116.0, delta=0.5)

        # Static UV sticker (0 px -> FAIL)
        l_uv, r_uv = build_pair(0.0)
        res_uv = analyze_parallax(l_uv, r_uv, p_left, p_right, self.u, self.v)
        self.assertFalse(res_uv["passed"], res_uv)
        self.assertLessEqual(abs(res_uv["lag_px"] - 0), 1)

        # Stuck remote camera (+116 px -> FAIL)
        l_stuck, r_stuck = build_pair(116.0)
        res_stuck = analyze_parallax(l_stuck, r_stuck, p_left, p_right, self.u, self.v)
        self.assertFalse(res_stuck["passed"], res_stuck)
        self.assertLessEqual(abs(res_stuck["lag_px"] - 116), 1)

        # Inverted X-axis (+142 px -> FAIL)
        l_inv, r_inv = build_pair(142.0)
        res_inv = analyze_parallax(l_inv, r_inv, p_left, p_right, self.u, self.v)
        self.assertFalse(res_inv["passed"], res_inv)
        self.assertLessEqual(abs(res_inv["lag_px"] - 142), 1)

        # Doorway center shift mismatch (mismatched z pose -> FAIL)
        p_bad = Player(x=+0.8, z=2.0, yaw=0.0, side=0)
        res_bad_cx = analyze_parallax(l_ok, r_ok, p_left, p_bad, self.u, self.v)
        self.assertFalse(res_bad_cx["passed"], res_bad_cx)
        self.assertIn("doorway center shift", " ".join(res_bad_cx["failures"]))

    def test_sim_delta_cases(self) -> None:
        p = Player(x=0.0, z=4.3, yaw=0.0, side=0)
        ap_m, _ = mask(p, self.u, self.v)
        fl_m = floor_region_mask(p, self.u, self.v)
        base = _make_textured_world(H, W, warm=True)

        # Animating aperture + static floor -> PASS
        moved = base.copy()
        anim = _make_textured_world(H, W, warm=False, phase=12.0)
        base_ap = base.copy()
        base_ap[ap_m] = _make_textured_world(H, W, warm=False, phase=0.0)[ap_m]
        moved[ap_m] = anim[ap_m]
        res_pass = analyze_sim_delta(base_ap, moved, ap_m, fl_m)
        self.assertTrue(res_pass["passed"], res_pass)

        # Frozen aperture -> FAIL
        res_frozen = analyze_sim_delta(base_ap, base_ap.copy(), ap_m, fl_m)
        self.assertFalse(res_frozen["passed"], res_frozen)

        # Moving floor -> FAIL
        moved_floor = moved.copy()
        moved_floor[fl_m] = np.clip(moved_floor[fl_m].astype(np.int16) + 25, 0, 255).astype(np.uint8)
        res_fl = analyze_sim_delta(base_ap, moved_floor, ap_m, fl_m)
        self.assertFalse(res_fl["passed"], res_fl)

    def test_facade_trim_and_hidden_portal(self) -> None:
        comp = CpuRgbCompositor(W, H)
        sol_world = _make_textured_world(H, W, warm=True)
        lune_world = _make_textured_world(H, W, warm=False)

        for side, prof in ((0, SOL_PROFILE), (1, LUNE_PROFILE)):
            p_vis = Player(x=0.0, z=4.3, yaw=0.0, side=side)
            comp.themes[p_vis.world_id] = PortalTheme(prof.base_rgb, prof.line_rgb, prof.light_rgb, prof.trim_rgb)
            out_vis, _ = comp.composite({0: sol_world, 1: lune_world}, p_vis)
            res_fac = analyze_facade_and_trim(out_vis, p_vis, self.u, self.v, prof)
            self.assertTrue(res_fac["passed"], res_fac)
            self.assertEqual(res_fac["facade_mismatch_frac"], 0.0)

            # Corrupted trim -> FAIL
            _, trim_m = mask(p_vis, self.u, self.v)
            bad_trim = out_vis.copy()
            bad_trim[trim_m] = (0, 0, 0)
            self.assertFalse(analyze_facade_and_trim(bad_trim, p_vis, self.u, self.v, prof)["passed"])

            # Hidden portal yaw=pi -> PASS
            p_hid = Player(x=0.0, z=4.3, yaw=math.pi, side=side)
            out_hid, stats_hid = comp.composite({0: sol_world, 1: lune_world}, p_hid)
            res_hid = analyze_hidden_portal(
                out_hid, p_hid, self.u, self.v, prof, stats_hid["aperture_px"]
            )
            self.assertTrue(res_hid["passed"], res_hid)

            # Non-zero reported_ap_px -> FAIL
            self.assertFalse(
                analyze_hidden_portal(out_hid, p_hid, self.u, self.v, prof, 10)["passed"]
            )

            # Leaked trim pixel patch (>= 0.001) -> FAIL
            leaked = out_hid.copy()
            leaked[:15, :30, :] = prof.trim_rgb  # 450 / 230400 = 0.00195 >= 0.001
            self.assertFalse(
                analyze_hidden_portal(leaked, p_hid, self.u, self.v, prof, 0)["passed"]
            )

    def test_backward_crossing_inv06_math(self) -> None:
        # Forward 0 -> 1
        p = Player(x=0.0, z=4.3, yaw=0.0, side=0, vz=-4.0)
        for _ in range(20):
            p.move(0.1)
        self.assertEqual(p.side, 1)
        self.assertAlmostEqual(abs(p.yaw), math.pi, places=9)
        self.assertGreater(p.vz, 0.0)
        self.assertAlmostEqual(p.z, 3.7, places=6)

        # Backward 1 -> 0 (face away yaw=pi, back up vz=-4; never touch yaw after crossing)
        p.yaw = math.pi
        p.vx = 0.0
        p.vz = -4.0
        speed_before = math.hypot(p.vx, p.vz)
        for _ in range(20):
            p.move(0.1)
        self.assertEqual(p.side, 0)
        self.assertAlmostEqual(p.yaw, 0.0, places=9)
        self.assertGreater(p.vz, 0.0)
        self.assertAlmostEqual(math.hypot(p.vx, p.vz), speed_before, places=9)
        self.assertAlmostEqual(p.z, 4.3, places=6)

    def test_contact_sheet_and_provenance(self) -> None:
        tag_sw = _format_provenance_tag(
            "software", {"sun": {"video_adapter_name": "llvmpipe"}}
        )
        self.assertIn("[SW:", tag_sw)
        tag_hw = _format_provenance_tag(
            "hardware", {"sun": {"video_adapter_name": "RTX 3060 Ti"}}
        )
        self.assertIn("[HW:", tag_hw)

        sample = _make_textured_world(180, 320, warm=True)
        tiles = [
            {"label": f"Tile {i}", "status": s, "metrics": "m=1.0", "image": sample if i % 2 == 0 else None}
            for i, s in enumerate(["PASS", "FAIL", "SKIP"] * 4)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            sheet_path = Path(tmp) / "portal_verification_sheet.png"
            build_contact_sheet(tiles, "RELAY TEST | [SW: mock] | 640x360", sheet_path)
            self.assertTrue(sheet_path.exists())
            surf = pg.image.load(str(sheet_path))
            self.assertEqual(surf.get_size(), (1000, 974))

            # Verify single-pass failure collection still emits sheet + report JSON schema.
            fail_dir = Path(tmp) / "fail_run"
            from tests.verify_portals_live import main as verify_main

            rc = verify_main(
                [
                    "--godot",
                    str(Path(tmp) / "nonexistent-godot"),
                    "--out-dir",
                    str(fail_dir),
                    "--no-compositor-parity",
                    "--skip-v02",
                    "--renderer-kind",
                    "software",
                ]
            )
            self.assertEqual(rc, 1)
            self.assertTrue((fail_dir / "portal_verification_sheet.png").exists())
            report_path = fail_dir / "verification_report.json"
            self.assertTrue(report_path.exists())
            report = json.loads(report_path.read_text(encoding="utf-8"))
            for key in (
                "overall_passed",
                "overall_status",
                "renderer_kind",
                "provenance_tag",
                "resolution",
                "git_sha",
                "elapsed_s",
                "out_dir",
                "tests",
            ):
                self.assertIn(key, report)
            self.assertFalse(report["overall_passed"])
            self.assertEqual(report["renderer_kind"], "software")
            self.assertIn("[SW:", report["provenance_tag"])
            self.assertEqual(report["tests"]["T8_report_and_sheet"]["status"], "PASS")

            # Also verify default --renderer-kind auto resolves cleanly on launch failure (INV-07).
            auto_dir = Path(tmp) / "auto_fail_run"
            rc_auto = verify_main(
                [
                    "--godot",
                    str(Path(tmp) / "nonexistent-godot"),
                    "--out-dir",
                    str(auto_dir),
                    "--no-compositor-parity",
                    "--skip-v02",
                ]
            )
            self.assertEqual(rc_auto, 1)
            auto_report = json.loads((auto_dir / "verification_report.json").read_text(encoding="utf-8"))
            self.assertIn(auto_report["renderer_kind"], ("hardware", "software", "mixed"))
            self.assertNotIn("auto", auto_report["provenance_tag"].lower())
            t1_err = str(auto_report["tests"]["T1_world_identity"].get("error", ""))
            self.assertNotIn("KeyError", t1_err)
            self.assertNotIn("'godot'", t1_err)

    def test_verify_session_launch_passes_godot_command_var(self) -> None:
        from unittest.mock import patch
        from relay.session.session import Session as CoreSession
        from tests.verify_portals_live import Session as VerifySession

        captured: dict[str, object] = {}

        def _fake_core_launch(self, engine_binary="", connect_timeout_s=25.0, command_vars=None):
            captured["engine_binary"] = engine_binary
            captured["command_vars"] = dict(command_vars or {})

        sess = VerifySession(width=64, height=36)
        try:
            with patch.object(CoreSession, "launch", _fake_core_launch):
                sess.launch(godot="/path/to/godot")
        finally:
            sess.close()

        self.assertEqual(captured["engine_binary"], "/path/to/godot")
        cmd_vars = captured["command_vars"]
        self.assertIsInstance(cmd_vars, dict)
        self.assertEqual(cmd_vars.get("godot"), "/path/to/godot")
        self.assertIn("root", cmd_vars)


class LiveMockV02Test(unittest.TestCase):
    def test_v02_check_50pct_drop_and_sim_tick(self) -> None:
        mock_script = r"""
import json, math, os, socket, struct, sys
import numpy as np
from pathlib import Path

log_path = Path(sys.argv[1])
port = int(sys.argv[sys.argv.index("--port") + 1])
width = int(sys.argv[sys.argv.index("--width") + 1])
height = int(sys.argv[sys.argv.index("--height") + 1])
adapter_id = os.environ["RELAY_ADAPTER_ID"]
token = os.environ["RELAY_AUTH_TOKEN"]
is_sol = adapter_id == "sun"

yy, xx = np.mgrid[0:height, 0:width].astype(np.float64)

def render(sim_t):
    phase = sim_t * 20.0
    wave = 0.5 + 0.5 * np.sin((xx + phase) * 0.14) * np.cos((yy + phase * 0.5) * 0.12)
    if is_sol:
        r = 160.0 + 70.0 * wave
        g = 100.0 + 50.0 * wave
        b = 50.0 + 25.0 * wave
    else:
        r = 15.0 + 25.0 * wave
        g = 35.0 + 45.0 * wave
        b = 75.0 + 95.0 * wave
    return np.clip(np.stack([r, g, b], axis=-1), 0.0, 255.0).astype(np.uint8).tobytes()

def send_frame(sock, msg, payload=b""):
    jb = json.dumps(msg).encode("utf-8")
    sock.sendall(struct.pack("<I", len(jb)) + jb + payload)

def recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        c = sock.recv(n - len(buf))
        if not c:
            return None
        buf.extend(c)
    return bytes(buf)

def recv_frame(sock):
    hdr = recv_exact(sock, 4)
    if hdr is None:
        return None
    (ln,) = struct.unpack("<I", hdr)
    jb = recv_exact(sock, ln)
    return json.loads(jb.decode("utf-8")) if jb is not None else None

records = []
sock = socket.create_connection(("127.0.0.1", port), timeout=5.0)
try:
    send_frame(sock, {
        "type": "hello",
        "protocol_version": "0.2.0",
        "adapter_id": adapter_id,
        "token": token,
        "pid": os.getpid(),
        "engine": {"name": "mock_v02", "version": "1.0"},
        "capabilities": {
            "transports": ["cpu_rgb8_tcp"],
            "origin": "top_left",
            "colorspace": "srgb_encoded_unorm",
            "control_mode": "host_locomotion",
            "platforms": ["windows", "linux"],
        },
        "theme": {"title": adapter_id},
    })
    ack = recv_frame(sock)
    assert ack and ack.get("accepted"), ack
    while True:
        msg = recv_frame(sock)
        if msg is None or msg.get("type") == "shutdown":
            break
        if msg.get("type") == "frame_req":
            records.append({
                "frame_id": msg["frame_id"],
                "sim_time_s": msg["sim_time_s"],
                "active": msg["active"],
                "skip_render": msg["skip_render"],
            })
            if msg["skip_render"]:
                send_frame(sock, {
                    "type": "frame_resp",
                    "frame_id": msg["frame_id"],
                    "status": "ok",
                    "inline_planes": [],
                })
            else:
                buf = render(float(msg["sim_time_s"]))
                send_frame(sock, {
                    "type": "frame_resp",
                    "frame_id": msg["frame_id"],
                    "status": "ok",
                    "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": len(buf)}],
                }, buf)
finally:
    sock.close()
    log_path.write_text(json.dumps(records), encoding="utf-8")
"""
        w, h = 160, 90
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script = tmp_path / "mock_v02.py"
            script.write_text(mock_script, encoding="utf-8")
            log_sun = tmp_path / "log_sun.json"
            log_moon = tmp_path / "log_moon.json"
            adapters = [
                {
                    "id": "sun",
                    "title": "SOL MOCK",
                    "platforms": ["windows", "linux"],
                    "command": {
                        "windows": ["{python}", str(script), str(log_sun)],
                        "linux": ["{python}", str(script), str(log_sun)],
                    },
                },
                {
                    "id": "moon",
                    "title": "LUNE MOCK",
                    "platforms": ["windows", "linux"],
                    "command": {
                        "windows": ["{python}", str(script), str(log_moon)],
                        "linux": ["{python}", str(script), str(log_moon)],
                    },
                },
            ]
            session = Session(
                width=w,
                height=h,
                out_dir=tmp_path / "v02",
                adapters=adapters,
                protocol="v0.2",
                transport="cpu",
                compositor="cpu",
                skip_hidden_render=True,
            )
            try:
                session.launch()
                res, img_f3 = run_v02_check(session, width=w, height=h)
            finally:
                session.close()

            self.assertTrue(res["passed"], res)
            self.assertIsNotNone(img_f3)
            self.assertEqual(res["frame1"]["bytes_rx_total"], 2 * w * h * 3)
            self.assertEqual(res["frame2_hidden"]["bytes_rx_total"], w * h * 3)
            self.assertEqual(res["frame2_hidden"]["aperture_px"], 0)
            self.assertEqual(res["frame3_resumed"]["bytes_rx_total"], 2 * w * h * 3)
            self.assertTrue(res["argv_audit"]["passed"])
            self.assertFalse(res["argv_audit"]["children"][0]["token_in_argv"])
            self.assertEqual(res["negotiated_accepted"], {"0": True, "1": True})

            recs_moon = json.loads(log_moon.read_text(encoding="utf-8"))
            # 2 warmup + 4 frames = 6 requests; frame 4 (index 3, t=1.5) is hidden skip_render=True
            self.assertEqual(len(recs_moon), 6)
            self.assertTrue(recs_moon[3]["skip_render"])
            self.assertAlmostEqual(recs_moon[3]["sim_time_s"], 1.5)
            self.assertFalse(recs_moon[4]["skip_render"])
            self.assertAlmostEqual(recs_moon[4]["sim_time_s"], 2.5)


if __name__ == "__main__":
    unittest.main()
