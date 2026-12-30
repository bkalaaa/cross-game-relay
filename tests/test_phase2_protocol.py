"""Phase 2 W2.1 tests: v0.2 framing, handles, registries, handshake, live session & INV-02 lint."""

from __future__ import annotations

import hashlib
import os
import re
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

import numpy as np

from relay.compositor.cpu_rgb import CpuRgbCompositor
from relay.compositor.registry import select_compositor
from relay.portal.geometry import Player, mask
from relay.session.handshake import negotiate_hello, resolve_adapter_command
from relay.session.session import Session
from relay.session.supervision import SocketBuffer
from relay.transport.framing import (
    ERR_ADAPTER_MISMATCH,
    ERR_BAD_TOKEN,
    ERR_DUPLICATE_ID,
    ERR_FORMAT_UNSUPPORTED,
    ERR_FRAME_TOO_LARGE,
    ERR_VERSION_MISMATCH,
    MAX_CONTROL_MSG,
    MAX_INLINE_BYTES,
    PROTOCOL_VERSION_V02,
    FrameChannel,
    FrameDecoder,
    ProtocolError,
    encode_frame,
)
from relay.transport.handles import recv_fds_unix, send_fds_unix
from relay.transport.registry import select_transport

ROOT = Path(__file__).resolve().parent.parent
RELAY_PKG_DIR = ROOT / "relay"


def _make_socketpair() -> tuple[socket.socket, socket.socket]:
    if hasattr(socket, "socketpair"):
        return socket.socketpair()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    cli = socket.create_connection(srv.getsockname())
    conn, _ = srv.accept()
    srv.close()
    return cli, conn


def _make_tcp_pair() -> tuple[socket.socket, socket.socket]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    cli = socket.create_connection(srv.getsockname())
    conn, _ = srv.accept()
    srv.close()
    return cli, conn


def _sample_hello(
    *,
    adapter_id: str = "world_a",
    token: str = "secret-token",
    protocol_version: str = PROTOCOL_VERSION_V02,
    capabilities: dict[str, Any] | None = None,
    adapter_luid: str | None = None,
    device_uuid: str | None = None,
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "type": "hello",
        "protocol_version": protocol_version,
        "adapter_id": adapter_id,
        "token": token,
        "pid": os.getpid(),
        "engine": {"name": "mock_engine", "version": "1.0.0"},
        "capabilities": capabilities
        if capabilities is not None
        else {
            "transports": ["gpu_win32_nt", "gpu_linux_dmabuf", "cpu_rgb8_tcp"],
            "sync_kinds": ["d3d12_fence", "binary_semaphore_pair"],
            "origin": "top_left",
            "colorspace": "srgb_encoded_unorm",
            "control_mode": "host_locomotion",
            "platforms": ["windows", "linux"],
        },
        "theme": {"title": "MOCK WORLD"},
    }
    if adapter_luid is not None:
        msg["adapter_luid"] = adapter_luid
    if device_uuid is not None:
        msg["device_uuid"] = device_uuid
    return msg


