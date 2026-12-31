"""Phase 2 Step 2B tests: Godot D3D12 GDExtension contracts, generic gpu_args, dual-GPU runner, pure-ASCII & INV-02."""

from __future__ import annotations

import configparser
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from relay.portal.geometry import Player
from relay.session.handshake import apply_gpu_args
from relay.session.session import Session

ROOT = Path(__file__).resolve().parent.parent
RELAY_PKG_DIR = ROOT / "relay"
GDEXT_CPP = ROOT / "sun" / "gdext" / "relay_d3d12_interop.cpp"
BUILD_PS1 = ROOT / "sun" / "gdext" / "build_win64.ps1"
GDEXT_MANIFEST = ROOT / "sun" / "relay_godot_interop.gdextension"
SUN_WORLD_GD = ROOT / "sun" / "world.gd"
SUN_PROJECT = ROOT / "sun" / "project.godot"
ADAPTERS_JSON = ROOT / "adapters.json"
VERIFY_2B_TOOL = ROOT / "tools" / "verify_phase2_step2b_win32.py"


class GdextStaticContractTests(unittest.TestCase):
    def test_gdextension_files_and_cpp_contracts(self) -> None:
        self.assertTrue(GDEXT_CPP.is_file(), f"Missing {GDEXT_CPP}")
        self.assertTrue(BUILD_PS1.is_file(), f"Missing {BUILD_PS1}")
        self.assertTrue(GDEXT_MANIFEST.is_file(), f"Missing {GDEXT_MANIFEST}")

        cpp = GDEXT_CPP.read_text(encoding="utf-8")
        for token in (
            "relay_d3d12_interop_init",
            "RelayD3D12Interop",
            "RefCounted",
            "classdb_register_extension_class4",
            "classdb_register_extension_class6",
            "OpenSharedHandle",
            "CloseHandle",
            "GetAdapterLuid",
            "CopyTextureRegion",
            "D3D12_RESOURCE_BARRIER",
            "D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE",
            "D3D12_RESOURCE_STATE_COPY_SOURCE",
            "RELAY_GODOT_SRC_STATE",
            "ExecuteCommandLists",
            "Signal(",
            "Wait(",
            "init_from_device",
            "get_adapter_luid",
            "open_shared_ring",
            "wait_fence",
            "signal_fence",
            "copy_texture_and_signal",
            "close_ring",
            "get_last_error",
            "0x%08x_0x%08x",
            "object_destroy",
        ):
            self.assertIn(token, cpp, f"Missing expected GDExtension token: {token!r}")

        # Zero godot-cpp dependency, no unused proc loads, and no 64-byte memset helper on caller Variant.
        self.assertNotIn("godot_cpp", cpp)
        self.assertNotIn("string_to_utf8_chars", cpp)
        self.assertNotIn("init_empty_packed_i64_variant", cpp)
        self.assertNotIn("reinterpret_cast<OpaqueVariant *>(dst)", cpp)

        ps1 = BUILD_PS1.read_text(encoding="utf-8")
        for token in (
            "--dump-gdextension-interface",
            "_win64_console.exe",
            "Start-Process",
            ".ExitCode",
            "build.cmd",
            "vswhere.exe",
            "cl.exe",
            "/std:c++17",
            "/LD",
            "d3d12.lib",
            "dxgi.lib",
            "ole32.lib",
            "relay_godot_interop.dll",
        ):
            self.assertIn(token, ps1, f"Missing build_win64.ps1 token: {token!r}")

    def test_gdextension_manifest_sections_and_no_linux_entry(self) -> None:
        parser = configparser.ConfigParser()
        parser.read(GDEXT_MANIFEST, encoding="utf-8")
        self.assertIn("configuration", parser.sections())
        self.assertIn("libraries", parser.sections())
        self.assertEqual(
            parser.get("configuration", "entry_symbol").strip('"'),
            "relay_d3d12_interop_init",
        )
        self.assertEqual(
            parser.get("configuration", "compatibility_minimum").strip('"'),
            "4.4",
        )
        self.assertEqual(parser.get("configuration", "reloadable").strip('"'), "false")

        libs = dict(parser.items("libraries"))
        self.assertIn("windows.debug.x86_64", libs)
        self.assertIn("windows.release.x86_64", libs)
        for key, val in libs.items():
            self.assertFalse(key.startswith("linux"), f"Unexpected Linux entry in manifest: {key}")
            self.assertIn("res://bin/relay_godot_interop.dll", val)

    def test_sun_project_keeps_gl_compatibility_and_world_gd_contracts(self) -> None:
        proj = SUN_PROJECT.read_text(encoding="utf-8")
        self.assertIn('renderer/rendering_method="gl_compatibility"', proj)

        gd = SUN_WORLD_GD.read_text(encoding="utf-8")
        for token in (
            'ClassDB.class_exists("RelayD3D12Interop")',
            'OS.get_environment("RELAY_FORCE_CPU")',
            "DRIVER_RESOURCE_LOGICAL_DEVICE",
            "DRIVER_RESOURCE_COMMAND_QUEUE",
            "DRIVER_RESOURCE_TEXTURE",
            '"gpu_win32_nt"',
            '"d3d12_fence"',
            "RELAY_GODOT_EXPERIMENTAL_RD_COPY",
            "texture_create_from_extension",
            "copy_texture_and_signal",
            '"surface_init"',
            '"surface_ack"',
            '"slot_release"',
            '"surface_teardown"',
            "signal_fence",
            "wait_fence",
            "close_ring",
            "BARCODE_ROW_HEIGHT",
        ):
            self.assertIn(token, gd, f"Missing expected sun/world.gd token: {token!r}")

        # Verify copy_texture_and_signal and signal_fence precede sending gpu_resp.
        idx_copy_sig = gd.index('"copy_texture_and_signal"')
        idx_sig = gd.index('gpu_interop.call("signal_fence", write_fence)')
        idx_send = gd.index("_send_v02(gpu_resp)")
        self.assertLess(idx_copy_sig, idx_send)
        self.assertLess(idx_sig, idx_send)

        wf_text = (ROOT / ".github" / "workflows" / "test-windows.yml").read_text(encoding="utf-8")
        for token in (
            "if-no-files-found: error",
            'ClassDB.instantiate("RelayD3D12Interop")',
            '"get_last_error"',
            '"open_shared_ring"',
            "_win64_console.exe",
            "Start-Process",
            '"--quit"',
        ):
            self.assertIn(token, wf_text, f"Missing test-windows.yml token: {token!r}")
        self.assertNotIn('"--import"', wf_text)
        ps1 = BUILD_PS1.read_text(encoding="utf-8")
        self.assertIn("extension_list.cfg", ps1)
        self.assertIn("res://relay_godot_interop.gdextension", ps1)


