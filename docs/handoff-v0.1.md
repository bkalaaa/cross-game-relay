# Relay | Cross-game portal runtime

## Start here in the next chat

Continue Relay v0.1 from the source embedded below or [Relay.zip](https://chatgpt.com/library?file_id=libfile_8156c859a28881918e12d8ad0f2e1e99&account_id=personal). The goal is a reusable portal between separately running game engines. Walk up, see the other world from the correct perspective, cross without a loading screen, then turn around and see the original world still running. The target PC has an RTX 3060 Ti. Windows is the priority.

**Suggested next task** — Run the existing tests and benchmark the frame pipeline before implementing shared GPU textures. Preserve the CPU path as a reference. Report what ran on real hardware versus software rendering. Keep the demo playable throughout.

## Project vision

Relay should make two games feel like neighboring places. Imagine standing in a sunlit courtyard and seeing a midnight observatory through a doorway. Step sideways and you can see behind a pillar on the other side. Start a rotating mechanism in the observatory, walk back into the courtyard, and watch it keep turning through the doorway. Run backward through the opening and you should emerge still facing the courtyard, moving at the same speed.

The long-term demo is a single uninterrupted trip through three independently running games. Each keeps its own visual style, rules and save state. A player might leave a stylized forest through a cabin door, enter a realistic survival game, then dive through a submerged gateway into an underwater world. Those are illustrative destinations. The two original scenes are the current test bed.

### What makes it universal?

Each supported game supplies one adapter. The adapter translates coordinates, supplies a camera view, reports what happened in its world and accepts control when the player arrives. Relay handles the relationship between doors, decides which world owns input and composes the view. Adding a third game should require one new adapter that can pair with either existing world without changes to the other games.

The first useful release should let a developer download an adapter template, connect a new scene and demonstrate a round trip. Support depends on what each engine or game exposes. Start with projects we control and documented mod interfaces. Keep inventories, quests and combat local until a pair of games explicitly agrees on how to translate them.

## What works

Sol runs in Godot and Lune runs in Panda3D. A third process, the Python host, owns player motion, crossing, input and compositing. Each engine runs its own animation and tracks three collectibles. The host changes which world accepts interactions. Engine-native player transfer is still future work.

The two-engine choice was made to test two available runtimes end to end. Neither Unity nor Unreal has been integrated. The project is independent of the earlier phone GPU experiment.

**Verified on Linux with software rendering** — Five geometry tests passed. The end-to-end check rendered 78 paired frames including the interactive window, crossed twice and finished at [3, 3]. Windows, NVIDIA hardware, 1080p and 60 FPS remain unverified. The frame count is a correctness result, not a speed measurement.

## Roadmap

Each phase should leave a playable build. The order below tests the biggest assumptions early. Only phase 0 has passed.

### 0 · Prove the illusion — complete

Godot and Panda3D run in separate processes. The host projects one fixed doorway, preserves movement through it and tracks both scores. Keep the current RGB implementation as the reference for future comparisons.

### 1 · Establish a Windows performance baseline — next

Run the geometry suite and integration check on the RTX 3060 Ti. Add a repeatable camera path that approaches obliquely, pauses at the threshold, crosses, turns and returns. Log per-frame IDs, engine readback time, host wait, bytes transferred, composition and presentation. The two renderers overlap, so measure end-to-end time separately.

**Exit test** — Produce a CSV and median and p95 frame times across three runs after warm-up. Compare the portal hidden, partly visible and filling the screen. Record the hardware and renderer. Use the results to choose between skipping invisible views, reducing readback and speeding up composition.

### 2 · Keep frames on the GPU

Check which graphics APIs each process actually uses. Prototype one producer sharing a texture with a GPU compositor on the same adapter. Define when the producer may reuse a texture and how the consumer detects a completed frame. Keep control messages on TCP and retain the CPU fallback. Extend to both engines only after the first connection works.

**Exit test** — Compare matching frames against the CPU reference, check for tearing or stale frames during rapid turns and rerun phase 1. Two raw RGB8 views at 1080p60 would move about 746 MB/s before extra copies. A 16.7 ms frame budget is a target, not a measured result.

### 3 · Make the doorway convincing

Add depth so a foreground pillar hides the right part of the portal. Clip the remote view against the exit plane. Replace the fixed half turn with paired doorway transforms, then add camera pitch and oblique entrances.

**Exit test** — Walk behind a pillar, look up through the portal and cross a doorway rotated 90 degrees while strafing. Verify occlusion, orientation, velocity and a round trip back to the starting pose within a documented tolerance.

### 4 · Prove the adapter model

Publish a versioned protocol and minimal adapter example. Try Unity as the third engine. Replace one existing world through configuration and test every pair before adding simultaneous three-world routing.

**Exit test** — Demonstrate Godot ↔ Unity and Panda3D ↔ Unity with the same Unity adapter and no pair-specific host changes. Document any feature the shared interface cannot express.

### 5 · Transfer control between actual games

Choose one moddable PC game with camera, player placement and input APIs. Pair it with an original world. On approach, prepare the destination. At crossing, transfer pose and velocity, wait for acceptance and give exactly one game control. If the destination fails, keep the player in the source world.

**Exit test** — Record an uncut round trip with native controls on both sides, then deliberately disconnect one adapter during approach and verify recovery.

### 6 · Optional experiments

Try passing a single rigid body through the portal before attempting shared physics. Give it one owner at a time and test for duplication or loss. Later explore cross-portal audio, independent players or remote machines. These can wait until the three-engine adapter test passes.

## Prior art

[DryxioGTA’s GTA trilogy demo](https://bailo167.github.io/awesome-game-mashups/projects/gta-trilogy-multiverse/) already showed traversable portals in a shared process. [Minecraft × GTA V Passthrough](https://github.com/LowBacon/minecraft-gta5-passthrough) demonstrates cross-game compositing. The interesting question is how much can be reused across unrelated engines. No claim of first invention.

---

## Original project notes

Walk through a live doorway between an amber Godot courtyard and a blue Panda3D observatory. Collect three rotating shards in each. The host owns locomotion, the portal surface, and the combined window. Separate processes own both game worlds and keep rendering throughout.

[Preview image](https://chatgpt.com/library?file_id=libfile_fb91fa4a32e08191be4b68754ed4b931&account_id=personal)

## Run on Windows

Use 64-bit Python 3.12 and the standard Godot 4 executable (tested on Linux with Godot 4.8, Panda3D 1.10.16 and pygame-ce 2.5.9). Extract the archive. Open PowerShell in the folder containing relay.py. Download Godot from https://godotengine.org/download/windows/ if needed. Replace the example path with the location of your executable.

    py -3.12 -m venv .venv
    .venv\Scripts\python.exe -m pip install -r requirements.txt
    .venv\Scripts\python.exe relay.py --godot "C:\Tools\Godot.exe"

On Linux use python3 -m venv .venv and .venv/bin/python instead. The default executable name is godot. A graphical session is required. No engine editor or separate Panda3D installation is needed.

Play in the RELAY window. Leave the smaller Godot rendering window running at its original size. Bring RELAY to the front if necessary. Walk forward with W through the glowing rectangle. Hold left or right arrow to turn around and walk back. A/D strafe, S reverses, left mouse drag turns, R returns you to the starting viewpoint without deleting progress, Esc exits. The other three shards are behind you at spawn.

## Tests

Use the same virtual environment. Append --godot with the executable path as above when needed.

    python test_geometry.py
    python relay.py --check

The first command tests swept collisions, velocity rotation, reverse-facing visibility and off-axis projection. The second opens the window, runs both engines, checks synchronized frame IDs and sizes, crosses in both directions, checks score persistence and verifies all six pickups. It writes sol.png, angle.png and lune.png into the current working directory, replacing those preview files. Run it from an empty directory with the full path to relay.py if you want to preserve them.

## Adapter contract v0.1

Change either entry in adapters.json to replace a world. Commands launch trusted code, so inspect changes before running. The host expands {root}, {python} and {godot} and appends two arguments, a loopback TCP port and a per-session token. Godot uses -- to delimit user arguments. Both processes must connect to 127.0.0.1 within 25 seconds. Send your configured ID, a space, the token and a newline in ASCII. See moon.py and sun/world.gd for independent reference implementations.

Each tick the host sends both adapters one newline-terminated JSON object with id (integer), t (elapsed seconds), x, z, yaw (radians) and active (boolean). Keep simulating even if inactive. Only collect when active. Render exactly one view per request. Reply with a line containing frame ID, cumulative local score and byte count separated by spaces, then exactly 691200 bytes of packed RGB8. Use bottom_up in the manifest for bottom-first image rows. No alpha, padding or compression. Terminate on EOF. Localhost only. No network service to configure.

Coordinates are metres, Y up, eye height 1.6, vertical FOV 60 degrees, 640 × 360. Forward is (sin(yaw),0,-cos(yaw)). Each world occupies z positive. A doorway at z zero spans x ±1.65 from floor to 3.5 m. Destination view maps (x,z) to (-x,-z) with a half turn. This camera is outside your play area and looks inward. Keep the negative half-space clear. Use the same transform for velocities on crossing. The host projects the doorway per pixel via ray-plane intersection, inserts the other engine's pixels and renders the surrounding facade.

## Scope

Two fixed slots, one upright opening, level gaze and a shared rectangular walkable region. This is an adapter prototype, not a loader for unmodified games. Keep the doorway sightline clear. RGB alone cannot resolve foreground occlusion. The host waits for both frames, transfers about 1.38 MB per pair and composites on CPU. No shared GPU textures, recursive portals, network play, object transfer or engine-native player handoff yet. A useful next experiment is a third adapter that requires no host edits, followed by depth comparison and transport timing.

## Complete runnable source

If the ZIP is unavailable, recreate these paths relative to a new Relay directory. Save each fenced block verbatim. The check regenerates the three preview images.

### requirements.txt

```text
pygame-ce>=2.5,<3
numpy>=1.26,<3
panda3d>=1.10.15,<1.11
```

### adapters.json

```json
[
  {"id":"sun","title":"SOL   /   GODOT","bottom_up":false,
   "command":["{godot}","--path","{root}/sun","--audio-driver","Dummy","--position","0,0","--script","res://world.gd","--"]},
  {"id":"moon","title":"LUNE   /   PANDA3D","bottom_up":true,
   "command":["{python}","{root}/moon.py"]}
]
```

### relay.py

```python
"""Relay v0.1 — host, traversal and RGB compositor."""

import argparse, json, math, os, secrets, socket, subprocess, sys, time
from pathlib import Path
from dataclasses import dataclass
import numpy as np
import pygame as pg

ROOT = Path(__file__).resolve().parent
ADAPTERS = json.loads((ROOT / "adapters.json").read_text())
W, H = 640, 360
F = H / 2 / math.tan(math.pi / 6)
HALF = 1.65
U = (np.arange(W) + 0.5 - W / 2) / F
V = (H / 2 - np.arange(H) - 0.5) / F


@dataclass
class Player:
    x: float = 0.0
    z: float = 4.3
    yaw: float = 0.0
    side: int = 0
    vx: float = 0.0
    vz: float = 0.0

    def view(self, side):
        if side == self.side:
            return dict(x=self.x, z=self.z, yaw=self.yaw, active=True)
        return dict(x=-self.x, z=-self.z, yaw=self.yaw + math.pi, active=False)

    def move(self, dt):
        nx, nz = self.x + self.vx * dt, self.z + self.vz * dt
        if nz <= 0 and self.z > 0:
            # Test where the swept segment crosses, not where it ends.
            at = self.x + (nx - self.x) * self.z / (self.z - nz)
            if abs(at) < HALF - 0.14:
                nx, nz = -nx, -nz
                self.yaw = math.remainder(self.yaw + math.pi, math.tau)
                self.vx, self.vz = -self.vx, -self.vz
                self.side ^= 1
            else:
                nz = 0.015
                self.vz = 0
        self.x = max(-3.0, min(3.0, nx))
        self.z = max(0.001, min(11.0, nz))


def mask(p):
    # Intersect unnormalised world rays with the local z=0 plane.
    c, s = math.cos(p.yaw), math.sin(p.yaw)
    forward = c - U * s
    distance = p.z / np.maximum(forward, 1e-9)
    hit_x = p.x + distance * (s + U * c)
    inside = (forward > 0) & (abs(hit_x) < HALF)
    hit_y = 1.6 + V[:, None] * distance
    aperture = inside & (hit_y >= 0) & (hit_y < 3.5)
    trim = (
        (forward > 0)
        & (abs(hit_x) < HALF + 0.12)
        & (hit_y >= 0)
        & (hit_y < 3.62)
        & ~aperture
    )
    return aperture, trim


def facade(out, p):
    # Inset ribs around the aperture, on the plane shared by both scenes.
    c, s = math.cos(p.yaw), math.sin(p.yaw)
    ray = c - U * s
    d = p.z / np.maximum(ray, 1e-9)
    x = abs(p.x + d * (s + U * c))
    y = 1.6 + V[:, None] * d
    wall = (ray > 0) & (y >= 0) & ((x > HALF) | (y >= 3.5))
    ribs = np.maximum(x - HALF, y - 3.5)
    base, line, light = (
        [(79, 32, 49), (126, 50, 49), (251, 156, 78)],
        [(19, 24, 67), (37, 45, 106), (80, 151, 215)],
    )[p.side]
    out[wall] = base
    out[wall & ((ribs % 0.46) < 0.22)] = line
    out[wall & (((ribs % 0.92) < 0.023) | (abs(y - 0.14) < 0.018))] = light
    emblem = abs(x - 2.52) + abs(y - 1.72)
    out[wall & ((emblem < 0.14) | (abs(emblem - 0.34) < 0.027))] = light


class Session:
    def __init__(self):
        self.children = []
        self.links = {}
        self.serial = 0
        self.scores = [0, 0]

    def launch(self, godot):
        token = secrets.token_hex(12)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(25)
            args = [str(listener.getsockname()[1]), token]
            for config in ADAPTERS:
                cmd = [
                    part.format(godot=godot, root=ROOT, python=sys.executable)
                    for part in config["command"]
                ]
                self.children.append(subprocess.Popen(cmd + args))
            while len(self.links) < 2:
                conn, _ = listener.accept()
                conn.settimeout(10)
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                stream = conn.makefile("rb")
                hello = stream.readline(80).decode().split()
                names = [a["id"] for a in ADAPTERS]
                if (
                    len(hello) != 2
                    or hello[0] not in names
                    or hello[1] != token
                    or names.index(hello[0]) in self.links
                ):
                    stream.close()
                    conn.close()
                    continue
                side = names.index(hello[0])
                self.links[side] = (conn, stream)

    def frame(self, p, t):
        self.serial += 1
        for side, (conn, _) in self.links.items():
            req = dict(id=self.serial, t=t, **p.view(side))
            conn.sendall((json.dumps(req) + "\n").encode())
        images = {}
        for side, (_, stream) in self.links.items():
            line = stream.readline(100)
            if not line:
                raise RuntimeError(f"Adapter {side} disconnected")
            seq, score, size = map(int, line.split())
            if seq != self.serial or size != W * H * 3:
                raise ValueError(line)
            self.scores[side] = score
            data = np.frombuffer(stream.read(size), np.uint8).reshape(H, W, 3)
            images[side] = data[::-1] if ADAPTERS[side]["bottom_up"] else data
        out = images[p.side].copy()
        aperture, trim = mask(p)
        np.copyto(out, images[1 - p.side], where=aperture[:, :, None])
        facade(out, p)
        out[trim] = (255, 247, 178) if p.side else (101, 255, 240)
        return pg.image.frombuffer(out.tobytes(), (W, H), "RGB")

    def close(self):
        for conn, f in self.links.values():
            f.close()
            conn.close()
        for proc in self.children:
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait()


def play(session, frame_limit=None):
    window = pg.display.set_mode((1152, 648))
    pg.display.set_caption("RELAY    /    Sol + Lune")
    clock = pg.time.Clock()
    font = pg.font.Font(None, 26)
    p = Player()
    start = time.monotonic()
    while True:
        dt = min(clock.tick(60) / 1000, 0.08)
        for e in pg.event.get():
            if e.type == pg.QUIT or (e.type == pg.KEYDOWN and e.key == pg.K_ESCAPE):
                return
            if e.type == pg.KEYDOWN and e.key == pg.K_r:
                p = Player()
            if e.type == pg.MOUSEMOTION and e.buttons[0]:
                p.yaw += e.rel[0] * 0.005
        keys = pg.key.get_pressed()
        p.yaw += 2.1 * dt * (keys[pg.K_RIGHT] - keys[pg.K_LEFT])
        f = keys[pg.K_w] - keys[pg.K_s]
        r = keys[pg.K_d] - keys[pg.K_a]
        speed = 3.8 / max(1, math.hypot(f, r))
        c, s = math.cos(p.yaw), math.sin(p.yaw)
        p.vx, p.vz = speed * (r * c + f * s), speed * (r * s - f * c)
        p.move(dt)
        surf = session.frame(p, time.monotonic() - start)
        pg.transform.scale(surf.convert(window), window.get_size(), window)
        label = ADAPTERS[p.side]["title"]
        score = sum(session.scores)
        for pos, text in [
            ((22, 22), label),
            (
                (22, 605),
                "WASD   Move      Arrows / drag   Turn      R   Recenter      Esc   Exit",
            ),
            (
                (940, 22),
                f"  SHARDS   {score} / 6  " if score < 6 else "  LINK COMPLETE  ",
            ),
        ]:
            window.blit(font.render(" " + text + " ", True, "#f1ffff", "#14203a"), pos)
        pg.display.flip()
        if frame_limit and session.serial >= frame_limit:
            return


def check(session):
    play(session, 8)
    p = Player()
    for i in range(4):
        image = session.frame(p, i * 0.25)
    pg.image.save(image, "sol.png")
    p.x = 0.5
    p.yaw = -0.17
    pg.image.save(session.frame(p, 0.9), "angle.png")
    p = Player()
    p.vz = -4
    for i in range(26):
        p.move(0.1)
        image = session.frame(p, 1 + i * 0.1)
    assert p.side == 1 and session.scores == [0, 1], session.scores
    p.yaw = 0
    p.vz = -4
    for i in range(33):
        p.move(0.1)
        image = session.frame(p, 4 + i * 0.1)
        if i == 4:
            pg.image.save(image, "lune.png")
    assert p.side == 0 and session.scores == [1, 1], session.scores
    for side in (0, 1):
        for x in (0, -1.8, 1.8):
            session.frame(Player(x, (6 if side else 7) + abs(x), side=side), 10.0)
    if session.scores != [3, 3]:
        raise AssertionError(session.scores)
    print(
        "PASS",
        session.serial,
        "paired frames, two crossings, persistent scores",
        session.scores,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--godot", default=os.getenv("GODOT", "godot"))
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    session = Session()
    try:
        session.launch(args.godot)
        pg.display.init()
        pg.font.init()
        (check if args.check else play)(session)
    finally:
        session.close()
        pg.quit()
```

### moon.py

```python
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
```

### sun/project.godot

```ini
config_version=5
[application]
config/name="Relay | Sol"
[display]
window/size/viewport_width=640
window/size/viewport_height=360
window/vsync/vsync_mode=0
window/size/resizable=false
[rendering]
renderer/rendering_method="gl_compatibility"
```

### sun/world.gd

```gdscript
extends SceneTree
var peer = StreamPeerTCP.new()
var camera = Camera3D.new()
var gems = []
var spinning = []
var score = 0
var ready_to_render = true
var buffer := ""
var serial = 0

func box(pos, size, tint):
    var obj = MeshInstance3D.new()
    obj.mesh = BoxMesh.new()
    obj.mesh.size = size
    var mat = StandardMaterial3D.new()
    mat.albedo_color = Color(tint)
    obj.material_override = mat
    root.add_child(obj)
    obj.position = pos
    return obj

func _initialize():
    var args = OS.get_cmdline_user_args()
    peer.connect_to_host("127.0.0.1", int(args[0]))
    RenderingServer.set_default_clear_color(Color("ffcc99"))
    camera.fov = 60
    camera.near = 0.025
    root.add_child(camera)
    var light = DirectionalLight3D.new()
    light.rotation_degrees = Vector3(-55, -35, 0)
    light.light_energy = 1.45
    root.add_child(light)
    var env = Environment.new()
    env.background_mode = Environment.BG_COLOR
    env.background_color = Color("ffd2a0")
    env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
    env.ambient_light_color = Color("ffd8d2")
    env.ambient_light_energy = 0.59
    camera.environment = env
    box(Vector3(0,-0.15,15),Vector3(60,0.28,30),"c45743")
    for x in range(-3,4):
        for z in range(12):
            box(Vector3(x,0,z+0.5),Vector3(.974,.02,.974),"ffe2ab" if abs(x)<2 else "e29768")
    for side in [-1,1]:
        for i in range(6):
            var p = Vector3(4*side,0,1+i*2)
            box(p+Vector3.UP*1.9,Vector3(.58,3.8,.58),"ae433d")
            for h in [.22,3.6]:
                box(p+Vector3.UP*h,Vector3(.94,.42,.94),"ffb657")
            box(p+Vector3.UP*4.1,Vector3(.92,.4,2),"742d49")
            var peak = box(Vector3(side*(8+i*2),.4,6+i*3),Vector3(5,5+i,5),"da7060")
            peak.rotation.z = .7
    for i in range(4):
        var ob = box(Vector3(0,3,15),Vector3(4.0-i,4.0-i,.24),"ffb845" if i%2==0 else "9b354d")
        spinning.append(ob)
    for x in [-1.8,0,1.8]:
        var gem=box(Vector3(x,1,7+abs(x)),Vector3.ONE*.48,"00f6d8")
        gems.append(gem)
    call_deferred("hello")

func hello():
    while peer.get_status()==StreamPeerTCP.STATUS_CONNECTING:
        peer.poll()
        await process_frame
    peer.set_no_delay(true)
    peer.put_data(("sun "+OS.get_cmdline_user_args()[1]+"\n").to_utf8_buffer())

func _process(_dt):
    peer.poll()
    if peer.get_status() in [StreamPeerTCP.STATUS_NONE,StreamPeerTCP.STATUS_ERROR]:
        quit()
        return false
    if not ready_to_render or peer.get_available_bytes()==0:
        return false
    buffer+=peer.get_utf8_string(peer.get_available_bytes())
    if not buffer.ends_with("\n"):
        return false
    var req=JSON.parse_string(buffer)
    buffer=""
    serial=int(req.id)
    camera.position=Vector3(req.x,1.6,req.z)
    camera.rotation.y=-req.yaw
    for i in range(spinning.size()):
        spinning[i].rotation.z=req.t*.32 + i*.38
        spinning[i].position.z=15-i*.26
    for gem in gems:
        gem.rotation=Vector3(.7,req.t*1.7,.7)
        gem.position.y=1.15+sin(req.t*2+gem.position.x)*.13
        if req.active and gem.visible and Vector2(req.x-gem.position.x,req.z-gem.position.z).length()<.8:
            gem.visible=false
            score+=1
    ready_to_render=false
    RenderingServer.frame_post_draw.connect(reply,CONNECT_ONE_SHOT)
    return false

func reply():
    var im=root.get_texture().get_image()
    im.convert(Image.FORMAT_RGB8)
    var data=im.get_data()
    peer.put_data(("%d %d %d\n"%[serial,score,data.size()]).to_utf8_buffer())
    peer.put_data(data)
    ready_to_render=true
```

### test_geometry.py

```python
import math, unittest
import numpy as np
from relay import Player, mask, U, V, HALF


class Geometry(unittest.TestCase):
    def test_blocked(self):
        p = Player(2, 0.1, vz=-4)
        p.move(0.1)
        self.assertEqual(p.side, 0)
        self.assertGreater(p.z, 0)

    def test_sweep(self):
        p = Player(1.7, 0.1, vx=-1, vz=-1)
        p.move(0.5)
        self.assertEqual(p.side, 0)

    def test_velocity(self):
        p = Player(0.5, 0.05, 0.23, vx=0.3, vz=-2)
        remote = p.view(1)
        p.move(0.05)
        self.assertEqual(p.side, 1)
        self.assertAlmostEqual(p.x, remote["x"] - 0.015)
        self.assertAlmostEqual(p.z, remote["z"] + 0.1)
        self.assertAlmostEqual(math.sin(p.yaw), math.sin(remote["yaw"]))
        self.assertEqual((p.vx, p.vz), (-0.3, 2))

    def test_back(self):
        self.assertFalse(mask(Player(yaw=math.pi))[0].any())

    def test_off_axis(self):
        for x, z, yaw in [(0.6, 3, 0.14), (-1, 2, -0.64), (0, 4, 0), (0.2, 0.05, 1.25)]:
            p = Player(x, z, yaw)
            a, _ = mask(p)
            # Independent ray test in the destination frame.
            q = p.view(1)
            forward = -np.cos(q["yaw"]) + U * np.sin(q["yaw"])
            d = -q["z"] / np.where(forward == 0, 1, forward)
            world_x = q["x"] + d * (np.sin(q["yaw"]) + U * np.cos(q["yaw"]))
            world_y = 1.6 + V[:, None] * d
            expected = (
                (d > 0) & (abs(world_x) < HALF) & (world_y >= 0) & (world_y < 3.5)
            )
            np.testing.assert_array_equal(a, expected)


if __name__ == "__main__":
    unittest.main()
```