class FramingTests(unittest.TestCase):
    def test_byte_by_byte_split_utf8_and_multi_plane(self) -> None:
        color = bytes((i * 3) % 256 for i in range(48))
        depth = struct.pack("<8f", *[float(i) * 0.25 for i in range(8)])
        msg = {
            "type": "frame_resp",
            "frame_id": 7,
            "status": "ok",
            "hud_kv": {"label": "Café — Ω 🚀"},
            "inline_planes": [
                {"plane": "color", "format": "RGB8", "byte_len": len(color)},
                {"plane": "empty", "format": "NONE", "byte_len": 0},
                {"plane": "depth", "format": "R32_SFLOAT", "byte_len": len(depth)},
            ],
        }
        wire = encode_frame(msg, [color, b"", depth])
        dec = FrameDecoder()
        decoded = []
        for i in range(len(wire)):
            dec.feed(wire[i : i + 1])
            frame = dec.pop_frame()
            if i < len(wire) - 1:
                self.assertIsNone(frame, f"Unexpected early frame at byte {i}")
            else:
                self.assertIsNotNone(frame)
                decoded.append(frame)

        self.assertEqual(len(decoded), 1)
        out_msg, planes = decoded[0]
        self.assertEqual(out_msg, msg)
        self.assertEqual(planes, [color, b"", depth])
        self.assertEqual(dec.buffered_bytes, 0)

    def test_coalesced_multi_frame_burst(self) -> None:
        p1 = b"\x01\x02\x03\x04\x05\x06"
        p2 = b"\xaa\xbb\xcc\xdd"
        frames_in = [
            ({"type": "heartbeat", "seq": 1}, []),
            (
                {
                    "type": "frame_resp",
                    "frame_id": 1,
                    "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": len(p1)}],
                },
                [p1],
            ),
            (
                {
                    "type": "frame_resp",
                    "frame_id": 2,
                    "inline_planes": [{"plane": "aux", "format": "RAW", "byte_len": len(p2)}],
                },
                [p2],
            ),
            ({"type": "shutdown", "reason": "done"}, []),
        ]
        burst = b"".join(encode_frame(m, pl) for m, pl in frames_in)
        dec = FrameDecoder()
        dec.feed(burst)
        frames_out = []
        while True:
            item = dec.pop_frame()
            if item is None:
                break
            frames_out.append(item)
        self.assertEqual(frames_out, frames_in)
        self.assertEqual(dec.buffered_bytes, 0)

    def test_rejects_zero_and_oversized_control_header_before_body(self) -> None:
        dec_zero = FrameDecoder()
        dec_zero.feed(struct.pack("<I", 0))
        with self.assertRaises(ProtocolError) as ctx_zero:
            dec_zero.pop_frame()
        self.assertEqual(ctx_zero.exception.code, ERR_FRAME_TOO_LARGE)
        # Decoder stays poisoned / fail-closed.
        with self.assertRaises(ProtocolError) as ctx_zero_again:
            dec_zero.pop_frame()
        self.assertEqual(ctx_zero_again.exception.code, ERR_FRAME_TOO_LARGE)

        dec_big = FrameDecoder()
        dec_big.feed(struct.pack("<I", MAX_CONTROL_MSG + 1))
        with self.assertRaises(ProtocolError) as ctx_big:
            dec_big.pop_frame()
        self.assertEqual(ctx_big.exception.code, ERR_FRAME_TOO_LARGE)

    def test_rejects_oversized_inline_planes_before_buffering_planes(self) -> None:
        msg = {
            "type": "frame_resp",
            "frame_id": 1,
            "inline_planes": [
                {"plane": "color", "format": "RGB8", "byte_len": MAX_INLINE_BYTES},
                {"plane": "extra", "format": "RGB8", "byte_len": 1},
            ],
        }
        import json

        raw_json = json.dumps(msg).encode("utf-8")
        dec = FrameDecoder()
        dec.feed(struct.pack("<I", len(raw_json)) + raw_json)
        with self.assertRaises(ProtocolError) as ctx:
            dec.pop_frame()
        self.assertEqual(ctx.exception.code, ERR_FRAME_TOO_LARGE)

        with self.assertRaises(ProtocolError) as enc_ctx:
            encode_frame(msg, [])
        self.assertEqual(enc_ctx.exception.code, ERR_FRAME_TOO_LARGE)

    def test_rejects_malformed_json_utf8_and_non_object(self) -> None:
        for payload in (b"{bad-json", b"\xff\xfe", b"[1, 2, 3]"):
            dec = FrameDecoder()
            dec.feed(struct.pack("<I", len(payload)) + payload)
            with self.assertRaises(ProtocolError) as ctx:
                dec.pop_frame()
            self.assertEqual(ctx.exception.code, ERR_FORMAT_UNSUPPORTED)

    def test_rejects_invalid_inline_plane_metadata_and_mismatched_encode(self) -> None:
        bad_msgs = [
            {"type": "x", "inline_planes": "not-a-list"},
            {"type": "x", "inline_planes": [{"plane": "", "format": "RGB8", "byte_len": 1}]},
            {"type": "x", "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": -1}]},
            {"type": "x", "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": True}]},
        ]
        import json

        for bad in bad_msgs:
            raw = json.dumps(bad).encode("utf-8")
            dec = FrameDecoder()
            dec.feed(struct.pack("<I", len(raw)) + raw)
            with self.assertRaises(ProtocolError) as ctx:
                dec.pop_frame()
            self.assertEqual(ctx.exception.code, ERR_FORMAT_UNSUPPORTED)

        valid_meta = {
            "type": "frame_resp",
            "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": 4}],
        }
        with self.assertRaises(ProtocolError):
            encode_frame(valid_meta, [b"12"])
        with self.assertRaises(ProtocolError):
            encode_frame(valid_meta, None)

        oversized_json = {"type": "big", "pad": "x" * (MAX_CONTROL_MSG + 10)}
        with self.assertRaises(ProtocolError) as ctx_json:
            encode_frame(oversized_json)
        self.assertEqual(ctx_json.exception.code, ERR_FRAME_TOO_LARGE)

    def test_frame_channel_single_writer_concurrent_stress(self) -> None:
        tx_sock, rx_sock = _make_socketpair()
        tx_sock.setblocking(False)
        rx_sock.setblocking(False)
        tx_chan = FrameChannel(SocketBuffer(tx_sock))
        rx_chan = FrameChannel(SocketBuffer(rx_sock))

        num_threads = 6
        per_thread = 10
        expected_total = num_threads * per_thread
        expected_digests: dict[tuple[int, int], str] = {}
        received: list[tuple[dict[str, Any], list[bytes]]] = []
        errors: list[BaseException] = []

        def _reader() -> None:
            try:
                while len(received) < expected_total:
                    received.append(rx_chan.recv_frame(timeout_s=10.0))
            except BaseException as exc:
                errors.append(exc)

        def _writer(tid: int) -> None:
            try:
                for seq in range(per_thread):
                    if seq % 2 == 0:
                        size = 49152 + (tid * 1024) + seq
                        payload = bytes([(tid * 37 + seq * 13 + i) % 256 for i in range(size)])
                        expected_digests[(tid, seq)] = hashlib.sha256(payload).hexdigest()
                        msg = {
                            "type": "frame_resp",
                            "tid": tid,
                            "seq": seq,
                            "inline_planes": [
                                {"plane": "color", "format": "RGB8", "byte_len": len(payload)}
                            ],
                        }
                        tx_chan.send_frame(msg, [payload], timeout_s=10.0)
                    else:
                        msg = {"type": "heartbeat", "tid": tid, "seq": seq}
                        tx_chan.send_frame(msg, timeout_s=10.0)
            except BaseException as exc:
                errors.append(exc)

        reader = threading.Thread(target=_reader, daemon=True)
        reader.start()
        writers = [threading.Thread(target=_writer, args=(t,), daemon=True) for t in range(num_threads)]
        for w in writers:
            w.start()
        for w in writers:
            w.join(timeout=10.0)
        reader.join(timeout=10.0)

        try:
            self.assertFalse(errors, f"Concurrent FrameChannel errors: {errors}")
            self.assertEqual(len(received), expected_total)
            seen_keys: set[tuple[int, int]] = set()
            for msg, planes in received:
                key = (msg["tid"], msg["seq"])
                self.assertNotIn(key, seen_keys)
                seen_keys.add(key)
                if key in expected_digests:
                    self.assertEqual(len(planes), 1)
                    self.assertEqual(hashlib.sha256(planes[0]).hexdigest(), expected_digests[key])
                else:
                    self.assertEqual(planes, [])
        finally:
            tx_chan.close()
            rx_chan.close()


