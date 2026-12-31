"""Phase 2 Step 2B tests: Godot D3D12 GDExtension contracts, generic gpu_args, dual-GPU runner, pure-ASCII & INV-02."""

from __future__ import annotations

import configparser
import json
import re
import selectors
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from relay.portal.geometry import Player
from relay.session.handshake import apply_gpu_args
from relay.session.session import _TRANSFER_POLL_S, Session
from relay.session.supervision import SocketBuffer
from relay.transport.d3d12_ring import DEVICE_REMOVED_FENCE_VALUE, D3D12SharedRing
from relay.transport.framing import FrameChannel, encode_frame
from relay.transport.gpu_win32 import Win32SharedSurfaceChannel
from relay.transport.ring import DEFAULT_FRAME_TIMEOUT_MS, SlotState
from tests.verifier_stubs import StubVerifySession, load_root_cli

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


class _PeerHarness(unittest.TestCase):
    """Session whose peers are real child processes and socket pairs, without a GPU or engine."""

    W, H = 4, 4

    def _session(
        self,
        *exit_codes: int | None,
        width: int = W,
        height: int = H,
        budget_ms: float | None = None,
    ) -> Session:
        """One peer per exit code: an int exits with that code, None stays alive."""
        kwargs = {} if budget_ms is None else {"gpu_watchdog_timeout_ms": budget_ms}
        sess = Session(
            width=width,
            height=height,
            adapters=[{"id": f"w{i}", "title": f"W{i}"} for i in range(len(exit_codes))],
            protocol="v0.2",
            transport="cpu",
            compositor="cpu",
            **kwargs,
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


class QuarantinedPeerLivenessTests(_PeerHarness):
    """A sealed peer's process exit is expected and must not end the session or mask real crashes."""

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


class _FakeFenceRing:
    """Runs the real D3D12SharedRing CPU poll against a scripted fence value."""

    wait_fence_bounded = D3D12SharedRing.wait_fence_bounded

    def __init__(self, *, completed: int = 1) -> None:
        self.completed = completed

    def fence_completed_value(self) -> int:
        return self.completed

    def close(self) -> None:
        pass


class _OverrunningFenceRing(_FakeFenceRing):
    """A fence that uses this side's whole budget: the host sees it complete after the deadline."""

    def __init__(self, budget_ms: float) -> None:
        super().__init__(completed=0)
        self.budget_s = budget_ms / 1000.0
        self.first_poll: float | None = None

    def fence_completed_value(self) -> int:
        now = time.monotonic()
        if self.first_poll is None:
            self.first_poll = now
        if now - self.first_poll >= self.budget_s / 4:
            time.sleep(max(0.0, self.first_poll + 1.1 * self.budget_s - now))
            self.completed = 1
        return self.completed


class FrameWatchdogSemanticsTests(_PeerHarness):
    """A peer is sealed for what it did not deliver, never because the host was late to look."""

    # Upper bound for "bounded" assertions on a slow CI runner, on top of the frame budget.
    SLACK_S = 1.5

    def _gpu_session(self, *rings: _FakeFenceRing, budget_ms: float | None = None, **kw: Any) -> Session:
        sess = self._session(*[None] * len(rings), budget_ms=budget_ms, **kw)
        self.adapters = []
        self.pending: dict[int, int] = {}
        for side, ring in enumerate(rings):
            self.adapters.append(self._connect(sess, side))
            channel = Win32SharedSurfaceChannel(
                surface_id=f"w{side}_color",
                width=sess.width,
                height=sess.height,
                adapter_luid="0x00000000_0x00000001",
                source_handles=[1, 2, 3],
                fence_handle=4,
                frame_timeout_ms=sess.gpu_watchdog_timeout_ms,
                close_fn=lambda _h: None,
            )
            sess._gpu_surfaces[side] = {
                "d3d_ring": ring,
                "channel": channel,
                "gl_ring": None,
                "surface_id": f"w{side}_color",
            }
            self.pending[side] = channel.begin_frame(sess.serial)
        return sess

    def _reply(self, side: int, **extra: Any) -> None:
        payloads = extra.pop("payloads", None)
        self.adapters[side].send_frame(
            {
                "type": "frame_resp",
                "frame_id": 1,
                "status": "ok",
                "surface_slot": self.pending[side],
                "fence_value": 1,
                **extra,
            },
            payloads,
        )

    def _receive(self, sess: Session) -> float:
        t0 = time.monotonic()
        sess._receive_all_frames_v02(pending_gpu_slots=dict(self.pending))
        return time.monotonic() - t0

    def _assert_sealed(self, sess: Session, side: int) -> None:
        self.assertEqual(sess.peer_states[side], "SEALED_FALLBACK")
        self.assertNotIn(side, sess._last_gpu_ready_slots, "host would queue a GPU wait on it")
        ring = sess._gpu_surfaces[side]["channel"].ring
        self.assertEqual(ring.states[self.pending[side]], SlotState.FAULTED)
        with self.assertRaises(RuntimeError):
            ring.acquire_for_write(2)

    def _stall_host_once(self, sess: Session, seconds: float, before: Any) -> Any:
        """Deschedule the host inside its idle poll; `before` runs first, while it is not looking."""
        stalled: list[bool] = []

        def _check_alive(ignore: Any = ()) -> None:
            del ignore
            if not stalled:
                stalled.append(True)
                before()
                time.sleep(seconds)

        return mock.patch.object(sess.supervisor, "check_alive", side_effect=_check_alive)

    def test_one_peers_slow_fence_does_not_seal_the_other_or_itself(self) -> None:
        for slow in (0, 1):
            with self.subTest(slow_side=slow):
                rings = [_FakeFenceRing(), _FakeFenceRing()]
                rings[slow] = _OverrunningFenceRing(1000.0)
                sess = self._gpu_session(*rings, budget_ms=1000.0)
                self._reply(0)
                # The other peer replies while the host is blocked in the slow peer's fence wait.
                timer = threading.Timer(0.1, self._reply, args=(1,))
                timer.start()
                self.addCleanup(timer.join)
                elapsed = self._receive(sess)
                self.assertGreaterEqual(elapsed, 1.0)
                self.assertEqual(sess.peer_states, {0: "ACTIVE", 1: "ACTIVE"}, sess.last_watchdog_error)
                self.assertEqual(sess._last_gpu_ready_slots, {0: (0, 1), 1: (0, 1)})
                self.assertEqual(sess.watchdog_timeouts, 0)

    def test_reply_that_arrived_during_a_host_stall_is_accepted(self) -> None:
        sess = self._gpu_session(_FakeFenceRing(), budget_ms=1000.0)
        with self._stall_host_once(sess, 1.1, before=lambda: self._reply(0)):
            self.assertGreaterEqual(self._receive(sess), 1.1)
        self.assertEqual(sess.peer_states[0], "ACTIVE", sess.last_watchdog_error)
        self.assertEqual(sess._last_gpu_ready_slots, {0: (0, 1)})

    def test_reply_larger_than_the_socket_buffer_survives_a_host_stall(self) -> None:
        # An inline depth plane does not fit in the socket buffer, so the sender is still blocked
        # part-way through its reply when the host wakes up.
        sess = self._gpu_session(_FakeFenceRing(), budget_ms=1000.0, width=1280, height=720)
        depth = bytes(1280 * 720 * 4)
        meta = [{"plane": "depth", "format": "R32_SFLOAT", "byte_len": len(depth)}]
        sender = threading.Thread(
            target=self._reply, args=(0,), kwargs={"inline_planes": meta, "payloads": [depth]}
        )
        self.addCleanup(sender.join)
        with self._stall_host_once(sess, 1.1, before=sender.start):
            self._receive(sess)
        self.assertEqual(sess.peer_states[0], "ACTIVE", sess.last_watchdog_error)

    def test_reply_completed_while_the_host_stalled_in_the_grace_is_accepted(self) -> None:
        # First visit after the deadline: only part of the reply is there. The rest arrives while
        # the host is descheduled past the grace, so it is complete in the socket on the next visit.
        sess = self._gpu_session(_FakeFenceRing(), budget_ms=200.0)
        depth = bytes(self.W * self.H * 4)
        data = encode_frame(
            {
                "type": "frame_resp", "frame_id": 1, "status": "ok",
                "surface_slot": self.pending[0], "fence_value": 1,
                "inline_planes": [{"plane": "depth", "format": "R32_SFLOAT", "byte_len": len(depth)}],
            },
            [depth],
        )
        self.adapters[0].sock.sendall(data[:-1])
        real_select = selectors.DefaultSelector.select
        stalls: list[float] = []

        def _select(sel: Any, timeout: float | None = None) -> Any:
            if timeout == _TRANSFER_POLL_S and not stalls:  # the wait inside the grace
                stalls.append(timeout)
                time.sleep(0.15)
                self.adapters[0].sock.sendall(data[-1:])
                return []
            return real_select(sel, timeout)

        with mock.patch.object(selectors.DefaultSelector, "select", _select):
            self._receive(sess)
        self.assertEqual(len(stalls), 1)
        self.assertEqual(sess.peer_states[0], "ACTIVE", sess.last_watchdog_error)
        self.assertEqual(sess._last_gpu_ready_slots, {0: (0, 1)})

    def test_peer_that_trickles_bytes_is_sealed_in_bounded_time(self) -> None:
        # Every visit reads something, but the reply never completes.
        sess = self._gpu_session(_FakeFenceRing(), budget_ms=200.0)
        channel = sess.channels[0]
        channel.decoder.feed(b"\x00\x10\x00\x00")  # a 4096-byte control message follows

        def _one_byte(_max: int = 0) -> int:
            time.sleep(0.001)
            channel.decoder.feed(b"{")
            return 1

        with mock.patch.object(channel, "recv_some", side_effect=_one_byte):
            self.assertLess(self._receive(sess), 0.3 + self.SLACK_S)
        self._assert_sealed(sess, 0)
        self.assertIn("reply incomplete", sess.last_watchdog_error)

    def test_dead_gpu_peer_is_sealed_on_a_frame_that_skips_it(self) -> None:
        def _exit(sess: Session) -> None:
            sess.supervisor.children[0].kill()
            sess.supervisor.children[0].wait(timeout=30)

        for name, kill in (("exit", _exit), ("EOF", lambda _s: self.adapters[0].close())):
            with self.subTest(case=name):
                sess = self._gpu_session(_FakeFenceRing(), _FakeFenceRing())
                kill(sess)
                # The host polls liveness while it waits for side 1.
                timer = threading.Timer(0.3, self._reply, args=(1,))
                timer.start()
                self.addCleanup(timer.join)
                sess._receive_all_frames_v02(
                    expected_skip_sides={0}, pending_gpu_slots={1: self.pending[1]}
                )
                self.assertEqual(sess.peer_states, {0: "SEALED_FALLBACK", 1: "ACTIVE"})
                self.assertEqual(sess._last_gpu_ready_slots, {1: (0, 1)})

    def test_dead_cpu_peer_still_ends_the_session_on_a_frame_that_skips_it(self) -> None:
        sess = self._session(None)
        self._connect(sess, 0).close()
        with self.assertRaisesRegex(RuntimeError, r"Adapter 0 \(w0\) disconnected"):
            sess._receive_all_frames_v02(timeout_s=5.0, expected_skip_sides={0})

    def test_missing_or_partial_reply_is_sealed_in_bounded_time(self) -> None:
        def _heartbeats() -> None:
            for seq in range(20):
                self.adapters[0].send_frame({"type": "heartbeat", "seq": seq})

        cases = {
            "no reply": lambda: None,
            "no reply ": _heartbeats,
            "reply incomplete": lambda: self.adapters[0].sock.send(b"\x40\x00\x00\x00{"),
        }
        for phase, send in cases.items():
            with self.subTest(phase=phase):
                sess = self._gpu_session(_FakeFenceRing(), budget_ms=200.0)
                send()
                elapsed = self._receive(sess)
                self.assertGreaterEqual(elapsed, 0.2)
                self.assertLess(elapsed, 0.2 + self.SLACK_S)
                self._assert_sealed(sess, 0)
                self.assertEqual(sess.watchdog_timeouts, 1)
                self.assertRegex(
                    sess.last_watchdog_error,
                    rf"side 0 \(w0\) frame 1: {phase.strip()} \d+\.\d ms after dispatch \(budget 200 ms\)",
                )

    def test_incomplete_fence_is_sealed_in_bounded_time_even_when_the_host_is_late(self) -> None:
        for host_stall_s in (0.0, 1.1):
            with self.subTest(host_stall_s=host_stall_s):
                sess = self._gpu_session(_FakeFenceRing(completed=0), budget_ms=1000.0)
                if host_stall_s:
                    with self._stall_host_once(sess, host_stall_s, before=lambda: self._reply(0)):
                        elapsed = self._receive(sess)
                else:
                    self._reply(0)
                    elapsed = self._receive(sess)
                self.assertGreaterEqual(elapsed, 1.0)
                self.assertLess(elapsed, 1.1 + self.SLACK_S)
                self._assert_sealed(sess, 0)
                self.assertRegex(
                    sess.last_watchdog_error,
                    r"\(timeout\) on side 0 \(w0\) frame 1: .*fence not complete \(value 1\) "
                    r"\d+\.\d ms after dispatch",
                )

    def test_two_incomplete_fences_share_one_budget(self) -> None:
        sess = self._gpu_session(
            _FakeFenceRing(completed=0), _FakeFenceRing(completed=0), budget_ms=1500.0
        )
        self._reply(0)
        self._reply(1)
        # One budget, not one per peer (3.0 s).
        self.assertLess(self._receive(sess), 2.8)
        self._assert_sealed(sess, 0)
        self._assert_sealed(sess, 1)

    def test_dead_producer_is_detected_quickly_at_the_default_budget(self) -> None:
        def _die(sess: Session) -> None:
            proc = sess.supervisor.children[0]
            proc.kill()
            proc.wait(timeout=30)

        cases = {
            "exit before reply": (False, _die, "crashed mid-frame"),
            "EOF before reply": (False, lambda _s: self.adapters[0].close(), "disconnected mid-frame"),
            "exit after reply": (True, _die, "producer exited"),
            "EOF after reply": (True, lambda _s: self.adapters[0].close(), "producer exited"),
        }
        for name, (replied, kill, expected) in cases.items():
            with self.subTest(case=name):
                # A killed producer's fence never signals.
                sess = self._gpu_session(_FakeFenceRing(completed=0))
                self.assertEqual(sess.gpu_watchdog_timeout_ms, 2000.0)
                if replied:
                    self._reply(0)
                kill(sess)
                # Far below the 2.0 s budget, so only exit/EOF detection can pass.
                self.assertLess(self._receive(sess), 1.0)
                self._assert_sealed(sess, 0)
                self.assertIn(expected, sess.last_watchdog_error)

    def test_removed_device_is_not_waited_out(self) -> None:
        sess = self._gpu_session(_FakeFenceRing(completed=DEVICE_REMOVED_FENCE_VALUE))
        self._reply(0)
        self.assertLess(self._receive(sess), 1.0)
        self._assert_sealed(sess, 0)
        self.assertIn("GPU device removed?", sess.last_watchdog_error)

    def test_peer_that_delivered_then_died_does_not_end_the_session(self) -> None:
        sess = self._gpu_session(_FakeFenceRing(), _FakeFenceRing())
        self._reply(0)
        sess.supervisor.children[0].kill()
        sess.supervisor.children[0].wait(timeout=30)
        # Long enough for the host to poll child liveness while it waits for side 1.
        timer = threading.Timer(0.3, self._reply, args=(1,))
        timer.start()
        self.addCleanup(timer.join)
        self._receive(sess)
        self.assertEqual(sess._last_gpu_ready_slots, {0: (0, 1), 1: (0, 1)})

    def test_every_default_matches_the_spec(self) -> None:
        import inspect

        from relay.transport.gpu_linux import LinuxDmaBufChannel

        spec = (ROOT / "docs" / "SYSTEM_DESIGN_AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("`frame_timeout_ms = 2,000` (interactive)", spec)
        self.assertEqual(DEFAULT_FRAME_TIMEOUT_MS, 2000.0)
        for cls, param in (
            (Session, "gpu_watchdog_timeout_ms"),
            (load_root_cli().Session, "gpu_watchdog_timeout_ms"),
            (D3D12SharedRing, "frame_timeout_ms"),
            (Win32SharedSurfaceChannel, "frame_timeout_ms"),
            (LinuxDmaBufChannel, "frame_timeout_ms"),
        ):
            self.assertEqual(inspect.signature(cls).parameters[param].default, 2000.0, cls)
        for step in ("2a", "2b"):
            tool = ROOT / "tools" / f"verify_phase2_step{step}_win32.py"
            res = subprocess.run(
                [sys.executable, str(tool), "--dry-run"], capture_output=True, text=True, check=True
            )
            gates = {g["id"]: g for g in json.loads(res.stdout)["plan"]["gates"]}
            self.assertEqual(gates["watchdog_kill"]["watchdog_timeout_ms"], 2000.0)


class VerifierGateHonestyTests(unittest.TestCase):
    """No hardware gate may pass once an adapter has left the GPU path (ADR-016)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.cli = load_root_cli()

    def _run_all_gates(
        self,
        *,
        seal_at_frame: int | None = None,
        seal_side: int = 0,
        checks_per_frame: int = 2,
        kill_adapter: str = "sun",
        raise_at_frame: int | None = None,
        handle_count: Any = lambda _pid: 120,
    ) -> dict[str, dict[str, Any]]:
        from tools import verify_phase2_step2b_win32 as verify_mod
        from tools._verify_common import run_gate

        class _Sess(StubVerifySession):
            terminated_pids: list[int] = []

        _Sess.seal_at_frame = seal_at_frame
        _Sess.seal_side = seal_side
        _Sess.raise_at_frame = raise_at_frame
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
            mock.patch.object(verify_mod, "_get_process_handle_count", side_effect=handle_count),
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
            results = {gid: run_gate(specs[gid], fn) for gid, fn in fns.items()}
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
        # The failed soak must still say which frames were slow.
        self.assertEqual(soak["metrics"]["frame_timing"]["frames"], 4)
        self.assertRegex(soak["summary"], r"max=[\d.]+ ms, frames>100ms=\d+")

    def test_soak_fails_when_an_observed_process_has_zero_handles(self) -> None:
        for name, pid in (("sun", 3100), ("moon", 3200)):
            counts = {3100: iter((90, 90)), 3200: iter((137, 137)), pid: iter((137, 0))}
            soak = self._run_all_gates(
                handle_count=lambda p: next(counts[p]) if p in counts else 600
            )["handle_soak"]
            self.assertFalse(soak["passed"], soak)
            self.assertIn(f"zero handle count (process had exited): {name}_after", soak["summary"])

    def test_soak_and_benchmark_report_frame_times(self) -> None:
        results = self._run_all_gates()
        self.assertEqual(results["handle_soak"]["metrics"]["frame_timing"]["frames"], 4)
        self.assertRegex(results["handle_soak"]["summary"], r"max=[\d.]+ ms, frames>100ms=\d+")
        per_res = results["benchmark"]["metrics"]["resolutions"]
        self.assertEqual([m["frame_timing"]["frames"] for m in per_res.values()], [6, 6])
        self.assertEqual(results["benchmark"]["summary"].count("frames>100ms="), 2)

    def test_session_crash_keeps_the_frame_times_measured_so_far(self) -> None:
        results = self._run_all_gates(raise_at_frame=53)  # third measured frame
        for gid, label in (("handle_soak", ""), ("benchmark", "640x360")):
            with self.subTest(gate=gid):
                self.assertFalse(results[gid]["passed"])
                self.assertIn("crashed mid-session", results[gid]["summary"])
                timing = results[gid]["metrics"]["frame_timing"]
                self.assertEqual((timing["frames"], timing["label"]), (2, label))

    def test_markdown_report_names_the_slowest_frames(self) -> None:
        from tools import verify_phase2_step2b_win32 as verify_mod

        for raise_at_frame, titles in (
            (None, [r"4-frame NT handle.*", "benchmark 640x360", "benchmark 1920x1080"]),
            (53, [r"4-frame NT handle.*", r"Multi-resolution .* \[640x360\]"]),
        ):
            gates = list(self._run_all_gates(raise_at_frame=raise_at_frame).values())
            text = verify_mod._render_markdown_report(
                {"provenance": "[SW: stub]", "passed": False, "resolution": "640x360", "gates": gates}
            )
            self.assertEqual(text.count("### Slowest frames: "), len(titles), text)
            for title in titles:
                self.assertRegex(text, rf"### Slowest frames: {title}\n")

    def test_slowest_frame_row_shows_who_was_waited_for(self) -> None:
        from tools._verify_common import FrameTimings, slowest_frames_markdown

        timings = FrameTimings()
        last_metrics = {
            "frame_id": 4559,
            "dispatch_ms": 0.1,
            "host_wait_first_ms": 1.0,
            "host_wait_second_ms": 899.0,
            "straggler_id": "moon",
            "fence_wait_ms": {"moon": 0.5},
            "adapter_telemetry": {"sun": {"render_ms": 0.9}, "moon": {"render_ms": 898.0}},
        }
        timings.add(SimpleNamespace(last_metrics=last_metrics), 900.0)
        lines = slowest_frames_markdown(
            [{"id": "x", "name": "Soak", "metrics": {"frame_timing": timings.metrics()}}]
        )
        self.assertIn(
            "| 4559 | 900.0 | moon | 1.0 / 899.0 | moon=0.5 | sun=0.9, moon=898.0 |", lines
        )

    def test_frame_timings_name_the_slowest_frames_and_straggler(self) -> None:
        from tools._verify_common import FrameTimings

        timings = FrameTimings()
        for frame_id, ms in enumerate((5.0, 140.0, 6.0, 100.0, 7.0, 900.0, 8.0, 101.0), start=1):
            timings.add(
                SimpleNamespace(
                    last_metrics={
                        "frame_id": frame_id,
                        "dispatch_ms": 0.1,
                        "host_wait_first_ms": 1.0,
                        "host_wait_second_ms": ms - 1.0,
                        "straggler_id": "moon",
                        "fence_wait_ms": {"moon": 0.5},
                        "adapter_telemetry": {"moon": {"render_ms": ms - 2.0, "readback_ms": 0.0}},
                    }
                ),
                ms,
            )
        m = timings.metrics()
        self.assertEqual((m["frames"], m["hitch_frames"], m["e2e_max_ms"]), (8, 3, 900.0))
        self.assertEqual([f["frame_id"] for f in m["slowest_frames"]], [6, 2, 8, 4, 7])
        self.assertEqual(
            m["slowest_frames"][0],
            {
                "frame_id": 6,
                "e2e_ms": 900.0,
                "dispatch_ms": 0.1,
                "host_wait_first_ms": 1.0,
                "host_wait_second_ms": 899.0,
                "straggler_id": "moon",
                "fence_wait_ms": {"moon": 0.5},
                "render_ms": {"moon": 898.0},
            },
        )
        self.assertEqual(timings.summary(), "max=900.0 ms, frames>100ms=3")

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

        class _StubSession(StubVerifySession):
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
