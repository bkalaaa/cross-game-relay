"""Independent Panda3D adapter. Map (x,y,z) to Panda (x,-z,y)."""

import argparse
import json
import math
import os
import platform
import socket
import struct
import sys
import time
from pathlib import Path
from panda3d.core import (
    loadPrcFileData,
    Texture,
    GraphicsOutput,
    GraphicsPipe,
    FrameBufferProperties,
    WindowProperties,
    Plane,
    PlaneNode,
    DirectionalLight,
    AmbientLight,
)

from relay.portal.depth import linearize_depth_std

MAX_CONTROL_MSG = 1_048_576
_HDR_STRUCT = struct.Struct("<I")
NEAR_M = 0.025
FAR_M = 200.0

parser = argparse.ArgumentParser(add_help=False)
parser.add_argument("--width", type=int, default=640)
parser.add_argument("--height", type=int, default=360)
parser.add_argument("--port", type=int, default=0)
parser.add_argument("--meta-out", default="")
opts, positional = parser.parse_known_args(sys.argv[1:])

auth_token = os.environ.get("RELAY_AUTH_TOKEN", "")
v02_mode = bool(auth_token)
adapter_id = os.environ.get("RELAY_ADAPTER_ID", "moon") if v02_mode else "moon"
meta_out = opts.meta_out or (os.environ.get("RELAY_META_OUT", "") if v02_mode else "")

W, H = opts.width, opts.height

loadPrcFileData(
    "",
    f"""window-type offscreen
win-size {W} {H}
audio-library-name null
sync-video false
notify-level warning
framebuffer-srgb false""",
)
from direct.showbase.ShowBase import ShowBase

app = ShowBase(windowType="offscreen")
app.disableMouse()
app.setBackgroundColor(0.045, 0.051, 0.16)
aspect = W / H
app.camLens.setFov(math.degrees(2 * math.atan(aspect * math.tan(math.pi / 6))), 60)
app.camLens.setNearFar(NEAR_M, FAR_M)
tex = Texture()
app.win.addRenderTexture(tex, GraphicsOutput.RTMCopyRam, GraphicsOutput.RTPColor)
depth_buf = None
depth_tex = None
depth_cam = None
clip_node = None
clip_np = None

if meta_out:
    gsg = app.win.getGsg()
    pipe = app.pipe
    ext_names = [
        "GL_EXT_memory_object",
        "GL_EXT_memory_object_win32",
        "GL_EXT_memory_object_fd",
        "GL_EXT_semaphore",
        "GL_EXT_semaphore_win32",
        "GL_EXT_semaphore_fd",
        "WGL_NV_DX_interop",
        "WGL_NV_DX_interop2",
    ]
    extensions = {}
    if gsg is not None:
        for ext in ext_names:
            try:
                extensions[ext] = bool(gsg.hasExtension(ext))
            except Exception:
                extensions[ext] = False
    def _safe_str(fn, fallback="unknown"):
        try:
            val = fn()
            return str(val) if val is not None else fallback
        except Exception:
            return fallback

    meta = {
        "adapter_id": adapter_id,
        "engine": "panda3d",
        "os": platform.system(),
        "pipe_interface": _safe_str(pipe.getInterfaceName) if pipe else "unknown",
        "driver_renderer": _safe_str(gsg.getDriverRenderer) if gsg else "unknown",
        "driver_vendor": _safe_str(gsg.getDriverVendor) if gsg else "unknown",
        "driver_version": _safe_str(gsg.getDriverVersion) if gsg else "unknown",
        "width": W,
        "height": H,
        "interop_extensions": extensions,
    }
    Path(meta_out).parent.mkdir(parents=True, exist_ok=True)
    Path(meta_out).write_text(json.dumps(meta, indent=2), encoding="utf-8")

for light, c in [
    (DirectionalLight("key"), (0.55, 0.77, 1, 1)),
    (AmbientLight("fill"), (0.52, 0.47, 0.76, 1)),
]:
    light.setColor(c)
    path = app.render.attachNewNode(light)
    path.setHpr(30, -50, 0)
    app.render.setLight(path)
cube = app.loader.loadModel("models/box")


def box(x, y, z, w, h, d, color):
    anchor = app.render.attachNewNode("block")
    anchor.setPos(x, -z, y)
    obj = cube.copyTo(anchor)
    obj.setScale(w, d, h)
    obj.setPos(-w / 2, -d / 2, -h / 2)
    obj.setTextureOff(1)
    obj.setColor(*(int(color[i : i + 2], 16) / 255 for i in (0, 2, 4)), 1)
    return anchor