class GenericGpuArgsTests(unittest.TestCase):
    def test_apply_gpu_args_insertion_missing_file_cpu_and_linux(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dll = root / "adapter" / "bin" / "interop.dll"
            dll.parent.mkdir(parents=True, exist_ok=True)
            dll.write_bytes(b"MZ")

            cfg_sep = {
                "id": "eng_a",
                "command": ["exe", "--path", "proj", "--"],
                "gpu_args": {"windows": ["--mode", "modern", "--driver", "dx12"]},
                "gpu_requires_file": {"windows": "adapter/bin/interop.dll"},
            }
            cfg_nosep = {
                "id": "eng_b",
                "command": ["exe", "--flag"],
                "gpu_args": {"windows": ["--gpu"]},
                "gpu_requires_file": {"windows": "adapter/bin/interop.dll"},
            }
            cfg_missing = {
                "id": "eng_c",
                "command": ["exe", "--"],
                "gpu_args": {"windows": ["--mode", "modern"]},
                "gpu_requires_file": {"windows": "adapter/bin/missing.dll"},
            }

            # Windows + gpu/auto + file exists -> before "--"
            for mode in ("gpu", "auto"):
                got = apply_gpu_args(
                    cfg_sep["command"],
                    cfg_sep,
                    requested_transport=mode,
                    platform_name="win32",
                    root_dir=root,
                )
                self.assertEqual(
                    got,
                    ["exe", "--path", "proj", "--mode", "modern", "--driver", "dx12", "--"],
                )

            # Without "--" -> appended
            self.assertEqual(
                apply_gpu_args(
                    cfg_nosep["command"],
                    cfg_nosep,
                    requested_transport="gpu",
                    platform_name="windows",
                    root_dir=root,
                ),
                ["exe", "--flag", "--gpu"],
            )

            # Missing prerequisite file -> skipped
            self.assertEqual(
                apply_gpu_args(
                    cfg_missing["command"],
                    cfg_missing,
                    requested_transport="gpu",
                    platform_name="win32",
                    root_dir=root,
                ),
                ["exe", "--"],
            )

            # CPU mode -> skipped
            self.assertEqual(
                apply_gpu_args(
                    cfg_sep["command"],
                    cfg_sep,
                    requested_transport="cpu",
                    platform_name="win32",
                    root_dir=root,
                ),
                cfg_sep["command"],
            )

            # Linux platform -> skipped
            self.assertEqual(
                apply_gpu_args(
                    cfg_sep["command"],
                    cfg_sep,
                    requested_transport="gpu",
                    platform_name="linux",
                    root_dir=root,
                ),
                cfg_sep["command"],
            )

    def test_adapters_json_declares_gpu_args_and_requires_file(self) -> None:
        adapters = json.loads(ADAPTERS_JSON.read_text(encoding="utf-8"))
        by_id = {entry["id"]: entry for entry in adapters}
        self.assertIn("sun", by_id)
        self.assertEqual(
            by_id["sun"].get("gpu_args", {}).get("windows"),
            ["--rendering-method", "forward_plus", "--rendering-driver", "d3d12"],
        )
        self.assertEqual(
            by_id["sun"].get("gpu_requires_file", {}).get("windows"),
            "sun/bin/relay_godot_interop.dll",
        )

    def test_session_launch_applies_gpu_args_only_for_v02_windows_gpu(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            fake_dll = tdir / "fake_interop.dll"
            fake_dll.write_bytes(b"MZ")
            cfg = [
                {
                    "id": "eng_x",
                    "title": "ENG_X",
                    "platforms": ["windows", "linux"],
                    "command": {
                        "windows": ["{python}", "-c", "pass", "--"],
                        "linux": ["{python}", "-c", "pass", "--"],
                    },
                    "gpu_args": {"windows": ["--fast-gpu", "1"]},
                    "gpu_requires_file": {"windows": str(fake_dll)},
                }
            ]
            spawned: list[list[str]] = []

            def _record_spawn(cmd: list[str], **_kwargs: Any) -> None:
                spawned.append(list(cmd))

            sess = Session(
                width=64,
                height=36,
                adapters=cfg,
                protocol="v0.2",
                transport="gpu",
                compositor="cpu",
                platform_name="win32",
            )
            with (
                mock.patch.object(sess.supervisor, "spawn", side_effect=_record_spawn),
                mock.patch.object(sess.supervisor, "check_alive", return_value=(0, 0)),
            ):
                with self.assertRaises(RuntimeError):
                    sess.launch()
            self.assertEqual(len(spawned), 1)
            cmd = spawned[0]
            self.assertLess(cmd.index("--fast-gpu"), cmd.index("--"))
            self.assertIn("1", cmd[cmd.index("--fast-gpu") + 1 : cmd.index("--")])

            # CPU transport must skip gpu_args.
            spawned.clear()
            sess_cpu = Session(
                width=64,
                height=36,
                adapters=cfg,
                protocol="v0.2",
                transport="cpu",
                compositor="cpu",
                platform_name="win32",
            )
            with (
                mock.patch.object(sess_cpu.supervisor, "spawn", side_effect=_record_spawn),
                mock.patch.object(sess_cpu.supervisor, "check_alive", return_value=(0, 0)),
            ):
                with self.assertRaises(RuntimeError):
                    sess_cpu.launch()
            self.assertEqual(len(spawned), 1)
            self.assertNotIn("--fast-gpu", spawned[0])

            # v0.1 protocol must skip gpu_args.
            spawned.clear()
            sess_v01 = Session(
                width=64,
                height=36,
                adapters=cfg,
                protocol="v0.1",
                transport="gpu",
                compositor="cpu",
                platform_name="win32",
            )
            with (
                mock.patch.object(sess_v01.supervisor, "spawn", side_effect=_record_spawn),
                mock.patch.object(sess_v01.supervisor, "check_alive", return_value=(0, 0)),
            ):
                with self.assertRaises(RuntimeError):
                    sess_v01.launch()
            self.assertEqual(len(spawned), 1)
            self.assertNotIn("--fast-gpu", spawned[0])


class Step2BRunnerAndComplianceTests(unittest.TestCase):
    def test_verify_phase2_step2b_help_and_dry_run(self) -> None:
        help_res = subprocess.run(
            [sys.executable, str(VERIFY_2B_TOOL), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(help_res.returncode, 0, help_res.stderr)
        self.assertIn("--dry-run", help_res.stdout)
        self.assertIn("--resolutions", help_res.stdout)

        dry_res = subprocess.run(
            [
                sys.executable,
                str(VERIFY_2B_TOOL),
                "--dry-run",
                "--resolutions",
                "640x360,1280x720,1920x1080",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(dry_res.returncode, 0, dry_res.stderr)
        payload = json.loads(dry_res.stdout)
        self.assertEqual(payload["mode"], "dry_run")
        plan = payload["plan"]
        self.assertEqual(plan["phase"], "2-step-2b")
        self.assertEqual(plan["resolutions"], ["640x360", "1280x720", "1920x1080"])
        self.assertEqual(
            [g["id"] for g in plan["gates"]],
            ["parity", "barcode", "handle_soak", "watchdog_kill", "benchmark"],
        )

    def test_verify_step2b_requires_both_adapters_and_tracks_all_pids(self) -> None:
        from tools import verify_phase2_step2b_win32 as verify_mod

        handle_queries: list[int] = []
        terminated_pids: list[int] = []

        class _StubSession:
            def __init__(self, **_kwargs: Any) -> None:
                self.adapters = [{"id": "sun"}, {"id": "moon"}]
                self.negotiated = {
                    0: {"selected_transport": "gpu_win32_nt"},
                    1: {"selected_transport": "gpu_win32_nt"},
                }
                self.supervisor = SimpleNamespace(
                    children=[SimpleNamespace(pid=3100), SimpleNamespace(pid=3200)]
                )
                self.peer_states = {0: "ACTIVE", 1: "ACTIVE"}
                self.last_metrics = {"bytes_rx_total": 0}
                self.closed = False

            def launch(self, godot: str = "") -> None:
                del godot

            def frame(self, _p: Any, _t: float) -> None:
                if terminated_pids:
                    self.peer_states[0] = "SEALED_FALLBACK"

            def close(self) -> None:
                self.closed = True

        stub_relay = SimpleNamespace(Session=_StubSession, Player=Player)
        args = SimpleNamespace(
            godot="godot",
            soak_frames=4,
            watchdog_timeout_ms=100.0,
            kill_adapter="sun",
        )
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            with (
                mock.patch.object(
                    verify_mod,
                    "_get_process_handle_count",
                    side_effect=lambda pid: (handle_queries.append(int(pid)) or 120),
                ),
                mock.patch.object(
                    verify_mod,
                    "_terminate_process_win32",
                    side_effect=lambda pid: terminated_pids.append(int(pid)),
                ),
            ):
                soak_res = verify_mod._run_gate_handle_soak(stub_relay, args, 640, 360, out_dir)
                kill_res = verify_mod._run_gate_watchdog_kill(stub_relay, args, 640, 360, out_dir)

        self.assertTrue(soak_res["passed"], soak_res)
        self.assertIn(3100, handle_queries)
        self.assertIn(3200, handle_queries)
        self.assertTrue(kill_res["passed"], kill_res)
        self.assertEqual(terminated_pids, [3100])

        # Verify single-GPU negotiation is rejected by _require_dual_gpu_transport.
        bad_sess = _StubSession()
        bad_sess.negotiated[0]["selected_transport"] = "cpu_rgb8_tcp"
        with self.assertRaisesRegex(RuntimeError, "sun"):
            verify_mod._require_dual_gpu_transport(bad_sess, "test")

    def test_all_windows_scripts_are_pure_ascii(self) -> None:
        checked = 0
        for ext in ("*.ps1", "*.bat"):
            for path in sorted(ROOT.rglob(ext)):
                rel = path.relative_to(ROOT)
                if any(part in (".git", ".venv", ".tools", "ci-artifacts", "artifacts") for part in rel.parts):
                    continue
                checked += 1
                raw = path.read_bytes()
                non_ascii = [(i, b) for i, b in enumerate(raw) if b >= 128]
                self.assertEqual(non_ascii, [], f"{rel} contains non-ASCII bytes: {non_ascii[:5]}")
        self.assertGreaterEqual(checked, 4)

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