class HandshakeAndRegistryTests(unittest.TestCase):
    def test_select_transport_platform_traits(self) -> None:
        caps = {
            "transports": ["gpu_win32_nt", "gpu_linux_dmabuf", "cpu_rgb8_tcp"],
            "sync_kinds": ["d3d12_fence", "binary_semaphore_pair"],
            "platforms": ["windows", "linux"],
        }
        self.assertEqual(select_transport(caps, requested="auto", platform_name="windows"), ("gpu_win32_nt", "d3d12_fence"))
        self.assertEqual(select_transport(caps, requested="auto", platform_name="linux"), ("gpu_linux_dmabuf", "binary_semaphore_pair"))
        self.assertEqual(select_transport(caps, requested="cpu", platform_name="windows"), ("cpu_rgb8_tcp", None))
        self.assertEqual(select_transport(caps, requested="cpu", platform_name="linux"), ("cpu_rgb8_tcp", None))

        cpu_only = {"transports": ["cpu_rgb8_tcp"], "sync_kinds": [], "platforms": ["linux"]}
        self.assertEqual(select_transport(cpu_only, requested="auto", platform_name="linux"), ("cpu_rgb8_tcp", None))
        with self.assertRaises(ProtocolError) as ctx_gpu:
            select_transport(cpu_only, requested="gpu", platform_name="linux")
        self.assertEqual(ctx_gpu.exception.code, ERR_FORMAT_UNSUPPORTED)

        win_only = {"transports": ["gpu_win32_nt", "cpu_rgb8_tcp"], "sync_kinds": ["d3d12_fence"], "platforms": ["windows"]}
        with self.assertRaises(ProtocolError) as ctx_plat:
            select_transport(win_only, requested="auto", platform_name="linux")
        self.assertEqual(ctx_plat.exception.code, ERR_FORMAT_UNSUPPORTED)

    def test_select_compositor(self) -> None:
        comp = select_compositor("cpu_rgb8_tcp")
        self.assertIsInstance(comp, CpuRgbCompositor)
        with self.assertRaises(ProtocolError) as ctx:
            select_compositor("gpu_win32_nt")
        self.assertEqual(ctx.exception.code, ERR_FORMAT_UNSUPPORTED)

    def test_negotiate_hello_validation_and_errors(self) -> None:
        allowed = {"world_a", "world_b"}
        all_compositors = frozenset({"gpu_win32_nt", "gpu_linux_dmabuf", "cpu_rgb8_tcp"})

        # Valid Windows auto negotiation when GPU compositor is registered
        ack_ok = negotiate_hello(
            _sample_hello(adapter_luid="0x0_0x1"),
            expected_token="secret-token",
            connected_ids=set(),
            allowed_ids=allowed,
            requested_transport="auto",
            host_adapter_luid="0x0_0x1",
            platform_name="windows",
            available_compositors=all_compositors,
        )
        self.assertTrue(ack_ok["accepted"])
        self.assertEqual(ack_ok["protocol_version"], PROTOCOL_VERSION_V02)
        self.assertEqual(ack_ok["selected_transport"], "gpu_win32_nt")
        self.assertEqual(ack_ok["selected_sync_kind"], "d3d12_fence")
        self.assertNotIn("error_code", ack_ok)

        # Dual GPU+CPU adapter with default registered compositors (CPU-only in W2.1):
        # auto falls back cleanly with compositor_unavailable; gpu rejects cleanly.
        ack_comp_auto = negotiate_hello(
            _sample_hello(adapter_luid="0x0_0x1"),
            expected_token="secret-token",
            connected_ids=set(),
            allowed_ids=allowed,
            requested_transport="auto",
            host_adapter_luid="0x0_0x1",
            platform_name="windows",
        )
        self.assertTrue(ack_comp_auto["accepted"])
        self.assertEqual(ack_comp_auto["selected_transport"], "cpu_rgb8_tcp")
        self.assertIsNone(ack_comp_auto["selected_sync_kind"])
        self.assertEqual(ack_comp_auto.get("fallback_reason"), "compositor_unavailable")

        ack_comp_gpu = negotiate_hello(
            _sample_hello(adapter_luid="0x0_0x1"),
            expected_token="secret-token",
            connected_ids=set(),
            allowed_ids=allowed,
            requested_transport="gpu",
            host_adapter_luid="0x0_0x1",
            platform_name="windows",
        )
        self.assertFalse(ack_comp_gpu["accepted"])
        self.assertEqual(ack_comp_gpu["error_code"], ERR_FORMAT_UNSUPPORTED)

        # Bad token & non-ASCII token (must return ERR_BAD_TOKEN, never raise TypeError)
        for bad_tok in ("wrong", "café"):
            ack_tok = negotiate_hello(
                _sample_hello(token=bad_tok),
                expected_token="secret-token",
                connected_ids=set(),
                allowed_ids=allowed,
            )
            self.assertFalse(ack_tok["accepted"])
            self.assertEqual(ack_tok["error_code"], ERR_BAD_TOKEN)

        # Version mismatch (including non-numeric patch strings)
        for bad_ver in ("0.1.0", "1.1.0", "2.0.0", "0.2.x", "0.2.1-alpha", "1.0.x", "0.2.²", 2):
            ack_ver = negotiate_hello(
                _sample_hello(protocol_version=bad_ver),  # type: ignore[arg-type]
                expected_token="secret-token",
                connected_ids=set(),
                allowed_ids=allowed,
            )
            self.assertFalse(ack_ver["accepted"])
            self.assertEqual(ack_ver["error_code"], ERR_VERSION_MISMATCH)

        # Duplicate ID
        ack_dup = negotiate_hello(
            _sample_hello(adapter_id="world_a"),
            expected_token="secret-token",
            connected_ids={"world_a"},
            allowed_ids=allowed,
        )
        self.assertFalse(ack_dup["accepted"])
        self.assertEqual(ack_dup["error_code"], ERR_DUPLICATE_ID)

        # Unknown ID
        ack_unk = negotiate_hello(
            _sample_hello(adapter_id="intruder"),
            expected_token="secret-token",
            connected_ids=set(),
            allowed_ids=allowed,
        )
        self.assertFalse(ack_unk["accepted"])
        self.assertEqual(ack_unk["error_code"], ERR_BAD_TOKEN)

        # LUID mismatch: auto falls back cleanly, gpu rejects, cpu accepts
        ack_luid_auto = negotiate_hello(
            _sample_hello(adapter_luid="0x0_0x2"),
            expected_token="secret-token",
            connected_ids=set(),
            allowed_ids=allowed,
            requested_transport="auto",
            host_adapter_luid="0x0_0x1",
            platform_name="windows",
            available_compositors=all_compositors,
        )
        self.assertTrue(ack_luid_auto["accepted"])
        self.assertEqual(ack_luid_auto["selected_transport"], "cpu_rgb8_tcp")
        self.assertIsNone(ack_luid_auto["selected_sync_kind"])
        self.assertEqual(ack_luid_auto.get("fallback_reason"), "adapter_mismatch")
        self.assertIn("adapter_luid", ack_luid_auto.get("detail", ""))

        ack_luid_gpu = negotiate_hello(
            _sample_hello(adapter_luid="0x0_0x2"),
            expected_token="secret-token",
            connected_ids=set(),
            allowed_ids=allowed,
            requested_transport="gpu",
            host_adapter_luid="0x0_0x1",
            platform_name="windows",
            available_compositors=all_compositors,
        )
        self.assertFalse(ack_luid_gpu["accepted"])
        self.assertEqual(ack_luid_gpu["error_code"], ERR_ADAPTER_MISMATCH)

        # UUID mismatch on Linux
        ack_uuid_auto = negotiate_hello(
            _sample_hello(device_uuid="uuid-b"),
            expected_token="secret-token",
            connected_ids=set(),
            allowed_ids=allowed,
            requested_transport="auto",
            host_device_uuid="uuid-a",
            platform_name="linux",
            available_compositors=all_compositors,
        )
        self.assertTrue(ack_uuid_auto["accepted"])
        self.assertEqual(ack_uuid_auto["selected_transport"], "cpu_rgb8_tcp")
        self.assertEqual(ack_uuid_auto.get("fallback_reason"), "adapter_mismatch")
        self.assertIn("device_uuid", ack_uuid_auto.get("detail", ""))

        ack_uuid_gpu = negotiate_hello(
            _sample_hello(device_uuid="uuid-b"),
            expected_token="secret-token",
            connected_ids=set(),
            allowed_ids=allowed,
            requested_transport="gpu",
            host_device_uuid="uuid-a",
            platform_name="linux",
            available_compositors=all_compositors,
        )
        self.assertFalse(ack_uuid_gpu["accepted"])
        self.assertEqual(ack_uuid_gpu["error_code"], ERR_ADAPTER_MISMATCH)

        ack_cpu = negotiate_hello(
            _sample_hello(device_uuid="uuid-b"),
            expected_token="secret-token",
            connected_ids=set(),
            allowed_ids=allowed,
            requested_transport="cpu",
            host_device_uuid="uuid-a",
            platform_name="linux",
            available_compositors=all_compositors,
        )
        self.assertTrue(ack_cpu["accepted"])
        self.assertEqual(ack_cpu["selected_transport"], "cpu_rgb8_tcp")

        # Inconsistent control_mode / native_control_handoff rejected
        bad_caps = {
            "transports": ["cpu_rgb8_tcp"],
            "control_mode": "host_locomotion",
            "native_control_handoff": True,
        }
        ack_bad_caps = negotiate_hello(
            _sample_hello(capabilities=bad_caps),
            expected_token="secret-token",
            connected_ids=set(),
            allowed_ids=allowed,
        )
        self.assertFalse(ack_bad_caps["accepted"])
        self.assertEqual(ack_bad_caps["error_code"], ERR_FORMAT_UNSUPPORTED)

    def test_resolve_adapter_command(self) -> None:
        v01 = {"id": "a", "command": ["{python}", "{root}/app.py"]}
        self.assertEqual(
            resolve_adapter_command(v01, template_vars={"root": "/tmp/r"}),
            [sys.executable, "/tmp/r/app.py"],
        )

        v02 = {
            "id": "b",
            "adapter_dir": "/opt/adapter_b",
            "platforms": ["windows", "linux"],
            "command": {
                "windows": ["{adapter_dir}/bin/app.exe", "-batchmode"],
                "linux": ["{adapter_dir}/bin/app.x86_64", "-batchmode"],
            },
        }
        self.assertEqual(
            resolve_adapter_command(v02, platform_name="windows"),
            ["/opt/adapter_b/bin/app.exe", "-batchmode"],
        )
        self.assertEqual(
            resolve_adapter_command(v02, platform_name="linux"),
            ["/opt/adapter_b/bin/app.x86_64", "-batchmode"],
        )
        with self.assertRaises(ProtocolError) as ctx:
            resolve_adapter_command(v02, platform_name="darwin")
        self.assertEqual(ctx.exception.code, ERR_FORMAT_UNSUPPORTED)