box(0, -0.1, 15, 55, 0.19, 30, "182458")
for x in range(-6, 7):
    box(x, 0, 14, 0.017, 0.015, 28, "537ee8")
for z in range(1, 29):
    box(0, 0, z, 12, 0.015, 0.018, "537ee8")
for side in (-1, 1):
    for i in range(20):
        h = 3 + 2 * math.sin(i * 1.6)
        x = side * (5.2 + 1.2 * math.sin(i))
        box(x, h / 2, i + 1, 1.55, h, 0.94, "343576")
        box(x, h, i + 1, 1.58, 0.075, 0.97, "55eaea")
    box(side * 3.4, 0.035, 9, 0.075, 0.055, 18, "39fff5")
rings = []
for j in range(3):
    ring = app.render.attachNewNode("orbit")
    ring.setPos(0, -14 - j, 3)
    for i in range(32):
        a = math.tau * i / 32
        part = box(
            (3 - j * 0.6) * math.cos(a),
            (3 - j * 0.6) * math.sin(a),
            0,
            0.28,
            0.28,
            0.28,
            ["ef63da", "65fff2", "fff6aa"][j],
        )
        part.reparentTo(ring)
    rings.append(ring)
gems = [box(x, 1, 6 + abs(x), 0.48, 0.48, 0.48, "ffac41") for x in (-1.8, 0, 1.8)]


def _tick_scene(x, z, yaw, t, active, score, pitch=0.0):
    app.camera.setPos(x, -z, 1.6)
    app.camera.setHpr(-math.degrees(yaw), math.degrees(pitch), 0)
    for j, ring in enumerate(rings):
        ring.setHpr(28 * math.sin(t + j), 18 * math.cos(t + j), t * 23)
    for gem in gems:
        gem.setHpr(t * 90, 45, 45)
        gem.setZ(1.15 + 0.13 * math.sin(t * 2 + gem.getX()))
        if (
            active
            and not gem.isHidden()
            and math.hypot(x - gem.getX(), z + gem.getY()) < 0.8
        ):
            score += 1
            gem.hide()
    return score


def _ensure_depth_buffer():
    global depth_buf, depth_tex, depth_cam
    if depth_buf is not None:
        return
    # Panda3D glxGraphicsBuffer returns cleared 1.0 depth for RTMCopyRam on app.win;
    # attach RTPDepth to a dedicated offscreen GraphicsBuffer sharing app.camLens/app.camera.
    wp = WindowProperties.size(W, H)
    for rgb_color in (False, True):
        fb = FrameBufferProperties()
        fb.setRgbColor(rgb_color)
        if not rgb_color:
            fb.setAlphaBits(0)
        fb.setDepthBits(24)
        buf = app.graphicsEngine.makeOutput(
            app.pipe,
            "depth_buf",
            -2,
            fb,
            wp,
            GraphicsPipe.BFRefuseWindow,
            app.win.getGsg(),
            app.win,
        )
        if buf is not None:
            depth_buf = buf
            break
    if depth_buf is None:
        raise RuntimeError("Failed to create offscreen depth buffer for R32_SFLOAT readback")
    depth_tex = Texture()
    depth_tex.setFormat(Texture.F_depth_component24)
    depth_buf.addRenderTexture(depth_tex, GraphicsOutput.RTMCopyRam, GraphicsOutput.RTPDepth)
    depth_cam = app.makeCamera(depth_buf, lens=app.camLens)
    depth_cam.reparentTo(app.camera)


def _read_depth_r32f():
    import numpy as np

    ram = memoryview(depth_tex.getRamImage())
    comp_type = depth_tex.getComponentType()
    comp_width = depth_tex.getComponentWidth()
    expected_len = W * H * comp_width
    if len(ram) != expected_len:
        raise RuntimeError(
            f"Unexpected depth buffer size: got {len(ram)} bytes, expected {expected_len} "
            f"(w={W}, h={H}, component_type={comp_type}, component_width={comp_width})"
        )
    if comp_type == Texture.T_float and comp_width == 4:
        d_norm = np.frombuffer(ram, dtype=np.float32).reshape(H, W).astype(np.float64)
    elif comp_type == Texture.T_unsigned_int_24_8 and comp_width == 4:
        d_norm = (
            np.frombuffer(ram, dtype=np.uint32).reshape(H, W) >> 8
        ).astype(np.float64) / 16777215.0
    elif comp_type == Texture.T_unsigned_int and comp_width == 4:
        d_norm = np.frombuffer(ram, dtype=np.uint32).reshape(H, W).astype(np.float64) / 4294967295.0
    elif comp_type == Texture.T_unsigned_short and comp_width == 2:
        d_norm = np.frombuffer(ram, dtype=np.uint16).reshape(H, W).astype(np.float64) / 65535.0
    else:
        raise RuntimeError(
            f"Unsupported depth texture component layout: type={comp_type}, width={comp_width}"
        )
    # Sampled depth is already in [0, 1]; never apply d * 0.5 + 0.5.
    d_norm = np.clip(d_norm, 0.0, 1.0)
    z_m = linearize_depth_std(d_norm, near_m=NEAR_M, far_m=FAR_M)
    return np.ascontiguousarray(z_m, dtype=np.float32).tobytes()


