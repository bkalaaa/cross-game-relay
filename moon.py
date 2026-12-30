"""Independent Panda3D adapter. Map (x,y,z) to Panda (x,-z,y)."""

import argparse
import json
import math
import platform
import socket
import sys
import time
from pathlib import Path
from panda3d.core import (
    loadPrcFileData,
    Texture,
    GraphicsOutput,
    DirectionalLight,
    AmbientLight,
)

parser = argparse.ArgumentParser(add_help=False)
parser.add_argument("--width", type=int, default=640)
parser.add_argument("--height", type=int, default=360)
parser.add_argument("--meta-out", default="")
opts, positional = parser.parse_known_args(sys.argv[1:])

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
app.camLens.setNearFar(0.025, 200)
tex = Texture()
app.win.addRenderTexture(tex, GraphicsOutput.RTMCopyRam, GraphicsOutput.RTPColor)

if opts.meta_out:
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
        "adapter_id": "moon",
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
    Path(opts.meta_out).parent.mkdir(parents=True, exist_ok=True)
    Path(opts.meta_out).write_text(json.dumps(meta, indent=2), encoding="utf-8")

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
s = socket.create_connection(("127.0.0.1", int(positional[0])))
s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
s.sendall(f"moon {positional[1]}\n".encode())
score = 0
last_ipc_send_us = 0
for line in s.makefile("rb"):
    r = json.loads(line)
    t0 = time.perf_counter_ns()
    x, z, t = r["x"], r["z"], r["t"]
    app.camera.setPos(x, -z, 1.6)
    app.camera.setHpr(-math.degrees(r["yaw"]), 0, 0)
    for j, ring in enumerate(rings):
        ring.setHpr(28 * math.sin(t + j), 18 * math.cos(t + j), t * 23)
    for gem in gems:
        gem.setHpr(t * 90, 45, 45)
        gem.setZ(1.15 + 0.13 * math.sin(t * 2 + gem.getX()))
        if (
            r["active"]
            and not gem.isHidden()
            and math.hypot(x - gem.getX(), z + gem.getY()) < 0.8
        ):
            score += 1
            gem.hide()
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
