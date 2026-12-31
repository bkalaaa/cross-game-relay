"""Phase 2 W2.4/W2.5 tests: 16-bit frame barcode, GPU transport channels, and live v0.2 sweep."""

from __future__ import annotations

import json
import os
import socket
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import numpy as np

import relay as relay_cli
from relay.compositor.gpu_compositor import is_available as gpu_is_available
from relay.portal.geometry import Player
from relay.session.session import Session
from relay.transport.barcode import (
    BARCODE_BITS,
    BARCODE_ROW_HEIGHT,
    MIN_BARCODE_HEIGHT,
    MIN_BARCODE_WIDTH,
    decode_barcode,
    stamp_barcode,
    verify_frame_barcode,
)
from relay.transport.framing import ERR_FORMAT_UNSUPPORTED, ProtocolError
from relay.transport.gpu_linux import LinuxDmaBufChannel
from relay.transport.gpu_win32 import (
    Win32SharedSurfaceChannel,
    query_dxgi_primary_adapter_luid,
)
from relay.transport.ring import SharedSurfaceDesc, SlotState


def _make_mem_fd(payload: bytes) -> int:
    if hasattr(os, "memfd_create"):
        fd = os.memfd_create("relay_dmabuf_test")
    else:
        tf = tempfile.TemporaryFile()
        fd = os.dup(tf.fileno())
        tf.close()
    os.write(fd, payload)
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


class BarcodeTests(unittest.TestCase):
    def test_round_trip_boundary_values_and_widths(self) -> None:
        boundary_ids = (0, 1, 0x5555, 0xAAAA, 12345, 65535)
        for width, height in ((128, 16), (130, 32), (640, 360)):
            for frame_id in boundary_ids:
                img = np.full((height, width, 3), 90, dtype=np.uint8)
                stamp_barcode(img, frame_id)
                top_id, bottom_id = decode_barcode(img)
                self.assertEqual(top_id, frame_id, f"w={width} id={frame_id}")
                self.assertEqual(bottom_id, frame_id, f"w={width} id={frame_id}")
                res = verify_frame_barcode(img, frame_id)
                self.assertEqual(
                    res,
                    {
                        "top_id": frame_id,
                        "bottom_id": frame_id,
                        "tearing": False,
                        "stale": False,
                        "ok": True,
                    },
                )
                # Bottom-up vertical flip preserves the barcode identically.
                flipped = np.ascontiguousarray(img[::-1])
                self.assertEqual(verify_frame_barcode(flipped, frame_id)["ok"], True)

    def test_rgba_stamp_preserves_opaque_alpha(self) -> None:
        img = np.zeros((32, 160, 4), dtype=np.uint8)
        stamp_barcode(img, 0xA55A)
        self.assertEqual(verify_frame_barcode(img, 0xA55A)["ok"], True)
        self.assertTrue(np.all(img[:BARCODE_ROW_HEIGHT, :, 3] == 255))
        self.assertTrue(np.all(img[-BARCODE_ROW_HEIGHT:, :, 3] == 255))

    def test_detects_torn_and_stale_frames(self) -> None:
        top_img = np.zeros((32, 160, 3), dtype=np.uint8)
        bot_img = np.zeros((32, 160, 3), dtype=np.uint8)
        stamp_barcode(top_img, 42)
        stamp_barcode(bot_img, 43)

        torn = top_img.copy()
        torn[-BARCODE_ROW_HEIGHT:, :, :] = bot_img[-BARCODE_ROW_HEIGHT:, :, :]
        res_torn = verify_frame_barcode(torn, 42)
        self.assertEqual(res_torn["top_id"], 42)
        self.assertEqual(res_torn["bottom_id"], 43)
        self.assertTrue(res_torn["tearing"])
        self.assertTrue(res_torn["stale"])
        self.assertFalse(res_torn["ok"])

        stale = np.zeros((32, 160, 3), dtype=np.uint8)
        stamp_barcode(stale, 41)
        res_stale = verify_frame_barcode(stale, 42)
        self.assertEqual(res_stale["top_id"], 41)
        self.assertEqual(res_stale["bottom_id"], 41)
        self.assertFalse(res_stale["tearing"])
        self.assertTrue(res_stale["stale"])
        self.assertFalse(res_stale["ok"])

    def test_rejects_invalid_images_and_inputs(self) -> None:
        with self.assertRaises(ValueError):
            stamp_barcode(np.zeros((MIN_BARCODE_HEIGHT, MIN_BARCODE_WIDTH - 1, 3), dtype=np.uint8), 1)
        with self.assertRaises(ValueError):
            stamp_barcode(np.zeros((MIN_BARCODE_HEIGHT - 1, MIN_BARCODE_WIDTH, 3), dtype=np.uint8), 1)
        with self.assertRaises(ValueError):
            stamp_barcode(np.zeros((32, 160, 3), dtype=np.float32), 1)
        ro = np.zeros((32, 160, 3), dtype=np.uint8)
        ro.setflags(write=False)
        with self.assertRaises(ValueError):
            stamp_barcode(ro, 1)
        self.assertEqual(BARCODE_BITS, 16)
        self.assertEqual(BARCODE_ROW_HEIGHT, 8)