class LiveSessionV02Tests(unittest.TestCase):
    def test_v02_session_round_trip_env_auth_and_compositing(self) -> None:
        mock_script = """
import json, os, socket, struct, sys
from pathlib import Path

adapter_id = os.environ["RELAY_ADAPTER_ID"]
port = int(os.environ["RELAY_PORT"])
token = os.environ["RELAY_AUTH_TOKEN"]
host = os.environ.get("RELAY_HOST", "127.0.0.1")
record_path = Path(sys.argv[1])
rgb = tuple(int(c) for c in sys.argv[2].split(","))

args = sys.argv[1:]
width = int(args[args.index("--width") + 1])
height = int(args[args.index("--height") + 1])

def send_frame(sock, msg, planes=None):
    jb = json.dumps(msg, separators=(",", ":")).encode("utf-8")
    sock.sendall(struct.pack("<I", len(jb)) + jb + b"".join(planes or []))

def recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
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

record = {"argv": sys.argv, "token_present": bool(token), "token_in_argv": any(token in a for a in sys.argv)}
sock = socket.create_connection((host, port), timeout=5.0)
try:
    send_frame(sock, {
        "type": "hello",
        "protocol_version": "0.2.0",
        "adapter_id": adapter_id,
        "token": token,
        "pid": os.getpid(),
        "engine": {"name": "mock", "version": "0.1"},
        "capabilities": {
            "transports": ["cpu_rgb8_tcp"],
            "sync_kinds": [],
            "origin": "top_left",
            "colorspace": "srgb_encoded_unorm",
            "control_mode": "host_locomotion",
            "platforms": ["windows", "linux"],
        },
        "theme": {"title": adapter_id},
    })
    ack = recv_frame(sock)
    record["hello_ack"] = ack
    if not ack or not ack.get("accepted"):
        record_path.write_text(json.dumps(record), encoding="utf-8")
        sys.exit(2)

    frame_bytes = bytes(rgb) * (width * height)
    while True:
        msg = recv_frame(sock)
        if msg is None:
            break
        if msg["type"] == "frame_req":
            send_frame(sock, {
                "type": "frame_resp",
                "frame_id": msg["frame_id"],
                "status": "ok",
                "hud_kv": {"counter": msg["frame_id"]},
                "events": [],
                "telemetry": {"render_us": 1200, "readback_us": 300, "convert_us": 100, "ipc_send_us": 200},
                "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": len(frame_bytes)}],
            }, [frame_bytes])
        elif msg["type"] == "shutdown":
            record["shutdown_received"] = True
            record["shutdown_reason"] = msg.get("reason")
            break
    record_path.write_text(json.dumps(record), encoding="utf-8")
finally:
    sock.close()
"""
        import json
        import pygame as pg

        width, height = 64, 36
        color_a = (210, 40, 60)
        color_b = (30, 180, 220)

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            script_path = out_dir / "mock_v02_adapter.py"
            script_path.write_text(mock_script, encoding="utf-8")
            rec_a = out_dir / "rec_a.json"
            rec_b = out_dir / "rec_b.json"

            adapters = [
                {
                    "id": "world_a",
                    "title": "WORLD A",
                    "platforms": ["windows", "linux"],
                    "command": {
                        "windows": ["{python}", str(script_path), str(rec_a), "210,40,60"],
                        "linux": ["{python}", str(script_path), str(rec_a), "210,40,60"],
                    },
                },
                {
                    "id": "world_b",
                    "title": "WORLD B",
                    "platforms": ["windows", "linux"],
                    "command": {
                        "windows": ["{python}", str(script_path), str(rec_b), "30,180,220"],
                        "linux": ["{python}", str(script_path), str(rec_b), "30,180,220"],
                    },
                },
            ]

            session = Session(
                width=width,
                height=height,
                out_dir=out_dir,
                telemetry=True,
                adapters=adapters,
                protocol="v0.2",
                transport="cpu",
            )
            try:
                session.launch()
                self.assertEqual(len(session.channels), 2)
                self.assertEqual(session.negotiated[0]["selected_transport"], "cpu_rgb8_tcp")
                self.assertEqual(session.negotiated[1]["selected_transport"], "cpu_rgb8_tcp")

                p = Player(x=0.0, z=4.3, yaw=0.0, side=0)
                surf = session.frame(p, 0.25)
                arr = np.frombuffer(pg.image.tobytes(surf, "RGB"), np.uint8).reshape(height, width, 3)

                aperture, _ = mask(p, session.u, session.v)
                self.assertTrue(aperture.any(), "Expected visible portal aperture pixels")
                # Center pixel inside aperture must show world_b.
                self.assertTrue(np.all(arr[aperture] == color_b))
                # Corner pixel outside wall/aperture/trim must show world_a.
                self.assertEqual(tuple(int(x) for x in arr[height - 1, width - 1]), color_a)

                m = session.last_metrics
                self.assertEqual(m["frame_id"], 1)
                self.assertEqual(m["bytes_rx_total"], width * height * 3 * 2)
                self.assertIn("adapter_telemetry", m)
                self.assertAlmostEqual(m["adapter_telemetry"]["world_a"]["render_ms"], 1.2)
                self.assertAlmostEqual(m["adapter_telemetry"]["world_b"]["render_ms"], 1.2)
                self.assertEqual(session.hud_kv[0], {"counter": 1})
                self.assertEqual(session.hud_kv[1], {"counter": 1})
            finally:
                session.close()

            self.assertEqual(len(session.supervisor.children), 0)
            self.assertEqual(len(session.channels), 0)

            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and (not rec_a.exists() or not rec_b.exists()):
                time.sleep(0.05)

            for rec_path in (rec_a, rec_b):
                self.assertTrue(rec_path.exists(), f"Missing mock record {rec_path}")
                data = json.loads(rec_path.read_text(encoding="utf-8"))
                self.assertTrue(data["token_present"])
                self.assertFalse(data["token_in_argv"], f"Auth token leaked in argv: {data['argv']}")
                self.assertTrue(data["hello_ack"]["accepted"])
                self.assertTrue(data.get("shutdown_received"))
                self.assertEqual(data.get("shutdown_reason"), "session_close")

    def test_v02_dual_gpu_cpu_adapter_auto_fallback_and_gpu_reject(self) -> None:
        mock_script = """
import json, os, socket, struct, sys
from pathlib import Path

adapter_id = os.environ["RELAY_ADAPTER_ID"]
port = int(os.environ["RELAY_PORT"])
token = os.environ["RELAY_AUTH_TOKEN"]
host = os.environ.get("RELAY_HOST", "127.0.0.1")
record_path = Path(sys.argv[1])

def send_frame(sock, msg):
    jb = json.dumps(msg, separators=(",", ":")).encode("utf-8")
    sock.sendall(struct.pack("<I", len(jb)) + jb)

def recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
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

sock = socket.create_connection((host, port), timeout=5.0)
try:
    send_frame(sock, {
        "type": "hello",
        "protocol_version": "0.2.0",
        "adapter_id": adapter_id,
        "token": token,
        "pid": os.getpid(),
        "engine": {"name": "mock_dual", "version": "0.1"},
        "capabilities": {
            "transports": ["gpu_win32_nt", "gpu_linux_dmabuf", "cpu_rgb8_tcp"],
            "sync_kinds": ["d3d12_fence", "binary_semaphore_pair"],
            "origin": "top_left",
            "colorspace": "srgb_encoded_unorm",
            "control_mode": "host_locomotion",
            "platforms": ["windows", "linux"],
        },
        "theme": {"title": adapter_id},
    })
    ack = recv_frame(sock)
    record_path.write_text(json.dumps({"hello_ack": ack}), encoding="utf-8")
    if ack and ack.get("accepted"):
        msg = recv_frame(sock)
        if msg and msg.get("type") == "shutdown":
            pass
finally:
    sock.close()
"""
        import json

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            script_path = out_dir / "mock_dual.py"
            script_path.write_text(mock_script, encoding="utf-8")

            # auto mode: negotiates cpu_rgb8_tcp cleanly with compositor_unavailable
            rec_auto = out_dir / "rec_auto.json"
            adapters_auto = [
                {
                    "id": "dual_a",
                    "title": "DUAL A",
                    "platforms": ["windows", "linux"],
                    "command": {
                        "windows": ["{python}", str(script_path), str(rec_auto)],
                        "linux": ["{python}", str(script_path), str(rec_auto)],
                    },
                }
            ]
            session_auto = Session(
                width=32,
                height=18,
                out_dir=out_dir,
                adapters=adapters_auto,
                protocol="v0.2",
                transport="auto",
            )
            try:
                session_auto.launch()
                ack = session_auto.negotiated[0]
                self.assertTrue(ack["accepted"])
                self.assertEqual(ack["selected_transport"], "cpu_rgb8_tcp")
                self.assertEqual(ack.get("fallback_reason"), "compositor_unavailable")
            finally:
                session_auto.close()
            self.assertEqual(len(session_auto.supervisor.children), 0)

            # gpu mode: sends hello_ack(accepted=False, error_code=ERR_FORMAT_UNSUPPORTED)
            rec_gpu = out_dir / "rec_gpu.json"
            adapters_gpu = [
                {
                    "id": "dual_a",
                    "title": "DUAL A",
                    "platforms": ["windows", "linux"],
                    "command": {
                        "windows": ["{python}", str(script_path), str(rec_gpu)],
                        "linux": ["{python}", str(script_path), str(rec_gpu)],
                    },
                }
            ]
            session_gpu = Session(
                width=32,
                height=18,
                out_dir=out_dir,
                adapters=adapters_gpu,
                protocol="v0.2",
                transport="gpu",
            )
            with self.assertRaises(RuntimeError):
                session_gpu.launch()
            self.assertEqual(len(session_gpu.supervisor.children), 0)
            self.assertTrue(rec_gpu.exists())
            gpu_ack = json.loads(rec_gpu.read_text(encoding="utf-8"))["hello_ack"]
            self.assertFalse(gpu_ack["accepted"])
            self.assertEqual(gpu_ack["error_code"], ERR_FORMAT_UNSUPPORTED)

        # Also verify allow_nan=False in encode_frame
        with self.assertRaises(ProtocolError) as nan_ctx:
            encode_frame({"type": "bad", "val": float("nan")})
        self.assertEqual(nan_ctx.exception.code, ERR_FORMAT_UNSUPPORTED)


