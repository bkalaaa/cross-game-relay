"""Independent Panda3D adapter. Map (x,y,z) to Panda (x,-z,y)."""

import socket, sys, json, math
from panda3d.core import (
    loadPrcFileData,
    Texture,
    GraphicsOutput,
    DirectionalLight,
    AmbientLight,
)

loadPrcFileData(
    "",
    """window-type offscreen
win-size 640 360
audio-library-name null
sync-video false
notify-level warning
framebuffer-srgb false""",
)
from direct.showbase.ShowBase import ShowBase

app = ShowBase(windowType="offscreen")
app.disableMouse()
app.setBackgroundColor(0.045, 0.051, 0.16)
app.camLens.setFov(math.degrees(2 * math.atan(16 / 9 * math.tan(math.pi / 6))), 60)
app.camLens.setNearFar(0.025, 200)
tex = Texture()
app.win.addRenderTexture(tex, GraphicsOutput.RTMCopyRam, GraphicsOutput.RTPColor)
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
s = socket.create_connection(("127.0.0.1", int(sys.argv[1])))
s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
s.sendall(f"moon {sys.argv[2]}\n".encode())
score = 0
for line in s.makefile("rb"):
    r = json.loads(line)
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
    rgb = memoryview(tex.getRamImageAs("RGB")).tobytes()
    s.sendall(f"{r['id']} {score} {len(rgb)}\n".encode() + rgb)
