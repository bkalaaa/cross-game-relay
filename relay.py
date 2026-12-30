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