class Win32ChannelTests(unittest.TestCase):
    def test_query_dxgi_luid_graceful_on_non_windows(self) -> None:
        if sys.platform != "win32":
            self.assertIsNone(query_dxgi_primary_adapter_luid())

    def test_export_release_symmetric_close_and_quarantine(self) -> None:
        dup_calls: list[tuple[int, int]] = []
        closed_handles: list[int] = []

        def fake_dup(handle: int, child_pid: int) -> int:
            dup_calls.append((handle, child_pid))
            return handle + 0x1000

        def fake_close(handle: int) -> None:
            closed_handles.append(handle)

        ch = Win32SharedSurfaceChannel(
            surface_id="world_a_color",
            width=1280,
            height=720,
            adapter_luid="0x00000000_0x00014a3c",
            source_handles=[0x100, 0x104, 0x108],
            fence_handle=0x10C,
            origin="top_left",
            frame_timeout_ms=50.0,
            dup_fn=fake_dup,
            close_fn=fake_close,
        )
        msg = ch.export_to_child(4321)
        self.assertEqual(
            dup_calls,
            [(0x100, 4321), (0x104, 4321), (0x108, 4321), (0x10C, 4321)],
        )
        desc = SharedSurfaceDesc.from_wire(msg)
        self.assertEqual(desc.transport, "gpu_win32_nt")
        self.assertEqual(desc.sync_kind, "d3d12_fence")
        self.assertEqual(desc.colorspace, "srgb_encoded_unorm")
        self.assertEqual(desc.format, "R8G8B8A8_UNORM")
        self.assertEqual([s.handle for s in desc.slots], ["0x00001100", "0x00001104", "0x00001108"])
        self.assertEqual(desc.sync["fence_handle"], "0x0000110C")

        # Normal frame lifecycle: begin_frame -> commit_and_begin_read -> release_slot.
        slot = ch.begin_frame(1, now_monotonic=10.0)
        self.assertEqual(slot, 0)
        self.assertTrue(
            ch.commit_and_begin_read(slot, 1, 10, fence_completed=True, now_monotonic=10.01)
        )
        rel = ch.release_slot(slot, 11)
        self.assertEqual(
            rel,
            {
                "type": "slot_release",
                "surface_id": "world_a_color",
                "slot": 0,
                "release_fence_value": 11,
            },
        )
        self.assertEqual(ch.ring.states[slot], SlotState.FREE)

        # A complete fence is accepted however late the host gets here (the 50 ms budget is over).
        late_slot = ch.begin_frame(2, now_monotonic=15.0)
        self.assertTrue(
            ch.commit_and_begin_read(late_slot, 2, 15, fence_completed=True, now_monotonic=19.0)
        )
        ch.release_slot(late_slot, 16)

        # An incomplete fence quarantines slot without reuse (TDR prevention).
        stuck_slot = ch.begin_frame(3, now_monotonic=20.0)
        with self.assertRaisesRegex(TimeoutError, r"fence not complete .* 100\.0 ms after dispatch"):
            ch.commit_and_begin_read(stuck_slot, 3, 20, fence_completed=False, now_monotonic=20.1)
        self.assertEqual(ch.ring.states[stuck_slot], SlotState.QUARANTINED)
        self.assertTrue(ch.ring.faulted)
        self.assertTrue(ch.ring.sealed_fallback)
        with self.assertRaises(RuntimeError):
            ch.begin_frame(4, now_monotonic=21.0)

        ch.teardown()
        self.assertEqual(ch.ring.states[stuck_slot], SlotState.FAULTED)
        self.assertEqual(closed_handles, [0x100, 0x104, 0x108, 0x10C])
        # Second close is idempotent.
        ch.close_host_handles()
        self.assertEqual(closed_handles, [0x100, 0x104, 0x108, 0x10C])

    def test_close_host_handles_continues_after_error(self) -> None:
        closed: list[int] = []

        def flaky_close(handle: int) -> None:
            closed.append(handle)
            if handle == 0x20:
                raise OSError("boom")

        ch = Win32SharedSurfaceChannel(
            surface_id="s",
            width=64,
            height=64,
            adapter_luid="0x0_0x1",
            source_handles=[0x10, 0x20, 0x30],
            fence_handle=0x40,
            close_fn=flaky_close,
        )
        with self.assertRaises(OSError):
            ch.close_host_handles()
        self.assertEqual(closed, [0x10, 0x20, 0x30, 0x40])


