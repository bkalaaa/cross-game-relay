"""Phase 4A tests: Protocol v1.0 schemas, SDK template, LH-basis conformance, pairwise session & INV-02 lint."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pygame as pg

from relay.portal.geometry import Player, mask
from relay.session.handshake import (
    load_adapter_manifest,
    negotiate_hello,
    resolve_adapter_command,
)
from relay.session.session import Session
from relay.transport.framing import (
    ERR_FORMAT_UNSUPPORTED,
    ERR_VERSION_MISMATCH,
    PROTOCOL_VERSION_V02,
    PROTOCOL_VERSION_V10,
    ProtocolError,
)

ROOT = Path(__file__).resolve().parent.parent
SCHEMAS_DIR = ROOT / "schemas" / "protocol-v1.0"
SDK_DIR = ROOT / "sdk" / "adapter_template"
CONFORMANCE_TOOL = ROOT / "tools" / "relay_conformance.py"
MOCK_LH_MANIFEST = ROOT / "tests" / "mock_lh_adapter.json"
RELAY_PKG_DIR = ROOT / "relay"

EXPECTED_SCHEMAS = (
    "adapter.schema.json",
    "hello.schema.json",
    "hello_ack.schema.json",
    "frame_req.schema.json",
    "frame_resp.schema.json",
)
EXPECTED_CONFORMANCE_CHECKS = (
    "manifest",
    "handshake_and_auth",
    "heartbeat",
    "axis_markers",
    "skip_render",
    "clean_shutdown",
)


class ProtocolV10SchemaAndHandshakeTests(unittest.TestCase):
    def test_protocol_v10_schemas_are_valid_and_complete(self) -> None:
        self.assertTrue(SCHEMAS_DIR.is_dir(), f"Missing schema directory {SCHEMAS_DIR}")
        for filename in EXPECTED_SCHEMAS:
            path = SCHEMAS_DIR / filename
            self.assertTrue(path.is_file(), f"Missing schema file {path}")
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict)
            for key in ("$schema", "title", "type", "required", "properties"):
                self.assertIn(key, data, f"{filename} missing key {key!r}")
            self.assertEqual(data["type"], "object")
            self.assertIsInstance(data["required"], list)
            self.assertGreater(len(data["required"]), 0)
            self.assertIsInstance(data["properties"], dict)
            self.assertGreater(len(data["properties"]), 0)

        adapter_schema = json.loads((SCHEMAS_DIR / "adapter.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(adapter_schema["properties"]["command"].get("minProperties"), 1)
        all_of = adapter_schema.get("allOf")
        self.assertIsInstance(all_of, list)
        required_platforms = {
            rule["if"]["properties"]["platforms"]["contains"]["const"]: rule["then"]["properties"]["command"]["required"]
            for rule in all_of
        }
        self.assertEqual(required_platforms, {"windows": ["windows"], "linux": ["linux"]})

    def test_negotiate_hello_v10_v02_and_feature_negotiation(self) -> None:
        base_caps = {
            "transports": ["cpu_rgb8_tcp"],
            "sync_kinds": [],
            "depth_plane": True,
            "depth_formats": ["R32_SFLOAT"],
            "oblique_clip": ["matrix", "clip_plane"],
            "origin": "top_left",
            "colorspace": "srgb_encoded_unorm",
            "control_mode": "host_locomotion",
            "platforms": ["windows", "linux"],
        }
        for sent_ver, expected_ack_ver in (
            ("1.0.0", PROTOCOL_VERSION_V10),
            ("1.0.4", PROTOCOL_VERSION_V10),
            ("0.2.0", PROTOCOL_VERSION_V02),
            ("0.2.7", PROTOCOL_VERSION_V02),
        ):
            msg = {
                "type": "hello",
                "protocol_version": sent_ver,
                "adapter_id": "sample_a",
                "token": "tok-123",
                "pid": 1234,
                "engine": {"name": "mock", "version": "1.0.0"},
                "capabilities": base_caps,
                "theme": {"title": "SAMPLE A"},
            }
            ack = negotiate_hello(
                msg,
                expected_token="tok-123",
                connected_ids=set(),
                allowed_ids={"sample_a"},
                requested_transport="cpu",
            )
            self.assertTrue(ack["accepted"], ack)
            self.assertEqual(ack["protocol_version"], expected_ack_ver)
            self.assertTrue(ack["selected_features"]["depth_plane"])
            self.assertEqual(ack["selected_features"]["oblique_clip"], ["matrix", "clip_plane"])

        # Reject invalid version
        bad_ack = negotiate_hello(
            {
                "type": "hello",
                "protocol_version": "1.1.0",
                "adapter_id": "sample_a",
                "token": "tok-123",
                "capabilities": base_caps,
            },
            expected_token="tok-123",
            connected_ids=set(),
            allowed_ids={"sample_a"},
            requested_transport="cpu",
        )
        self.assertFalse(bad_ack["accepted"])
        self.assertEqual(bad_ack["error_code"], ERR_VERSION_MISMATCH)

        # Reject invalid oblique_clip modes
        for bad_modes in (["invalid_mode"], [""]):
            bad_caps = dict(base_caps, oblique_clip=bad_modes)
            ack_bad_clip = negotiate_hello(
                {
                    "type": "hello",
                    "protocol_version": "1.0.0",
                    "adapter_id": "sample_a",
                    "token": "tok-123",
                    "capabilities": bad_caps,
                },
                expected_token="tok-123",
                connected_ids=set(),
                allowed_ids={"sample_a"},
                requested_transport="cpu",
            )
            self.assertFalse(ack_bad_clip["accepted"])
            self.assertEqual(ack_bad_clip["error_code"], ERR_FORMAT_UNSUPPORTED)

    def test_load_adapter_manifest_validation_and_adapter_dir_substitution(self) -> None:
        manifest = load_adapter_manifest(SDK_DIR / "adapter.json")
        self.assertEqual(manifest["id"], "template_world")
        self.assertEqual(manifest["_adapter_dir"], str(SDK_DIR.resolve()))
        resolved = resolve_adapter_command(manifest)
        self.assertEqual(resolved[0], sys.executable)
        self.assertEqual(Path(resolved[1]).resolve(), (SDK_DIR / "adapter.py").resolve())

        with tempfile.TemporaryDirectory() as tmp:
            bad_path = Path(tmp) / "adapter.json"
            bad_path.write_text(json.dumps({"id": "incomplete"}), encoding="utf-8")
            with self.assertRaises(ProtocolError) as ctx:
                load_adapter_manifest(bad_path)
            self.assertEqual(ctx.exception.code, ERR_FORMAT_UNSUPPORTED)

            for bad_modes in (["invalid_mode"], [""]):
                bad_manifest = dict(manifest)
                bad_manifest.pop("_adapter_dir", None)
                bad_manifest["capabilities"] = dict(manifest["capabilities"], oblique_clip=bad_modes)
                bad_path.write_text(json.dumps(bad_manifest), encoding="utf-8")
                with self.assertRaises(ProtocolError) as ctx_clip:
                    load_adapter_manifest(bad_path)
                self.assertEqual(ctx_clip.exception.code, ERR_FORMAT_UNSUPPORTED)

    def test_capability_trait_full_comparison_and_skipped_status(self) -> None:
        from relay.transport.framing import FrameChannel
        from relay.session.supervision import SocketBuffer
        import socket

        sys.path.insert(0, str(ROOT / "tools"))
        try:
            from relay_conformance import _verify_capabilities_match
        finally:
            sys.path.pop(0)

        manifest_caps = {
            "transports": ["cpu_rgb8_tcp", "gpu_linux_dmabuf"],
            "sync_kinds": ["binary_semaphore_pair"],
            "depth_plane": True,
            "depth_formats": ["R32_SFLOAT"],
            "oblique_clip": ["matrix", "clip_plane"],
            "origin": "top_left",
            "colorspace": "srgb_encoded_unorm",
            "control_mode": "host_locomotion",
            "platforms": ["linux", "windows"],
            "max_resolution": [1920, 1080],
        }
        reordered = dict(
            manifest_caps,
            transports=["gpu_linux_dmabuf", "cpu_rgb8_tcp"],
            oblique_clip=["clip_plane", "matrix"],
            platforms=["windows", "linux"],
        )
        _verify_capabilities_match(manifest_caps, reordered)

        missing_trait = dict(manifest_caps)
        missing_trait.pop("max_resolution")
        with self.assertRaises(AssertionError):
            _verify_capabilities_match(manifest_caps, missing_trait)

        bad_scalar = dict(manifest_caps, depth_plane=1)
        with self.assertRaises(AssertionError):
            _verify_capabilities_match(manifest_caps, bad_scalar)

        bad_list = dict(manifest_caps, oblique_clip=["matrix"])
        with self.assertRaises(AssertionError):
            _verify_capabilities_match(manifest_caps, bad_list)

        # Verify Session._receive_all_frames_v02 status == "skipped" handling
        sess = Session(
            width=4,
            height=4,
            adapters=[{"id": "w0", "title": "W0"}],
            protocol="v1.0",
            transport="cpu",
            compositor="cpu",
        )
        sess.serial = 1
        sess.negotiated[0] = {"selected_features": {"origin": "top_left"}}
        left, right = socket.socketpair()
        try:
            left.setblocking(False)
            right.setblocking(False)
            tx = FrameChannel(SocketBuffer(left))
            rx = FrameChannel(SocketBuffer(right))
            sess.channels[0] = rx

            # Allowed when side in expected_skip_sides
            tx.send_frame(
                {
                    "type": "frame_resp",
                    "frame_id": 1,
                    "status": "skipped",
                    "hud_kv": {"k": 1},
                    "events": [],
                    "inline_planes": [],
                }
            )
            raw, _, _, _, _, _, bytes_rx = sess._receive_all_frames_v02(expected_skip_sides={0})
            self.assertEqual(bytes_rx, 0)
            self.assertEqual(len(raw[0]), 4 * 4 * 3)
            self.assertIn(0, sess._last_skipped_sides)

            # Rejected when side NOT in expected_skip_sides
            tx.send_frame(
                {
                    "type": "frame_resp",
                    "frame_id": 1,
                    "status": "skipped",
                    "hud_kv": {},
                    "events": [],
                    "inline_planes": [],
                }
            )
            with self.assertRaises(RuntimeError):
                sess._receive_all_frames_v02(expected_skip_sides=set())

            # Rejected for unknown status
            tx.send_frame(
                {
                    "type": "frame_resp",
                    "frame_id": 1,
                    "status": "bogus",
                    "hud_kv": {},
                    "events": [],
                    "inline_planes": [],
                }
            )
            with self.assertRaises(RuntimeError):
                sess._receive_all_frames_v02(expected_skip_sides={0})
        finally:
            tx.close()
            rx.close()


class ConformanceHarnessTests(unittest.TestCase):
    def _run_harness_and_assert_pass(self, manifest_path: Path, out_dir: Path) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(CONFORMANCE_TOOL),
                "--manifest",
                str(manifest_path),
                "--width",
                "160",
                "--height",
                "90",
                "--out-dir",
                str(out_dir),
            ],
            capture_output=True,
            text=True,
            timeout=30.0,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Conformance failed for {manifest_path}:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        report_path = out_dir / "conformance_report.json"
        self.assertTrue(report_path.is_file(), f"Missing {report_path}")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertTrue(report["passed"], report)
        for check_name in EXPECTED_CONFORMANCE_CHECKS:
            self.assertIn(check_name, report["checks"])
            self.assertTrue(
                report["checks"][check_name]["passed"],
                f"Check {check_name} failed: {report['checks'][check_name]}",
            )
            self.assertIn("PASS", proc.stdout)

    def test_sdk_template_copied_outside_repo_passes_conformance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            copied_dir = tmp_root / "adapter_template"
            out_dir = tmp_root / "out"
            shutil.copytree(SDK_DIR, copied_dir)
            self._run_harness_and_assert_pass(copied_dir / "adapter.json", out_dir)

    def test_mock_lh_adapter_passes_conformance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._run_harness_and_assert_pass(MOCK_LH_MANIFEST, Path(tmp) / "out_lh")


class PairwiseV10SessionTests(unittest.TestCase):
    def test_pairwise_template_and_lh_mock_crossing_v10(self) -> None:
        manifest_rh = load_adapter_manifest(SDK_DIR / "adapter.json")
        manifest_lh = load_adapter_manifest(MOCK_LH_MANIFEST)
        width, height = 160, 90

        with tempfile.TemporaryDirectory() as tmp:
            session = Session(
                width=width,
                height=height,
                out_dir=Path(tmp) / "session_out",
                adapters=[manifest_rh, manifest_lh],
                protocol="v1.0",
                transport="cpu",
                compositor="cpu",
                request_depth=True,
            )
            try:
                session.launch(connect_timeout_s=10.0)
                self.assertEqual(len(session.channels), 2)
                self.assertEqual(session.negotiated[0]["protocol_version"], PROTOCOL_VERSION_V10)
                self.assertEqual(session.negotiated[1]["protocol_version"], PROTOCOL_VERSION_V10)
                self.assertTrue(session.negotiated[0]["selected_features"]["depth_plane"])
                self.assertTrue(session.negotiated[1]["selected_features"]["depth_plane"])

                p = Player(x=0.0, z=4.3, yaw=0.0, side=0)
                surf_before = session.frame(p, 0.0)
                arr_before = np.frombuffer(pg.image.tobytes(surf_before, "RGB"), np.uint8).reshape(
                    height, width, 3
                )
                aperture_before, _ = mask(p, session.u, session.v)
                self.assertTrue(aperture_before.any())
                self.assertGreater(float(arr_before.std()), 10.0)
                self.assertTrue(session.last_metrics["has_depth"])

                # Cross once from side 0 (RH template) into side 1 (LH mock).
                p.vz = -4.0
                for step in range(15):
                    p.move(0.1)
                    surf_after = session.frame(p, (step + 1) * 0.1)

                self.assertEqual(p.side, 1)
                arr_after = np.frombuffer(pg.image.tobytes(surf_after, "RGB"), np.uint8).reshape(
                    height, width, 3
                )
                self.assertGreater(float(arr_after.std()), 10.0)
                self.assertFalse(np.array_equal(arr_before, arr_after))
                self.assertEqual(session.hud_kv[1]["basis"], "LH")
                self.assertGreaterEqual(session.hud_kv[0]["sim_ticks"], 16)
                self.assertGreaterEqual(session.hud_kv[1]["sim_ticks"], 16)
            finally:
                session.close()

            self.assertEqual(len(session.supervisor.children), 0)
            self.assertEqual(len(session.channels), 0)

    def test_relay_cli_help_lists_v10(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "relay.py"), "--help"],
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("v1.0", proc.stdout)


class Inv02Phase4ALintTests(unittest.TestCase):
    def test_no_engine_or_world_names_inside_relay_package(self) -> None:
        forbidden_re = re.compile(
            r"\b(sun|moon|godot|panda3d|unity|unreal|vespera|engine_type)\b",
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