def _apply_oblique_clip(plane_vals):
    global clip_node, clip_np
    if plane_vals is None:
        if clip_np is not None:
            app.render.clearClipPlane(clip_np)
        return
    if not isinstance(plane_vals, (list, tuple)) or len(plane_vals) != 4:
        raise ValueError(f"Expected 4-element oblique_clip_plane, got {plane_vals!r}")
    nx, ny, nz, d = (float(v) for v in plane_vals)
    n2 = nx * nx + ny * ny + nz * nz
    if not all(math.isfinite(v) for v in (nx, ny, nz, d)) or n2 <= 1e-12:
        raise ValueError(f"Invalid oblique_clip_plane coefficients: {plane_vals!r}")
    inv_len = 1.0 / math.sqrt(n2)
    # Map Relay view space (RH +X right, +Y up, -Z forward) to Panda3D camera local (x, -z, y).
    # Plane(a, b, c, d) evaluates a*x + b*y + c*z + d >= 0 (unlike Plane(LVector3, float)).
    panda_plane = Plane(nx * inv_len, -nz * inv_len, ny * inv_len, d * inv_len)
    if clip_np is None:
        clip_node = PlaneNode("oblique_clip", panda_plane)
        clip_np = app.camera.attachNewNode(clip_node)
    else:
        clip_node.setPlane(panda_plane)
    app.render.setClipPlane(clip_np)


def _send_v02(sock, msg, payload=b""):
    jb = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    header = _HDR_STRUCT.pack(len(jb))
    if payload:
        sock.sendall(header + jb + payload)
    else:
        sock.sendall(header + jb)


