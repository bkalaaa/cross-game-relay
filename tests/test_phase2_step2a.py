"""Phase 2 Step 2A tests: mixed-transport compositor, moon Win32GpuProducer, Session GPU round-trip, watchdog quarantine, auto-fallback, runner smoke, pure-ASCII & INV-02."""

from __future__ import annotations

import json
import math
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import moon
from relay.compositor.cpu_rgb import CpuRgbCompositor
from relay.compositor.gpu_compositor import GpuShaderCompositor, is_available as gpu_is_available
from relay.portal.geometry import Player
from relay.session.session import Session
from relay.transport.gpu_win32 import Win32SharedSurfaceChannel
from relay.transport.ring import SlotState
from tests.diff_frames import compare_arrays
from tests.verifier_stubs import (
    STUB_ADAPTERS,
    StubPresenter,
    StubVerifySession,
    assert_runner_guards_the_console,
    fake_process_metrics,
    follows,
    grows_by,
    load_root_cli,
    stub_label,
)

ROOT = Path(__file__).resolve().parent.parent
RELAY_PKG_DIR = ROOT / "relay"
VERIFY_TOOL = ROOT / "tools" / "verify_phase2_step2a_win32.py"


def _make_pattern_pair(width: int = 160, height: int = 90) -> tuple[np.ndarray, np.ndarray]:
    xs = np.linspace(0, 255, width, dtype=np.uint8)
    ys = np.linspace(0, 255, height, dtype=np.uint8)
    gx = np.broadcast_to(xs[None, :], (height, width))
    gy = np.broadcast_to(ys[:, None], (height, width))
    img0 = np.ascontiguousarray(np.stack([gx, gy, 255 - gx], axis=-1))
    img1 = np.ascontiguousarray(np.stack([255 - gy, gx, gy], axis=-1))
    img0[:8, :, :] = (255, 40, 20)
    img0[-8:, :, :] = (20, 220, 255)
    img1[:8, :, :] = (40, 255, 60)
    img1[-8:, :, :] = (250, 20, 230)
    return img0, img1


class _FakeD3D12Ring:
    """Test double implementing the D3D12SharedRing contract with single-close tracking."""

    def __init__(
        self,
        width: int,
        height: int,
        slot_count: int = 3,
        *,
        adapter_luid: str = "0x00000000_0x00014a3c",
        frame_timeout_ms: float = 100.0,
        fence_ready: bool = True,
        closed_host_handles: list[int] | None = None,
        dup_counter: list[int] | None = None,
    ) -> None:
        self.width = int(width)
        self.height = int(height)
        self.slot_count = int(slot_count)
        self.adapter_luid = adapter_luid
        self.frame_timeout_ms = float(frame_timeout_ms)
        self.allocation_size_bytes = max(width * height * 4, 65536)
        self.slot_handles = [0x1001, 0x1002, 0x1003][:slot_count]
        self.fence_handle = 0x1010
        self.fence_ready = fence_ready
        self._closed_host_handles = closed_host_handles if closed_host_handles is not None else []
        self._dup_counter = dup_counter if dup_counter is not None else [0x2000]
        self._closed = False
        self.wait_calls: list[tuple[int, float]] = []
        self.channel_ref: Win32SharedSurfaceChannel | None = None

    def _close_owned_handle(self, handle: int) -> None:
        h = int(handle)
        if not h:
            return
        owned = False
        if h in self.slot_handles:
            self.slot_handles.remove(h)
            owned = True
        elif self.fence_handle == h:
            self.fence_handle = 0
            owned = True
        if owned:
            self._closed_host_handles.append(h)

    def _dup_handle(self, source_handle: int, child_pid: int) -> int:
        assert source_handle > 0 and child_pid > 0
        self._dup_counter[0] += 1
        return self._dup_counter[0]

    def to_win32_channel(self, surface_id: str, origin: str = "top_left") -> Win32SharedSurfaceChannel:
        ch = Win32SharedSurfaceChannel(
            surface_id=surface_id,
            width=self.width,
            height=self.height,
            adapter_luid=self.adapter_luid,
            source_handles=list(self.slot_handles),
            fence_handle=self.fence_handle,
            slot_count=self.slot_count,
            origin=origin,
            allocation_size_bytes=self.allocation_size_bytes,
            stride_bytes=self.width * 4,
            dedicated_allocation=True,
            frame_timeout_ms=self.frame_timeout_ms,
            dup_fn=self._dup_handle,
            close_fn=self._close_owned_handle,
        )
        self.channel_ref = ch
        return ch

    def wait_fence_bounded(self, target_value: int, timeout_ms: float) -> bool:
        self.wait_calls.append((int(target_value), float(timeout_ms)))
        return bool(self.fence_ready)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for h in list(self.slot_handles):
            self._close_owned_handle(h)
        if self.fence_handle:
            self._close_owned_handle(self.fence_handle)


class _FakeHostGLRing:
    """Host GL ring double backed by real moderngl RGBA8 textures when ctx is provided."""

    def __init__(self, ctx: Any | None = None, rgba_data: bytes | None = None) -> None:
        self._ctx = ctx
        self._rgba_data = rgba_data
        self._gl_tex_objs: list[Any] = []
        self.textures: list[int] = []
        self.fbos: list[int] = []
        self.calls: list[tuple[Any, ...]] = []
        self.import_close_flags: list[bool] = []
        self._closed = False

    def import_from_surface_init(
        self,
        desc_dict: dict[str, Any],
        close_handles_after_import: bool = True,
    ) -> None:
        self.import_close_flags.append(bool(close_handles_after_import))
        slot_count = int(desc_dict["slot_count"])
        w = int(desc_dict["width"])
        h = int(desc_dict["height"])
        if self._ctx is not None:
            for _ in range(slot_count):
                data = self._rgba_data if self._rgba_data is not None else bytes(w * h * 4)
                tex = self._ctx.texture((w, h), 4, data=data, alignment=1)
                self._gl_tex_objs.append(tex)
                self.textures.append(int(tex.glo))
                self.fbos.append(0)
        else:
            self.textures = [500 + i for i in range(slot_count)]
            self.fbos = [600 + i for i in range(slot_count)]
        self.calls.append(("import", slot_count, close_handles_after_import))

    def wait_slot(self, slot: int, fence_value: int) -> None:
        self.calls.append(("wait_slot", int(slot), int(fence_value)))

    def signal_slot_and_flush(self, slot: int, fence_value: int) -> None:
        self.calls.append(("signal_slot_and_flush", int(slot), int(fence_value)))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for tex in self._gl_tex_objs:
            try:
                tex.release()
            except Exception:
                pass
        self._gl_tex_objs.clear()
        self.textures.clear()
        self.fbos.clear()
        self.calls.append(("close",))


