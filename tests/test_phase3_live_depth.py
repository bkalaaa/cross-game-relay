"""Phase 3 live depth, pitch, and oblique clip-plane integration tests."""

from __future__ import annotations

import json
import math
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from relay.compositor.gpu_compositor import is_available as gpu_is_available
from relay.portal.geometry import H, Player, W
from relay.portal.transforms import CameraPose, PortalFrame, PortalProjector
from relay.session.session import Session
from relay.session.supervision import SocketBuffer
from relay.transport.framing import FrameChannel
from tests.diff_frames import compare_arrays

_REPO_ROOT = Path(__file__).resolve().parents[1]

_MOCK_DEPTH_ADAPTER = """
import json, os, socket, struct, sys
from pathlib import Path
import numpy as np

hdr = struct.Struct("<I")

def send_v02(sock, msg, payload=b""):
    jb = json.dumps(msg, separators=(",", ":")).encode("utf-8")
    sock.sendall(hdr.pack(len(jb)) + jb + payload)

def recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)

def recv_v02(sock):
    raw_hdr = recv_exact(sock, 4)
    if raw_hdr is None:
        return None
    (plen,) = hdr.unpack(raw_hdr)
    raw = recv_exact(sock, plen)
    if raw is None:
        return None
    return json.loads(raw.decode("utf-8"))

args = sys.argv[1:]
port = int(os.environ.get("RELAY_PORT") or args[args.index("--port") + 1])
width = int(args[args.index("--width") + 1])
height = int(args[args.index("--height") + 1])
role = args[args.index("--role") + 1]
origin = args[args.index("--origin") + 1]
req_log = Path(args[args.index("--req-log") + 1])

# Build top-down synthetic RGB8 + R32_SFLOAT depth frames.
if role == "active":
    rgb = np.full((height, width, 3), (30, 50, 90), dtype=np.uint8)
    depth = np.full((height, width), 10.0, dtype=np.float32)
    # Place foreground pillar asymmetrically in the UPPER half so missing vertical flips fail.
    rgb[20:160, 280:360] = (220, 40, 180)
    depth[20:160, 280:360] = 2.0
    rgb[100:150, 140:240] = (220, 40, 180)
    depth[100:150, 140:240] = 2.0
else:
    rgb = np.full((height, width, 3), (240, 170, 40), dtype=np.uint8)
    depth = np.full((height, width), 10.0, dtype=np.float32)

if origin == "bottom_left":
    rgb = np.ascontiguousarray(rgb[::-1])
    depth = np.ascontiguousarray(depth[::-1])

rgb_bytes = rgb.tobytes()
depth_bytes = depth.tobytes()

sock = socket.create_connection((os.environ.get("RELAY_HOST", "127.0.0.1"), port))
sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
try:
    send_v02(sock, {
        "type": "hello",
        "protocol_version": "0.2.0",
        "adapter_id": os.environ["RELAY_ADAPTER_ID"],
        "token": os.environ["RELAY_AUTH_TOKEN"],
        "pid": os.getpid(),
        "engine": {"name": "mock", "version": "1.0"},
        "capabilities": {
            "transports": ["cpu_rgb8_tcp"],
            "sync_kinds": [],
            "origin": origin,
            "colorspace": "srgb_encoded_unorm",
            "depth_plane": True,
            "depth_formats": ["R32_SFLOAT"],
            "oblique_clip": ["clip_plane"],
            "control_mode": "host_locomotion",
            "platforms": ["windows", "linux"],
        },
        "theme": {"title": "MOCK"},
    })
    ack = recv_v02(sock)
    if not ack or not ack.get("accepted"):
        sys.exit(1)

    with req_log.open("a", encoding="utf-8") as log_f:
        while True:
            msg = recv_v02(sock)
            if msg is None or msg.get("type") == "shutdown":
                break
            if msg.get("type") == "heartbeat":
                send_v02(sock, {"type": "heartbeat_ack", "seq": msg.get("seq", 0), "monotonic_ms": 0})
                continue
            if msg.get("type") != "frame_req":
                continue
            log_f.write(json.dumps(msg) + "\\n")
            log_f.flush()
            planes = [{"plane": "color", "format": "RGB8", "byte_len": len(rgb_bytes)}]
            payload = rgb_bytes
            if msg.get("request_depth"):
                planes.append({"plane": "depth", "format": "R32_SFLOAT", "byte_len": len(depth_bytes)})
                payload = rgb_bytes + depth_bytes
            send_v02(sock, {
                "type": "frame_resp",
                "frame_id": int(msg["frame_id"]),
                "status": "ok",
                "hud_kv": {"role": role},
                "events": [],
                "inline_planes": planes,
            }, payload)
finally:
    sock.close()
"""


