"""Phase 2 W2.2/W2.3 tests: SharedSurfaceDesc, SurfaceRing FSM, frame diff, GPU shader parity, and skip_render."""

from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import numpy as np

from relay.compositor.cpu_rgb import CpuRgbCompositor
from relay.compositor.gpu_compositor import GpuShaderCompositor, is_available as gpu_is_available
from relay.compositor.registry import select_compositor
from relay.portal.geometry import Player, count_aperture_pixels, make_grid, mask
from relay.session.session import Session
from relay.transport.framing import ERR_FORMAT_UNSUPPORTED, ProtocolError
from relay.transport.registry import CPU_TRANSPORT
from relay.transport.ring import SharedSurfaceDesc, SlotHandle, SlotState, SurfaceRing
from tests.diff_frames import compare_arrays

ROOT = Path(__file__).resolve().parent.parent
DIFF_SCRIPT = ROOT / "tests" / "diff_frames.py"


def _win32_surface_wire(
    *,
    width: int = 1920,
    height: int = 1080,
    slot_count: int = 3,
    allocation_size_bytes: int = 8388608,
    sync_kind: str = "d3d12_fence",
) -> dict[str, Any]:
    return {
        "type": "surface_init",
        "surface_id": "world_a_color",
        "plane": "color",
        "transport": "gpu_win32_nt",
        "adapter_luid": "0x00000000_0x00014a3c",
        "device_uuid": None,
        "width": width,
        "height": height,
        "format": "R8G8B8A8_UNORM",
        "colorspace": "srgb_encoded_unorm",
        "origin": "top_left",
        "handoff_layout": "GENERAL",
        "allocation_size_bytes": allocation_size_bytes,
        "dedicated_allocation": True,
        "slot_count": slot_count,
        "slots": [
            {
                "slot": i,
                "handle": f"0x000003A{4 + i * 4:X}",
                "stride_bytes": width * 4,
                "offset_bytes": 0,
                "drm_modifier": None,
            }
            for i in range(slot_count)
        ],
        "sync_kind": sync_kind,
        "sync": {"fence_handle": "0x000003B0"},
    }


def _linux_surface_wire() -> dict[str, Any]:
    return {
        "type": "surface_init",
        "surface_id": "world_b_color",
        "plane": "color",
        "transport": "gpu_linux_dmabuf",
        "adapter_luid": None,
        "device_uuid": "00112233-4455-6677-8899-aabbccddeeff",
        "width": 640,
        "height": 360,
        "format": "R8G8B8A8_UNORM",
        "colorspace": "srgb_encoded_unorm",
        "origin": "bottom_left",
        "handoff_layout": "SHADER_READ_ONLY_OPTIMAL",
        "allocation_size_bytes": 640 * 360 * 4,
        "dedicated_allocation": True,
        "slot_count": 3,
        "slots": [
            {
                "slot": i,
                "fd_index": i,
                "stride_bytes": 640 * 4,
                "offset_bytes": 0,
                "drm_modifier": "0x0100000000000001",
            }
            for i in range(3)
        ],
        "sync_kind": "binary_semaphore_pair",
        "sync": {"write_done_fd_indices": [3, 4, 5], "read_done_fd_indices": [6, 7, 8]},
    }


