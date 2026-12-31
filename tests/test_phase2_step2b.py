"""Phase 2 Step 2B tests: Godot D3D12 GDExtension contracts, generic gpu_args, dual-GPU runner, pure-ASCII & INV-02."""

from __future__ import annotations

import configparser
import importlib.util
import json
import re
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from relay.portal.geometry import Player
from relay.session.handshake import apply_gpu_args
from relay.session.session import Session
from relay.session.supervision import SocketBuffer
from relay.transport.framing import FrameChannel

ROOT = Path(__file__).resolve().parent.parent
RELAY_PKG_DIR = ROOT / "relay"
GDEXT_CPP = ROOT / "sun" / "gdext" / "relay_d3d12_interop.cpp"
BUILD_PS1 = ROOT / "sun" / "gdext" / "build_win64.ps1"
WARP_TEST_CPP = ROOT / "sun" / "gdext" / "test_interop_warp.cpp"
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
            "DXGI_FORMAT_R8G8B8A8_TYPELESS",
            "requested=%lldx%lld src=%llux%u dst=%llux%u",
            "D3D12_FEATURE_D3D12_OPTIONS12",
            "options12.EnhancedBarriersSupported",
            "ID3D12GraphicsCommandList7",
            "D3D12_BARRIER_LAYOUT_SHADER_RESOURCE",
            "D3D12_BARRIER_LAYOUT_COPY_SOURCE",
            "D3D12_BARRIER_LAYOUT_RENDER_TARGET",
            "D3D12_BARRIER_LAYOUT_COMMON",
            "D3D12_BARRIER_LAYOUT_GENERIC_READ",
            "cmd_list7_->Barrier(",
            "cmd_list7_->Release()",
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
            "[switch]$WarpTest",
            "test_interop_warp.cpp",
        ):
            self.assertIn(token, ps1, f"Missing build_win64.ps1 token: {token!r}")

    def test_warp_interop_test_covers_typeless_copy_and_runs_in_windows_ci(self) -> None:
        cpp = WARP_TEST_CPP.read_text(encoding="utf-8")
        for token in (
            '#include "relay_d3d12_interop.cpp"',
            "EnumWarpAdapter",
            "DXGI_FORMAT_R8G8B8A8_TYPELESS",
            "D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE",
            "D3D12_RESOURCE_FLAG_ALLOW_SIMULTANEOUS_ACCESS",
            "D3D12_HEAP_FLAG_SHARED",
            "D3D12_FENCE_FLAG_SHARED",
            "init_from_device",
            "open_shared_ring",
            "copy_texture_and_signal",
            "DXGI_FORMAT_B8G8R8A8_UNORM",
            "run_session(gpu, false)",
            "run_session(gpu, true)",
            "CreateCommittedResource3",
            "D3D12_BARRIER_LAYOUT_SHADER_RESOURCE",
            "require_source_reusable",
            "EnableDebugLayer",
            "ID3D12InfoQueue",
            "D3D12_MESSAGE_SEVERITY_ERROR",
            "D3D12_MESSAGE_SEVERITY_CORRUPTION",
        ):
            self.assertIn(token, cpp, f"Missing WARP test token: {token!r}")

        # The test program is built next to the other by-products, never into the uploaded sun/bin.
        ps1 = BUILD_PS1.read_text(encoding="utf-8")
        self.assertIn('Join-Path $BuildDir "test_interop_warp.exe"', ps1)
        wf_text = (ROOT / ".github" / "workflows" / "test-windows.yml").read_text(encoding="utf-8")
        self.assertRegex(wf_text, r'build_win64\.ps1" .*-WarpTest')
        self.assertIn("path: sun/bin/relay_godot_interop.dll", wf_text)

    def test_native_sources_are_pure_ascii(self) -> None:
        for path in (GDEXT_CPP, WARP_TEST_CPP):
            self.assertTrue(path.read_bytes().isascii(), f"{path.name} contains non-ASCII bytes")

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

        # The scene renders into an exact-size SubViewport that the root window samples; the OS
        # window size never decides the shared texture size.
        for token in (
            "SubViewport.new()",
            "scene_viewport.size = Vector2i(target_width, target_height)",
            "SubViewport.UPDATE_ALWAYS",
            "scene_viewport.add_child(camera)",
            "root.disable_3d = true",
            "preview.texture = scene_viewport.get_texture()",
            "root.add_child(preview)",
            "scene_viewport.get_texture().get_rid()",
            "scene_viewport.get_texture().get_image()",
        ):
            self.assertIn(token, gd, f"Missing SubViewport contract token: {token!r}")
        for token in ("root.get_texture()", "window_set_size", "root.size ="):
            self.assertNotIn(token, gd)
        # The source state the copy relies on is documented for both D3D12 barrier models.
        design = (ROOT / "docs" / "SYSTEM_DESIGN_AGENTS.md").read_text(encoding="utf-8")
        for token in ("SHADER_RESOURCE layout (enhanced barriers)", "PIXEL_SHADER_RESOURCE state (legacy)"):
            self.assertIn(token, gd)
            self.assertIn(token, design.replace("`", ""))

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