def _recv_exact(sock, count):
    buf = bytearray()
    while len(buf) < count:
        chunk = sock.recv(count - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def _recv_v02(sock):
    hdr = _recv_exact(sock, 4)
    if hdr is None:
        return None
    (payload_len,) = _HDR_STRUCT.unpack(hdr)
    if payload_len == 0 or payload_len > MAX_CONTROL_MSG:
        raise ValueError(f"Invalid v0.2 control frame length: {payload_len}")
    raw = _recv_exact(sock, payload_len)
    if raw is None:
        return None
    msg = json.loads(raw.decode("utf-8"))
    if not isinstance(msg, dict):
        raise ValueError("v0.2 control message root must be a JSON object")
    return msg


def _run_v02():
    import panda3d

    host = os.environ.get("RELAY_HOST", "127.0.0.1")
    port = int(os.environ.get("RELAY_PORT") or opts.port)
    panda_ver = getattr(panda3d, "__version__", "unknown")
    sock = socket.create_connection((host, port))
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    try:
        _send_v02(
            sock,
            {
                "type": "hello",
                "protocol_version": "0.2.0",
                "adapter_id": adapter_id,
                "token": auth_token,
                "pid": os.getpid(),
                "engine": {"name": "panda3d", "version": str(panda_ver)},
                "capabilities": {
                    "transports": ["cpu_rgb8_tcp"],
                    "sync_kinds": [],
                    "origin": "bottom_left",
                    "colorspace": "srgb_encoded_unorm",
                    "depth_plane": True,
                    "depth_formats": ["R32_SFLOAT"],
                    "oblique_clip": ["clip_plane"],
                    "control_mode": "host_locomotion",
                    "platforms": ["windows", "linux"],
                    "max_resolution": [1920, 1080],
                },
                "theme": {"title": "LUNE   /   PANDA3D"},
            },
        )
        ack = _recv_v02(sock)
        if not ack or not ack.get("accepted"):
            sys.exit(1)

        score = 0
        last_ipc_send_us = 0
        while True:
            msg = _recv_v02(sock)
            if msg is None:
                break
            mtype = msg.get("type")
            if mtype == "heartbeat":
                _send_v02(
                    sock,
                    {
                        "type": "heartbeat_ack",
                        "seq": int(msg.get("seq", 0)),
                        "monotonic_ms": int(time.monotonic() * 1000),
                    },
                )
                continue
            if mtype == "shutdown":
                break
            if mtype != "frame_req":
                continue

            t0 = time.perf_counter_ns()
            frame_id = int(msg["frame_id"])
            sim_t = float(msg.get("sim_time_s", 0.0))
            active = bool(msg.get("active", False))
            skip_render = bool(msg.get("skip_render", False))
            cam = msg.get("camera", {})
            x = float(cam.get("x", 0.0))
            z = float(cam.get("z", 0.0))
            yaw = float(cam.get("yaw", 0.0))
            pitch = float(cam.get("pitch", 0.0))

            score = _tick_scene(x, z, yaw, sim_t, active, score, pitch=pitch)

            if skip_render:
                if depth_buf is not None:
                    depth_buf.setActive(False)
                _send_v02(
                    sock,
                    {
                        "type": "frame_resp",
                        "frame_id": frame_id,
                        "status": "ok",
                        "hud_kv": {"score": score},
                        "events": [],
                        "inline_planes": [],
                    },
                )
                continue

            request_depth = bool(msg.get("request_depth", False))
            _apply_oblique_clip(msg.get("oblique_clip_plane"))
            if request_depth:
                _ensure_depth_buffer()
                depth_buf.setActive(True)
            elif depth_buf is not None:
                depth_buf.setActive(False)

            app.graphicsEngine.renderFrame()
            t1 = time.perf_counter_ns()
            ram = tex.getRamImageAs("RGB")
            t2 = time.perf_counter_ns()
            rgb = memoryview(ram).tobytes()
            if msg.get("debug_barcode"):
                import numpy as np
                from relay.transport.barcode import stamp_barcode

                # Panda3D stores pixels bottom-up; top and bottom barcode strips are
                # symmetric, so flipping vertically on the host preserves the MSB-first code.
                arr = np.frombuffer(rgb, dtype=np.uint8).reshape(H, W, 3).copy()
                stamp_barcode(arr, frame_id)
                rgb = arr.tobytes()
            inline_planes = [{"plane": "color", "format": "RGB8", "byte_len": len(rgb)}]
            payload = rgb
            if request_depth:
                depth_bytes = _read_depth_r32f()
                inline_planes.append(
                    {"plane": "depth", "format": "R32_SFLOAT", "byte_len": len(depth_bytes)}
                )
                payload = rgb + depth_bytes
            t3 = time.perf_counter_ns()
            resp = {
                "type": "frame_resp",
                "frame_id": frame_id,
                "status": "ok",
                "hud_kv": {"score": score},
                "events": [],
                "inline_planes": inline_planes,
            }
            if msg.get("telemetry"):
                resp["telemetry"] = {
                    "render_us": (t1 - t0) // 1000,
                    "readback_us": (t2 - t1) // 1000,
                    "convert_us": (t3 - t2) // 1000,
                    "ipc_send_us": last_ipc_send_us,
                }
            t4 = time.perf_counter_ns()
            _send_v02(sock, resp, payload)
            last_ipc_send_us = (time.perf_counter_ns() - t4) // 1000
    finally:
        sock.close()


if v02_mode:
    _run_v02()
else:
    s = socket.create_connection(("127.0.0.1", int(positional[0])))
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    s.sendall(f"moon {positional[1]}\n".encode())
    score = 0
    last_ipc_send_us = 0
    for line in s.makefile("rb"):
        r = json.loads(line)
        t0 = time.perf_counter_ns()
        score = _tick_scene(
            r["x"],
            r["z"],
            r["yaw"],
            r["t"],
            r["active"],
            score,
            pitch=float(r.get("pitch", 0.0)),
        )
        app.graphicsEngine.renderFrame()
        t1 = time.perf_counter_ns()
        ram = tex.getRamImageAs("RGB")
        t2 = time.perf_counter_ns()
        rgb = memoryview(ram).tobytes()
        t3 = time.perf_counter_ns()
        if r.get("telemetry"):
            header = (
                f"{r['id']} {score} {len(rgb)} "
                f"{(t1 - t0) // 1000} {(t2 - t1) // 1000} {(t3 - t2) // 1000} {last_ipc_send_us}\n"
            ).encode()
        else:
            header = f"{r['id']} {score} {len(rgb)}\n".encode()
        t4 = time.perf_counter_ns()
        s.sendall(header + rgb)
        last_ipc_send_us = (time.perf_counter_ns() - t4) // 1000