class MixedTransportCompositorTests(unittest.TestCase):
    def test_mixed_cpu_and_external_gl_textures_match_cpu_ref(self) -> None:
        if not gpu_is_available():
            self.skipTest("moderngl standalone OpenGL 3.3+ context unavailable")

        w, h = 160, 90
        img0, img1 = _make_pattern_pair(w, h)
        # Store img1 bottom-up in the external GL texture to exercise GPU flip parity.
        img1_bu = np.ascontiguousarray(img1[::-1])
        cpu = CpuRgbCompositor(width=w, height=h)
        player = Player(x=0.35, z=3.4, yaw=-0.18, side=0)
        ref, cpu_stats = cpu.composite({0: img0, 1: img1}, player)

        with GpuShaderCompositor(width=w, height=h) as gpu:
            with gpu._ctx:
                tex0 = gpu._ctx.texture((w, h), 3, data=img0.tobytes(), alignment=1)
                tex1_bu = gpu._ctx.texture((w, h), 3, data=img1_bu.tobytes(), alignment=1)
            try:
                # Active CPU + Remote EXT (bottom_left)
                got_cpu_ext = gpu.composite_external_gl_textures(
                    {1: tex1_bu.glo},
                    player,
                    bottom_up_by_side={0: False, 1: True},
                    cpu_images={0: img0},
                )
                # Active EXT + Remote CPU
                got_ext_cpu = gpu.composite_external_gl_textures(
                    {0: tex0.glo},
                    player,
                    bottom_up_by_side={0: False, 1: False},
                    cpu_images={1: img1},
                )
                # Both EXT
                got_ext_ext = gpu.composite_external_gl_textures(
                    {0: tex0.glo, 1: tex1_bu.glo},
                    player,
                    bottom_up_by_side={0: False, 1: True},
                )
            finally:
                with gpu._ctx:
                    tex0.release()
                    tex1_bu.release()

            for label, got in (
                ("cpu+ext", got_cpu_ext),
                ("ext+cpu", got_ext_cpu),
                ("ext+ext", got_ext_ext),
            ):
                self.assertEqual(got.shape, ref.shape, label)
                self.assertEqual(gpu.last_stats["aperture_px"], cpu_stats["aperture_px"], label)
                metrics = compare_arrays(ref, got)
                self.assertTrue(metrics["passed"], f"{label}: {metrics}")

    def test_mixed_transport_with_depth_occlusion(self) -> None:
        if not gpu_is_available():
            self.skipTest("moderngl standalone OpenGL 3.3+ context unavailable")

        w, h = 160, 90
        img0, img1 = _make_pattern_pair(w, h)
        z_local = np.full((h, w), 10.0, dtype=np.float32)
        z_local[:, : w // 2] = 0.5  # Occludes left half of portal aperture.
        player = Player(x=0.0, z=3.0, yaw=0.0, side=0)

        cpu = CpuRgbCompositor(width=w, height=h)
        ref, cpu_stats = cpu.composite({0: img0, 1: img1}, player, z_local_m=z_local)

        with GpuShaderCompositor(width=w, height=h) as gpu:
            with gpu._ctx:
                tex1 = gpu._ctx.texture((w, h), 3, data=img1.tobytes(), alignment=1)
            try:
                got = gpu.composite_external_gl_textures(
                    {1: tex1.glo},
                    player,
                    cpu_images={0: img0},
                    z_local_m=z_local,
                )
            finally:
                with gpu._ctx:
                    tex1.release()

            self.assertEqual(gpu.last_stats["aperture_px"], cpu_stats["aperture_px"])
            metrics = compare_arrays(ref, got)
            self.assertTrue(metrics["passed"], str(metrics))


class MoonGpuProducerTests(unittest.TestCase):
    def test_probe_win32_gl_interop_gates(self) -> None:
        class _FakeGsg:
            def __init__(self, supported: set[str]) -> None:
                self.supported = supported

            def hasExtension(self, name: str) -> bool:
                return name in self.supported

        all_exts = set(moon.REQUIRED_WIN32_GL_INTEROP_EXTS)

        ok_linux, _ = moon.probe_win32_gl_interop(
            _FakeGsg(all_exts), platform_name="linux", env={}, proc_resolver=lambda: None
        )
        self.assertFalse(ok_linux)

        ok_forced, _ = moon.probe_win32_gl_interop(
            _FakeGsg(all_exts),
            platform_name="win32",
            env={"RELAY_FORCE_CPU": "1"},
            proc_resolver=lambda: None,
        )
        self.assertFalse(ok_forced)

        ok_missing, ext_map = moon.probe_win32_gl_interop(
            _FakeGsg(all_exts - {"GL_EXT_semaphore_win32"}),
            platform_name="win32",
            env={},
            proc_resolver=lambda: None,
        )
        self.assertFalse(ok_missing)
        self.assertFalse(ext_map["GL_EXT_semaphore_win32"])

        def _boom() -> None:
            raise RuntimeError("GDI Generic GL 1.1")

        ok_proc_fail, _ = moon.probe_win32_gl_interop(
            _FakeGsg(all_exts), platform_name="win32", env={}, proc_resolver=_boom
        )
        self.assertFalse(ok_proc_fail)

        ok_win, ext_map_ok = moon.probe_win32_gl_interop(
            _FakeGsg(all_exts), platform_name="win32", env={}, proc_resolver=lambda: None
        )
        self.assertTrue(ok_win)
        self.assertTrue(all(ext_map_ok.values()))

    def test_gpu_producer_strict_ordering_surface_ack_and_teardown(self) -> None:
        events: list[tuple[Any, ...]] = []

        class _MockRing:
            def __init__(self, fail_import: bool = False) -> None:
                self.fail_import = fail_import
                self.closed = False

            def import_from_surface_init(
                self, desc: dict[str, Any], close_handles_after_import: bool = True
            ) -> None:
                events.append(("import", desc["surface_id"], close_handles_after_import))
                if self.fail_import:
                    raise RuntimeError("import failed")

            def wait_slot(self, slot: int, fence_value: int) -> None:
                events.append(("wait_slot", slot, fence_value))

            def blit_from_fbo(self, src_fbo: int, slot: int, width: int, height: int) -> None:
                events.append(("blit_from_fbo", src_fbo, slot, width, height))

            def signal_slot_and_flush(self, slot: int, fence_value: int) -> None:
                events.append(("signal_slot_and_flush", slot, fence_value))

            def close(self) -> None:
                self.closed = True
                events.append(("close",))

        surface_init = {
            "type": "surface_init",
            "surface_id": "obs_color",
            "slot_count": 3,
            "width": 64,
            "height": 36,
        }

        # Failure returns surface_ack(ok=False, error=...) and cleans up.
        bad_ring = _MockRing(fail_import=True)
        bad_prod = moon.Win32GpuProducer(ring_factory=lambda: bad_ring)
        bad_ack = bad_prod.handle_surface_init(surface_init)
        self.assertEqual(bad_ack["type"], "surface_ack")
        self.assertFalse(bad_ack["ok"])
        self.assertIn("import failed", bad_ack["error"])
        self.assertFalse(bad_prod.active)
        self.assertTrue(bad_ring.closed)

        # Success path: verify strict ordering blit -> signal_slot_and_flush -> send(frame_resp).
        events.clear()
        good_ring = _MockRing()
        prod = moon.Win32GpuProducer(ring_factory=lambda: good_ring)
        ack = prod.handle_surface_init(surface_init)
        self.assertEqual(ack, {"type": "surface_ack", "surface_id": "obs_color", "ok": True})
        self.assertTrue(prod.active)

        sent_frames: list[dict[str, Any]] = []
        events.clear()
        resp = prod.produce_and_commit(
            frame_id=1,
            slot=0,
            src_fbo=42,
            width=64,
            height=36,
            hud_kv={"score": 2},
            barcode_fn=lambda s, fid, w, h: events.append(("barcode", s, fid, w, h)),
            after_flush_fn=lambda: events.append(("after_flush",)),
            send_fn=lambda r: (events.append(("send_frame_resp", r["frame_id"])), sent_frames.append(r)),
        )
        self.assertEqual(
            events,
            [
                ("blit_from_fbo", 42, 0, 64, 36),
                ("barcode", 0, 1, 64, 36),
                ("signal_slot_and_flush", 0, 1),
                ("after_flush",),
                ("send_frame_resp", 1),
            ],
        )
        self.assertEqual(resp["transport"], "gpu_win32_nt")
        self.assertEqual(resp["surface_id"], "obs_color")
        self.assertEqual(resp["surface_slot"], 0)
        self.assertEqual(resp["fence_value"], 1)
        self.assertNotIn("inline_planes", resp)

        # slot_release waits immediately by default and prevents redundant double-wait.
        events.clear()
        prod.handle_slot_release(
            {"type": "slot_release", "surface_id": "obs_color", "slot": 0, "release_fence_value": 2}
        )
        self.assertEqual(events, [("wait_slot", 0, 2)])

        events.clear()
        resp2 = prod.produce_and_commit(
            frame_id=2,
            slot=0,
            src_fbo=42,
            width=64,
            height=36,
            hud_kv={"score": 2},
            send_fn=lambda r: events.append(("send_frame_resp", r["frame_id"])),
        )
        self.assertEqual(resp2["fence_value"], 3)
        self.assertEqual(
            events,
            [
                ("blit_from_fbo", 42, 0, 64, 36),
                ("signal_slot_and_flush", 0, 3),
                ("send_frame_resp", 2),
            ],
        )

        # Deferred wait executes inside produce_and_commit right before blit.
        events.clear()
        prod.handle_slot_release(
            {"type": "slot_release", "surface_id": "obs_color", "slot": 1, "release_fence_value": 4},
            defer_slot_wait=True,
        )
        self.assertEqual(events, [])
        resp3 = prod.produce_and_commit(
            frame_id=3,
            slot=1,
            src_fbo=42,
            width=64,
            height=36,
            hud_kv={"score": 2},
            send_fn=lambda r: events.append(("send_frame_resp", r["frame_id"])),
        )
        self.assertEqual(resp3["fence_value"], 5)
        self.assertEqual(
            events,
            [
                ("wait_slot", 1, 4),
                ("blit_from_fbo", 42, 1, 64, 36),
                ("signal_slot_and_flush", 1, 5),
                ("send_frame_resp", 3),
            ],
        )

        events.clear()
        prod.handle_surface_teardown({"type": "surface_teardown", "surface_id": "obs_color"})
        self.assertFalse(prod.active)
        self.assertTrue(good_ring.closed)
        self.assertEqual(events, [("close",)])


_MOCK_ADAPTER_SCRIPT = r"""
import json, os, socket, struct, sys
from pathlib import Path

repo_root = sys.argv[1]
mode = sys.argv[2]
record_path = Path(sys.argv[3])
sys.path.insert(0, repo_root)
import moon

port = int(sys.argv[sys.argv.index("--port") + 1])
width = int(sys.argv[sys.argv.index("--width") + 1])
height = int(sys.argv[sys.argv.index("--height") + 1])
adapter_id = os.environ["RELAY_ADAPTER_ID"]
token = os.environ["RELAY_AUTH_TOKEN"]
rgb_len = width * height * 3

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
    if jb is None:
        return None
    return json.loads(jb.decode("utf-8"))

trace = []
closed_handles = []
releases = []
hello_ack_seen = {}

class _FakeChildRing:
    def import_from_surface_init(self, desc, close_handles_after_import=True):
        trace.append(["import", desc["surface_id"], close_handles_after_import])
        if mode == "fail_ack":
            raise RuntimeError("mock child import failure")
        if close_handles_after_import:
            for s in desc["slots"]:
                closed_handles.append(int(s["handle"], 0))
            closed_handles.append(int(desc["sync"]["fence_handle"], 0))
    def wait_slot(self, slot, fence_value):
        trace.append(["wait_slot", int(slot), int(fence_value)])
    def blit_from_fbo(self, src_fbo, slot, width, height):
        trace.append(["blit_from_fbo", int(src_fbo), int(slot), int(width), int(height)])
    def signal_slot_and_flush(self, slot, fence_value):
        trace.append(["signal_slot_and_flush", int(slot), int(fence_value)])
    def close(self):
        trace.append(["close"])

gpu_producer = moon.Win32GpuProducer(ring_factory=lambda: _FakeChildRing())
is_gpu_cap = mode in ("gpu", "fail_ack", "kill_on_frame2", "stall_fence")
caps = {
    "transports": ["gpu_win32_nt", "cpu_rgb8_tcp"] if is_gpu_cap else ["cpu_rgb8_tcp"],
    "sync_kinds": ["d3d12_fence"] if is_gpu_cap else [],
    "origin": "bottom_left" if is_gpu_cap else "top_left",
    "colorspace": "srgb_encoded_unorm",
    "control_mode": "host_locomotion",
    "platforms": ["windows", "linux"],
}

def solid_rgb(r, g, b):
    return bytes([r, g, b]) * (width * height)

sock = socket.create_connection(("127.0.0.1", port), timeout=5.0)
try:
    send_frame(sock, {
        "type": "hello",
        "protocol_version": "0.2.0",
        "adapter_id": adapter_id,
        "token": token,
        "pid": os.getpid(),
        "engine": {"name": "mock_step2a", "version": "1.0"},
        "capabilities": caps,
        "theme": {"title": adapter_id},
    })
    ack = recv_frame(sock)
    hello_ack_seen.update(ack or {})
    if not ack or not ack.get("accepted"):
        sys.exit(0)
    while True:
        msg = recv_frame(sock)
        if msg is None:
            break
        mt = msg.get("type")
        if mt == "shutdown":
            break
        if mt == "surface_init":
            sack = gpu_producer.handle_surface_init(msg)
            send_frame(sock, sack)
            continue
        if mt == "slot_release":
            releases.append(msg)
            gpu_producer.handle_slot_release(msg)
            continue
        if mt == "surface_teardown":
            gpu_producer.handle_surface_teardown(msg)
            continue
        if mt == "frame_req":
            fid = int(msg["frame_id"])
            if mode == "kill_on_frame2" and fid == 2:
                break
            if gpu_producer.active and "surface_slot" in msg:
                gpu_producer.produce_and_commit(
                    frame_id=fid,
                    slot=int(msg["surface_slot"]),
                    src_fbo=17,
                    width=width,
                    height=height,
                    hud_kv={"score": fid},
                    telemetry={"render_us": 500, "readback_us": 0, "convert_us": 0, "ipc_send_us": 10},
                    send_fn=lambda r: (trace.append(["send_frame_resp", r["frame_id"]]), send_frame(sock, r)),
                )
            else:
                rgb = solid_rgb(180, 70, 40) if adapter_id == "world_a" else solid_rgb(40, 120, 210)
                send_frame(sock, {
                    "type": "frame_resp",
                    "frame_id": fid,
                    "status": "ok",
                    "hud_kv": {"score": fid},
                    "events": [],
                    "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": rgb_len}],
                }, rgb)
finally:
    gpu_producer.close()
    record_path.write_text(
        json.dumps({
            "hello_ack": hello_ack_seen,
            "trace": trace,
            "closed_handles": closed_handles,
            "releases": releases,
        }),
        encoding="utf-8",
    )
    sock.close()
"""


class SessionStep2ARoundTripTests(unittest.TestCase):
    def _adapter_cfg(self, aid: str, script: Path, mode: str, rec: Path) -> dict[str, Any]:
        cmd = ["{python}", str(script), str(ROOT), mode, str(rec)]
        return {
            "id": aid,
            "title": aid.upper(),
            "platforms": ["windows", "linux"],
            "command": {"windows": cmd, "linux": cmd},
        }

    def test_mixed_transport_round_trip_and_single_close_handles(self) -> None:
        if not gpu_is_available():
            self.skipTest("moderngl standalone OpenGL 3.3+ context unavailable")

        w, h = 64, 36
        img0 = np.full((h, w, 3), (180, 70, 40), dtype=np.uint8)
        img1 = np.full((h, w, 3), (40, 120, 210), dtype=np.uint8)
        rgba1_bu = np.full((h, w, 4), (40, 120, 210, 255), dtype=np.uint8)[::-1].tobytes()

        closed_host: list[int] = []
        created_d3d: list[_FakeD3D12Ring] = []
        created_gl: list[_FakeHostGLRing] = []

        def _d3d_factory(rw: int, rh: int, slots: int) -> _FakeD3D12Ring:
            r = _FakeD3D12Ring(rw, rh, slots, closed_host_handles=closed_host)
            created_d3d.append(r)
            return r

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            script = tdir / "mock_step2a.py"
            script.write_text(_MOCK_ADAPTER_SCRIPT, encoding="utf-8")
            rec_a = tdir / "rec_a.json"
            rec_b = tdir / "rec_b.json"

            session = Session(
                width=w,
                height=h,
                out_dir=tdir / "logs",
                adapters=[
                    self._adapter_cfg("world_a", script, "cpu", rec_a),
                    self._adapter_cfg("world_b", script, "gpu", rec_b),
                ],
                protocol="v0.2",
                transport="auto",
                compositor="gpu",
                platform_name="windows",
                gpu_ring_factory=_d3d_factory,
                host_gl_ring_factory=lambda: (
                    created_gl.append(_FakeHostGLRing(session.compositor._ctx, rgba1_bu))
                    or created_gl[-1]
                ),
            )
            try:
                session.launch()
                self.assertEqual(session.negotiated[0]["selected_transport"], "cpu_rgb8_tcp")
                self.assertEqual(session.negotiated[1]["selected_transport"], "gpu_win32_nt")
                self.assertEqual(len(created_d3d), 1)
                self.assertEqual(len(created_gl), 1)
                self.assertEqual(created_gl[0].import_close_flags, [False])
                # Host handles closed exactly once right after import + DuplicateHandle.
                self.assertEqual(closed_host, [0x1001, 0x1002, 0x1003, 0x1010])

                cpu_ref = CpuRgbCompositor(width=w, height=h)
                for fid in range(1, 4):
                    p = Player(x=0.0, z=4.3, yaw=0.0, side=0)
                    surf = session.frame(p, fid * 0.1)
                    ref, _ = cpu_ref.composite({0: img0, 1: img1}, p)
                    import pygame as pg

                    got = np.frombuffer(pg.image.tobytes(surf, "RGB"), np.uint8).reshape(h, w, 3)
                    metrics = compare_arrays(ref, got)
                    self.assertTrue(metrics["passed"], f"frame {fid}: {metrics}")
                    self.assertEqual(session.last_metrics["bytes_rx_total"], w * h * 3)
                    self.assertEqual(
                        session.last_metrics["adapter_telemetry"]["world_b"]["readback_ms"], 0.0
                    )
            finally:
                session.close()

            # Still closed exactly once after teardown (zero double-close).
            self.assertEqual(closed_host, [0x1001, 0x1002, 0x1003, 0x1010])
            rec = json.loads(rec_b.read_text(encoding="utf-8"))
            self.assertEqual(rec["closed_handles"], [0x2001, 0x2002, 0x2003, 0x2004])
            self.assertEqual(len(rec["releases"]), 3)
            self.assertEqual([r["slot"] for r in rec["releases"]], [0, 1, 2])
            self.assertEqual([r["release_fence_value"] for r in rec["releases"]], [2, 4, 6])
            # Producer ordering: blit -> signal_slot_and_flush strictly BEFORE send_frame_resp.
            trace = rec["trace"]
            for fid, slot, wf in ((1, 0, 1), (2, 1, 3), (3, 2, 5)):
                i_blit = trace.index(["blit_from_fbo", 17, slot, w, h])
                i_sig = trace.index(["signal_slot_and_flush", slot, wf])
                i_send = trace.index(["send_frame_resp", fid])
                self.assertLess(i_blit, i_sig)
                self.assertLess(i_sig, i_send)

    def test_dual_gpu_round_trip_zero_inline_bytes(self) -> None:
        if not gpu_is_available():
            self.skipTest("moderngl standalone OpenGL 3.3+ context unavailable")

        w, h = 64, 36
        rgba = bytes([60, 100, 180, 255]) * (w * h)
        closed_host: list[int] = []
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            script = tdir / "mock_step2a.py"
            script.write_text(_MOCK_ADAPTER_SCRIPT, encoding="utf-8")
            rec_a = tdir / "rec_a.json"
            rec_b = tdir / "rec_b.json"

            session = Session(
                width=w,
                height=h,
                out_dir=tdir / "logs",
                adapters=[
                    self._adapter_cfg("world_a", script, "gpu", rec_a),
                    self._adapter_cfg("world_b", script, "gpu", rec_b),
                ],
                protocol="v0.2",
                transport="gpu",
                compositor="gpu",
                platform_name="windows",
                gpu_ring_factory=lambda rw, rh, slots: _FakeD3D12Ring(
                    rw, rh, slots, closed_host_handles=closed_host
                ),
                host_gl_ring_factory=lambda: _FakeHostGLRing(session.compositor._ctx, rgba),
            )
            try:
                session.launch()
                self.assertEqual(session.negotiated[0]["selected_transport"], "gpu_win32_nt")
                self.assertEqual(session.negotiated[1]["selected_transport"], "gpu_win32_nt")
                session.frame(Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.1)
                self.assertEqual(session.last_metrics["bytes_rx_total"], 0)
            finally:
                session.close()
            self.assertEqual(len(closed_host), 8)

    def test_watchdog_timeout_and_mid_frame_disconnect_seal_fallback(self) -> None:
        if not gpu_is_available():
            self.skipTest("moderngl standalone OpenGL 3.3+ context unavailable")

        w, h = 32, 18
        rgba = bytes([50, 90, 140, 255]) * (w * h)
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            script = tdir / "mock_step2a.py"
            script.write_text(_MOCK_ADAPTER_SCRIPT, encoding="utf-8")

            # Case 1: Fence watchdog returns False -> quarantine & SEALED_FALLBACK with zero hang.
            rings_timeout: list[_FakeD3D12Ring] = []
            closed_t: list[int] = []
            session_t = Session(
                width=w,
                height=h,
                out_dir=tdir / "logs_t",
                adapters=[
                    self._adapter_cfg("world_a", script, "cpu", tdir / "ta.json"),
                    self._adapter_cfg("world_b", script, "stall_fence", tdir / "tb.json"),
                ],
                protocol="v0.2",
                transport="auto",
                compositor="gpu",
                platform_name="windows",
                gpu_watchdog_timeout_ms=50.0,
                gpu_ring_factory=lambda rw, rh, slots: (
                    rings_timeout.append(
                        _FakeD3D12Ring(rw, rh, slots, fence_ready=False, closed_host_handles=closed_t)
                    )
                    or rings_timeout[-1]
                ),
                host_gl_ring_factory=lambda: _FakeHostGLRing(session_t.compositor._ctx, rgba),
            )
            try:
                session_t.launch()
                t0 = time.monotonic()
                session_t.frame(Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.1)
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 0.5)
                self.assertEqual(session_t.watchdog_timeouts, 1)
                self.assertEqual(session_t.peer_states[1], "SEALED_FALLBACK")
                assert rings_timeout[0].channel_ref is not None
                self.assertEqual(rings_timeout[0].channel_ref.ring.states[0], SlotState.FAULTED)
                self.assertTrue(rings_timeout[0].channel_ref.ring.sealed_fallback)
                # Subsequent frame keeps working smoothly without blocking.
                session_t.frame(Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.2)
            finally:
                session_t.close()
            self.assertEqual(closed_t, [0x1001, 0x1002, 0x1003, 0x1010])

            # Case 2: Mid-frame disconnect on frame 2 -> SEALED_FALLBACK in < 500 ms. With the
            # default 2000 ms budget this must come from EOF, not from the timeout.
            closed_k: list[int] = []
            session_k = Session(
                width=w,
                height=h,
                out_dir=tdir / "logs_k",
                adapters=[
                    self._adapter_cfg("world_a", script, "cpu", tdir / "ka.json"),
                    self._adapter_cfg("world_b", script, "kill_on_frame2", tdir / "kb.json"),
                ],
                protocol="v0.2",
                transport="auto",
                compositor="gpu",
                platform_name="windows",
                gpu_ring_factory=lambda rw, rh, slots: _FakeD3D12Ring(
                    rw, rh, slots, closed_host_handles=closed_k
                ),
                host_gl_ring_factory=lambda: _FakeHostGLRing(session_k.compositor._ctx, rgba),
            )
            try:
                session_k.launch()
                session_k.frame(Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.1)
                t0 = time.monotonic()
                session_k.frame(Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.2)
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 0.5)
                self.assertEqual(session_k.peer_states[1], "SEALED_FALLBACK")
                self.assertEqual(session_k.gpu_watchdog_timeout_ms, 2000.0)
                self.assertEqual(session_k.watchdog_timeouts, 0)
            finally:
                session_k.close()
            self.assertEqual(closed_k, [0x1001, 0x1002, 0x1003, 0x1010])

    def test_auto_fallback_vs_gpu_strict_error(self) -> None:
        if not gpu_is_available():
            self.skipTest("moderngl standalone OpenGL 3.3+ context unavailable")

        w, h = 32, 18
        rgba = bytes([50, 90, 140, 255]) * (w * h)
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            script = tdir / "mock_step2a.py"
            script.write_text(_MOCK_ADAPTER_SCRIPT, encoding="utf-8")

            # Allocation failure: auto falls back; gpu raises.
            def _fail_alloc(rw: int, rh: int, slots: int) -> Any:
                raise RuntimeError("D3D12 alloc failed")

            s_auto_alloc = Session(
                width=w,
                height=h,
                out_dir=tdir / "aa",
                adapters=[self._adapter_cfg("world_b", script, "gpu", tdir / "aa.json")],
                protocol="v0.2",
                transport="auto",
                compositor="gpu",
                platform_name="windows",
                gpu_ring_factory=_fail_alloc,
                host_gl_ring_factory=lambda: _FakeHostGLRing(),
            )
            try:
                s_auto_alloc.launch()
                self.assertEqual(s_auto_alloc.negotiated[0]["selected_transport"], "cpu_rgb8_tcp")
                self.assertEqual(s_auto_alloc.negotiated[0].get("fallback_reason"), "surface_init_failed")
            finally:
                s_auto_alloc.close()

            s_gpu_alloc = Session(
                width=w,
                height=h,
                out_dir=tdir / "ga",
                adapters=[self._adapter_cfg("world_b", script, "gpu", tdir / "ga.json")],
                protocol="v0.2",
                transport="gpu",
                compositor="gpu",
                platform_name="windows",
                gpu_ring_factory=_fail_alloc,
                host_gl_ring_factory=lambda: _FakeHostGLRing(),
            )
            with self.assertRaisesRegex(RuntimeError, "D3D12 alloc failed"):
                s_gpu_alloc.launch()

            # surface_ack(ok=False): auto falls back & closes ring; gpu raises & closes ring.
            closed_fb: list[int] = []
            s_auto_ack = Session(
                width=w,
                height=h,
                out_dir=tdir / "af",
                adapters=[
                    self._adapter_cfg("world_a", script, "cpu", tdir / "afa.json"),
                    self._adapter_cfg("world_b", script, "fail_ack", tdir / "afb.json"),
                ],
                protocol="v0.2",
                transport="auto",
                compositor="gpu",
                platform_name="windows",
                gpu_ring_factory=lambda rw, rh, slots: _FakeD3D12Ring(
                    rw, rh, slots, closed_host_handles=closed_fb
                ),
                host_gl_ring_factory=lambda: _FakeHostGLRing(s_auto_ack.compositor._ctx, rgba),
            )
            try:
                s_auto_ack.launch()
                self.assertEqual(s_auto_ack.negotiated[0]["selected_transport"], "cpu_rgb8_tcp")
                self.assertEqual(s_auto_ack.negotiated[1]["selected_transport"], "cpu_rgb8_tcp")
                self.assertEqual(s_auto_ack.negotiated[1].get("fallback_reason"), "surface_init_failed")
                self.assertEqual(closed_fb, [0x1001, 0x1002, 0x1003, 0x1010])
                s_auto_ack.frame(Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.1)
            finally:
                s_auto_ack.close()

            closed_st: list[int] = []
            s_gpu_ack = Session(
                width=w,
                height=h,
                out_dir=tdir / "gf",
                adapters=[self._adapter_cfg("world_b", script, "fail_ack", tdir / "gf.json")],
                protocol="v0.2",
                transport="gpu",
                compositor="gpu",
                platform_name="windows",
                gpu_ring_factory=lambda rw, rh, slots: _FakeD3D12Ring(
                    rw, rh, slots, closed_host_handles=closed_st
                ),
                host_gl_ring_factory=lambda: _FakeHostGLRing(s_gpu_ack.compositor._ctx, rgba),
            )
            with self.assertRaisesRegex(RuntimeError, "mock child import failure"):
                s_gpu_ack.launch()
            self.assertEqual(closed_st, [0x1001, 0x1002, 0x1003, 0x1010])

    def test_fence_seen_complete_after_the_deadline_is_accepted(self) -> None:
        if not gpu_is_available():
            self.skipTest("moderngl standalone OpenGL 3.3+ context unavailable")

        w, h = 32, 18
        rgba = bytes([50, 90, 140, 255]) * (w * h)
        rings: list[_FakeD3D12Ring] = []
        closed: list[int] = []

        class _LateReadyRing(_FakeD3D12Ring):
            def wait_fence_bounded(self, target_value: int, timeout_ms: float) -> bool:
                self.wait_calls.append((int(target_value), float(timeout_ms)))
                # The host only gets to see the completed fence after the whole budget has passed.
                time.sleep(0.08)
                return True

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            script = tdir / "mock_step2a.py"
            script.write_text(_MOCK_ADAPTER_SCRIPT, encoding="utf-8")

            session = Session(
                width=w,
                height=h,
                out_dir=tdir / "logs_late",
                adapters=[
                    self._adapter_cfg("world_a", script, "cpu", tdir / "la.json"),
                    self._adapter_cfg("world_b", script, "gpu", tdir / "lb.json"),
                ],
                protocol="v0.2",
                transport="auto",
                compositor="gpu",
                platform_name="windows",
                gpu_watchdog_timeout_ms=50.0,
                gpu_ring_factory=lambda rw, rh, slots: (
                    rings.append(_LateReadyRing(rw, rh, slots, closed_host_handles=closed))
                    or rings[-1]
                ),
                host_gl_ring_factory=lambda: _FakeHostGLRing(session.compositor._ctx, rgba),
            )
            try:
                session.launch()
                session.frame(Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.1)
                self.assertEqual(session.watchdog_timeouts, 0, session.last_watchdog_error)
                self.assertEqual(session.peer_states[1], "ACTIVE")
                assert rings[0].channel_ref is not None
                self.assertEqual(rings[0].channel_ref.ring.states[0], SlotState.FREE)
                self.assertGreaterEqual(session.last_metrics["fence_wait_ms"]["world_b"], 50.0)
            finally:
                session.close()
            self.assertEqual(closed, [0x1001, 0x1002, 0x1003, 0x1010])

    def test_watchdog_timeout_bounds_validation(self) -> None:
        for bad in (0.0, -5.0, float("nan"), float("inf"), float("-inf"), 2000.1, True):
            with self.assertRaises(ValueError, msg=f"Expected ValueError for {bad!r}"):
                Session(width=32, height=18, gpu_watchdog_timeout_ms=bad)  # type: ignore[arg-type]

    def test_late_surface_ack_for_torndown_surface_ignored(self) -> None:
        import socket
        from relay.session.supervision import SocketBuffer
        from relay.transport.framing import FrameChannel

        sess = Session(
            width=4,
            height=4,
            adapters=[{"id": "w0", "title": "W0"}],
            protocol="v0.2",
            transport="cpu",
            compositor="cpu",
        )
        sess.serial = 1
        sess.negotiated[0] = {"selected_features": {"origin": "top_left"}}
        sess._torndown_surface_ids[0] = {"w0_color"}
        left, right = socket.socketpair()
        try:
            left.setblocking(False)
            right.setblocking(False)
            tx = FrameChannel(SocketBuffer(left))
            rx = FrameChannel(SocketBuffer(right))
            sess.channels[0] = rx
            tx.send_frame({"type": "surface_ack", "surface_id": "w0_color", "ok": True})
            rgb = bytes([10, 20, 30]) * (4 * 4)
            tx.send_frame(
                {
                    "type": "frame_resp",
                    "frame_id": 1,
                    "status": "ok",
                    "hud_kv": {"score": 1},
                    "events": [],
                    "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": len(rgb)}],
                },
                [rgb],
            )
            raw, _, _, _, _, _, bytes_rx = sess._receive_all_frames_v02()
            self.assertEqual(raw[0], rgb)
            self.assertEqual(bytes_rx, len(rgb))
        finally:
            left.close()
            right.close()


