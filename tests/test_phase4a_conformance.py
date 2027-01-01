"""Phase 4A tests: Protocol v1.0 schemas, SDK template, LH-basis conformance, pairwise session & INV-02 lint."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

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
    "surface_init.schema.json",
    "surface_ack.schema.json",
    "surface_teardown.schema.json",
    "slot_release.schema.json",
    "heartbeat.schema.json",
    "heartbeat_ack.schema.json",
    "shutdown.schema.json",
    "error.schema.json",
    "graph.schema.json",
)
EXPECTED_CONFORMANCE_CHECKS = (
    "manifest",
    "handshake_and_auth",
    "heartbeat",
    "axis_markers",
    "skip_render",
    "render_on_request",
    "camera_rotation",
    "memory_growth",
    "clean_shutdown",
    "depth_plane",
    "shared_depth",
    "exit_clip",
    "capability_fallback",
    "rejection",
    "disconnect",
    "newer_host",
    "messages",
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

        # Reject oblique_clip of a wrong type. Modes that are only unknown are tested in test_phase4a_protocol.py.
        for bad_modes in ([1], "matrix"):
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

            for bad_modes in ([1], "matrix"):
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

        with self.assertRaises(AssertionError):
            _verify_capabilities_match(manifest_caps, dict(manifest_caps, laser=True))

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
            self.assertIn("w0", sess._last_skipped_sides)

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
            timeout=60.0,
            env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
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

    def _run_template_with(self, statement: str) -> dict[str, Any]:
        """Conformance checks of the template with ``statement`` run on every simulated frame."""
        from tools.relay_conformance import run_conformance

        with tempfile.TemporaryDirectory() as tmp:
            copied_dir = Path(tmp) / "adapter_template"
            shutil.copytree(SDK_DIR, copied_dir)
            script = copied_dir / "adapter.py"
            source = script.read_text(encoding="utf-8")
            tick = "                sim_ticks += 1\n"
            self.assertEqual(source.count(tick), 1)
            source = source.replace(tick, f"{tick}                {statement}\n")
            source = source.replace("def main()", "HOARD = []\n\n\ndef main()", 1)
            script.write_text(source, encoding="utf-8")
            return run_conformance(copied_dir / "adapter.json")["checks"]

    def _growth(self, checks: dict[str, Any]) -> list[float]:
        """The per-window growth in MB that the memory check reported."""
        return [float(mb) for mb in re.findall(r"[+-]\d+\.\d", checks["memory_growth"]["detail"])]

    def test_memory_growth_fails_a_steady_leak(self) -> None:
        checks = self._run_template_with("HOARD.append(b'x' * 120_000)")
        self.assertEqual([n for n, c in checks.items() if not c["passed"]], ["memory_growth"], checks)
        self.assertEqual(len(self._growth(checks)), 10, checks)
        self.assertGreater(min(self._growth(checks)), 8.0)
        self.assertIn("possible leak", checks["memory_growth"]["detail"])

    def test_memory_growth_accepts_a_garbage_collected_heap(self) -> None:
        # 13 MB per window, and the first "collection" comes only after two full windows.
        checks = self._run_template_with(
            "HOARD.append(b'x' * 90_000) if len(HOARD) < 500 else HOARD.clear()"
        )
        self.assertTrue(all(c["passed"] for c in checks.values()), checks)
        growth = self._growth(checks)
        self.assertGreater(len(growth), 2, "the heap must outlast the first two windows to test this")
        self.assertGreater(min(growth[:-1]), 8.0)

    def test_memory_growth_costs_a_steady_adapter_one_window(self) -> None:
        self.assertEqual(len(self._growth(self._run_template_with("pass"))), 1)
        # A one-off allocation inside the first window takes a second one.
        checks = self._run_template_with("HOARD.append(b'x' * (40 << 20 if sim_ticks == 100 else 0))")
        self.assertTrue(checks["memory_growth"]["passed"], checks)
        self.assertEqual(len(self._growth(checks)), 2, checks)

    def _run_edited_template(
        self, *edits: tuple[str, str], checks: tuple[str, ...] = (), capabilities: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Conformance report of the template with text edits to its script and its manifest's capabilities."""
        from tools.relay_conformance import _CHECK_NAMES, run_conformance

        with tempfile.TemporaryDirectory() as tmp:
            copied_dir = Path(tmp) / "adapter_template"
            shutil.copytree(SDK_DIR, copied_dir)
            script = copied_dir / "adapter.py"
            source = script.read_text(encoding="utf-8")
            for old, new in edits:
                self.assertEqual(source.count(old), 1, old)
                source = source.replace(old, new)
            script.write_text(source, encoding="utf-8")
            manifest = copied_dir / "adapter.json"
            data = json.loads(manifest.read_text(encoding="utf-8"))
            data["capabilities"].update(capabilities or {})
            manifest.write_text(json.dumps(data), encoding="utf-8")
            return run_conformance(manifest, checks=checks or _CHECK_NAMES)

    def _assert_only_failure(self, name: str, message: str, report: dict[str, Any]) -> None:
        checks = report["checks"]
        self.assertEqual([n for n, c in checks.items() if not c["passed"]], [name], checks)
        self.assertIn(message, checks[name]["detail"])

    def test_messages_fails_a_wrong_field(self) -> None:
        self._assert_only_failure(
            "messages",
            "hud_kv.score",
            self._run_edited_template(
                ('"sim_time_s": round(sim_time_s, 3)', '"score": str(sim_ticks)'), checks=("heartbeat", "messages")
            ),
        )

    def test_rejection_fails_an_adapter_that_does_not_mind(self) -> None:
        refused = 'if ack_pair is None or not ack_pair[0].get("accepted"):\n            return 2'
        for instead, message in (("return 0", "exit code 0"), ("time.sleep(60)", "still runs")):
            report = self._run_edited_template((refused, refused.replace("return 2", instead)), checks=("rejection",))
            self._assert_only_failure("rejection", message, report)

    def test_disconnect_fails_an_adapter_that_stays(self) -> None:
        report = self._run_edited_template(
            ("if incoming is None:\n                return 0", "if incoming is None:\n                time.sleep(60)"),
            checks=("disconnect", "rejection"),
        )
        self._assert_only_failure("disconnect", "still runs", report)

    def test_live_capabilities_must_equal_the_manifest(self) -> None:
        for edit, message in (
            (('"multi_portal": False,', ""), "'multi_portal': missing"),
            (('"multi_portal": False,', '"multi_portal": False, "laser": True,'), "hello has laser"),
        ):
            report = self._run_edited_template(edit, checks=("heartbeat",))
            self.assertIn(message, report["checks"]["handshake_and_auth"]["detail"])
            self.assertFalse(report["passed"])

    def test_capability_fallback(self) -> None:
        always = ('include_depth = bool(msg.get("request_depth", False))', "include_depth = True")
        self._assert_only_failure(
            "capability_fallback",
            "more than the inline colour plane",
            self._run_edited_template(always, checks=("capability_fallback",)),
        )
        gpu = {"transports": ["gpu_win32_nt", "cpu_rgb8_tcp"], "sync_kinds": ["d3d12_fence"]}
        # A computer whose driver cannot do it: the live list is shorter than the manifest's.
        report = self._run_edited_template(checks=("capability_fallback", "heartbeat"), capabilities=gpu)
        self.assertTrue(report["passed"], report)
        self.assertIn("not available here: gpu_win32_nt", report["checks"]["handshake_and_auth"]["detail"])
        # One where it can, and where importing the handles fails or is claimed to have worked.
        offer = (
            ('"transports": ["cpu_rgb8_tcp"],', '"transports": ["gpu_win32_nt", "cpu_rgb8_tcp"],'),
            ('"sync_kinds": [],', '"sync_kinds": ["d3d12_fence"],'),
        )
        shutdown = '            elif mtype == "shutdown":\n'
        for answer, good in (
            ('{"ok": False, "error": "no"}', True),
            ('{"ok": True}', False),
        ):
            reply = (
                f'            elif mtype == "surface_init":\n                _send_frame(sock, {{"type": "surface_ack", '
                f'"surface_id": msg["surface_id"], **{answer}}})\n'
            )
            report = self._run_edited_template(
                *offer, (shutdown, reply + shutdown), checks=("capability_fallback", "messages"), capabilities=gpu
            )
            self.assertEqual(report["checks"]["capability_fallback"]["passed"], good, report)

    def test_adapter_that_allows_one_instance_passes(self) -> None:
        # The lock file exists exactly as long as an instance runs.
        report = self._run_edited_template(
            (
                "    sock = socket.create_connection(",
                "    lock = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'running.lock')\n"
                "    try:\n"
                "        os.close(os.open(lock, os.O_CREAT | os.O_EXCL))\n"
                "    except FileExistsError:\n"
                "        return 3\n"
                "    sock = socket.create_connection(",
            ),
            ("    finally:\n        sock.close()\n", "    finally:\n        sock.close()\n        os.remove(lock)\n"),
        )
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["unverified"], [])

    def test_adapter_that_drops_a_silent_host_passes(self) -> None:
        # It takes longer to start than it waits for the host, so no check may leave it idle meanwhile.
        report = self._run_edited_template(
            ("    sock = socket.create_connection(", "    time.sleep(2.0)\n    sock = socket.create_connection("),
            ("sock.settimeout(None)", "sock.settimeout(1.5)"),
        )
        self.assertTrue(report["passed"], report)

    def test_world_without_the_variants_passes_as_not_verified(self) -> None:
        from tools.relay_conformance import _print_table

        report = self._run_edited_template(('"RELAY_SCENE_VARIANT", ""', '"OTHER", ""'))
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["unverified"], ["axis_markers", "depth_plane", "exit_clip"])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            _print_table(report)
        self.assertRegex(out.getvalue(), r"axis_markers +PARTIAL +not verified: .*'axis_markers'")
        self.assertRegex(out.getvalue(), r"depth_plane +PARTIAL +content not verified")
        self.assertIn("OVERALL: PASS (content not verified: axis_markers, depth_plane, exit_clip)", out.getvalue())

    def test_render_on_request_fails_an_engine_that_draws_more_frames(self) -> None:
        # One more frame per request, skipped or not, like a main loop that draws on its own.
        checks = self._run_template_with("frames_drawn += 1")
        self.assertEqual([n for n, c in checks.items() if not c["passed"]], ["render_on_request"], checks)
        self.assertIn("the engine draws frames nobody requested", checks["render_on_request"]["detail"])

    def test_render_on_request_admits_what_it_cannot_check(self) -> None:
        report = self._run_edited_template(('"frames_drawn": frames_drawn,', ""), checks=("render_on_request",))
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["unverified"], ["render_on_request"])
        self.assertIn("does not report telemetry.frames_drawn", report["checks"]["render_on_request"]["detail"])

    def test_axis_markers_names_the_mistake(self) -> None:
        picture = "color_bytes = np.ascontiguousarray(img, dtype=np.uint8).tobytes()"
        x = '[float(camera.get("x", 0.0)), float(camera.get("y", 1.6)), float(camera.get("z", 4.3))]'
        for (old, new), message in (
            ((picture, picture.replace("img", "img[:, ::-1]")), "mirrored left to right"),
            ((picture, picture.replace("img", "img[::-1]")), "upside down"),
            ((picture, picture.replace("img", "img[::-1, ::-1]")), "half a circle"),
            ((picture, picture.replace("img", "img[..., ::-1]")), "BGR"),
            # Right from the middle of the doorway, so only the moved view shows them.
            ((x, x.replace('float(camera.get("x", 0.0))', '-float(camera.get("x", 0.0))')), "x=0.5 y=2 z=3.8"),
            ((x, x.replace('float(camera.get("y", 1.6))', '3.2 - float(camera.get("y", 1.6))')), "x=0.5 y=2 z=3.8"),
            ((x, x.replace('float(camera.get("z", 4.3))', '8.6 - float(camera.get("z", 4.3))')), "x=0.5 y=2 z=3.8"),
            # Centimetres for metres, and a left-handed world: both put the markers elsewhere.
            ((x, x.replace('float(camera.get("z", 4.3))', '100 * float(camera.get("z", 4.3))')), "not where they should be"),
            ((x, x.replace('float(camera.get("z", 4.3))', '-float(camera.get("z", 4.3))')), "not where they should be"),
            (("yaw = float(camera.get", "yaw = -float(camera.get"), "straight ahead is right"),
            (("pitch = float(camera.get", "pitch = -float(camera.get"), "straight ahead is right"),
        ):
            with self.subTest(new=new):
                report = self._run_edited_template((old, new), checks=("axis_markers",))
                self._assert_only_failure("axis_markers", message, report)

    def test_axis_markers_judges_only_a_size_that_shows_them(self) -> None:
        from tools.relay_conformance import run_conformance

        report = run_conformance(SDK_DIR / "adapter.json", width=48, height=27, checks=("axis_markers",))
        self.assertEqual((report["passed"], report["unverified"]), (True, ["axis_markers"]), report)

    def test_newer_host_fails_an_adapter_that_minds_what_it_does_not_know(self) -> None:
        known = (
            '{"type", "frame_id", "sim_time_s", "dt_s", "active", "skip_render", "camera", "telemetry", "seq", '
            '"monotonic_ms", "reason"}'
        )
        read = '            mtype = msg.get("type")\n'
        camera = "x y z yaw pitch fov_v_deg rot_quat vel ang_vel".split()
        for edit, where in (
            ((read, f"{read}            assert set(msg) <= {known}\n"), "a message of an unknown type"),
            (
                (read, f'{read}            assert mtype in ("heartbeat", "shutdown", "frame_req")\n'),
                "a message of an unknown type",
            ),
            (
                (read, f'{read}            assert mtype != "frame_req" or set(msg) <= {known}\n'),
                "frame_req with unknown fields",
            ),
            (
                (read, f'{read}            assert set(msg.get("camera") or []) <= set({camera})\n'),
                "frame_req with unknown fields",
            ),
            (
                (read, f'{read}            assert mtype != "heartbeat" or set(msg) <= {known}\n'),
                "heartbeat with an unknown field",
            ),
            (
                ("        sock.settimeout(None)\n", "        sock.settimeout(None)\n        assert len(ack_pair[0]) < 8\n"),
                "hello_ack with unknown fields",
            ),
            (
                (
                    "        sock.settimeout(None)\n",
                    '        sock.settimeout(None)\n        assert len(ack_pair[0]["selected_features"]) < 6\n',
                ),
                "hello_ack with unknown fields",
            ),
        ):
            with self.subTest(where, edit=edit[1]):
                report = self._run_edited_template(edit, checks=("newer_host",))
                self._assert_only_failure("newer_host", f"does not go on after {where}", report)

    def test_manifest_check_points_at_unknown_names_but_passes(self) -> None:
        report = self._run_edited_template(
            ('"oblique_clip": ["shader_discard"],', '"oblique_clip": ["shader_discard", "stencil"],'),
            ('"multi_portal": False,', '"multi_portal": False, "weather": {"rain": True},'),
            checks=("manifest", "newer_host", "exit_clip", "messages"),
            capabilities={"oblique_clip": ["shader_discard", "stencil"], "weather": {"rain": True}},
        )
        self.assertTrue(report["passed"], report)
        detail = report["checks"]["manifest"]["detail"]
        self.assertIn("'weather' is not described", detail)
        self.assertIn("$.capabilities.oblique_clip: 'stencil'", detail)
        self.assertRegex(report["checks"]["exit_clip"]["detail"], "^shader_discard: wall removed")

    def test_manifest_from_notepad_and_any_text_on_any_console(self) -> None:
        """A byte order mark is read over, and text that the console cannot show does not end the tool."""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "\u65e5\u672c"
            shutil.copytree(SDK_DIR, folder)
            manifest = folder / "adapter.json"
            manifest.write_text(manifest.read_text(encoding="utf-8"), encoding="utf-8-sig")
            proc = subprocess.run(
                [sys.executable, str(CONFORMANCE_TOOL), "--manifest", str(manifest), "--checks", "heartbeat"],
                capture_output=True, timeout=60.0, env={**os.environ, "PYTHONIOENCODING": "cp1252"},
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn(b"\\u65e5\\u672c", proc.stdout)

    def test_adapter_that_ends_at_once_is_reported_with_its_last_words(self) -> None:
        from tools.relay_conformance import run_conformance

        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(SDK_DIR, Path(tmp) / "a")
            (Path(tmp) / "a" / "adapter.py").write_text("raise SystemExit('no licence')", encoding="utf-8")
            report = run_conformance(Path(tmp) / "a" / "adapter.json", out_dir=Path(tmp) / "out")
            detail = report["checks"]["handshake_and_auth"]["detail"]
            self.assertIn("exited before connecting (rc=1)", detail)
            self.assertIn("| no licence", detail)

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