class LinuxDmaBufChannelTests(unittest.TestCase):
    def test_rejects_timeline_semaphore_sync_kind(self) -> None:
        with self.assertRaises(ProtocolError) as ctx:
            LinuxDmaBufChannel(
                surface_id="lin_bad",
                width=64,
                height=64,
                device_uuid="00112233-4455-6677-8899-aabbccddeeff",
                slot_fds=[10, 11, 12],
                write_done_fds=[13, 14, 15],
                read_done_fds=[16, 17, 18],
                drm_modifiers=["0x1", "0x1", "0x1"],
                sync_kind="timeline_fence",
            )
        self.assertEqual(ctx.exception.code, ERR_FORMAT_UNSUPPORTED)

    @unittest.skipIf(sys.platform == "win32", "AF_UNIX SCM_RIGHTS is Linux/POSIX-only")
    def test_af_unix_sideband_fd_round_trip_and_quarantine(self) -> None:
        slot_payloads = [f"slot-{i}".encode("ascii") for i in range(3)]
        write_payloads = [f"wsem-{i}".encode("ascii") for i in range(3)]
        read_payloads = [f"rsem-{i}".encode("ascii") for i in range(3)]
        all_payloads = slot_payloads + write_payloads + read_payloads

        slot_fds = [_make_mem_fd(p) for p in slot_payloads]
        write_fds = [_make_mem_fd(p) for p in write_payloads]
        read_fds = [_make_mem_fd(p) for p in read_payloads]

        ch = LinuxDmaBufChannel(
            surface_id="world_b_color",
            width=160,
            height=90,
            device_uuid="00112233-4455-6677-8899-aabbccddeeff",
            slot_fds=slot_fds,
            write_done_fds=write_fds,
            read_done_fds=read_fds,
            drm_modifiers=["0x0100000000000001"] * 3,
            origin="bottom_left",
            frame_timeout_ms=50.0,
        )
        sock_dir = ch.socket_path.parent
        recv_fds: list[int] = []
        client: socket.socket | None = None
        server_conn: socket.socket | None = None
        try:
            self.assertEqual(stat.S_IMODE(os.stat(sock_dir).st_mode), 0o700)
            listener = ch.create_sideband_listener()
            self.assertEqual(stat.S_IMODE(os.stat(ch.socket_path).st_mode), 0o600)

            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            client.connect(str(ch.socket_path))
            server_conn, _ = listener.accept()

            sent_msg = ch.send_surface_bundle(server_conn)
            recv_msg, recv_fds = LinuxDmaBufChannel.recv_surface_bundle(client, max_fds=16)

            self.assertEqual(recv_msg, sent_msg)
            desc = SharedSurfaceDesc.from_wire(recv_msg)
            self.assertEqual(desc.transport, "gpu_linux_dmabuf")
            self.assertEqual(desc.sync_kind, "binary_semaphore_pair")
            self.assertEqual(len(recv_fds), 9)
            for idx, expected in enumerate(all_payloads):
                os.lseek(recv_fds[idx], 0, os.SEEK_SET)
                self.assertEqual(os.read(recv_fds[idx], 64), expected)

            # Verify slot watchdog quarantine path.
            s0 = ch.begin_frame(1, now_monotonic=1.0)
            self.assertTrue(
                ch.commit_and_begin_read(s0, 1, 1, semaphore_ready=True, now_monotonic=1.01)
            )
            rel = ch.release_slot(s0, 2)
            self.assertEqual(rel["type"], "slot_release")

            # A signaled semaphore is accepted however late the host gets here.
            s_late = ch.begin_frame(2, now_monotonic=2.0)
            self.assertTrue(
                ch.commit_and_begin_read(s_late, 2, 2, semaphore_ready=True, now_monotonic=60.0)
            )
            ch.release_slot(s_late, 3)

            s1 = ch.begin_frame(3, now_monotonic=70.0)
            with self.assertRaises(TimeoutError):
                ch.commit_and_begin_read(s1, 3, 4, semaphore_ready=False, now_monotonic=70.01)
            self.assertEqual(ch.ring.states[s1], SlotState.QUARANTINED)
            self.assertTrue(ch.ring.faulted)
        finally:
            for fd in recv_fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if client is not None:
                client.close()
            if server_conn is not None:
                server_conn.close()
            ch.teardown()

        self.assertFalse(sock_dir.exists())