class UnixFdPassingTests(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "AF_UNIX SCM_RIGHTS is POSIX/Linux-only")
    def test_af_unix_scm_rights_round_trip(self) -> None:
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        sender_fd: int | None = None
        recv_fds: list[int] = []
        try:
            payload = b"relay-fd-roundtrip"
            if hasattr(os, "memfd_create"):
                sender_fd = os.memfd_create("relay_test_fd")
            else:
                tf = tempfile.TemporaryFile()
                sender_fd = os.dup(tf.fileno())
                tf.close()
            os.write(sender_fd, payload)
            os.lseek(sender_fd, 0, os.SEEK_SET)

            send_fds_unix(left, b"H", [sender_fd])
            msg, recv_fds = recv_fds_unix(right, max_fds=1)
            self.assertEqual(msg, b"H")
            self.assertEqual(len(recv_fds), 1)
            os.lseek(recv_fds[0], 0, os.SEEK_SET)
            self.assertEqual(os.read(recv_fds[0], 64), payload)
        finally:
            for fd in recv_fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if sender_fd is not None:
                try:
                    os.close(sender_fd)
                except OSError:
                    pass
            left.close()
            right.close()

    def test_tcp_socket_rejects_scm_rights(self) -> None:
        left, right = _make_tcp_pair()
        try:
            with self.assertRaises(ValueError):
                send_fds_unix(left, b"H", [0])
            with self.assertRaises(ValueError):
                recv_fds_unix(right, max_fds=1)
        finally:
            left.close()
            right.close()


class Inv02LintTests(unittest.TestCase):
    def test_no_engine_or_world_names_inside_relay_package(self) -> None:
        forbidden_re = re.compile(
            r"\b(sun|moon|godot|panda3d|unity|unreal|vespera|engine_type)\b",
            re.IGNORECASE,
        )
        import_re = re.compile(
            r"^\s*(from|import)\s+(adapters|sun|moon)\b",
            re.MULTILINE,
        )
        py_files = sorted(RELAY_PKG_DIR.rglob("*.py"))
        self.assertGreater(len(py_files), 0, "Expected Python modules inside relay/")

        violations: list[str] = []
        for path in py_files:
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