class QuarantinedPeerLivenessTests(unittest.TestCase):
    """A sealed peer's process exit is expected and must not end the session or mask real crashes."""

    W, H = 4, 4

    def _session(self, *exit_codes: int | None) -> Session:
        """Two-peer session with real child processes: an int exits with that code, None stays alive."""
        sess = Session(
            width=self.W,
            height=self.H,
            adapters=[{"id": "w0", "title": "W0"}, {"id": "w1", "title": "W1"}],
            protocol="v0.2",
            transport="cpu",
            compositor="cpu",
            gpu_watchdog_timeout_ms=2000.0,
        )
        self.addCleanup(sess.close)
        sess.serial = 1
        for idx, code in enumerate(exit_codes):
            body = "import time; time.sleep(60)" if code is None else f"raise SystemExit({code})"
            proc = sess.supervisor.spawn([sys.executable, "-c", body], adapter_id=f"w{idx}")
            if code is None:
                self.addCleanup(proc.kill)
            else:
                proc.wait(timeout=30)
        return sess

    def _connect(self, sess: Session, side: int) -> FrameChannel:
        host_sock, adapter_sock = socket.socketpair()
        self.addCleanup(adapter_sock.close)
        host_sock.setblocking(False)
        adapter_sock.setblocking(False)
        sess.channels[side] = FrameChannel(SocketBuffer(host_sock))
        sess.negotiated[side] = {"selected_features": {"origin": "top_left"}}
        sess.peer_states[side] = "ACTIVE"
        return FrameChannel(SocketBuffer(adapter_sock))

    def test_exited_quarantined_peer_does_not_end_session_while_other_peer_is_slow(self) -> None:
        sess = self._session(0, None)
        sess._quarantined_sides.add(0)
        sess.peer_states[0] = "SEALED_FALLBACK"
        adapter = self._connect(sess, 1)
        rgb = bytes(range(self.W * self.H * 3))
        reply = {
            "type": "frame_resp",
            "frame_id": 1,
            "status": "ok",
            "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": len(rgb)}],
        }
        # Slower than the 50 ms GPU-side select() interval, so the host polls child liveness.
        timer = threading.Timer(0.3, adapter.send_frame, args=(reply, [rgb]))
        timer.start()
        self.addCleanup(timer.join)
        with mock.patch.object(
            sess.supervisor, "check_alive", wraps=sess.supervisor.check_alive
        ) as liveness:
            raw = sess._receive_all_frames_v02(pending_gpu_slots={1: 0})[0]
        self.assertGreaterEqual(liveness.call_count, 1)
        self.assertEqual(raw[1], rgb)
        self.assertEqual(raw[0], bytes(len(rgb)))
        self.assertEqual(sess.peer_states, {0: "SEALED_FALLBACK", 1: "ACTIVE"})

    def test_dead_quarantined_peer_does_not_mask_a_real_crash(self) -> None:
        sess = self._session(0, 7)
        self.assertEqual(sess.supervisor.check_alive(), (0, 0))
        self.assertEqual(sess.supervisor.check_alive(ignore={0}), (1, 7))
        self.assertIsNone(sess.supervisor.check_alive(ignore={0, 1}))

        sess._quarantined_sides.add(0)
        self._connect(sess, 1)
        with self.assertRaisesRegex(RuntimeError, r"'w1' crashed mid-session \(rc=7\)"):
            sess._receive_all_frames_v02(timeout_s=5.0)

        # The same crash with a GPU slot in flight seals that peer instead of raising.
        sess._receive_all_frames_v02(timeout_s=5.0, pending_gpu_slots={1: 0})
        self.assertEqual(sess.peer_states[1], "SEALED_FALLBACK")

    def test_unquarantined_exit_still_ends_session(self) -> None:
        sess = self._session(3, None)
        self._connect(sess, 0)
        self._connect(sess, 1)
        with self.assertRaisesRegex(RuntimeError, r"'w0' crashed mid-session \(rc=3\)"):
            sess._receive_all_frames_v02(timeout_s=5.0)