class LiveBarcodeSweepSessionTests(unittest.TestCase):
    _MOCK_ADAPTER = r"""
import json, os, socket, struct, sys
from pathlib import Path
import numpy as np

repo_root = sys.argv[1]
origin = sys.argv[2]
fault_mode = sys.argv[3]
sys.path.insert(0, repo_root)
from relay.transport.barcode import BARCODE_ROW_HEIGHT, stamp_barcode

adapter_id = os.environ["RELAY_ADAPTER_ID"]
host = os.environ.get("RELAY_HOST", "127.0.0.1")
port = int(os.environ["RELAY_PORT"])
token = os.environ["RELAY_AUTH_TOKEN"]
args = sys.argv[1:]
width = int(args[args.index("--width") + 1])
height = int(args[args.index("--height") + 1])

def send_frame(sock, msg, payload=b""):
    jb = json.dumps(msg, separators=(",", ":")).encode("utf-8")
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

base = np.full((height, width, 3), 40 if origin == "top_left" else 180, dtype=np.uint8)
sock = socket.create_connection((host, port), timeout=5.0)
try:
    send_frame(sock, {
        "type": "hello",
        "protocol_version": "0.2.0",
        "adapter_id": adapter_id,
        "token": token,
        "pid": os.getpid(),
        "engine": {"name": "mock_barcode", "version": "1.0"},
        "capabilities": {
            "transports": ["cpu_rgb8_tcp"],
            "sync_kinds": [],
            "origin": origin,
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
        if msg.get("type") == "heartbeat":
            send_frame(sock, {"type": "heartbeat_ack", "seq": msg.get("seq", 0), "monotonic_ms": 0})
            continue
        if msg.get("type") == "frame_req":
            fid = int(msg["frame_id"])
            if msg.get("skip_render"):
                send_frame(sock, {"type": "frame_resp", "frame_id": fid, "status": "ok", "inline_planes": []})
                continue
            img = base.copy()
            if msg.get("debug_barcode"):
                if fault_mode == "torn" and fid == 2:
                    stamp_barcode(img, fid)
                    alt = base.copy()
                    stamp_barcode(alt, fid + 1)
                    img[-BARCODE_ROW_HEIGHT:, :, :] = alt[-BARCODE_ROW_HEIGHT:, :, :]
                elif fault_mode == "stale" and fid == 2:
                    stamp_barcode(img, max(0, fid - 1))
                else:
                    stamp_barcode(img, fid)
            payload = img.tobytes()
            send_frame(sock, {
                "type": "frame_resp",
                "frame_id": fid,
                "status": "ok",
                "hud_kv": {"score": 0},
                "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": len(payload)}],
            }, payload)
finally:
    sock.close()
"""

    def _make_adapters(self, script: Path, fault_a: str = "clean", fault_b: str = "clean") -> list[dict[str, Any]]:
        repo_root = str(Path(__file__).resolve().parents[1])
        return [
            {
                "id": "world_a",
                "title": "WORLD A",
                "platforms": ["windows", "linux"],
                "command": {
                    "windows": ["{python}", str(script), repo_root, "top_left", fault_a],
                    "linux": ["{python}", str(script), repo_root, "top_left", fault_a],
                },
            },
            {
                "id": "world_b",
                "title": "WORLD B",
                "platforms": ["windows", "linux"],
                "command": {
                    "windows": ["{python}", str(script), repo_root, "bottom_left", fault_b],
                    "linux": ["{python}", str(script), repo_root, "bottom_left", fault_b],
                },
            },
        ]

    def test_v02_gpu_compositor_sinusoidal_yaw_sweep_zero_tearing_zero_stale(self) -> None:
        if not gpu_is_available():
            self.skipTest("moderngl standalone OpenGL 3.3+ context unavailable")

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            script = out_dir / "mock_barcode_adapter.py"
            script.write_text(self._MOCK_ADAPTER, encoding="utf-8")
            session = Session(
                width=160,
                height=90,
                out_dir=out_dir,
                adapters=self._make_adapters(script),
                protocol="v0.2",
                transport="cpu",
                compositor="gpu",
                debug_barcode=True,
            )
            try:
                session.launch()
                report = relay_cli.run_barcode_sweep(
                    session,
                    n_frames=120,
                    out_dir=out_dir,
                    renderer_kind="software",
                )
            finally:
                session.close()

            self.assertTrue(report["passed"])
            self.assertEqual(report["checked_frames"], 240)
            self.assertEqual(report["tearing_frames"], 0)
            self.assertEqual(report["stale_frames"], 0)
            self.assertTrue((out_dir / "barcode_report.json").exists())
            saved = json.loads((out_dir / "barcode_report.json").read_text(encoding="utf-8"))
            self.assertEqual(saved, report)

    def test_v02_barcode_detects_injected_tearing_stale_and_ignores_skipped_frames(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            script = out_dir / "mock_barcode_fault.py"
            script.write_text(self._MOCK_ADAPTER, encoding="utf-8")
            session = Session(
                width=160,
                height=90,
                out_dir=out_dir,
                adapters=self._make_adapters(script, fault_a="torn", fault_b="stale"),
                protocol="v0.2",
                transport="cpu",
                compositor="cpu",
                skip_hidden_render=True,
                debug_barcode=True,
            )
            try:
                session.launch()
                session.frame(Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.1)
                self.assertEqual(session.barcode_stats["tearing_frames"], 0)
                self.assertEqual(session.barcode_stats["stale_frames"], 0)

                session.frame(Player(x=0.0, z=4.3, yaw=0.0, side=0), 0.2)
                self.assertEqual(session.barcode_stats["tearing_frames"], 1)
                self.assertEqual(session.barcode_stats["stale_frames"], 2)

                # Frame 3 faces away: world_b is skipped (cached frame must not trigger false stale).
                session.frame(Player(x=0.0, z=4.3, yaw=3.14159265, side=0), 0.3)
                self.assertEqual(session.barcode_stats["checked_frames"], 5)
                self.assertEqual(session.barcode_stats["tearing_frames"], 1)
                self.assertEqual(session.barcode_stats["stale_frames"], 2)
            finally:
                session.close()


if __name__ == "__main__":
    unittest.main()
