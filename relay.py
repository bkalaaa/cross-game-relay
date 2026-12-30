"""Relay v0.1 + Phase 1 — host, traversal, RGB compositor, supervision & benchmarking."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import platform
import secrets
import selectors
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pygame as pg

from supervision import ProcessSupervisor, SocketBuffer

ROOT = Path(__file__).resolve().parent
ADAPTERS = json.loads((ROOT / "adapters.json").read_text(encoding="utf-8"))
W, H = 640, 360
F = H / 2 / math.tan(math.pi / 6)
HALF = 1.65
U = (np.arange(W) + 0.5 - W / 2) / F
V = (H / 2 - np.arange(H) - 0.5) / F

BENCH_COLUMNS = [
    "run_id",
    "segment",
    "resolution",
    "renderer_kind",
    "frame_id",
    "is_warmup",
    "side",
    "aperture_px",
    "aperture_frac",
    "dispatch_ms",
    "sun_render_ms",
    "sun_readback_ms",
    "sun_convert_ms",
    "sun_ipc_send_ms",
    "moon_render_ms",
    "moon_readback_ms",
    "moon_convert_ms",
    "moon_ipc_send_ms",
    "host_wait_first_ms",
    "host_wait_second_ms",
    "ipc_overhead_ms",
    "straggler_id",
    "bytes_rx_total",
    "flip_ms",
    "mask_ms",
    "copy_blend_ms",
    "facade_trim_ms",
    "upload_scale_ms",
    "present_ms",
    "e2e_frame_ms",
    "notes",
]

_SW_KEYWORDS = ("llvmpipe", "softpipe", "swrast", "swiftshader", "basic render", "warp", "gdi generic")


def make_grid(width: int, height: int) -> tuple[float, np.ndarray, np.ndarray]:
    f = height / 2 / math.tan(math.pi / 6)
    u = (np.arange(width) + 0.5 - width / 2) / f
    v = (height / 2 - np.arange(height) - 0.5) / f
    return f, u, v


@dataclass
class Player:
    x: float = 0.0
    z: float = 4.3
    yaw: float = 0.0
    side: int = 0
    vx: float = 0.0
    vz: float = 0.0

    def view(self, side: int) -> dict[str, Any]:
        if side == self.side:
            return dict(x=self.x, z=self.z, yaw=self.yaw, active=True)
        return dict(x=-self.x, z=-self.z, yaw=self.yaw + math.pi, active=False)

    def move(self, dt: float) -> None:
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


def mask(p: Player, u: np.ndarray = U, v: np.ndarray = V) -> tuple[np.ndarray, np.ndarray]:
    # Intersect unnormalised world rays with the local z=0 plane.
    c, s = math.cos(p.yaw), math.sin(p.yaw)
    forward = c - u * s
    distance = p.z / np.maximum(forward, 1e-9)
    hit_x = p.x + distance * (s + u * c)
    inside = (forward > 0) & (abs(hit_x) < HALF)
    hit_y = 1.6 + v[:, None] * distance
    aperture = inside & (hit_y >= 0) & (hit_y < 3.5)
    trim = (
        (forward > 0)
        & (abs(hit_x) < HALF + 0.12)
        & (hit_y >= 0)
        & (hit_y < 3.62)
        & ~aperture
    )
    return aperture, trim


def facade(out: np.ndarray, p: Player, u: np.ndarray = U, v: np.ndarray = V) -> None:
    # Inset ribs around the aperture, on the plane shared by both scenes.
    c, s = math.cos(p.yaw), math.sin(p.yaw)
    ray = c - u * s
    d = p.z / np.maximum(ray, 1e-9)
    x = abs(p.x + d * (s + u * c))
    y = 1.6 + v[:, None] * d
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


def _is_software_renderer(text: str) -> bool:
    low = text.lower()
    return any(k in low for k in _SW_KEYWORDS)


def detect_renderer_kind(out_dir: Path | None, override: str = "auto") -> tuple[str, dict[str, Any]]:
    if override in ("hardware", "software", "mixed"):
        return override, {}
    meta_by_id: dict[str, Any] = {}
    if out_dir is None:
        return "software" if os.getenv("LIBGL_ALWAYS_SOFTWARE") == "1" else "hardware", meta_by_id
    flags: list[bool] = []
    for cfg in ADAPTERS:
        aid = cfg["id"]
        p = out_dir / f"env_{aid}.json"
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                meta_by_id[aid] = data
                renderer_str = " ".join(
                    str(data.get(k, ""))
                    for k in ("video_adapter_name", "driver_renderer", "driver_vendor")
                )
                flags.append(_is_software_renderer(renderer_str))
            except Exception:
                pass
    if not flags:
        return ("software" if os.getenv("LIBGL_ALWAYS_SOFTWARE") == "1" else "hardware"), meta_by_id
    if all(flags):
        return "software", meta_by_id
    if not any(flags):
        return "hardware", meta_by_id
    return "mixed", meta_by_id


def write_host_metadata(out_dir: Path, width: int, height: int, godot: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    gpu_info: list[str] = []
    if sys.platform == "win32":
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_VideoController).Name"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            gpu_info = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        except Exception:
            pass
    nvidia_smi = ""
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0:
            nvidia_smi = res.stdout.strip()
    except Exception:
        pass
    try:
        import panda3d
        panda_ver = getattr(panda3d, "__version__", "unknown")
    except Exception:
        panda_ver = "unknown"
    meta = {
        "os": platform.platform(),
        "system": platform.system(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "numpy": np.__version__,
        "pygame": pg.version.ver,
        "panda3d": panda_ver,
        "godot_arg": godot,
        "width": width,
        "height": height,
        "display_adapters": gpu_info,
        "nvidia_smi": nvidia_smi,
    }
    (out_dir / "env_host.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")


class Session:
    def __init__(
        self,
        width: int = W,
        height: int = H,
        out_dir: Path | None = None,
        telemetry: bool = False,
        adapters: list[dict[str, Any]] | None = None,
    ) -> None:
        self.width = width
        self.height = height
        self.out_dir = out_dir.resolve() if out_dir is not None else None
        self.telemetry = telemetry
        self.adapters = adapters if adapters is not None else ADAPTERS
        _, self.u, self.v = make_grid(width, height)
        log_dir = (self.out_dir / "logs") if self.out_dir is not None else None
        self.supervisor = ProcessSupervisor(log_dir=log_dir)
        self.links: dict[int, SocketBuffer] = {}
        self.serial = 0
        self.scores = [0] * len(self.adapters)
        self.last_metrics: dict[str, Any] = {}

    def launch(self, godot: str, connect_timeout_s: float = 25.0) -> None:
        token = secrets.token_hex(12)
        try:
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                listener.settimeout(0.25)
                port = str(listener.getsockname()[1])
                base_args = [port, token, "--width", str(self.width), "--height", str(self.height)]
                for config in self.adapters:
                    cmd = [
                        part.format(godot=godot, root=ROOT, python=sys.executable)
                        for part in config["command"]
                    ]
                    extra = list(base_args)
                    if self.out_dir is not None:
                        abs_out = self.out_dir.resolve()
                        abs_out.mkdir(parents=True, exist_ok=True)
                        extra += ["--meta-out", str(abs_out / f"env_{config['id']}.json")]
                    self.supervisor.spawn(cmd + extra, adapter_id=config["id"])

                deadline = time.monotonic() + connect_timeout_s
                names = [a["id"] for a in self.adapters]
                while len(self.links) < len(self.adapters):
                    dead = self.supervisor.check_alive()
                    if dead is not None:
                        idx, rc = dead
                        raise RuntimeError(
                            f"Adapter '{self.adapters[idx]['id']}' exited early during launch with code {rc}"
                        )
                    if time.monotonic() > deadline:
                        raise TimeoutError(
                            f"Timed out after {connect_timeout_s}s waiting for adapters ({len(self.links)}/{len(self.adapters)} connected)"
                        )
                    try:
                        conn, _ = listener.accept()
                    except socket.timeout:
                        continue
                    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    sbuf = SocketBuffer(conn)
                    try:
                        hello_raw = sbuf.read_line_blocking(timeout_s=5.0, max_len=160)
                        hello = hello_raw.decode("utf-8").split()
                    except Exception:
                        sbuf.close()
                        continue
                    if (
                        len(hello) != 2
                        or hello[0] not in names
                        or hello[1] != token
                        or names.index(hello[0]) in self.links
                    ):
                        sbuf.close()
                        continue
                    side = names.index(hello[0])
                    conn.setblocking(False)
                    self.links[side] = sbuf
        except BaseException:
            self.close()
            raise

    def _receive_all_frames(self, timeout_s: float = 10.0) -> tuple[dict[int, bytes], dict[int, dict[str, int]], float, float, str]:
        expected_bytes = self.width * self.height * 3
        pending: dict[int, dict[str, Any]] = {
            side: {"header_done": False, "size": expected_bytes, "telemetry": {}}
            for side in self.links
        }
        raw_frames: dict[int, bytes] = {}
        adapter_tel: dict[int, dict[str, int]] = {}
        t_start = time.perf_counter_ns()
        t_first: int | None = None
        t_second: int | None = None
        straggler_side: int = 0

        sel = selectors.DefaultSelector()
        try:
            for side, sbuf in self.links.items():
                sel.register(sbuf.sock, selectors.EVENT_READ, data=side)

            deadline = time.monotonic() + timeout_s
            while len(raw_frames) < len(self.links):
                # First drain anything already buffered in bytearray before calling select()
                progressed = False
                for side in list(pending.keys()):
                    if side in raw_frames:
                        continue
                    sbuf = self.links[side]
                    st = pending[side]
                    if not st["header_done"]:
                        line = sbuf.try_read_line(max_len=256)
                        if line is not None:
                            parts = line.decode("utf-8").split()
                            if len(parts) not in (3, 7):
                                raise ValueError(f"Invalid header from side {side}: {line!r}")
                            seq, score, size = int(parts[0]), int(parts[1]), int(parts[2])
                            if seq != self.serial or size != expected_bytes:
                                raise ValueError(f"Header mismatch from side {side}: {line!r} (expected seq={self.serial}, size={expected_bytes})")
                            self.scores[side] = score
                            if len(parts) == 7:
                                st["telemetry"] = {
                                    "render_us": int(parts[3]),
                                    "readback_us": int(parts[4]),
                                    "convert_us": int(parts[5]),
                                    "ipc_send_us": int(parts[6]),
                                }
                            st["header_done"] = True
                            progressed = True
                    if st["header_done"]:
                        payload = sbuf.try_read_exact(expected_bytes)
                        if payload is not None:
                            now_ns = time.perf_counter_ns()
                            if t_first is None:
                                t_first = now_ns
                            else:
                                t_second = now_ns
                                straggler_side = side
                            raw_frames[side] = payload
                            adapter_tel[side] = st["telemetry"]
                            sel.unregister(sbuf.sock)
                            progressed = True

                if len(raw_frames) == len(self.links):
                    break
                if progressed:
                    continue

                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError(f"Timed out waiting for frame {self.serial} from adapters")
                events = sel.select(timeout=min(0.25, rem))
                if not events:
                    dead = self.supervisor.check_alive()
                    if dead is not None:
                        idx, rc = dead
                        raise RuntimeError(
                            f"Adapter '{self.adapters[idx]['id']}' crashed mid-session (rc={rc})"
                        )
                    continue
                for key, _ in events:
                    side = key.data
                    try:
                        n = self.links[side].recv_some(262144)
                    except (BlockingIOError, InterruptedError):
                        continue
                    if n == 0:
                        raise RuntimeError(f"Adapter {side} ({self.adapters[side]['id']}) disconnected")
        finally:
            sel.close()

        t_first_ns = t_first if t_first is not None else t_start
        t_second_ns = t_second if t_second is not None else t_first_ns
        host_wait_first_ms = (t_first_ns - t_start) / 1e6
        host_wait_second_ms = (t_second_ns - t_first_ns) / 1e6
        straggler_id = self.adapters[straggler_side]["id"]
        return raw_frames, adapter_tel, host_wait_first_ms, host_wait_second_ms, straggler_id

    def frame(self, p: Player, t: float) -> pg.Surface:
        t_frame_start = time.perf_counter_ns()
        self.serial += 1
        for side, sbuf in self.links.items():
            req = dict(id=self.serial, t=t, **p.view(side))
            if self.telemetry:
                req["telemetry"] = True
            sbuf.send_all((json.dumps(req) + "\n").encode("utf-8"))
        t_after_dispatch = time.perf_counter_ns()

        raw_frames, adapter_tel, wait_first_ms, wait_second_ms, straggler_id = self._receive_all_frames()
        t_after_recv = time.perf_counter_ns()

        images: dict[int, np.ndarray] = {}
        for side, raw in raw_frames.items():
            data = np.frombuffer(raw, np.uint8).reshape(self.height, self.width, 3)
            images[side] = data[::-1] if self.adapters[side]["bottom_up"] else data
        t_after_flip = time.perf_counter_ns()

        aperture, trim = mask(p, self.u, self.v)
        t_after_mask = time.perf_counter_ns()

        out = images[p.side].copy()
        np.copyto(out, images[1 - p.side], where=aperture[:, :, None])
        t_after_blend = time.perf_counter_ns()

        facade(out, p, self.u, self.v)
        out[trim] = (255, 247, 178) if p.side else (101, 255, 240)
        t_after_facade = time.perf_counter_ns()

        surf = pg.image.frombuffer(out.tobytes(), (self.width, self.height), "RGB")
        t_after_surf = time.perf_counter_ns()

        aperture_px = int(np.count_nonzero(aperture))
        tel_by_id = {self.adapters[side]["id"]: adapter_tel.get(side, {}) for side in self.links}
        sun_t = tel_by_id.get("sun", {})
        moon_t = tel_by_id.get("moon", {})
        sun_total_ms = (sun_t.get("render_us", 0) + sun_t.get("readback_us", 0) + sun_t.get("convert_us", 0) + sun_t.get("ipc_send_us", 0)) / 1000.0
        moon_total_ms = (moon_t.get("render_us", 0) + moon_t.get("readback_us", 0) + moon_t.get("convert_us", 0) + moon_t.get("ipc_send_us", 0)) / 1000.0
        max_adapter_ms = max(sun_total_ms, moon_total_ms)
        total_wait_ms = wait_first_ms + wait_second_ms

        self.last_metrics = {
            "frame_id": self.serial,
            "side": p.side,
            "aperture_px": aperture_px,
            "aperture_frac": aperture_px / float(self.width * self.height),
            "dispatch_ms": (t_after_dispatch - t_frame_start) / 1e6,
            "sun_render_ms": sun_t.get("render_us", 0) / 1000.0,
            "sun_readback_ms": sun_t.get("readback_us", 0) / 1000.0,
            "sun_convert_ms": sun_t.get("convert_us", 0) / 1000.0,
            "sun_ipc_send_ms": sun_t.get("ipc_send_us", 0) / 1000.0,
            "moon_render_ms": moon_t.get("render_us", 0) / 1000.0,
            "moon_readback_ms": moon_t.get("readback_us", 0) / 1000.0,
            "moon_convert_ms": moon_t.get("convert_us", 0) / 1000.0,
            "moon_ipc_send_ms": moon_t.get("ipc_send_us", 0) / 1000.0,
            "host_wait_first_ms": wait_first_ms,
            "host_wait_second_ms": wait_second_ms,
            "ipc_overhead_ms": max(0.0, total_wait_ms - max_adapter_ms),
            "straggler_id": straggler_id,
            "bytes_rx_total": sum(len(b) for b in raw_frames.values()),
            "flip_ms": (t_after_flip - t_after_recv) / 1e6,
            "mask_ms": (t_after_mask - t_after_flip) / 1e6,
            "copy_blend_ms": (t_after_blend - t_after_mask) / 1e6,
            "facade_trim_ms": (t_after_facade - t_after_blend) / 1e6,
            "surf_ms": (t_after_surf - t_after_facade) / 1e6,
            "t_frame_start_ns": t_frame_start,
        }
        return surf

    def close(self) -> None:
        for sbuf in self.links.values():
            sbuf.close()
        self.links.clear()
        self.supervisor.close()


def play(session: Session, frame_limit: int | None = None) -> None:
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
        label = session.adapters[p.side]["title"]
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


def check(session: Session, out_dir: Path | None = None) -> None:
    save_root = out_dir if out_dir is not None else Path(".")
    save_root.mkdir(parents=True, exist_ok=True)
    play(session, 8)
    p = Player()
    for i in range(4):
        image = session.frame(p, i * 0.25)
    pg.image.save(image, str(save_root / "sol.png"))
    p.x = 0.5
    p.yaw = -0.17
    pg.image.save(session.frame(p, 0.9), str(save_root / "angle.png"))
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
            pg.image.save(image, str(save_root / "lune.png"))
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


def _bench_segment_poses(segment: str, count: int) -> list[Player]:
    poses: list[Player] = []
    if segment == "hidden":
        for i in range(count):
            frac = i / max(1, count - 1)
            x = -1.5 + 3.0 * frac
            poses.append(Player(x=x, z=4.3, yaw=math.pi, side=0))
    elif segment == "partial":
        pause_start = int(count * 0.75)
        for i in range(count):
            if i < pause_start:
                frac = i / max(1, pause_start - 1)
                x = -2.2 + (-0.4 - (-2.2)) * frac
                z = 6.0 + (2.2 - 6.0) * frac
                yaw = -0.45 + (0.25 - (-0.45)) * frac
                poses.append(Player(x=x, z=z, yaw=yaw, side=0))
            else:
                poses.append(Player(x=0.0, z=0.35, yaw=0.0, side=0))
    elif segment == "fullscreen":
        # Centered fullscreen view -> single forward crossing (without resetting vz)
        # -> 180 deg turn -> fullscreen hold on side=1 -> single return crossing.
        p = Player(x=0.0, z=0.45, yaw=0.0, side=0)
        hold1_end = max(1, int(count * 0.35))
        cross1_end = max(hold1_end + 1, int(count * 0.42))
        turn_end = max(cross1_end + 1, int(count * 0.52))
        hold2_end = max(turn_end + 1, int(count * 0.90))
        for i in range(count):
            if i < hold1_end:
                frac = i / max(1, hold1_end - 1) if hold1_end > 1 else 0.0
                p.z = 0.45 - 0.40 * frac
                p.yaw = 0.0
                p.vx, p.vz = 0.0, 0.0
            elif i < cross1_end:
                if i == hold1_end:
                    p.z = min(p.z, 0.05)
                    p.yaw = 0.0
                    p.vx, p.vz = 0.0, -3.8
                p.move(1.0 / 60.0)
            elif i < turn_end:
                frac = (i + 1 - cross1_end) / max(1, turn_end - cross1_end)
                p.yaw = math.pi * (1.0 - frac)
                p.vx, p.vz = 0.0, 0.0
            elif i < hold2_end:
                frac = (i - turn_end) / max(1, hold2_end - turn_end - 1) if (hold2_end - turn_end) > 1 else 0.0
                p.z = max(0.05, 0.45 - 0.40 * frac)
                p.yaw = 0.0
                p.vx, p.vz = 0.0, 0.0
            else:
                if i == hold2_end:
                    p.z = min(p.z, 0.05)
                    p.yaw = 0.0
                    p.vx, p.vz = 0.0, -3.8
                p.move(1.0 / 60.0)
            poses.append(Player(x=p.x, z=p.z, yaw=p.yaw, side=p.side))
    else:
        raise ValueError(f"Unknown segment: {segment}")
    return poses


def run_benchmark(args: argparse.Namespace) -> None:
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    write_host_metadata(out_dir, args.width, args.height, args.godot)

    runs = 1 if args.smoke else args.runs
    warmup_frames = 2 if args.smoke else args.warmup
    seg_frames = 10 if args.smoke else args.frames_per_segment
    resolution = f"{args.width}x{args.height}"
    csv_path = out_dir / "bench_frames.csv"

    pg.display.init()
    pg.font.init()
    window = pg.display.set_mode((1152, 648))
    pg.display.set_caption(f"RELAY BENCH ({resolution})")
    clock = pg.time.Clock()
    font = pg.font.Font(None, 24)

    rows: list[dict[str, Any]] = []
    detected_kind = args.renderer_kind

    try:
        for run_id in range(1, runs + 1):
            session = Session(
                width=args.width,
                height=args.height,
                out_dir=out_dir,
                telemetry=True,
            )
            try:
                session.launch(args.godot)
                detected_kind, _ = detect_renderer_kind(out_dir, override=args.renderer_kind)

                # Build full deterministic frame sequence: warmup + 3 regimes
                schedule: list[tuple[str, int, Player]] = []
                for i in range(warmup_frames):
                    schedule.append(("partial", 1, Player(x=0.0, z=4.3, yaw=0.0, side=0)))
                for seg in ("hidden", "partial", "fullscreen"):
                    for pose in _bench_segment_poses(seg, seg_frames):
                        schedule.append((seg, 0, pose))

                for idx, (segment, is_warmup, pose) in enumerate(schedule):
                    if not args.uncapped:
                        clock.tick(60)
                    for e in pg.event.get():
                        if e.type == pg.QUIT:
                            return

                    sim_t = idx / 60.0
                    surf = session.frame(pose, sim_t)
                    m = session.last_metrics

                    t_up_start = time.perf_counter_ns()
                    pg.transform.scale(surf.convert(window), window.get_size(), window)
                    t_up_end = time.perf_counter_ns()

                    t_pres_start = t_up_end
                    hud = f"RUN {run_id}/{runs}  {segment.upper()}  {resolution}  [{detected_kind}]"
                    window.blit(font.render(hud, True, "#f1ffff", "#14203a"), (16, 16))
                    pg.display.flip()
                    t_pres_end = time.perf_counter_ns()

                    upload_scale_ms = m["surf_ms"] + (t_up_end - t_up_start) / 1e6
                    present_ms = (t_pres_end - t_pres_start) / 1e6
                    e2e_frame_ms = (t_pres_end - m["t_frame_start_ns"]) / 1e6

                    rows.append(
                        {
                            "run_id": run_id,
                            "segment": segment,
                            "resolution": resolution,
                            "renderer_kind": detected_kind,
                            "frame_id": m["frame_id"],
                            "is_warmup": is_warmup,
                            "side": m["side"],
                            "aperture_px": m["aperture_px"],
                            "aperture_frac": f"{m['aperture_frac']:.6f}",
                            "dispatch_ms": f"{m['dispatch_ms']:.4f}",
                            "sun_render_ms": f"{m['sun_render_ms']:.4f}",
                            "sun_readback_ms": f"{m['sun_readback_ms']:.4f}",
                            "sun_convert_ms": f"{m['sun_convert_ms']:.4f}",
                            "sun_ipc_send_ms": f"{m['sun_ipc_send_ms']:.4f}",
                            "moon_render_ms": f"{m['moon_render_ms']:.4f}",
                            "moon_readback_ms": f"{m['moon_readback_ms']:.4f}",
                            "moon_convert_ms": f"{m['moon_convert_ms']:.4f}",
                            "moon_ipc_send_ms": f"{m['moon_ipc_send_ms']:.4f}",
                            "host_wait_first_ms": f"{m['host_wait_first_ms']:.4f}",
                            "host_wait_second_ms": f"{m['host_wait_second_ms']:.4f}",
                            "ipc_overhead_ms": f"{m['ipc_overhead_ms']:.4f}",
                            "straggler_id": m["straggler_id"],
                            "bytes_rx_total": m["bytes_rx_total"],
                            "flip_ms": f"{m['flip_ms']:.4f}",
                            "mask_ms": f"{m['mask_ms']:.4f}",
                            "copy_blend_ms": f"{m['copy_blend_ms']:.4f}",
                            "facade_trim_ms": f"{m['facade_trim_ms']:.4f}",
                            "upload_scale_ms": f"{upload_scale_ms:.4f}",
                            "present_ms": f"{present_ms:.4f}",
                            "e2e_frame_ms": f"{e2e_frame_ms:.4f}",
                            "notes": "uncapped" if args.uncapped else "",
                        }
                    )
            finally:
                session.close()
    finally:
        pg.quit()

    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=BENCH_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    print(
        f"BENCH DONE: wrote {len(rows)} rows ({runs} run(s), {resolution}, renderer_kind={detected_kind}) to {csv_path}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Relay — Cross-game portal runtime")
    parser.add_argument("--godot", default=os.getenv("GODOT", "godot"))
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--bench", action="store_true")
    parser.add_argument("--smoke", action="store_true", help="Short 10-frame-per-segment CI benchmark smoke run")
    parser.add_argument("--uncapped", action="store_true", help="Skip 60 FPS cap during --bench")
    parser.add_argument("--telemetry", action="store_true", help="Enable v0.1+telemetry reply tokens")
    parser.add_argument("--width", type=int, default=W)
    parser.add_argument("--height", type=int, default=H)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--warmup", type=int, default=60)
    parser.add_argument("--frames-per-segment", type=int, default=120)
    parser.add_argument("--out-dir", default="")
    parser.add_argument("--renderer-kind", choices=["auto", "hardware", "software", "mixed"], default="auto")
    args = parser.parse_args()

    if args.bench:
        if not args.out_dir:
            args.out_dir = "artifacts/phase1"
        run_benchmark(args)
        return

    out_dir = Path(args.out_dir) if args.out_dir else None
    session = Session(
        width=args.width,
        height=args.height,
        out_dir=out_dir,
        telemetry=args.telemetry,
    )
    try:
        session.launch(args.godot)
        pg.display.init()
        pg.font.init()
        if args.check:
            check(session, out_dir=out_dir)
        else:
            play(session)
    finally:
        session.close()
        pg.quit()


if __name__ == "__main__":
    main()