def _load_root_cli() -> Any:
    spec = importlib.util.spec_from_file_location("relay_root_cli_step2b_test", ROOT / "relay.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _StubVerifySession:
    """Dual-GPU session double. The host keeps returning frames after a peer is sealed."""

    # Test knobs (reset by _VerifierGateHarness): frame number at which `seal_side` is quarantined.
    seal_at_frame: int | None = None
    seal_side = 0
    checks_per_frame = 2
    terminated_pids: list[int] = []
    frames_after_kill = 0

    def __init__(self, width: int = 640, height: int = 360, **_kwargs: Any) -> None:
        self.width = width
        self.height = height
        self.protocol = "v0.2"
        self.requested_compositor = "gpu"
        self.adapters = [{"id": "sun"}, {"id": "moon"}]
        self.negotiated = {
            0: {"selected_transport": "gpu_win32_nt"},
            1: {"selected_transport": "gpu_win32_nt"},
        }
        self.supervisor = SimpleNamespace(
            children=[SimpleNamespace(pid=3100), SimpleNamespace(pid=3200)]
        )
        self.peer_states = {0: "ACTIVE", 1: "ACTIVE"}
        self.last_watchdog_error = ""
        self.barcode_stats = {"checked_frames": 0, "tearing_frames": 0, "stale_frames": 0}
        self.serial = 0
        self.last_metrics: dict[str, Any] = {}

    def launch(self, godot: str = "") -> None:
        del godot

    def _seal(self, side: int, reason: str) -> None:
        self.peer_states[side] = "SEALED_FALLBACK"
        self.last_watchdog_error = reason

    def frame(self, p: Any, _t: float) -> Any:
        import numpy as np
        import pygame as pg

        self.serial += 1
        cls = type(self)
        if cls.seal_at_frame is not None and self.serial == cls.seal_at_frame:
            self._seal(cls.seal_side, "copy_texture_and_signal format mismatch: src=27 dst=28")
        if cls.terminated_pids:
            self._seal(0 if cls.terminated_pids[0] == 3100 else 1, "disconnected mid-frame")
            cls.frames_after_kill += 1
        self.barcode_stats["checked_frames"] += cls.checks_per_frame
        self.last_metrics = {
            "bytes_rx_total": 0,
            "t_frame_start_ns": 0,
            "adapter_telemetry": {},
            "frame_id": self.serial,
            "side": p.side,
            "straggler_id": "sun",
            **dict.fromkeys(
                (
                    "aperture_px", "aperture_frac", "dispatch_ms", "host_wait_first_ms",
                    "host_wait_second_ms", "ipc_overhead_ms", "flip_ms", "mask_ms",
                    "copy_blend_ms", "facade_trim_ms", "surf_ms",
                ),
                0.0,
            ),
        }
        pixels = np.random.default_rng(0).integers(0, 255, (36, 64, 3), dtype=np.uint8)
        return pg.image.frombuffer(pixels.tobytes(), (64, 36), "RGB")

    def close(self) -> None:
        pass


class VerifierGateHonestyTests(unittest.TestCase):
    """No hardware gate may pass once an adapter has left the GPU path (ADR-016)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.cli = _load_root_cli()

    def _run_all_gates(
        self,
        *,
        seal_at_frame: int | None = None,
        seal_side: int = 0,
        checks_per_frame: int = 2,
        kill_adapter: str = "sun",
    ) -> dict[str, dict[str, Any]]:
        from tools import verify_phase2_step2b_win32 as verify_mod

        class _Sess(_StubVerifySession):
            terminated_pids: list[int] = []

        _Sess.seal_at_frame = seal_at_frame
        _Sess.seal_side = seal_side
        _Sess.checks_per_frame = checks_per_frame
        self.stub = _Sess
        relay_mod = SimpleNamespace(
            Session=_Sess,
            Player=Player,
            ADAPTERS=[],
            BENCH_COLUMNS=self.cli.BENCH_COLUMNS,
            run_barcode_sweep=self.cli.run_barcode_sweep,
        )
        args = SimpleNamespace(
            godot="godot",
            barcode_frames=6,
            soak_frames=4,
            bench_frames=6,
            watchdog_timeout_ms=100.0,
            kill_adapter=kill_adapter,
            out_dir="unused",
        )
        res = [(640, 360), (1920, 1080)]
        specs = {g["id"]: g for g in verify_mod._build_plan(args, res)["gates"]}
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(verify_mod, "_get_process_handle_count", return_value=120),
            mock.patch.object(
                verify_mod,
                "_terminate_process_win32",
                side_effect=lambda pid: _Sess.terminated_pids.append(int(pid)),
            ),
        ):
            out = Path(tmp)
            fns = {
                "parity": lambda: verify_mod._run_gate_parity(relay_mod, args, 640, 360, out),
                "barcode": lambda: verify_mod._run_gate_barcode(
                    relay_mod, args, 640, 360, out, "software"
                ),
                "handle_soak": lambda: verify_mod._run_gate_handle_soak(
                    relay_mod, args, 640, 360, out
                ),
                "benchmark": lambda: verify_mod._run_gate_benchmark(
                    relay_mod, args, res, out, "[SW: stub]", "software"
                ),
                "watchdog_kill": lambda: verify_mod._run_gate_watchdog_kill(
                    relay_mod, args, 640, 360, out
                ),
            }
            self.assertEqual(set(fns), set(specs))
            results = {gid: verify_mod._run_gate(specs[gid], fn) for gid, fn in fns.items()}
        for gid, gate in results.items():
            self.assertEqual((gate["id"], gate["name"]), (gid, specs[gid]["name"]))
        return results

    def test_all_gates_pass_when_both_adapters_stay_active(self) -> None:
        for kill_adapter in ("sun", "moon"):
            results = self._run_all_gates(kill_adapter=kill_adapter)
            self.assertEqual({g: r["passed"] for g, r in results.items()}, dict.fromkeys(results, True), results)
            # First post-kill frame plus a sustained run with the dead peer sealed.
            self.assertGreaterEqual(self.stub.frames_after_kill, 60)
            self.assertEqual(results["watchdog_kill"]["metrics"]["survivor_state"], "ACTIVE")

    def test_every_gate_fails_when_an_adapter_is_quarantined_mid_run(self) -> None:
        for side, name in ((0, "sun"), (1, "moon")):
            # Frame 4 falls inside the measured part of parity and barcode, and inside warmup elsewhere.
            for gid, gate in self._run_all_gates(seal_at_frame=4, seal_side=side).items():
                with self.subTest(gate=gid, adapter=name):
                    self.assertFalse(gate["passed"], gate)
                    self.assertIn(f"{name}=SEALED_FALLBACK", gate["summary"])
                    self.assertIn("format mismatch: src=27 dst=28", gate["summary"])

        # Past the soak's 50-frame warmup.
        soak = self._run_all_gates(seal_at_frame=52)["handle_soak"]
        self.assertFalse(soak["passed"], soak)

    def test_kill_gate_fails_when_the_survivor_is_sealed_after_the_kill(self) -> None:
        kill = self._run_all_gates(seal_at_frame=30, seal_side=1)["watchdog_kill"]
        self.assertFalse(kill["passed"], kill)
        self.assertEqual(kill["metrics"]["survivor_state"], "SEALED_FALLBACK")

    def test_barcode_gate_requires_both_adapters_checked_every_frame(self) -> None:
        barcode = self._run_all_gates(checks_per_frame=1)["barcode"]
        self.assertFalse(barcode["passed"], barcode)
        self.assertIn("checked=6/12", barcode["summary"])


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

        class _StubSession(_StubVerifySession):
            pass

        _StubSession.terminated_pids = terminated_pids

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