class Step2AVerifierHonestyTests(unittest.TestCase):
    """No Step 2A gate may pass once the zero-copy adapter has left the GPU path (ADR-016)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.cli = load_root_cli()

    def _run_all_gates(
        self,
        *,
        seal_at_frame: int | None = None,
        seal_side: int = 1,
        raise_at_frame: int | None = None,
        frames_before_death: int = 0,
        size: tuple[int, int] = (640, 360),
        knobs: dict[str, Any] | None = None,
        **process_metrics: Any,
    ) -> dict[str, dict[str, Any]]:
        from types import SimpleNamespace
        from tools import verify_phase2_step2a_win32 as verify_mod
        from tools._verify_common import run_gate

        sess_cls = type(
            "_Sess",
            (StubVerifySession,),
            {
                "terminated_pids": [],
                "seal_at_frame": seal_at_frame,
                "seal_side": seal_side,
                "raise_at_frame": raise_at_frame,
                "frames_before_death": frames_before_death,
                **(knobs or {}),
            },
        )
        self.stub = sess_cls
        relay_mod = SimpleNamespace(
            Session=sess_cls,
            Player=Player,
            ADAPTERS=STUB_ADAPTERS,
            BENCH_COLUMNS=self.cli.BENCH_COLUMNS,
            run_barcode_sweep=self.cli.run_barcode_sweep,
            open_presenter=StubPresenter.open,
            label_font=lambda _size: stub_label,
        )
        args = SimpleNamespace(
            godot="godot", width=size[0], height=size[1], barcode_frames=6, soak_frames=4,
            bench_frames=6, bench_cpu_frames=3, watchdog_timeout_ms=2000.0, out_dir="unused",
        )
        specs = {g["id"]: g for g in verify_mod._build_plan(args)["gates"]}
        with (
            tempfile.TemporaryDirectory() as tmp,
            fake_process_metrics(
                verify_mod, terminated_pids=sess_cls.terminated_pids, **process_metrics
            ),
        ):
            out = Path(tmp)
            fns = {
                "parity": lambda: verify_mod._run_gate_parity(relay_mod, args, out),
                "barcode": lambda: verify_mod._run_gate_barcode(relay_mod, args, out, "software"),
                "handle_soak": lambda: verify_mod._run_gate_handle_soak(relay_mod, args, out),
                "benchmark": lambda: verify_mod._run_gate_benchmark(
                    relay_mod, args, out, "[SW: stub]", "software"
                ),
                "present": lambda: verify_mod._run_gate_present(relay_mod, args, out),
                "present_barcode": lambda: verify_mod._run_gate_present_barcode(relay_mod, args, out),
                "present_kill": lambda: verify_mod._run_gate_present_kill(relay_mod, args, out),
                "watchdog_kill": lambda: verify_mod._run_gate_watchdog_kill(relay_mod, args, out),
            }
            self.assertEqual(set(fns), set(specs))
            return {gid: run_gate(specs[gid], fn) for gid, fn in fns.items()}

    def test_gates_pass_and_report_frame_times_while_every_adapter_is_active(self) -> None:
        results = self._run_all_gates()
        self.assertEqual({g: r["passed"] for g, r in results.items()}, dict.fromkeys(results, True), results)
        soak = results["handle_soak"]
        self.assertEqual(soak["metrics"]["frame_timing"]["frames"], 4)
        entry = results["benchmark"]["metrics"]["resolutions"]["640x360"]
        self.assertEqual(
            {run: (entry[run]["frames"], entry[run]["ends_at"]) for run in entry["frame_timings"]},
            {"gpu": (6, "presented"), "cpu": (3, "presented"), "gpu_composited": (6, "composited")},
        )
        for gate in (soak, results["benchmark"]):
            self.assertRegex(gate["summary"], r"max=[\d.]+ ms, frames>100ms=\d+")

    def test_every_gate_fails_when_the_zero_copy_adapter_is_sealed(self) -> None:
        for gid, gate in self._run_all_gates(seal_at_frame=4).items():
            with self.subTest(gate=gid):
                self.assertFalse(gate["passed"], gate)
                self.assertIn("moon=SEALED_FALLBACK", gate["summary"])
        # Past the 50-frame warmup, the soak still reports the frame times it measured.
        soak = self._run_all_gates(seal_at_frame=52)["handle_soak"]
        self.assertFalse(soak["passed"], soak)
        self.assertEqual(soak["metrics"]["frame_timing"]["frames"], 4)

    def test_kill_gate_requires_the_survivor_to_stay_active_after_the_kill(self) -> None:
        kill = self._run_all_gates()["watchdog_kill"]
        self.assertEqual(kill["metrics"]["survivor_states"], {"sun": "ACTIVE"})
        # First post-kill frame plus a sustained run with the dead peer sealed.
        self.assertGreaterEqual(self.stub.frames_after_kill, 60)
        # 5 frames run before the kill: seal the survivor with the first frame after it, and later.
        for frame in (6, 30):
            with self.subTest(sealed_at_frame=frame):
                kill = self._run_all_gates(seal_at_frame=frame, seal_side=0)["watchdog_kill"]
                self.assertFalse(kill["passed"], kill)
                self.assertEqual(kill["metrics"]["peer_state"], "SEALED_FALLBACK")
                self.assertIn("survivors=sun=SEALED_FALLBACK", kill["summary"])

    def test_every_session_keeps_the_other_adapter_on_cpu_when_its_interop_is_built(self) -> None:
        from types import SimpleNamespace
        from relay.session.handshake import apply_gpu_args
        from tools import verify_phase2_step2a_win32 as verify_mod

        passed_adapters: list[Any] = []
        real_init = StubVerifySession.__init__

        def _spy(self_: Any, *args: Any, **kwargs: Any) -> None:
            passed_adapters.append(kwargs.get("adapters"))
            real_init(self_, *args, **kwargs)

        with mock.patch.object(StubVerifySession, "__init__", _spy):
            self._run_all_gates()
        # Eight gates; parity also has a CPU reference, and the benchmark three runs.
        self.assertEqual(len(passed_adapters), 11)
        for adapters in passed_adapters:
            self.assertEqual(adapters, [{"id": "sun"}, {"id": "moon"}])

        # The shipped manifest, launched on Windows with the interop library present.
        shipped = self.cli.ADAPTERS
        before = json.dumps(shipped)
        copies = verify_mod._step2a_adapters(SimpleNamespace(ADAPTERS=shipped))
        self.assertEqual(json.dumps(shipped), before, "the global manifest was mutated")
        with tempfile.TemporaryDirectory() as tmp:
            for cfg in shipped:
                for rel in cfg.get("gpu_requires_file", {}).values():
                    (Path(tmp) / rel).parent.mkdir(parents=True)
                    (Path(tmp) / rel).touch()

            def _launch(cfg: dict[str, Any]) -> list[str]:
                return apply_gpu_args(
                    cfg["command"],
                    cfg,
                    requested_transport="auto",
                    platform_name="windows",
                    root_dir=Path(tmp),
                )

            self.assertIn("d3d12", _launch(shipped[0]))
            for cfg, original in zip(copies, shipped, strict=True):
                self.assertEqual(_launch(cfg), original["command"])

    def test_every_gate_fails_if_the_other_adapter_negotiates_gpu(self) -> None:
        from tools import verify_phase2_step2a_win32 as verify_mod

        with mock.patch.object(verify_mod, "_step2a_adapters", lambda relay_mod: relay_mod.ADAPTERS):
            for gid, gate in self._run_all_gates().items():
                with self.subTest(gate=gid):
                    self.assertFalse(gate["passed"], gate)
                    self.assertIn("Expected 'sun' on cpu_rgb8_tcp, got 'gpu_win32_nt'", gate["summary"])

    def test_session_crash_keeps_the_frame_times_measured_so_far(self) -> None:
        results = self._run_all_gates(raise_at_frame=53)  # third measured frame
        for gid in ("handle_soak", "benchmark"):
            with self.subTest(gate=gid):
                self.assertFalse(results[gid]["passed"])
                self.assertIn("crashed mid-session", results[gid]["summary"])
                timing = results[gid]["metrics"]["frame_timing"]
                self.assertEqual(timing["frames"], 2)
                self.assertEqual({f["frame_id"] for f in timing["slowest_frames"]}, {51, 52})

    def test_markdown_report_names_the_slowest_frames(self) -> None:
        from tools import verify_phase2_step2a_win32 as verify_mod

        # Also for gates that ended early, which is when the report matters most.
        for raise_at_frame, frames in ((None, {"soak": 4, "benchmark": 6}), (53, {"soak": 2, "benchmark": 2})):
            tables = 5 if raise_at_frame is None else 3
            gates = list(self._run_all_gates(raise_at_frame=raise_at_frame).values())
            text = verify_mod._render_markdown_report(
                {
                    "provenance": "[SW: stub]", "passed": False, "resolution": "640x360", "gates": gates,
                    "git": {"commit": "abc123", "dirty": True},
                }
            )
            self.assertIn("- **Commit:** `abc123 (uncommitted changes in tracked files)`", text)
            self.assertEqual(text.count("### Slowest frames: "), tables, text)
            for word, count in frames.items():
                self.assertRegex(text, rf"### Slowest frames: .*{word}.*\n\n{count} frames, ")
            self.assertRegex(text, r"\| 51 \| [\d.]+ \| sun \| 0\.0 / 0\.0 \| - \| sun=0\.0 \|(?: 0\.0 \|){5} 0\.0 / 0\.\d \| [\d.]+ \|")

    def test_soak_fails_on_the_archived_exited_process_handle_counts(self) -> None:
        # Commit 79fc03a archived moon's handles as "137 -> 0" and passed.
        reads = grows_by(-30.0, start=137.0)
        soak = self._run_all_gates(
            handle_count=lambda pid: max(0, int(reads())) if pid == 3200 else 627
        )["handle_soak"]
        self.assertFalse(soak["passed"], soak)
        self.assertIn("INVALID: moon process had exited (pid 3200)", soak["summary"])

    def test_soak_fails_on_a_leak_in_any_adapter_and_on_unmeasured_vram(self) -> None:
        for name, pid in (("sun", 3100), ("moon", 3200)):
            read = grows_by(20.0)
            soak = self._run_all_gates(private_mb=lambda p: read() if p == pid else 200.0)["handle_soak"]
            self.assertFalse(soak["passed"], soak)
            self.assertIn(f"{name} private memory grew by 80.0 MB", soak["summary"])
        soak = self._run_all_gates(vram_mb=lambda p: None if p == 3200 else 50.0)["handle_soak"]
        self.assertFalse(soak["passed"], soak)
        self.assertIn("moon VRAM not measured", soak["summary"])

    def test_soak_confirms_a_handle_step_in_a_second_block(self) -> None:
        for later, passed in ((140, True), (160, False)):
            read = follows([120, 120, 140, 140, 140, 140, later, later, later])
            soak = self._run_all_gates(
                handle_count=lambda p: read() if p == os.getpid() and self.stub.terminated_pids == [] else 120
            )["handle_soak"]
            self.assertEqual(soak["passed"], passed, soak)
            self.assertEqual(soak["metrics"]["frames"], 8)
            self.assertIn("host: one step of +20 handles between frames 1 and 2", soak["summary"])

    def test_runner_restores_the_console_after_ctrl_c(self) -> None:
        from tools import verify_phase2_step2a_win32 as verify_mod

        assert_runner_guards_the_console(self, verify_mod, [])

    def test_kill_gate_times_the_recovery_up_to_the_sealed_frame(self) -> None:
        kill = self._run_all_gates(frames_before_death=3)["watchdog_kill"]
        self.assertTrue(kill["passed"], kill)
        self.assertEqual(kill["metrics"]["frames_until_sealed"], 4)
        self.assertEqual(kill["metrics"]["killed_pids"], [3200])

    def test_phase1_multiple_is_only_reported_at_the_baseline_resolution(self) -> None:
        self.assertIn("vs Phase 1 38.707 ms", self._run_all_gates()["benchmark"]["summary"])
        bench = self._run_all_gates(size=(1280, 720))["benchmark"]
        self.assertTrue(bench["passed"], bench)
        self.assertIsNone(bench["metrics"]["speedup_vs_phase1"])
        self.assertIn("not comparable at 1280x720", bench["summary"])


@unittest.skipUnless(
    sys.platform.startswith("linux") and os.environ.get("DISPLAY"), "needs Linux with an X display"
)
class MoonMemoryTests(unittest.TestCase):
    """The real moon.py must not leak: it drives rendering itself, so no engine loop cleans up after it.

    Without the clean-up these 600 frames grow it by about 70 MB (skipped frames: 2.7 MB), with it by 0.
    """

    SETTLE_FRAMES = 100
    FRAMES = 600
    MAX_GROWTH_MB = 1.5

    def _run_moon(self, argv: list[str], extra_env: dict[str, str], serve: Any) -> None:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            listener.settimeout(30.0)
            port = str(listener.getsockname()[1])
            env = {k: v for k, v in os.environ.items() if not k.startswith("RELAY_")}
            env |= {"LP_NUM_THREADS": "1", "RELAY_HOST": "127.0.0.1", "RELAY_PORT": port, **extra_env}
            proc = subprocess.Popen(
                [sys.executable, str(ROOT / "moon.py"), port, *argv, "--width", "96", "--height", "54"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                conn, _ = listener.accept()
                with conn:
                    request_frame = serve(conn)
                    self._assert_bounded(proc.pid, request_frame)
            finally:
                proc.kill()
                proc.wait()

    def _assert_bounded(self, pid: int, request_frame: Any) -> None:
        from tools._process_metrics import process_private_bytes

        used: list[int] = []
        frame_id = 0
        for frames in (self.SETTLE_FRAMES, self.FRAMES):
            for frame_id in range(frame_id + 1, frame_id + 1 + frames):
                t = frame_id / 60.0
                # Alternate both sides of the doorway, as a session shows both.
                view = Player(z=4.3, yaw=0.6 * math.sin(2.0 * t)).view(frame_id % 2)
                request_frame(frame_id, t, view)
            used.append(process_private_bytes(pid))
        growth_mb = (used[1] - used[0]) / 2**20
        self.assertLess(growth_mb, self.MAX_GROWTH_MB, f"moon.py grew by {growth_mb:.1f} MB in {self.FRAMES} frames")

    def _check_v02(self, **request: Any) -> None:
        from relay.session.supervision import SocketBuffer
        from relay.transport.framing import FrameChannel
        from tools.relay_conformance import _request_frame

        def _serve(conn: socket.socket) -> Any:
            conn.setblocking(False)
            channel = FrameChannel(SocketBuffer(conn))
            hello, _ = channel.recv_frame(timeout_s=10.0)
            self.assertEqual(hello["type"], "hello")
            channel.send_frame(
                {"type": "hello_ack", "accepted": True, "selected_transport": "cpu_rgb8_tcp"}
            )
            return lambda frame_id, t, view: _request_frame(
                channel, frame_id, sim_time_s=t, **view, **request
            )

        self._run_moon([], {"RELAY_AUTH_TOKEN": "t"}, _serve)

    def test_rendered_frames_do_not_leak(self) -> None:
        self._check_v02()

    def test_skipped_frames_do_not_leak(self) -> None:
        self._check_v02(skip_render=True)

    def test_v01_frames_do_not_leak(self) -> None:
        def _serve(conn: socket.socket) -> Any:
            stream = conn.makefile("rwb")
            self.assertEqual(stream.readline(), b"moon token\n")

            def _request(frame_id: int, t: float, view: dict[str, Any]) -> None:
                stream.write((json.dumps({"id": frame_id, "t": t, **view}) + "\n").encode())
                stream.flush()
                size = int(stream.readline().split()[2])
                self.assertEqual(len(stream.read(size)), size)

            return _request

        self._run_moon(["token"], {}, _serve)


class ToolsAndComplianceTests(unittest.TestCase):
    def test_verify_phase2_step2a_help_and_dry_run(self) -> None:
        help_res = subprocess.run(
            [sys.executable, str(VERIFY_TOOL), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(help_res.returncode, 0, help_res.stderr)
        self.assertIn("--dry-run", help_res.stdout)

        dry_res = subprocess.run(
            [sys.executable, str(VERIFY_TOOL), "--dry-run"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(dry_res.returncode, 0, dry_res.stderr)
        payload = json.loads(dry_res.stdout)
        self.assertEqual(payload["mode"], "dry_run")
        gate_ids = [g["id"] for g in payload["plan"]["gates"]]
        self.assertEqual(
            gate_ids,
            [
                "parity", "barcode", "handle_soak", "watchdog_kill", "present", "present_barcode",
                "present_kill", "benchmark",
            ],
        )

    def test_verify_runner_gates_use_supervisor_child_pid(self) -> None:
        from types import SimpleNamespace
        from tools import verify_phase2_step2a_win32 as verify_mod

        created: list[Any] = []
        handle_queries: list[int] = []
        terminated_pids: list[int] = []

        class _StubSession:
            readbacks = 0

            def __init__(self, presenter: Any = None, **_kwargs: Any) -> None:
                self.presenter = presenter
                self.adapters = [{"id": "world_0"}, {"id": "moon"}]
                self.negotiated = {
                    0: {"selected_transport": "cpu_rgb8_tcp"},
                    1: {"selected_transport": "gpu_win32_nt"},
                }
                self.supervisor = SimpleNamespace(
                    children=[SimpleNamespace(pid=1111), SimpleNamespace(pid=2222)]
                )
                self.peer_states = {0: "ACTIVE", 1: "ACTIVE"}
                self.barcode_stats = {"checked_frames": 0, "tearing_frames": 0, "stale_frames": 0}
                self.frames = 0
                self.closed = False
                created.append(self)

            def launch(self, godot: str = "") -> None:
                del godot

            def frame(self, _p: Any, _t: float) -> None:
                self.frames += 1
                self.barcode_stats["checked_frames"] += 1
                if terminated_pids:
                    self.peer_states[1] = "SEALED_FALLBACK"

            def present(self, _labels: Any) -> None:
                self.presenter.frames += 1

            def close(self) -> None:
                self.closed = True

        stub_relay = SimpleNamespace(
            Session=_StubSession, Player=Player, ADAPTERS=[], open_presenter=StubPresenter.open
        )
        args = SimpleNamespace(
            width=32,
            height=18,
            godot="godot",
            soak_frames=5,
            watchdog_timeout_ms=100.0,
        )

        def _fake_handles(pid: int) -> int:
            handle_queries.append(int(pid))
            return 100

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            with fake_process_metrics(
                verify_mod, handle_count=_fake_handles, terminated_pids=terminated_pids
            ):
                soak_res = verify_mod._run_gate_handle_soak(stub_relay, args, out_dir)
                kill_res = verify_mod._run_gate_watchdog_kill(stub_relay, args, out_dir)

        self.assertTrue(soak_res["passed"], soak_res)
        self.assertTrue(kill_res["passed"], kill_res)
        # Every adapter is measured, not only the one under test.
        self.assertLessEqual({1111, 2222}, set(handle_queries))
        self.assertEqual(terminated_pids, [2222])
        self.assertTrue(all(s.closed for s in created))

    def test_windows_scripts_are_pure_ascii(self) -> None:
        for rel in (
            "run-local-windows.ps1",
            "run-local-windows.bat",
            "environments/windows/run-tests.ps1",
        ):
            raw = (ROOT / rel).read_bytes()
            non_ascii = [(i, b) for i, b in enumerate(raw) if b >= 128]
            self.assertEqual(non_ascii, [], f"{rel} contains non-ASCII bytes: {non_ascii[:5]}")

    def test_inv02_zero_engine_or_world_names_in_relay(self) -> None:
        forbidden_re = re.compile(
            r"\b(sol|lune|sun|moon|godot|panda3d|unity|unreal|vespera|engine_type)\b",
            re.IGNORECASE,
        )
        import_re = re.compile(
            r"^\s*(from|import)\s+(adapters|sun|moon)\b",
            re.MULTILINE,
        )
        violations: list[str] = []
        for path in sorted(RELAY_PKG_DIR.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            rel = path.relative_to(ROOT)
            for match in forbidden_re.finditer(text):
                line_no = text.count("\n", 0, match.start()) + 1
                violations.append(f"{rel}:{line_no}: forbidden token {match.group(0)!r}")
            for match in import_re.finditer(text):
                line_no = text.count("\n", 0, match.start()) + 1
                violations.append(f"{rel}:{line_no}: forbidden import {match.group(0).strip()!r}")
        self.assertEqual(violations, [], "INV-02 violations inside relay/:\n" + "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