def _make_pattern_images(width: int = 640, height: int = 360) -> dict[int, np.ndarray]:
    xs = np.linspace(0, 255, width, dtype=np.uint8)
    ys = np.linspace(0, 255, height, dtype=np.uint8)
    gx = np.broadcast_to(xs[None, :], (height, width))
    gy = np.broadcast_to(ys[:, None], (height, width))

    # Asymmetric patterns make vertical flips or horizontal mirrors immediately obvious.
    img0 = np.stack([gx, gy, ((gx.astype(np.uint16) + gy.astype(np.uint16)) // 2).astype(np.uint8)], axis=-1)
    img1 = np.stack([255 - gy, gx, ((255 - gx.astype(np.uint16) + gy.astype(np.uint16)) // 2).astype(np.uint8)], axis=-1)
    # Add high-contrast top marker bar to confirm orientation rigorously.
    img0[:12, :, :] = (255, 40, 20)
    img0[-12:, :, :] = (20, 220, 255)
    img1[:12, :, :] = (40, 255, 60)
    img1[-12:, :, :] = (250, 20, 230)
    return {0: np.ascontiguousarray(img0), 1: np.ascontiguousarray(img1)}


class SharedSurfaceDescTests(unittest.TestCase):
    def test_valid_win32_round_trip(self) -> None:
        raw = _win32_surface_wire()
        desc = SharedSurfaceDesc.from_wire(raw)
        self.assertEqual(desc.surface_id, "world_a_color")
        self.assertEqual(desc.slot_count, 3)
        self.assertEqual(desc.sync_kind, "d3d12_fence")
        self.assertEqual(desc.to_wire(), raw)

    def test_valid_linux_dmabuf_round_trip(self) -> None:
        raw = _linux_surface_wire()
        desc = SharedSurfaceDesc.from_wire(raw)
        self.assertEqual(desc.transport, "gpu_linux_dmabuf")
        self.assertEqual(desc.origin, "bottom_left")
        self.assertEqual(desc.sync_kind, "binary_semaphore_pair")
        self.assertEqual(desc.to_wire(), raw)

    def test_rejects_invalid_sync_kind(self) -> None:
        bad = _win32_surface_wire(sync_kind="keyed_mutex_unbounded")
        with self.assertRaises(ProtocolError) as ctx:
            SharedSurfaceDesc.from_wire(bad)
        self.assertEqual(ctx.exception.code, ERR_FORMAT_UNSUPPORTED)

    def test_rejects_missing_required_fields(self) -> None:
        for missing_key in (
            "surface_id",
            "allocation_size_bytes",
            "dedicated_allocation",
            "handoff_layout",
            "origin",
            "colorspace",
            "sync_kind",
            "adapter_luid",
            "device_uuid",
        ):
            bad = _win32_surface_wire()
            del bad[missing_key]
            with self.assertRaises(ProtocolError, msg=f"Should reject missing {missing_key}"):
                SharedSurfaceDesc.from_wire(bad)

        bad_slot = _win32_surface_wire()
        del bad_slot["slots"][0]["drm_modifier"]
        with self.assertRaises(ProtocolError):
            SharedSurfaceDesc.from_wire(bad_slot)

    def test_rejects_invalid_slot_count_and_undersized_allocation(self) -> None:
        bad_slots = _win32_surface_wire(slot_count=0)
        with self.assertRaises(ProtocolError):
            SharedSurfaceDesc.from_wire(bad_slots)

        min_bytes = 640 * 360 * 4
        bad_alloc = _win32_surface_wire(width=640, height=360, allocation_size_bytes=min_bytes - 1)
        with self.assertRaises(ProtocolError):
            SharedSurfaceDesc.from_wire(bad_alloc)

        with self.assertRaises(ProtocolError):
            SharedSurfaceDesc(
                surface_id="direct",
                plane="color",
                transport="gpu_win32_nt",
                adapter_luid="0x0_0x1",
                device_uuid=None,
                width=64,
                height=64,
                allocation_size_bytes=64 * 64 * 4,
                slot_count=1,
                slots=(SlotHandle(slot=0, handle="", stride_bytes=256, offset_bytes=0),),
            )

    def test_rejects_platform_identifiers_fence_handle_stride_offset_and_modifier(self) -> None:
        # gpu_win32_nt requires non-null adapter_luid and fence_handle for d3d12_fence.
        win_no_luid = _win32_surface_wire()
        win_no_luid["adapter_luid"] = None
        with self.assertRaises(ProtocolError):
            SharedSurfaceDesc.from_wire(win_no_luid)

        for bad_sync in ({}, {"fence_handle": ""}, {"fence_handle": None}):
            win_bad_fence = _win32_surface_wire()
            win_bad_fence["sync"] = bad_sync
            with self.assertRaises(ProtocolError):
                SharedSurfaceDesc.from_wire(win_bad_fence)

        # gpu_linux_dmabuf requires non-null device_uuid and non-null drm_modifier on every slot.
        lin_no_uuid = _linux_surface_wire()
        lin_no_uuid["device_uuid"] = None
        with self.assertRaises(ProtocolError):
            SharedSurfaceDesc.from_wire(lin_no_uuid)

        for bad_mod in (None, ""):
            lin_no_mod = _linux_surface_wire()
            lin_no_mod["slots"][1]["drm_modifier"] = bad_mod
            with self.assertRaises(ProtocolError):
                SharedSurfaceDesc.from_wire(lin_no_mod)

        # Stride and offset bounds apply to all slots.
        bad_stride = _win32_surface_wire(width=64, height=64, allocation_size_bytes=64 * 64 * 4)
        bad_stride["slots"][0]["stride_bytes"] = 64 * 4 - 4
        with self.assertRaises(ProtocolError):
            SharedSurfaceDesc.from_wire(bad_stride)

        bad_offset_eq = _win32_surface_wire(width=64, height=64, allocation_size_bytes=64 * 64 * 4)
        bad_offset_eq["slots"][0]["offset_bytes"] = 64 * 64 * 4
        with self.assertRaises(ProtocolError):
            SharedSurfaceDesc.from_wire(bad_offset_eq)


class SurfaceRingFsmTests(unittest.TestCase):
    def _make_ring(self) -> SurfaceRing:
        return SurfaceRing(SharedSurfaceDesc.from_wire(_win32_surface_wire(width=64, height=64, allocation_size_bytes=64 * 64 * 4)))

    def test_full_lifecycle_and_round_robin(self) -> None:
        ring = self._make_ring()
        self.assertEqual(ring.states, [SlotState.FREE, SlotState.FREE, SlotState.FREE])

        s0 = ring.acquire_for_write(frame_id=1)
        self.assertEqual(s0, 0)
        self.assertEqual(ring.states[s0], SlotState.WRITING)

        self.assertTrue(ring.mark_ready(s0, frame_id=1, write_fence_value=10))
        self.assertEqual(ring.states[s0], SlotState.READY)

        ring.begin_read(s0, watchdog_ready=True)
        self.assertEqual(ring.states[s0], SlotState.READING)

        rel = ring.release_after_submit(s0, release_fence_value=11)
        self.assertEqual(
            rel,
            {
                "type": "slot_release",
                "surface_id": "world_a_color",
                "slot": 0,
                "release_fence_value": 11,
            },
        )
        self.assertEqual(ring.states[s0], SlotState.FREE)

        # Next acquisitions rotate cleanly across all 3 slots, then exhaust.
        acquired = [ring.acquire_for_write(frame_id=i) for i in (2, 3, 4)]
        self.assertEqual(acquired, [1, 2, 0])
        with self.assertRaises(RuntimeError):
            ring.acquire_for_write(frame_id=5)

    def test_stale_frame_id_is_dropped(self) -> None:
        ring = self._make_ring()
        s0 = ring.acquire_for_write(frame_id=10)
        self.assertTrue(ring.mark_ready(s0, frame_id=10, write_fence_value=100))
        ring.begin_read(s0, watchdog_ready=True)
        ring.release_after_submit(s0, release_fence_value=101)

        s1 = ring.acquire_for_write(frame_id=9)
        ok = ring.mark_ready(s1, frame_id=9, write_fence_value=99)
        self.assertFalse(ok)
        self.assertEqual(ring.states[s1], SlotState.FREE)
        self.assertEqual(ring.latest_committed_frame_id, 10)

    def test_misrouted_stale_frame_id_raises_without_freeing_active_slot(self) -> None:
        ring = self._make_ring()
        s0 = ring.acquire_for_write(frame_id=10)
        self.assertTrue(ring.mark_ready(s0, frame_id=10, write_fence_value=100))
        ring.begin_read(s0, watchdog_ready=True)
        ring.release_after_submit(s0, release_fence_value=101)

        active_slot = ring.acquire_for_write(frame_id=11)
        with self.assertRaises(ValueError):
            ring.mark_ready(active_slot, frame_id=9, write_fence_value=99)
        self.assertEqual(ring.states[active_slot], SlotState.WRITING)
        self.assertEqual(ring.slot_frame_ids[active_slot], 11)

    def test_watchdog_timeout_quarantines_slot_faults_and_tears_down(self) -> None:
        ring = self._make_ring()
        s0 = ring.acquire_for_write(frame_id=1)
        # Watchdog fails directly from WRITING (producer hung before commit).
        with self.assertRaises(TimeoutError):
            ring.begin_read(s0, watchdog_ready=False)

        self.assertEqual(ring.states[s0], SlotState.QUARANTINED)
        self.assertTrue(ring.faulted)
        self.assertTrue(ring.sealed_fallback)

        # Late reply and re-acquire must never reuse the quarantined slot.
        self.assertFalse(ring.mark_ready(s0, frame_id=1, write_fence_value=50))
        self.assertEqual(ring.states[s0], SlotState.QUARANTINED)
        with self.assertRaises(RuntimeError):
            ring.release_after_submit(s0, release_fence_value=51)
        with self.assertRaises(RuntimeError):
            ring.acquire_for_write(frame_id=2)

        # teardown() transitions QUARANTINED -> FAULTED.
        ring.teardown()
        self.assertEqual(ring.states[s0], SlotState.FAULTED)
        self.assertTrue(ring.faulted)
        self.assertTrue(ring.sealed_fallback)

        # Also verify watchdog failure from READY state.
        ring2 = self._make_ring()
        r0 = ring2.acquire_for_write(frame_id=1)
        self.assertTrue(ring2.mark_ready(r0, frame_id=1, write_fence_value=1))
        with self.assertRaises(TimeoutError):
            ring2.begin_read(r0, watchdog_ready=False)
        self.assertEqual(ring2.states[r0], SlotState.QUARANTINED)
        self.assertTrue(ring2.faulted)

    def test_begin_read_on_free_slot_does_not_quarantine_or_fault(self) -> None:
        ring = self._make_ring()
        with self.assertRaises(RuntimeError):
            ring.begin_read(0, watchdog_ready=False)
        self.assertEqual(ring.states[0], SlotState.FREE)
        self.assertFalse(ring.faulted)
        self.assertFalse(ring.sealed_fallback)


class DiffFramesTests(unittest.TestCase):
    def test_compare_arrays_thresholds(self) -> None:
        base = _make_pattern_images(128, 72)[0]
        identical = compare_arrays(base, base.copy())
        self.assertEqual(identical["mae"], 0.0)
        self.assertEqual(identical["p99"], 0.0)
        self.assertEqual(identical["max_err"], 0.0)
        self.assertAlmostEqual(identical["ssim"], 1.0, places=9)
        self.assertTrue(identical["passed"])

        plus_one = np.clip(base.astype(np.int16) + 1, 0, 255).astype(np.uint8)
        one_lsb = compare_arrays(base, plus_one)
        self.assertLessEqual(one_lsb["mae"], 1.0)
        self.assertLessEqual(one_lsb["p99"], 1.0)
        self.assertGreaterEqual(one_lsb["ssim"], 0.995)
        self.assertTrue(one_lsb["passed"])

        corrupted = 255 - base
        bad = compare_arrays(base, corrupted)
        self.assertFalse(bad["passed"])
        self.assertGreater(bad["mae"], 1.5)

    def test_cli_exit_codes(self) -> None:
        import pygame as pg

        base = _make_pattern_images(64, 36)[0]
        corrupted = 255 - base
        with tempfile.TemporaryDirectory() as tmp:
            ref_path = Path(tmp) / "ref.png"
            same_path = Path(tmp) / "same.png"
            bad_path = Path(tmp) / "bad.png"
            for path, arr in ((ref_path, base), (same_path, base), (bad_path, corrupted)):
                surf = pg.image.frombuffer(arr.tobytes(), (64, 36), "RGB")
                pg.image.save(surf, str(path))

            ok = subprocess.run(
                [sys.executable, str(DIFF_SCRIPT), str(ref_path), str(same_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertTrue(json.loads(ok.stdout)["passed"])

            fail = subprocess.run(
                [sys.executable, str(DIFF_SCRIPT), str(ref_path), str(bad_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(fail.returncode, 1, fail.stdout + fail.stderr)
            self.assertFalse(json.loads(fail.stdout)["passed"])


class ApertureCountParityTests(unittest.TestCase):
    def test_fast_aperture_count_matches_mask(self) -> None:
        width, height = 640, 360
        f, u, v = make_grid(width, height)
        poses = [
            Player(x=0.0, z=4.3, yaw=0.0, side=0),
            Player(x=0.0, z=4.3, yaw=0.0, side=1),
            Player(x=0.8, z=3.2, yaw=-0.35, side=0),
            Player(x=-2.2, z=6.0, yaw=-0.45, side=0),
            Player(x=0.0, z=0.25, yaw=0.0, side=0),
            Player(x=0.0, z=0.05, yaw=0.0, side=0),
            Player(x=0.3, z=4.3, yaw=math.pi, side=0),
            Player(x=-1.5, z=4.3, yaw=math.pi, side=1),
            Player(x=2.8, z=1.1, yaw=1.15, side=0),
            Player(x=-2.8, z=1.1, yaw=-1.15, side=1),
            Player(x=0.0, z=1.0, yaw=math.pi / 2, side=0),
            Player(x=0.0, z=1.0, yaw=-math.pi / 2, side=0),
        ]
        for p in poses:
            expected = int(np.count_nonzero(mask(p, u, v)[0]))
            got = count_aperture_pixels(p, width, height, f=f, v=v)
            self.assertEqual(got, expected, f"Mismatch for pose {p}")


class GpuShaderParityTests(unittest.TestCase):
    def test_gpu_shader_matches_cpu_reference_across_six_poses(self) -> None:
        if not gpu_is_available():
            self.skipTest("moderngl standalone OpenGL 3.3+ context unavailable")

        width, height = 640, 360
        cpu = CpuRgbCompositor(width=width, height=height)
        images = _make_pattern_images(width=width, height=height)
        images_bottom_up = {k: np.ascontiguousarray(v[::-1]) for k, v in images.items()}

        poses: list[tuple[str, Player, dict[int, bool] | None]] = [
            ("side0_center", Player(x=0.0, z=4.3, yaw=0.0, side=0), None),
            ("side1_center", Player(x=0.0, z=4.3, yaw=0.0, side=1), None),
            ("oblique_yaw", Player(x=0.8, z=3.2, yaw=-0.35, side=0), None),
            ("near_threshold", Player(x=0.0, z=0.25, yaw=0.0, side=0), None),
            ("hidden_yaw_pi", Player(x=0.3, z=4.3, yaw=math.pi, side=0), None),
            ("bottom_up_flip", Player(x=-0.3, z=3.5, yaw=0.18, side=0), {0: True, 1: True}),
        ]

        with GpuShaderCompositor(width=width, height=height) as gpu:
            for label, player, bottom_up_map in poses:
                # CpuRgbCompositor always receives top-down images (flip happens in normalize_buffer).
                ref, cpu_stats = cpu.composite(images, player)
                gpu_inputs = images_bottom_up if bottom_up_map else images
                got = gpu.composite(gpu_inputs, player, bottom_up_by_side=bottom_up_map)

                self.assertEqual(got.shape, ref.shape, label)
                self.assertEqual(got.dtype, np.uint8, label)
                self.assertEqual(gpu.last_stats["aperture_px"], cpu_stats["aperture_px"], label)

                metrics = compare_arrays(ref, got)
                self.assertLessEqual(metrics["mae"], 1.5, f"{label}: {metrics}")
                self.assertLessEqual(metrics["p99"], 6.0, f"{label}: {metrics}")
                self.assertGreaterEqual(metrics["ssim"], 0.995, f"{label}: {metrics}")
                self.assertTrue(metrics["passed"], f"{label}: {metrics}")

    def test_registry_compositor_mode_selection(self) -> None:
        cpu_comp = select_compositor(CPU_TRANSPORT, width=64, height=36, compositor_mode="cpu")
        self.assertIsInstance(cpu_comp, CpuRgbCompositor)

        auto_comp = select_compositor(CPU_TRANSPORT, width=64, height=36, compositor_mode="auto")
        if hasattr(auto_comp, "close"):
            auto_comp.close()

        if gpu_is_available():
            gpu_comp = select_compositor(CPU_TRANSPORT, width=64, height=36, compositor_mode="gpu")
            self.assertIsInstance(gpu_comp, GpuShaderCompositor)
            gpu_comp.close()


class SkipRenderSessionTests(unittest.TestCase):
    def test_v02_skip_hidden_render_keeps_sim_ticking_and_allows_empty_planes(self) -> None:
        mock_script = r"""
import json, os, socket, struct, sys
from pathlib import Path

log_path = Path(sys.argv[1])
port = int(sys.argv[sys.argv.index("--port") + 1])
width = int(sys.argv[sys.argv.index("--width") + 1])
height = int(sys.argv[sys.argv.index("--height") + 1])
adapter_id = os.environ["RELAY_ADAPTER_ID"]
token = os.environ["RELAY_AUTH_TOKEN"]
rgb_len = width * height * 3
solid = (bytes([20, 120, 220]) if adapter_id == "world_a" else bytes([220, 120, 20])) * (width * height)

def send_frame(sock, msg, planes=None):
    jb = json.dumps(msg).encode("utf-8")
    data = struct.pack("<I", len(jb)) + jb
    if planes:
        data += b"".join(planes)
    sock.sendall(data)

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

records = []
sock = socket.create_connection(("127.0.0.1", port), timeout=5.0)
try:
    send_frame(sock, {
        "type": "hello",
        "protocol_version": "0.2.0",
        "adapter_id": adapter_id,
        "token": token,
        "pid": os.getpid(),
        "engine": {"name": "mock_skip", "version": "1.0"},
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
            records.append({"frame_id": msg["frame_id"], "active": msg["active"], "skip_render": msg["skip_render"], "sim_time_s": msg["sim_time_s"]})
            if msg["skip_render"]:
                send_frame(sock, {"type": "frame_resp", "frame_id": msg["frame_id"], "status": "ok", "inline_planes": []})
            else:
                send_frame(sock, {
                    "type": "frame_resp",
                    "frame_id": msg["frame_id"],
                    "status": "ok",
                    "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": rgb_len}],
                }, [solid])
finally:
    sock.close()
    log_path.write_text(json.dumps(records), encoding="utf-8")
"""
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            script = out_dir / "mock_skip.py"
            script.write_text(mock_script, encoding="utf-8")
            log_a = out_dir / "log_a.json"
            log_b = out_dir / "log_b.json"
            adapters = [
                {
                    "id": "world_a",
                    "title": "WORLD A",
                    "platforms": ["windows", "linux"],
                    "command": {
                        "windows": ["{python}", str(script), str(log_a)],
                        "linux": ["{python}", str(script), str(log_a)],
                    },
                },
                {
                    "id": "world_b",
                    "title": "WORLD B",
                    "platforms": ["windows", "linux"],
                    "command": {
                        "windows": ["{python}", str(script), str(log_b)],
                        "linux": ["{python}", str(script), str(log_b)],
                    },
                },
            ]
            session = Session(
                width=32,
                height=18,
                out_dir=out_dir,
                adapters=adapters,
                protocol="v0.2",
                transport="cpu",
                compositor="cpu",
                skip_hidden_render=True,
            )
            single_frame_bytes = 32 * 18 * 3
            try:
                session.launch()
                # Frame 1: visible portal -> both sides render.
                session.frame(Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.1)
                self.assertGreater(session.last_metrics["aperture_px"], 0)
                self.assertEqual(session.last_metrics["bytes_rx_total"], 2 * single_frame_bytes)
                # Frame 2: facing away (yaw=pi) -> remote world_b receives skip_render=True.
                session.frame(Player(x=0.0, z=4.3, yaw=math.pi, side=0), 0.2)
                self.assertEqual(session.last_metrics["aperture_px"], 0)
                self.assertEqual(session.last_metrics["bytes_rx_total"], single_frame_bytes)
            finally:
                session.close()

            recs_a = json.loads(log_a.read_text(encoding="utf-8"))
            recs_b = json.loads(log_b.read_text(encoding="utf-8"))
            self.assertEqual(len(recs_a), 2)
            self.assertEqual(len(recs_b), 2)
            self.assertEqual([r["skip_render"] for r in recs_a], [False, False])
            self.assertEqual([r["skip_render"] for r in recs_b], [False, True])
            self.assertAlmostEqual(recs_b[1]["sim_time_s"], 0.2)


if __name__ == "__main__":
    unittest.main()