@dataclass
class _PitchedPlayer(Player):
    pitch: float = 0.0


def _surface_to_rgb(surf: Any, width: int, height: int) -> np.ndarray:
    import pygame as pg

    return np.frombuffer(pg.image.tobytes(surf, "RGB"), dtype=np.uint8).reshape(height, width, 3).copy()


def _has_panda3d() -> bool:
    try:
        import panda3d.core  # noqa: F401

        return True
    except Exception:
        return False


def _probe_panda3d_offscreen_depth() -> tuple[bool, str]:
    probe_code = """
import sys
from panda3d.core import (
    FrameBufferProperties,
    GraphicsOutput,
    GraphicsPipe,
    Texture,
    WindowProperties,
    loadPrcFileData,
)
loadPrcFileData("", "window-type offscreen\\nwin-size 64 36\\naudio-library-name null\\nsync-video false\\nnotify-level error")
from direct.showbase.ShowBase import ShowBase
app = ShowBase(windowType="offscreen")
try:
    if app.win is None or app.win.getGsg() is None:
        raise RuntimeError("ShowBase offscreen window or GSG is None")
    wp = WindowProperties.size(64, 36)
    buf = None
    for rgb_color in (False, True):
        fb = FrameBufferProperties()
        fb.setRgbColor(rgb_color)
        if not rgb_color:
            fb.setAlphaBits(0)
        fb.setDepthBits(24)
        buf = app.graphicsEngine.makeOutput(
            app.pipe,
            "probe_depth",
            -2,
            fb,
            wp,
            GraphicsPipe.BFRefuseWindow,
            app.win.getGsg(),
            app.win,
        )
        if buf is not None:
            break
    if buf is None:
        raise RuntimeError("makeOutput(BFRefuseWindow) returned None")
    dtex = Texture()
    dtex.setFormat(Texture.F_depth_component24)
    buf.addRenderTexture(dtex, GraphicsOutput.RTMCopyRam, GraphicsOutput.RTPDepth)
    cam = app.makeCamera(buf, lens=app.camLens)
    cam.reparentTo(app.camera)
    app.graphicsEngine.renderFrame()
    if not dtex.hasRamImage():
        raise RuntimeError("depth texture has no RAM image after renderFrame()")
finally:
    app.destroy()
"""
    try:
        res = subprocess.run(
            [sys.executable, "-c", probe_code],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except Exception as exc:
        return False, str(exc)
    if res.returncode == 0:
        return True, ""
    detail = (res.stderr or res.stdout or f"exit code {res.returncode}").strip()
    return False, detail


class SessionLiveDepthTests(unittest.TestCase):
    def _run_mock_session(
        self,
        tmp_path: Path,
        *,
        origin: str,
        compositor: str,
        request_depth: bool,
        player: Player,
        oblique_clip_planes: dict[int, list[float]] | None = None,
    ) -> tuple[np.ndarray, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        script = tmp_path / "mock_depth_adapter.py"
        script.write_text(_MOCK_DEPTH_ADAPTER, encoding="utf-8")
        log_a = tmp_path / f"req_a_{origin}_{compositor}_{int(request_depth)}.jsonl"
        log_b = tmp_path / f"req_b_{origin}_{compositor}_{int(request_depth)}.jsonl"
        adapters = [
            {
                "id": "mock_a",
                "platforms": ["windows", "linux"],
                "command": {
                    "windows": ["{python}", str(script), "--role", "active", "--origin", origin, "--req-log", str(log_a)],
                    "linux": ["{python}", str(script), "--role", "active", "--origin", origin, "--req-log", str(log_a)],
                },
            },
            {
                "id": "mock_b",
                "platforms": ["windows", "linux"],
                "command": {
                    "windows": ["{python}", str(script), "--role", "remote", "--origin", origin, "--req-log", str(log_b)],
                    "linux": ["{python}", str(script), "--role", "remote", "--origin", origin, "--req-log", str(log_b)],
                },
            },
        ]
        session = Session(
            width=W,
            height=H,
            out_dir=tmp_path / f"out_{origin}_{compositor}_{int(request_depth)}",
            adapters=adapters,
            protocol="v0.2",
            transport="cpu",
            compositor=compositor,
            request_depth=request_depth,
        )
        try:
            session.launch(connect_timeout_s=10.0)
            surf = session.frame(player, 0.25, oblique_clip_planes=oblique_clip_planes)
            arr = _surface_to_rgb(surf, W, H)
            metrics = dict(session.last_metrics)
        finally:
            session.close()

        reqs_a = [json.loads(line) for line in log_a.read_text(encoding="utf-8").splitlines() if line]
        reqs_b = [json.loads(line) for line in log_b.read_text(encoding="utf-8").splitlines() if line]
        return arr, metrics, reqs_a, reqs_b

    def test_session_live_depth_top_left_and_bottom_up_cpu_gpu_parity(self) -> None:
        has_gpu = gpu_is_available()
        player = _PitchedPlayer(x=0.0, z=4.3, yaw=0.0, side=0, pitch=0.25)
        clip_plane = [0.0, 0.0, -1.0, -2.5]

        cam = CameraPose(0.0, 1.6, 4.3, yaw=0.0, pitch=0.25, world_id="world_a")
        portal = PortalFrame("world_a", "p0", 0.0, 0.0, 0.0, 0.0)
        ap_mask, _, _ = PortalProjector(W, H, fov_y_deg=60.0).project(cam, portal, trim_m=0.12)

        pillar_color = (220, 40, 180)
        remote_color = (240, 170, 40)
        pillar_mask = np.zeros((H, W), dtype=bool)
        pillar_mask[20:160, 280:360] = True
        pillar_mask[100:150, 140:240] = True
        visible_ap = ap_mask & ~pillar_mask
        lower_ap = visible_ap.copy()
        lower_ap[: H // 2, :] = False

        # Only the active world sends depth.
        expected_wire_bytes = 2 * W * H * 3 + W * H * 4

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            for origin in ("top_left", "bottom_left"):
                with self.subTest(origin=origin):
                    cpu_out, cpu_m, reqs_a, reqs_b = self._run_mock_session(
                        tmp_path,
                        origin=origin,
                        compositor="cpu",
                        request_depth=True,
                        player=player,
                        oblique_clip_planes={1: clip_plane},
                    )
                    self.assertTrue(cpu_m["has_depth"])
                    self.assertEqual(cpu_m["bytes_rx_total"], expected_wire_bytes)
                    self.assertEqual(reqs_a[0]["request_depth"], True)
                    self.assertNotIn("request_depth", reqs_b[0])
                    self.assertAlmostEqual(reqs_a[0]["camera"]["pitch"], 0.25, places=6)
                    self.assertAlmostEqual(reqs_b[0]["camera"]["pitch"], 0.25, places=6)
                    self.assertNotIn("oblique_clip_plane", reqs_a[0])
                    self.assertEqual(reqs_b[0]["oblique_clip_plane"], clip_plane)

                    self.assertTrue((pillar_mask & ap_mask).any())
                    self.assertTrue(lower_ap.any())
                    self.assertTrue(np.all(cpu_out[pillar_mask] == pillar_color))
                    self.assertTrue(np.all(cpu_out[visible_ap] == remote_color))
                    self.assertTrue(np.all(cpu_out[lower_ap] == remote_color))

                    if has_gpu:
                        gpu_out, gpu_m, _, _ = self._run_mock_session(
                            tmp_path,
                            origin=origin,
                            compositor="gpu",
                            request_depth=True,
                            player=player,
                            oblique_clip_planes={1: clip_plane},
                        )
                        self.assertTrue(gpu_m["has_depth"])
                        self.assertEqual(gpu_m["bytes_rx_total"], expected_wire_bytes)
                        self.assertEqual(gpu_m["aperture_px"], cpu_m["aperture_px"])
                        diff = compare_arrays(cpu_out, gpu_out)
                        self.assertTrue(
                            diff["passed"],
                            f"Session depth parity failed for origin={origin}: {diff}",
                        )

    def test_session_default_no_depth_and_plane_validation(self) -> None:
        player = Player(x=0.0, z=4.3, yaw=0.0, side=0)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _, metrics, reqs_a, reqs_b = self._run_mock_session(
                tmp_path,
                origin="top_left",
                compositor="cpu",
                request_depth=False,
                player=player,
                oblique_clip_planes=None,
            )
            self.assertFalse(metrics["has_depth"])
            self.assertEqual(metrics["bytes_rx_total"], 2 * W * H * 3)
            self.assertNotIn("request_depth", reqs_a[0])
            self.assertNotIn("request_depth", reqs_b[0])
            self.assertEqual(reqs_a[0]["camera"]["pitch"], 0.0)
            self.assertNotIn("oblique_clip_plane", reqs_a[0])
            self.assertNotIn("oblique_clip_plane", reqs_b[0])

            # Invalid clip planes on side=1 must fail before serial increments or either side receives frame_req.
            script = tmp_path / "mock_depth_adapter.py"
            log_err_a = tmp_path / "req_err_a.jsonl"
            log_err_b = tmp_path / "req_err_b.jsonl"
            adapters = [
                {
                    "id": "mock_a",
                    "platforms": ["windows", "linux"],
                    "command": {
                        "windows": ["{python}", str(script), "--role", "active", "--origin", "top_left", "--req-log", str(log_err_a)],
                        "linux": ["{python}", str(script), "--role", "active", "--origin", "top_left", "--req-log", str(log_err_a)],
                    },
                },
                {
                    "id": "mock_b",
                    "platforms": ["windows", "linux"],
                    "command": {
                        "windows": ["{python}", str(script), "--role", "remote", "--origin", "top_left", "--req-log", str(log_err_b)],
                        "linux": ["{python}", str(script), "--role", "remote", "--origin", "top_left", "--req-log", str(log_err_b)],
                    },
                },
            ]
            session = Session(
                width=W,
                height=H,
                out_dir=tmp_path / "out_err",
                adapters=adapters,
                protocol="v0.2",
            )
            try:
                session.launch(connect_timeout_s=10.0)
                serial_before = session.serial
                bad_planes = [
                    [0.0, 0.0, -1.0],
                    [0.0, 0.0, float("nan"), -1.0],
                    [0.0, 0.0, 0.0, -1.0],
                ]
                for bad_plane in bad_planes:
                    with self.subTest(bad_plane=bad_plane):
                        with self.assertRaises(ValueError):
                            session.frame(player, 0.0, oblique_clip_planes={1: bad_plane})
                        self.assertEqual(session.serial, serial_before)
            finally:
                session.close()

            reqs_err_a = (
                [json.loads(line) for line in log_err_a.read_text(encoding="utf-8").splitlines() if line]
                if log_err_a.exists()
                else []
            )
            reqs_err_b = (
                [json.loads(line) for line in log_err_b.read_text(encoding="utf-8").splitlines() if line]
                if log_err_b.exists()
                else []
            )
            self.assertEqual(reqs_err_a, [])
            self.assertEqual(reqs_err_b, [])


class LiveMoonDepthTests(unittest.TestCase):
    def test_live_moon_v02_depth_pitch_and_clip_plane(self) -> None:
        if not _has_panda3d():
            self.skipTest("panda3d is not installed")

        probe_ok, probe_reason = _probe_panda3d_offscreen_depth()
        if not probe_ok:
            if sys.platform == "win32":
                self.skipTest(
                    f"Panda3D offscreen depth buffer unavailable on this runner: {probe_reason}"
                )
            self.fail(f"Panda3D offscreen depth buffer probe failed: {probe_reason}")

        width, height = 320, 180
        token = secrets.token_hex(12)
        env = dict(os.environ)
        env["RELAY_AUTH_TOKEN"] = token
        env["RELAY_HOST"] = "127.0.0.1"
        env["RELAY_ADAPTER_ID"] = "moon"

        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "moon_depth.log"
            proc: subprocess.Popen[bytes] | None = None
            channel: FrameChannel | None = None
            try:
                with socket.socket() as listener:
                    listener.bind(("127.0.0.1", 0))
                    listener.listen(1)
                    listener.settimeout(0.25)
                    port = listener.getsockname()[1]
                    env["RELAY_PORT"] = str(port)
                    with log_path.open("wb") as log_f:
                        proc = subprocess.Popen(
                            [
                                sys.executable,
                                str(_REPO_ROOT / "moon.py"),
                                "--port",
                                str(port),
                                "--width",
                                str(width),
                                "--height",
                                str(height),
                            ],
                            stdout=log_f,
                            stderr=subprocess.STDOUT,
                            env=env,
                        )
                        deadline = time.monotonic() + 10.0
                        conn = None
                        while conn is None:
                            rc = proc.poll()
                            if rc is not None:
                                log_text = log_path.read_text(errors="replace") if log_path.exists() else ""
                                raise RuntimeError(
                                    f"moon.py exited early with code {rc} before connecting:\n{log_text}"
                                )
                            if time.monotonic() > deadline:
                                log_text = log_path.read_text(errors="replace") if log_path.exists() else ""
                                raise TimeoutError(
                                    f"Timed out waiting for moon.py to connect:\n{log_text}"
                                )
                            try:
                                conn, _ = listener.accept()
                            except socket.timeout:
                                continue
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                conn.setblocking(False)
                channel = FrameChannel(SocketBuffer(conn))

                hello, _ = channel.recv_frame(timeout_s=10.0)
                self.assertEqual(hello.get("type"), "hello")
                caps = hello["capabilities"]
                self.assertTrue(caps.get("depth_plane"))
                self.assertIn("R32_SFLOAT", caps.get("depth_formats", []))
                self.assertIn("clip_plane", caps.get("oblique_clip", []))

                channel.send_frame(
                    {
                        "type": "hello_ack",
                        "protocol_version": "0.2.0",
                        "accepted": True,
                        "selected_transport": "cpu_rgb8_tcp",
                        "selected_sync_kind": None,
                        "selected_features": {
                            "depth_plane": True,
                            "oblique_clip": ["clip_plane"],
                            "origin": caps["origin"],
                            "colorspace": caps["colorspace"],
                            "control_mode": caps["control_mode"],
                        },
                    }
                )

                def request_frame(
                    frame_id: int,
                    *,
                    pitch: float = 0.0,
                    request_depth: bool = True,
                    oblique_clip_plane: list[float] | None = None,
                ) -> tuple[dict[str, Any], np.ndarray, np.ndarray | None]:
                    req: dict[str, Any] = {
                        "type": "frame_req",
                        "frame_id": frame_id,
                        "sim_time_s": 0.5,
                        "dt_s": 0.0,
                        "active": True,
                        "skip_render": False,
                        # z=2.0, yaw=pi looks straight into the observatory (+z).
                        "camera": {
                            "x": 0.0,
                            "y": 1.6,
                            "z": 2.0,
                            "yaw": math.pi,
                            "pitch": pitch,
                        },
                    }
                    if request_depth:
                        req["request_depth"] = True
                    if oblique_clip_plane is not None:
                        req["oblique_clip_plane"] = oblique_clip_plane
                    channel.send_frame(req)
                    resp, planes = channel.recv_frame(timeout_s=10.0)
                    self.assertEqual(resp.get("type"), "frame_resp")
                    self.assertEqual(resp.get("frame_id"), frame_id)
                    meta = resp["inline_planes"]
                    color_len = width * height * 3
                    depth_len = width * height * 4
                    self.assertEqual(meta[0]["plane"], "color")
                    self.assertEqual(meta[0]["format"], "RGB8")
                    self.assertEqual(meta[0]["byte_len"], color_len)
                    rgb = np.frombuffer(planes[0], dtype=np.uint8).reshape(height, width, 3)[::-1].copy()
                    if request_depth:
                        self.assertEqual(len(meta), 2)
                        self.assertEqual(meta[1]["plane"], "depth")
                        self.assertEqual(meta[1]["format"], "R32_SFLOAT")
                        self.assertEqual(meta[1]["byte_len"], depth_len)
                        depth = np.frombuffer(planes[1], dtype=np.float32).reshape(height, width)[::-1].copy()
                    else:
                        self.assertEqual(len(meta), 1)
                        depth = None
                    return resp, rgb, depth

                # 1. Baseline unclipped frame with live R32_SFLOAT depth.
                _, rgb_base, depth_base = request_frame(1, pitch=0.0, request_depth=True)
                assert depth_base is not None
                self.assertTrue(np.all(np.isfinite(depth_base)))
                self.assertGreaterEqual(float(np.min(depth_base)), 0.025 - 1e-4)
                self.assertLessEqual(float(np.max(depth_base)), 205.0)
                self.assertGreater(float(np.std(depth_base)), 1.0)
                self.assertTrue(np.any(depth_base < 50.0))
                # Top-down orientation: lower half shows the nearby floor, upper half looks toward sky/far rings.
                self.assertLess(
                    float(np.median(depth_base[height // 2 :, :])),
                    float(np.median(depth_base[: height // 2, :])),
                )

                # 2. Without request_depth, only RGB8 color plane is returned.
                _, _, depth_omitted = request_frame(2, pitch=0.0, request_depth=False)
                self.assertIsNone(depth_omitted)

                # 3. Pitch +0.4 rad tilts the camera up significantly.
                _, rgb_pitch, depth_pitch = request_frame(3, pitch=0.4, request_depth=True)
                assert depth_pitch is not None
                pitch_delta = float(np.mean(np.abs(rgb_pitch.astype(np.float64) - rgb_base.astype(np.float64))))
                self.assertGreater(pitch_delta, 5.0)
                self.assertGreater(
                    float(np.median(depth_pitch[height // 2 :, :])),
                    float(np.median(depth_base[height // 2 :, :])),
                )

                # 4. Oblique clip plane removes all geometry closer than 10 m in front of the camera.
                _, rgb_clip, depth_clip = request_frame(
                    4,
                    pitch=0.0,
                    request_depth=True,
                    oblique_clip_plane=[0.0, 0.0, -1.0, -10.0],
                )
                assert depth_clip is not None
                clip_delta = float(np.mean(np.abs(rgb_clip.astype(np.float64) - rgb_base.astype(np.float64))))
                self.assertGreater(clip_delta, 5.0)
                self.assertGreaterEqual(float(np.min(depth_clip)), 9.9)

                # 5. Clearing the clip plane restores the unclipped view.
                _, rgb_restored, depth_restored = request_frame(
                    5,
                    pitch=0.0,
                    request_depth=True,
                    oblique_clip_plane=None,
                )
                assert depth_restored is not None
                restore_mae = float(np.mean(np.abs(rgb_restored.astype(np.float64) - rgb_base.astype(np.float64))))
                self.assertLess(restore_mae, 1.0)
                self.assertLess(float(np.max(np.abs(depth_restored - depth_base))), 0.05)

                channel.send_frame({"type": "shutdown", "reason": "test_complete"})
            finally:
                if channel is not None:
                    channel.close()
                if proc is not None:
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        proc.terminate()
                        try:
                            proc.wait(timeout=2.0)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
