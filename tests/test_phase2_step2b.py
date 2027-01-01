"""Phase 2 Step 2B tests: Godot D3D12 GDExtension contracts, generic gpu_args, dual-GPU runner, pure-ASCII & INV-02."""

from __future__ import annotations

import configparser
import contextlib
import ctypes
import io
import json
import os
import re
import selectors
import signal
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
from relay.session.replies import MAX_FENCE_VALUE
from relay.session.session import _TRANSFER_POLL_S, Session
from relay.session.supervision import SocketBuffer
from relay.transport.d3d12_ring import DEVICE_REMOVED_FENCE_VALUE, D3D12SharedRing
from relay.transport.framing import FrameChannel, ProtocolError, encode_frame
from relay.transport.gpu_win32 import Win32SharedSurfaceChannel
from relay.transport.ring import DEFAULT_FRAME_TIMEOUT_MS, SlotState
from tests.verifier_stubs import (
    StubPresenter,
    StubVerifySession,
    assert_runner_guards_the_console,
    fake_process_metrics,
    follows,
    grows_by,
    load_root_cli,
    stub_label,
    stub_play,
)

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
            "get_interop_version",
            "open_depth_ring",
            "copy_frame_and_signal",
            "DXGI_FORMAT_R32_FLOAT",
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
            "SubViewport.UPDATE_ONCE",
            "scene_viewport.add_child(camera)",
            "root.disable_3d = true",
            "preview.texture = scene_viewport.get_texture()",
            "root.add_child(preview)",
            "scene_viewport.get_texture().get_rid()",
            "scene_viewport.get_texture().get_image()",
        ):
            self.assertIn(token, gd, f"Missing SubViewport contract token: {token!r}")
        for token in ("root.get_texture()", "window_set_size", "root.size =", "UPDATE_ALWAYS"):
            self.assertNotIn(token, gd)
        # The source state the copy relies on is documented for both D3D12 barrier models.
        design = (ROOT / "docs" / "SYSTEM_DESIGN_AGENTS.md").read_text(encoding="utf-8")
        for token in ("SHADER_RESOURCE layout (enhanced barriers)", "PIXEL_SHADER_RESOURCE state (legacy)"):
            self.assertIn(token, gd)
            self.assertIn(token, design.replace("`", ""))

        # Verify copy_texture_and_signal and signal_fence precede sending gpu_resp.
        idx_copy_sig = gd.index('"copy_texture_and_signal"')
        idx_sig = gd.index('gpu_interop.call("signal_fence", write_fence)')
        idx_send = gd.index("_send_v02(gpu_resp, depth_data)")
        self.assertLess(idx_copy_sig, idx_send)
        self.assertLess(idx_sig, idx_send)
        # The inline depth readback stalls the GPU, so it must not delay the shared color copy.
        idx_depth = gd.index("depth_data = _read_depth_r32f()")
        self.assertLess(max(idx_copy_sig, idx_sig), idx_depth)
        self.assertLess(idx_depth, idx_send)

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
        sess._quarantined_sides.add("w0")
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
        self.assertEqual(sess.peer_states, {"w0": "SEALED_FALLBACK", "w1": "ACTIVE"})

    def test_dead_quarantined_peer_does_not_mask_a_real_crash(self) -> None:
        sess = self._session(0, 7)
        self.assertEqual(sess.supervisor.check_alive(), (0, 0))
        self.assertEqual(sess.supervisor.check_alive(ignore={0}), (1, 7))
        self.assertIsNone(sess.supervisor.check_alive(ignore={0, 1}))

        sess._quarantined_sides.add("w0")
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


class _CoarseMonotonicClock:
    """The ``time`` module of Windows before Python 3.13: monotonic() ticks in 15.6 ms steps."""

    TICK_S = 0.015625

    def __init__(self, start: float) -> None:
        self.now = start

    def perf_counter(self) -> float:
        self.now += 2e-6
        return self.now

    def monotonic(self) -> float:
        return int(self.perf_counter() / self.TICK_S) * self.TICK_S

    def sleep(self, seconds: float) -> None:
        self.now += seconds + 0.0005 if seconds else 2e-5


class ProducerFenceClockTests(unittest.TestCase):
    BUDGET_S = 0.5

    def _await(self, start: float, fence: Any) -> tuple[str, float]:
        """The real session and ring polls; ``fence(elapsed)`` is the fence's value."""
        clock = _CoarseMonotonicClock(start)
        ring = _FakeFenceRing()
        ring.fence_completed_value = lambda: fence(clock.now - start)
        host = SimpleNamespace(_gpu_surfaces={0: {"d3d_ring": ring}}, _producer_gone=lambda _side: False)
        with (
            mock.patch("relay.session.session.time", clock),
            mock.patch("relay.transport.d3d12_ring.time", clock),
        ):
            why = Session._await_producer_fence(host, 0, 1, clock.monotonic() + self.BUDGET_S)
        return why, clock.now - start

    def test_a_coarse_monotonic_clock_does_not_seal_a_late_but_healthy_peer(self) -> None:
        for i in range(50):  # every position within a clock tick
            start = 100.0 + i * _CoarseMonotonicClock.TICK_S / 50
            with self.subTest(start=start):
                why, elapsed = self._await(start, lambda t: int(t >= 0.12))
                self.assertEqual(why, "")
                self.assertAlmostEqual(elapsed, 0.12, delta=0.005)

                why, elapsed = self._await(start, lambda _t: 0)
                self.assertEqual(why, "timeout")
                self.assertAlmostEqual(elapsed, self.BUDGET_S, delta=0.02)

                why, elapsed = self._await(start, lambda t: DEVICE_REMOVED_FENCE_VALUE if t >= 0.12 else 0)
                self.assertIn("GPU device removed?", why)
                self.assertLess(elapsed, 0.13)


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
                self.assertEqual(sess.peer_states, {"w0": "ACTIVE", "w1": "ACTIVE"}, sess.last_watchdog_error)
                self.assertEqual(sess._last_gpu_ready_slots, {"w0": (0, 1), "w1": (0, 1)})
                self.assertEqual(sess.watchdog_timeouts, 0)

    def test_fence_value_must_fit_the_fence(self) -> None:
        for value in (MAX_FENCE_VALUE + 1, -1, 1.0, True, "1"):
            with self.subTest(value=value):
                sess = self._gpu_session(_FakeFenceRing(completed=2**64), budget_ms=1000.0)
                self._reply(0, fence_value=value)
                with self.assertRaisesRegex(ProtocolError, "fence_value") as ctx:
                    self._receive(sess)
                self.assertEqual(ctx.exception.code, 2004)
        sess = self._gpu_session(_FakeFenceRing(completed=2**64), budget_ms=1000.0)
        self._reply(0, fence_value=MAX_FENCE_VALUE)
        self._receive(sess)
        self.assertEqual(sess._last_gpu_ready_slots, {"w0": (0, MAX_FENCE_VALUE)})

    def test_reply_that_arrived_during_a_host_stall_is_accepted(self) -> None:
        sess = self._gpu_session(_FakeFenceRing(), budget_ms=1000.0)
        with self._stall_host_once(sess, 1.1, before=lambda: self._reply(0)):
            self.assertGreaterEqual(self._receive(sess), 1.1)
        self.assertEqual(sess.peer_states[0], "ACTIVE", sess.last_watchdog_error)
        self.assertEqual(sess._last_gpu_ready_slots, {"w0": (0, 1)})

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
        self.assertEqual(sess._last_gpu_ready_slots, {"w0": (0, 1)})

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
                self.assertEqual(sess.peer_states, {"w0": "SEALED_FALLBACK", "w1": "ACTIVE"})
                self.assertEqual(sess._last_gpu_ready_slots, {"w1": (0, 1)})

    def test_dead_cpu_peer_still_ends_the_session_on_a_frame_that_skips_it(self) -> None:
        sess = self._session(None)
        self._connect(sess, 0).close()
        with self.assertRaisesRegex(RuntimeError, r"Adapter 'w0' disconnected"):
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
                    rf"world 'w0' frame 1: {phase.strip()} \d+\.\d ms after dispatch \(budget 200 ms\)",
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
                    r"\(timeout\) on world 'w0' frame 1: .*fence not complete \(value 1\) "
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
        self.assertEqual(sess._last_gpu_ready_slots, {"w0": (0, 1), "w1": (0, 1)})

    def test_every_default_matches_the_spec(self) -> None:
        import inspect

        from relay.transport.gpu_linux import LinuxDmaBufChannel

        spec = (ROOT / "docs" / "SYSTEM_DESIGN_AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("`frame_timeout_ms = 2,000` for a world on the GPU", spec)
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
        frames_before_death: int = 0,
        session_hook: Any = None,
        knobs: dict[str, Any] | None = None,
        **process_metrics: Any,
    ) -> dict[str, dict[str, Any]]:
        from tools import verify_phase2_step2b_win32 as verify_mod
        from tools._verify_common import run_gate

        class _Sess(StubVerifySession):
            terminated_pids: list[int] = []

            def __init__(self, **kwargs: Any) -> None:
                super().__init__(**kwargs)
                if session_hook is not None:
                    session_hook(self, kwargs)

        _Sess.seal_at_frame = seal_at_frame
        _Sess.seal_side = seal_side
        _Sess.raise_at_frame = raise_at_frame
        _Sess.checks_per_frame = checks_per_frame
        _Sess.frames_before_death = frames_before_death
        for knob, value in (knobs or {}).items():
            setattr(_Sess, knob, value)
        self.stub = _Sess
        relay_mod = SimpleNamespace(
            Session=_Sess,
            Player=Player,
            ADAPTERS=[],
            BENCH_COLUMNS=self.cli.BENCH_COLUMNS,
            run_barcode_sweep=self.cli.run_barcode_sweep,
            check=lambda sess, out_dir: [sess.frame(Player(), 0.0) for _ in range(8)],
            play=stub_play,
            open_presenter=StubPresenter.open,
            label_font=lambda _size: stub_label,
        )
        args = SimpleNamespace(
            godot="godot",
            barcode_frames=6,
            soak_frames=4,
            bench_frames=6,
            bench_cpu_frames=3,
            watchdog_timeout_ms=100.0,
            kill_adapter=kill_adapter,
            out_dir="unused",
        )
        res = [(640, 360), (1920, 1080)]
        specs = {g["id"]: g for g in verify_mod._build_plan(args, res)["gates"]}
        with (
            tempfile.TemporaryDirectory() as tmp,
            fake_process_metrics(verify_mod, terminated_pids=_Sess.terminated_pids, **process_metrics),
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
                "present": lambda: verify_mod._run_gate_present(relay_mod, args, 640, 360, out),
                "present_barcode": lambda: verify_mod._run_gate_present_barcode(
                    relay_mod, args, 640, 360, out
                ),
                "present_kill": lambda: verify_mod._run_gate_present_kill(
                    relay_mod, args, 640, 360, out
                ),
                "playable": lambda: verify_mod._run_gate_playable(relay_mod, args, 640, 360, out),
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

    def test_soak_fails_when_an_observed_process_has_exited(self) -> None:
        for name, pid in (("sun", 3100), ("moon", 3200)):
            reads = grows_by(-30.0, start=137.0)  # 137, 107, ... 0 handles at the sixth read
            soak = self._run_all_gates(
                handle_count=lambda p: max(0, int(reads())) if p == pid else 600
            )["handle_soak"]
            self.assertFalse(soak["passed"], soak)
            self.assertIn(f"INVALID: {name} process had exited (pid {pid})", soak["summary"])

    def test_soak_fails_on_memory_or_vram_growth_of_any_process(self) -> None:
        for name, pid in (("host", os.getpid()), ("sun", 3100), ("moon", 3200)):
            for counter, unit, step in (("private_mb", "private memory", 20.0), ("vram_mb", "VRAM", 5.0)):
                with self.subTest(process=name, counter=counter):
                    read = grows_by(step)
                    soak = self._run_all_gates(
                        **{counter: lambda p: read() if p == pid else 100.0}
                    )["handle_soak"]
                    self.assertFalse(soak["passed"], soak)
                    failures = soak["metrics"]["resources"]["failures"]
                    # Warm-up read, first sample, then one sample after each of the 4 measured frames.
                    self.assertEqual(len(failures), 1, failures)
                    self.assertIn(f"{name} {unit} grew by {4 * step:.1f} MB", failures[0])
                    self.assertIn(failures[0], soak["summary"])

    def test_soak_accepts_allocator_noise(self) -> None:
        noise = {"private_mb": grows_by(15.0), "vram_mb": grows_by(3.0)}  # 60 MB and 12 MB in total
        soak = self._run_all_gates(
            **{k: (lambda p, read=read: read() if p == 3200 else 100.0) for k, read in noise.items()}
        )["handle_soak"]
        self.assertTrue(soak["passed"], soak)
        moon = soak["metrics"]["resources"]["processes"]["moon"]
        self.assertAlmostEqual(moon["private_mb_growth"], 60.0)
        self.assertAlmostEqual(moon["vram_mb_growth"], 12.0)

    def test_soak_growth_is_the_peak_not_the_last_sample(self) -> None:
        # Evicted just before the last sample: baseline 50, peak 90, final 50.
        values = iter((50.0, 50.0, 60.0, 90.0, 80.0, 50.0))
        soak = self._run_all_gates(vram_mb=lambda p: next(values) if p == 3100 else 50.0)["handle_soak"]
        self.assertFalse(soak["passed"], soak)
        self.assertIn("sun VRAM grew by 40.0 MB", soak["summary"])

    def test_soak_never_passes_with_unmeasured_memory(self) -> None:
        from tools import _verify_common as common

        soak = self._run_all_gates(vram_mb=lambda p: None if p == 3200 else 50.0)["handle_soak"]
        self.assertFalse(soak["passed"], soak)
        self.assertIn("moon VRAM not measured", soak["summary"])
        self.assertIsNone(soak["metrics"]["resources"]["processes"]["moon"]["vram_mb_growth"])

        # The same for private memory: a running process never has 0 bytes.
        soak = self._run_all_gates(private_mb=lambda p: 0.0 if p == 3200 else 200.0)["handle_soak"]
        self.assertFalse(soak["passed"], soak)
        self.assertIn("moon private memory not measured", soak["summary"])

        # No GPU counter on this machine at all: name the reason.
        real_read = common.SoakResources._read

        def _no_counter(self_: Any, frame: int, **kwargs: Any) -> Any:
            with mock.patch.object(
                common, "dedicated_vram_by_pid", side_effect=common.CounterUnavailable("0xC0000BB8")
            ):
                return real_read(self_, frame, **kwargs)

        with mock.patch.object(common.SoakResources, "_read", _no_counter):
            soak = self._run_all_gates()["handle_soak"]
        self.assertFalse(soak["passed"], soak)
        for name in ("host", "sun", "moon"):
            self.assertIn(f"{name} VRAM not measured: 0xC0000BB8", soak["summary"])

    def test_soak_retries_a_vram_reading_before_it_fails(self) -> None:
        from tools import _verify_common as common

        # Five attempts, spread over about one second.
        self.assertAlmostEqual(4 * common.VRAM_RETRY_S, 1.0)
        tree = {3200: [3200, 4200]}

        # Reading 0 primes the counter, 1 is the first sample; the gap starts at the second sample.
        def _gap(attempts: int, pid: int) -> Any:
            reading = iter(range(1000))
            return lambda p: None if p == pid and 2 <= next(reading) < 2 + attempts else 50.0

        # 4200 is the second GPU process of one adapter: a sum without it would hide its growth.
        for pid in (3100, 4200):
            name = "sun" if pid == 3100 else "moon"
            for attempts in (1, 4, 5):
                with self.subTest(pid=pid, attempts=attempts):
                    soak = self._run_all_gates(trees=tree, vram_mb=_gap(attempts, pid))["handle_soak"]
                    recovers = attempts < 5
                    self.assertEqual(soak["passed"], recovers, soak)
                    self.assertEqual(f"{name} VRAM not measured" in soak["summary"], not recovers)

        # The same when the counter query itself fails.
        for failures in (1, 4, 5):
            with self.subTest(failures=failures):
                reading = iter(range(1000))

                def _raises(p: int, reading: Any = reading, failures: int = failures) -> float:
                    if p == os.getpid() and 2 <= next(reading) < 2 + failures:
                        raise common.CounterUnavailable("0x800007D5")
                    return 50.0

                soak = self._run_all_gates(vram_mb=_raises)["handle_soak"]
                self.assertEqual(soak["passed"], failures < 5, soak)
                self.assertEqual("0x800007D5" in soak["summary"], failures >= 5)

    def test_soak_measures_the_engine_behind_a_launcher(self) -> None:
        # A Windows venv python.exe only launches the interpreter that runs the engine.
        read = grows_by(100.0)
        soak = self._run_all_gates(
            trees={3200: [3200, 4200]}, private_mb=lambda p: read() if p == 4200 else 5.0
        )["handle_soak"]
        self.assertFalse(soak["passed"], soak)
        self.assertIn("moon private memory grew by 400.0 MB", soak["summary"])
        self.assertEqual(soak["metrics"]["resources"]["processes"]["moon"]["pids"], [3200, 4200])

        # The launcher outlives the engine: still invalid.
        tree = [3200, 4200]
        reads = grows_by(-30.0, start=137.0)

        def _private(pid: int) -> float:
            if pid == 4200 and reads() < 60 and 4200 in tree:
                tree.remove(4200)
            return 5.0

        soak = self._run_all_gates(trees={3200: tree}, private_mb=_private)["handle_soak"]
        self.assertFalse(soak["passed"], soak)
        self.assertIn("INVALID: moon process had exited (pid 4200)", soak["summary"])

    def test_benchmark_compares_like_for_like_with_the_cpu_transport(self) -> None:
        sessions: list[tuple[str, str, bool, bool]] = []

        def _record(sess: Any, kwargs: dict[str, Any]) -> None:
            if "bench" in Path(kwargs["out_dir"]).parts:
                forced = os.environ.get("RELAY_FORCE_CPU") == "1"
                presented = kwargs.get("presenter") is not None
                sessions.append((f"{sess.width}x{sess.height}", kwargs["transport"], presented, forced))

        bench = self._run_all_gates(session_hook=_record)["benchmark"]
        self.assertTrue(bench["passed"], bench)
        # Adapters are forced to the CPU only for the reference, on every resolution.
        self.assertEqual(
            sessions,
            [
                (res, transport, presented, transport == "cpu")
                for res in ("640x360", "1920x1080")
                for presented in (True, False)
                for transport in ("gpu", "cpu")
            ],
        )
        per_res = bench["metrics"]["resolutions"]
        for res, m in per_res.items():
            self.assertEqual((m["gpu"]["frames"], m["cpu"]["frames"]), (6, 3))
            self.assertAlmostEqual(m["speedup_vs_cpu"], m["cpu"]["e2e_p50_ms"] / m["gpu"]["e2e_p50_ms"])
            for run in ("gpu", "cpu"):
                self.assertEqual(m[run]["ends_at"], "presented")
                self.assertEqual(m[f"{run}_composited"]["ends_at"], "composited")
                self.assertEqual(m[f"{run}_composited"]["frames"], m[run]["frames"])
            for transport in ("gpu", "cpu"):
                self.assertLessEqual(
                    m[transport]["e2e_p50_ms"], m[transport]["e2e_p95_ms"], (res, transport)
                )
                self.assertLessEqual(m[transport]["e2e_p95_ms"], m[transport]["e2e_p99_ms"])
        # The Phase 1 and Step 2A baselines exist at 640x360 only.
        # Phase 1 included the display and Step 2A did not: each is compared with its equivalent.
        base = per_res["640x360"]
        self.assertAlmostEqual(base["speedup_vs_phase1"], 38.707 / base["gpu"]["e2e_p50_ms"])
        self.assertAlmostEqual(base["speedup_vs_step2a"], 6.436 / base["gpu_composited"]["e2e_p50_ms"])
        self.assertNotIn("speedup_vs_phase1", per_res["1920x1080"])
        self.assertNotIn("speedup_vs_step2a", per_res["1920x1080"])
        self.assertEqual(bench["summary"].count("vs Phase 1"), 1)
        self.assertEqual(bench["summary"].count("vs CPU transport"), 4)

    def test_benchmark_keeps_other_results_when_one_run_fails(self) -> None:
        from tools import verify_phase2_step2b_win32 as verify_mod

        for failing in (("1920x1080", "gpu"), ("640x360", "cpu")):

            def _break(sess: Any, kwargs: dict[str, Any], failing: Any = failing) -> None:
                run = (f"{sess.width}x{sess.height}", kwargs["transport"])
                if run == failing and kwargs.get("presenter") and "bench" in Path(kwargs["out_dir"]).parts:
                    sess.launch = mock.Mock(side_effect=RuntimeError("device lost"))

            bench = self._run_all_gates(session_hook=_break)["benchmark"]
            self.assertFalse(bench["passed"], bench)
            self.assertIn(f"FAILED {failing[1]}: RuntimeError: device lost", bench["summary"])
            measured = {
                (res, t) for res, m in bench["metrics"]["resolutions"].items() for t in ("gpu", "cpu") if t in m
            }
            expected = {(r, t) for r in ("640x360", "1920x1080") for t in ("gpu", "cpu")} - {failing}
            self.assertEqual(measured, expected)
            self.assertNotIn("speedup_vs_cpu", bench["metrics"]["resolutions"][failing[0]])
            text = verify_mod._render_markdown_report(
                {"provenance": "[SW: stub]", "passed": False, "resolution": "640x360", "gates": [bench],
                 "git": {"commit": "abc123", "dirty": False}}
            )
            self.assertIn(f"| {failing[0]} | {failing[1]} | presented | no result |", text)
            self.assertNotIn("| composited | no result |", text)

    def test_parity_covers_both_sides_of_a_crossing(self) -> None:
        from tools._verify_common import parity_poses

        poses = dict(parity_poses(Player))
        self.assertEqual(
            list(poses), ["sol_portal", "angle_portal", "lune_view", "crossing_before", "crossing_after"]
        )
        before, after = poses["crossing_before"], poses["crossing_after"]
        self.assertEqual((before.side, after.side), (0, 1))
        self.assertLess(max(before.z, after.z), 0.1)
        sessions: list[tuple[str, bool]] = []
        results = self._run_all_gates(
            session_hook=lambda _sess, kw: sessions.append(
                (kw["transport"], os.environ.get("RELAY_FORCE_CPU") == "1")
            )
        )
        self.assertEqual(set(results["parity"]["metrics"]["diffs"]), set(poses))
        # Forced-CPU reference on the GPU run's backends, the GPU run, then the default backends.
        self.assertEqual(sessions[:3], [("cpu", True), ("gpu", False), ("cpu", False)])

    def test_parity_documents_the_default_backend_delta_without_gating_it(self) -> None:
        from tests import diff_frames

        real = diff_frames.compare_arrays
        for off_by, call_range, passes in (("backend", range(5, 10), True), ("gpu", range(5), False)):
            calls = iter(range(100))

            def _compare(ref: Any, tst: Any, call_range: Any = call_range, calls: Any = calls) -> Any:
                shift = 90 if next(calls) in call_range else 0
                return real(ref, (tst.astype(int) + shift).clip(0, 255).astype("uint8"))

            with mock.patch.object(diff_frames, "compare_arrays", _compare):
                parity = self._run_all_gates()["parity"]
            self.assertEqual(parity["passed"], passes, (off_by, parity["summary"]))
            wrong = parity["metrics"]["default_backend_delta" if passes else "diffs"]
            self.assertTrue(all(m["mae"] > 10 for m in wrong.values()), wrong)
            self.assertIn("not gated: default engine backends", parity["summary"])

    def test_kill_gate_times_the_recovery_up_to_the_sealed_frame(self) -> None:
        from tools import _verify_common as common

        for target, root in (("sun", 3100), ("moon", 3200)):
            kill = self._run_all_gates(
                kill_adapter=target, frames_before_death=3, trees={root: [root, 4200]}
            )["watchdog_kill"]
            self.assertTrue(kill["passed"], kill)
            self.assertEqual(kill["metrics"]["frames_until_sealed"], 4)
            self.assertEqual(kill["metrics"]["killed_pids"], [root, 4200])
            self.assertIn("sealed in frame 4 after the kill", kill["summary"])
            self.assertEqual(self.stub.frames_after_kill, 4 + 60)

        # Four slow ordinary frames before the host notices are not a fast recovery.
        real_frame = StubVerifySession.frame

        def _slow(sess: Any, p: Any, t: float) -> Any:
            if type(sess).terminated_pids and sess.peer_states[0] == "ACTIVE":
                time.sleep(0.15)
            return real_frame(sess, p, t)

        with mock.patch.object(StubVerifySession, "frame", _slow):
            kill = self._run_all_gates(frames_before_death=3)["watchdog_kill"]
        self.assertFalse(kill["passed"], kill)
        self.assertGreater(kill["metrics"]["recovery_ms"], 500.0)

        # A peer that is never sealed fails, and does not hang the runner.
        with mock.patch.object(common, "KILL_SEAL_TIMEOUT_MS", 20.0):
            kill = self._run_all_gates(frames_before_death=10**9)["watchdog_kill"]
        self.assertFalse(kill["passed"], kill)
        self.assertEqual(kill["metrics"]["peer_state"], "ACTIVE")

    def test_playable_gate_closes_the_game_window(self) -> None:
        import pygame as pg

        from tools import verify_phase2_step2b_win32 as verify_mod

        open_window: list[bool] = []

        def _check(sess: Any, out_dir: Path) -> None:
            pg.display.set_mode((64, 36))
            open_window.append(pg.display.get_surface() is not None)
            if len(open_window) == 3:
                raise AssertionError("wrong scores")

        relay_mod = SimpleNamespace(
            Session=StubVerifySession, Player=Player, check=_check, play=stub_play,
            open_presenter=StubPresenter.open,
        )
        args = SimpleNamespace(godot="godot", watchdog_timeout_ms=100.0)
        with mock.patch.dict(os.environ, {"SDL_VIDEODRIVER": "dummy"}), tempfile.TemporaryDirectory() as tmp:
            gate = verify_mod._run_gate_playable(relay_mod, args, 64, 36, Path(tmp))
            self.assertTrue(gate["passed"], gate)
            self.assertIn("presented play: 120 frames, readbacks=0", gate["summary"])
            self.assertTrue(StubPresenter.opened[-1].closed)
            self.assertEqual(open_window, [True, True])
            self.assertFalse(pg.display.get_init())
            with self.assertRaisesRegex(AssertionError, "wrong scores"):
                verify_mod._run_gate_playable(relay_mod, args, 64, 36, Path(tmp))
            self.assertFalse(pg.display.get_init())

    def test_presented_gates_fail_on_a_readback_a_missing_frame_or_a_wrong_picture(self) -> None:
        presented = {"handle_soak", "present", "present_barcode", "present_kill", "playable", "benchmark"}
        for knobs, failing, reason in (
            ({"readbacks_per_present": 1}, presented, "CPU readbacks in presented frames"),
            ({"window_error": 3}, {"present", "present_kill"}, "differs from the surface output by up to"),
            ({"drop_present_at": 52}, presented - {"present_barcode"}, "presented "),
            # The barcode sweep ends before frame 52; the soak and the benchmark are still warming up.
            ({"drop_present_at": 14}, {"present_barcode"}, "presented 5 of 6 frames"),
        ):
            with self.subTest(**knobs):
                results = self._run_all_gates(knobs=knobs)
                failed = {gid for gid, r in results.items() if not r["passed"]}
                if knobs.get("drop_present_at") == 14:
                    failed &= {"present_barcode"}
                self.assertEqual(failed, failing)
                for gid in failing:
                    self.assertIn(reason, results[gid]["summary"])

    def test_presented_barcode_gate_needs_one_good_result_per_peer_and_frame(self) -> None:
        for fault, reason in (
            ("tearing", "1 tearing"), ("stale", "1 stale"), ("missed", "1 missed"),
            ("absent", "1 of 12 checks without any result"), ("twice", "twice"),
            ("wrong_source", "1 wrong source"),
        ):
            with self.subTest(fault=fault):
                results = self._run_all_gates(knobs={"barcode_fault": fault})
                self.assertEqual([g for g, r in results.items() if not r["passed"]], ["present_barcode"])
                self.assertIn(reason, results["present_barcode"]["summary"])
                self.assertIn("FAILED", results["present_barcode"]["summary"])

    def test_benchmark_fails_and_says_so_when_vsync_may_cap_it(self) -> None:
        from tools._verify_common import benchmark_markdown

        for interval, reason, cell in (
            (1, "CAPPED by vsync", "| 1 (capped) |"), (None, "may be capped", "| unknown (may be capped) |"),
        ):
            with self.subTest(interval=interval), mock.patch.object(StubPresenter, "swap_interval", interval):
                gate = self._run_all_gates()["benchmark"]
                self.assertFalse(gate["passed"], gate)
                self.assertIn(reason, gate["summary"])
                self.assertIn(cell, "\n".join(benchmark_markdown([gate])))
        text = "\n".join(benchmark_markdown([self._run_all_gates()["benchmark"]]))
        self.assertIn("| presented | 0 | 6 |", text)
        self.assertNotIn("capped) |", text)

    def test_presented_gates_fail_without_a_gpu_window(self) -> None:
        from relay.compositor.present import PresentError

        with mock.patch.object(StubPresenter, "open", side_effect=PresentError("no OpenGL 3.3 window")):
            results = self._run_all_gates()
        for gid in ("handle_soak", "present", "present_barcode", "present_kill", "playable", "benchmark"):
            self.assertFalse(results[gid]["passed"], gid)
            self.assertIn("no OpenGL 3.3 window", results[gid]["summary"])

    def test_git_state_names_the_commit_and_uncommitted_changes(self) -> None:
        from tools._verify_common import git_label, git_state

        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(git_label(git_state(Path(tmp))), "unknown (tree state unknown)")

            def _git(*args: str) -> str:
                user = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
                cmd = ["git", *user, "-c", "commit.gpgsign=false", *args]
                return subprocess.run(cmd, cwd=tmp, check=True, capture_output=True, text=True).stdout

            _git("init", "-q")
            tracked = Path(tmp) / "a.txt"
            tracked.write_text("1")
            _git("add", "a.txt")
            _git("commit", "-q", "-m", "x")
            commit = _git("rev-parse", "HEAD").strip()
            (Path(tmp) / "untracked.txt").write_text("1")
            self.assertEqual(git_state(Path(tmp)), {"commit": commit, "dirty": False})
            tracked.write_text("2")
            self.assertEqual(git_state(Path(tmp)), {"commit": commit, "dirty": True})

    def test_kill_gate_fails_on_a_stale_frame_after_the_kill(self) -> None:
        def _stale(sess: Any, _kwargs: dict[str, Any]) -> None:
            sess.barcode_stats["stale_frames"] = 1

        kill = self._run_all_gates(session_hook=_stale)["watchdog_kill"]
        self.assertFalse(kill["passed"], kill)
        kill = self._run_all_gates(checks_per_frame=0)["watchdog_kill"]
        self.assertFalse(kill["passed"], kill)

    def test_markdown_report_shows_resources_and_the_cpu_comparison(self) -> None:
        from tools import verify_phase2_step2b_win32 as verify_mod

        gates = list(self._run_all_gates(vram_mb=lambda p: None if p == 3200 else 50.0).values())
        text = verify_mod._render_markdown_report(
            {"provenance": "[SW: stub]", "passed": False, "resolution": "640x360", "gates": gates,
             "git": {"commit": "abc123", "dirty": False}}
        )
        self.assertIn("- **Commit:** `abc123 (clean tree)`", text)
        self.assertIn("### Resource growth: 4-frame handle, memory and VRAM leak soak", text)
        self.assertIn(
            "| sun | 3100 | +0 (120->120) | +0.0 MB (200.0->200.0) | +0.0 MB (50.0->50.0) |", text
        )
        self.assertIn("| moon | 3200 | +0 (120->120) | +0.0 MB (200.0->200.0) | not measured |", text)
        self.assertIn("| 4 | 120 / 200.0 / 50.0 | 120 / 200.0 / 50.0 | 120 / 200.0 / - |", text)
        for res in ("640x360", "1920x1080"):
            for ends_at in (r"presented \| 0", r"composited \| -"):
                self.assertRegex(
                    text,
                    rf"\| {res} \| gpu \| {ends_at} \| 6 \|.*x \|\n\| {res} \| cpu \| {ends_at} \| 3 \|",
                )

    def test_soak_and_benchmark_report_frame_times(self) -> None:
        results = self._run_all_gates()
        self.assertEqual(results["handle_soak"]["metrics"]["frame_timing"]["frames"], 4)
        self.assertRegex(results["handle_soak"]["summary"], r"max=[\d.]+ ms, frames>100ms=\d+")
        per_res = results["benchmark"]["metrics"]["resolutions"]
        for m in per_res.values():
            self.assertEqual(
                {t: ft["frames"] for t, ft in m["frame_timings"].items()},
                {"gpu": 6, "cpu": 3, "gpu_composited": 6, "cpu_composited": 3},
            )
        self.assertEqual(results["benchmark"]["summary"].count("frames>100ms="), 8)

    def test_session_crash_keeps_what_was_measured_so_far(self) -> None:
        results = self._run_all_gates(raise_at_frame=53)  # third measured frame
        for gid in ("handle_soak", "benchmark"):
            self.assertFalse(results[gid]["passed"])
            self.assertIn("crashed mid-session", results[gid]["summary"])
        soak = results["handle_soak"]["metrics"]
        self.assertEqual(soak["frame_timing"]["frames"], 2)
        self.assertEqual([r["frame"] for r in soak["resources"]["samples"]], [0, 1, 2])
        for m in results["benchmark"]["metrics"]["resolutions"].values():
            self.assertEqual({ft["frames"] for ft in m["frame_timings"].values()}, {2})
            self.assertEqual(len(m["frame_timings"]), 4)

    def test_markdown_report_names_the_slowest_frames(self) -> None:
        from tools import verify_phase2_step2b_win32 as verify_mod

        soak_and_bench = [r"4-frame handle, memory.*", r"6-frame dual-GPU barcode sweep in a presented.*"] + [
            f"benchmark {res} {t}"
            for res in ("640x360", "1920x1080")
            for t in ("gpu", "cpu", "gpu composited", "cpu composited")
        ]
        for raise_at_frame, titles in (
            (None, soak_and_bench),
            (53, soak_and_bench),
        ):
            gates = list(self._run_all_gates(raise_at_frame=raise_at_frame).values())
            text = verify_mod._render_markdown_report(
                {"provenance": "[SW: stub]", "passed": False, "resolution": "640x360", "gates": gates,
             "git": {"commit": "abc123", "dirty": False}}
            )
            self.assertEqual(text.count("### Slowest frames: "), len(titles), text)
            for title in titles:
                self.assertRegex(text, rf"### Slowest frames: {title}\n")

    def test_slowest_frame_row_shows_who_was_waited_for(self) -> None:
        from tools._verify_common import FrameTimings, slowest_frames_markdown

        timings = FrameTimings()
        last_metrics = {
            "frame_id": 4559,
            "release_wait_ms": 1.4,
            "dispatch_ms": 0.1,
            "host_wait_first_ms": 1.0,
            "host_wait_second_ms": 899.0,
            "straggler_id": "moon",
            "fence_wait_ms": {"moon": 0.5},
            "adapter_telemetry": {"sun": {"render_ms": 0.9}, "moon": {"render_ms": 898.0}},
            "composite_ms": 0.2,
            "readback_ms": 0.3,
            "surf_ms": 0.1,
            "scale_ms": 0.4,
            "present_ms": 0.5,
            "gpu_wait_ms": 2.0,
        }
        timings.add(SimpleNamespace(last_metrics=last_metrics), 910.0)
        lines = slowest_frames_markdown(
            [{"id": "x", "name": "Soak", "metrics": {"frame_timing": timings.metrics()}}]
        )
        self.assertIn(
            "| 4559 | 910.0 | moon | 1.0 / 899.0 | moon=0.5 | sun=0.9, moon=898.0 "
            "| 1.4 | 0.1 | 0.2 | 0.4 | 0.4 | 0.5 / 2.0 | 5.0 |",  # 5.0 ms are in no reported stage
            lines,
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
                "release_wait_ms": None,
                "dispatch_ms": 0.1,
                "host_wait_first_ms": 1.0,
                "host_wait_second_ms": 899.0,
                "straggler_id": "moon",
                "fence_wait_ms": {"moon": 0.5},
                "render_ms": {"moon": 898.0},
                # These metrics have no host stages: reported as missing, not as 0.
                **dict.fromkeys(
                    (
                        "composite_ms", "readback_ms", "surf_ms", "scale_ms", "present_ms",
                        "gpu_wait_ms", "rest_ms",
                    )
                ),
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


# Host handles after every 1,000 frames of the Step 2A soak on the RTX 3060 Ti, commit 04e5a01.
ARCHIVED_HOST_HANDLES = [717, 717, 717, 714, 714, 714, 714, 735, 734, 734, 734]
ARCHIVED_SUN_HANDLES = [523] * 9 + [517, 519]
ARCHIVED_MOON_HANDLES = [2694] * 5 + [2682] * 4 + [2680] * 2


class SoakConfirmationTests(unittest.TestCase):
    """A second block of frames tells one settled handle step from a leak (ADR-018)."""

    def _soak(
        self,
        host: list[int],
        *,
        sun: list[int] | None = None,
        moon: list[int] | None = None,
        frames: int = 10,
        knobs: dict[str, Any] | None = None,
        **process_metrics: Any,
    ) -> dict[str, Any]:
        from tools import _verify_common as common
        from tools import verify_phase2_step2b_win32 as verify_mod

        series = {os.getpid(): host, 3100: sun, 3200: moon}
        reads = {pid: follows(values) for pid, values in series.items() if values}
        presenter = StubPresenter()
        session = type("_Sess", (StubVerifySession,), dict(knobs or {}))(presenter=presenter)
        with fake_process_metrics(
            verify_mod,
            handle_count=lambda pid: reads[pid]() if pid in reads else 120,
            **process_metrics,
        ):
            return common.run_gate(
                {"id": "handle_soak", "name": "Soak"},
                lambda: common.run_soak(session, Player, spec_id="handle_soak", name="Soak", frames=frames),
            )

    def _assert(self, soak: dict[str, Any], *, passed: bool, frames: int) -> None:
        self.assertEqual(soak["passed"], passed, soak["summary"])
        self.assertEqual(soak["metrics"]["frame_timing"]["frames"], frames)

    def test_archived_step_passes_only_after_a_flat_second_block(self) -> None:
        settled = ARCHIVED_HOST_HANDLES + [734] * 10
        soak = self._soak(
            settled,
            sun=ARCHIVED_SUN_HANDLES + [519] * 10,
            moon=ARCHIVED_MOON_HANDLES + [2680] * 10,
            frames=10000,
        )
        self._assert(soak, passed=True, frames=20000)
        self.assertEqual(soak["metrics"]["presented_frames"], 20000)
        self.assertIn("host: handles +17 (717->734), peak +18", soak["summary"])
        self.assertIn(
            "host: one step of +21 handles between frames 6000 and 7000, flat over the next 10000 frames "
            "(at most +0)",
            soak["summary"],
        )
        # The falling counts of the adapters are no growth.
        self.assertEqual(soak["summary"].count("step of"), 1)

        # The archived run alone, without that block, is a failure.
        from tools import _verify_common as common

        cut = self._soak(ARCHIVED_HOST_HANDLES + [734] * 10, knobs={"raise_at_frame": 50 + 11})
        self._assert(cut, passed=False, frames=10)
        self.assertIn("FAILED: host handles grew by 18 (max 16)", cut["summary"])
        self.assertEqual(common.MAX_HANDLE_DELTA, 16)

    def test_leaks_and_recurring_steps_still_fail(self) -> None:
        for title, host in {
            "steady slow leak": [700 + 2 * i for i in range(21)],
            "recurring step": [700] * 7 + [721] * 10 + [742] * 4,
            "recurring spike": [700] * 4 + [730] + [700] * 10 + [730] + [700] * 5,
            "larger drift after the step": [700] * 7 + [721] * 4 + [721 + 2 * i for i in range(1, 11)],
        }.items():
            with self.subTest(title):
                soak = self._soak(host)
                self._assert(soak, passed=False, frames=20)
                self.assertRegex(
                    soak["summary"],
                    r"FAILED: host handles grew by \d+ \(max 16\) in the confirmation block \(frames 10 to 20\)",
                )
                self.assertIn("rising again over the next 10 frames", soak["summary"])

    def test_every_process_is_held_to_the_limit_in_the_second_block(self) -> None:
        soak = self._soak([700] * 7 + [721] * 14, sun=[500] * 15 + [520] * 6)
        self._assert(soak, passed=False, frames=20)
        self.assertIn("FAILED: sun handles grew by 20 (max 16) in the confirmation block", soak["summary"])

    def test_a_spike_that_returns_is_not_missed(self) -> None:
        soak = self._soak([700] * 4 + [730] + [700] * 16)
        self._assert(soak, passed=True, frames=20)
        self.assertIn("host: handles +0 (700->700), peak +30", soak["summary"])
        self.assertIn(
            "host: one step of +30 handles between frames 3 and 4, 30 of them gone again by frame 10, "
            "flat over the next 10 frames (at most +0)",
            soak["summary"],
        )

    def test_small_rises_that_stop_are_not_called_one_step(self) -> None:
        soak = self._soak([700 + 2 * i for i in range(11)] + [720] * 10)
        self._assert(soak, passed=True, frames=20)
        self.assertIn("host: +20 handles in 10 rises between frames 0 and 10, flat over", soak["summary"])

    def test_a_normal_run_has_no_second_block(self) -> None:
        for host in ([700] * 11, [700] * 5 + [716] * 6, [700, 600] + [610] * 9):
            soak = self._soak(host)
            self._assert(soak, passed=True, frames=10)
            self.assertNotIn("rises", soak["summary"])
            self.assertNotIn("step of", soak["summary"])

    def test_other_failures_get_no_second_block(self) -> None:
        step = [700] * 7 + [721] * 14
        exited = [500] * 9 + [0] * 12
        growing = {"private_mb": (lambda read: lambda p: read() if p == 3200 else 200.0)(grows_by(10.0))}
        for reason, soak in {
            "private memory grew by 100.0 MB": self._soak(step, **growing),
            "VRAM not measured": self._soak(step, vram_mb=lambda p: None if p == 3200 else 50.0),
            "sun process had exited": self._soak(step, sun=exited),
            "10 CPU readbacks": self._soak(step, knobs={"readbacks_per_present": 1}),
            "moon=SEALED_FALLBACK": self._soak(step, knobs={"seal_at_frame": 55, "seal_side": 1}),
        }.items():
            with self.subTest(reason):
                self._assert(soak, passed=False, frames=10)
                self.assertIn(reason, soak["summary"])
                self.assertIn("host handles grew by 21 (max 16)", soak["summary"])

    def test_other_limits_hold_over_both_blocks(self) -> None:
        step = [700] * 7 + [721] * 14
        # 4 MB per sample: 40 MB in each block, but 80 MB since the very first sample.
        read = grows_by(4.0)
        soak = self._soak(step, private_mb=lambda p: read() if p == 3200 else 200.0)
        self._assert(soak, passed=False, frames=20)
        self.assertIn("moon private memory grew by 80.0 MB", soak["summary"])
        for reason, soak in {
            "sun process had exited": self._soak(step, sun=[500] * 15 + [0] * 6),
            "moon=SEALED_FALLBACK": self._soak(step, knobs={"seal_at_frame": 65, "seal_side": 1}),
        }.items():
            self._assert(soak, passed=False, frames=20)
            self.assertIn(reason, soak["summary"])

    def test_report_shows_every_handle_count_and_the_types_around_a_rise(self) -> None:
        from tools import _verify_common as common

        def _types(pid: int) -> dict[str, int]:
            if pid == 3200:
                raise common.CounterUnavailable("no such query")
            host_reads.append(pid)
            return {"Event": 100 + len(host_reads), "File": 7}

        host_reads: list[int] = []
        soak = self._soak([700] * 7 + [721] * 14, handle_types=_types)
        self._assert(soak, passed=True, frames=20)
        samples = soak["metrics"]["resources"]["samples"]
        self.assertEqual([s["frame"] for s in samples], list(range(21)))
        self.assertEqual(
            {name: [s["frame"] for s in samples if "handle_types" in s["processes"][name]]
             for name in ("host", "sun", "moon")},
            {"host": [0, 7, 10, 20], "sun": [0, 10, 20], "moon": [0, 10, 20]},
        )
        text = "\n".join(common.soak_markdown([soak]))
        self.assertIn("- host: one step of +21 handles between frames 6 and 7, flat over", text)
        self.assertIn("| 6 | 700 / 200.0 / 50.0 | 120 / 200.0 / 50.0 | 120 / 200.0 / 50.0 |", text)
        self.assertIn("| 7 | 721 / 200.0 / 50.0 |", text)
        self.assertRegex(text, r"- host, change from frame 0 to 20: Event \+\d+\n  - frame 0: Event \d+, File 7\n")
        self.assertIn("- moon: not available (CounterUnavailable: no such query)", text)

    def test_soak_reports_the_frames_the_engine_drew(self) -> None:
        soak = self._soak([700] * 11)
        self.assertEqual(soak["metrics"]["engine_frames_drawn"], {"sun": 10})
        self.assertIn("sun drew 10 frames for 10 requests", soak["summary"])


class QuickEditTests(unittest.TestCase):
    """The console guard of the hardware runners, against a fake console on every OS."""

    class _Console:
        def __init__(self, mode: int | None, handle: int | None = 44) -> None:
            self.mode, self.handle = mode, handle
            self.set_modes: list[int] = []
            self.closed: list[int | None] = []

        def CreateFileW(self, name: str, *_args: Any) -> int | None:
            assert name == "CONIN$"
            return self.handle

        def GetConsoleMode(self, _handle: int, mode: Any) -> int:
            if self.mode is None:
                return 0
            mode._obj.value = self.mode
            return 1

        def SetConsoleMode(self, _handle: int, mode: int) -> int:
            self.set_modes.append(mode)
            return 1

        def CloseHandle(self, handle: int) -> int:
            self.closed.append(handle)
            return 1

    def test_quick_edit_is_off_inside_and_restored_after_any_exit(self) -> None:
        from tools._verify_common import quick_edit_off

        for error in (None, RuntimeError, KeyboardInterrupt):
            console = self._Console(0x1F7)
            with self.subTest(error=error), contextlib.suppress(RuntimeError, KeyboardInterrupt):
                with quick_edit_off(console) as changed:
                    self.assertTrue(changed)
                    self.assertEqual(console.set_modes, [0x1B7])
                    if error is not None:
                        raise error
            self.assertEqual(console.set_modes, [0x1B7, 0x1F7])
            self.assertEqual(console.closed, [44])

    def test_console_is_left_alone_when_there_is_nothing_to_restore(self) -> None:
        from tools._verify_common import quick_edit_off

        for title, console in {
            "no console": self._Console(None, handle=ctypes.c_void_p(-1).value),
            "not a console": self._Console(None),
            "already off": self._Console(0x1B7),
            "state unknown": self._Console(0x007),
        }.items():
            printed = io.StringIO()
            with self.subTest(title), contextlib.redirect_stdout(printed), quick_edit_off(console) as changed:
                self.assertFalse(changed)
            self.assertEqual("press Esc" in printed.getvalue(), title == "state unknown", title)
            self.assertEqual(console.set_modes, [])
        with quick_edit_off():  # the real one: a test run may or may not have a console
            pass

    def test_runner_restores_the_console_after_ctrl_c(self) -> None:
        from tools import verify_phase2_step2b_win32 as verify_mod

        with mock.patch.object(verify_mod, "_default_gdext_dll", lambda: Path(__file__)):
            assert_runner_guards_the_console(self, verify_mod, [])


class ProcessMetricsTests(unittest.TestCase):
    """The counters behind the soak gate, on real processes (Linux and Windows)."""

    def test_the_engine_behind_a_launcher_is_measured(self) -> None:
        from tools._process_metrics import process_handle_count, process_private_bytes, process_tree

        engine = (
            "import os, sys; print(os.getpid(), flush=True); sys.stdin.readline(); "
            "block = b'x' * (64 << 20); print('grown', flush=True); sys.stdin.readline()"
        )
        launcher = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {engine!r}])"
        proc = subprocess.Popen(
            [sys.executable, "-c", launcher], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        assert proc.stdin is not None and proc.stdout is not None
        try:
            engine_pid = int(proc.stdout.readline())
            tree = process_tree(proc.pid)
            self.assertEqual(tree[0], proc.pid)
            self.assertIn(engine_pid, tree[1:])
            self.assertNotIn(os.getpid(), tree)
            self.assertIn(proc.pid, process_tree(os.getpid()))
            self.assertGreater(process_handle_count(engine_pid), 0)

            launcher_before = process_private_bytes(proc.pid)
            before = sum(process_private_bytes(pid) for pid in tree)
            print("go", file=proc.stdin, flush=True)
            self.assertEqual(proc.stdout.readline().strip(), "grown")
            growth_mb = (sum(process_private_bytes(pid) for pid in tree) - before) / 2**20
            self.assertGreater(growth_mb, 60.0)
            self.assertLess(growth_mb, 80.0)
            # Watching only the pid that was launched would have missed it.
            self.assertLess((process_private_bytes(proc.pid) - launcher_before) / 2**20, 8.0)
        finally:
            proc.stdin.close()
            proc.wait(timeout=30)
            proc.stdout.close()
        self.assertEqual(process_tree(proc.pid), [proc.pid])
        with self.assertRaises(OSError):
            process_private_bytes(engine_pid)

    def test_terminate_kills_the_engine_behind_a_launcher(self) -> None:
        from tools._process_metrics import process_tree, terminate_process_tree

        engine = "import os, time; print(os.getpid(), flush=True); time.sleep(60)"
        launcher = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {engine!r}])"
        proc = subprocess.Popen([sys.executable, "-c", launcher], stdout=subprocess.PIPE, text=True)
        assert proc.stdout is not None
        engine_pid = int(proc.stdout.readline())
        tree = process_tree(proc.pid)
        try:
            before_ns = time.perf_counter_ns()
            killed, t_kill_ns = terminate_process_tree(proc.pid)
            self.assertEqual(sorted(killed), sorted(tree))
            self.assertIn(engine_pid, killed)
            self.assertLess(before_ns, t_kill_ns)
            self.assertLess(t_kill_ns, time.perf_counter_ns())
            proc.communicate(timeout=10)  # end of file only once the engine is dead too
        finally:
            for pid in (engine_pid, proc.pid):
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
        with self.assertRaises(OSError):
            terminate_process_tree(proc.pid)

    def test_pdh_values_are_read_as_unscaled_bytes(self) -> None:
        from tools import _process_metrics as pm

        rows = [("pid_7_a", 5 << 33, 0), ("pid_8_a", 3, 0xC0000BBA)]
        formats: list[int] = []
        names = [ctypes.create_unicode_buffer(name) for name, _, _ in rows]

        def _array(_counter: Any, fmt: int, size: Any, count: Any, buffer: Any) -> int:
            formats.append(fmt)
            if buffer is None:
                size._obj.value = 24 * len(rows)
                return pm._PDH_MORE_DATA
            items = ctypes.cast(buffer, ctypes.POINTER(pm._PdhCounterValueItemW))
            for i, (_, value, status) in enumerate(rows):
                items[i].szName = ctypes.cast(names[i], ctypes.c_wchar_p)
                items[i].FmtValue.CStatus = status
                items[i].FmtValue.value.largeValue = value
            count._obj.value = len(rows)
            return 0

        pdh = SimpleNamespace(
            PdhOpenQueryW=lambda *_a: 0,
            PdhAddEnglishCounterW=lambda *_a: 0,
            PdhCollectQueryData=lambda *_a: 0,
            PdhGetFormattedCounterArrayW=_array,
            PdhCloseQuery=lambda *_a: 0,
        )
        self.assertEqual(pm.pdh_instance_values(r"\X(*)\Y", pdh=pdh), [("pid_7_a", 5 << 33)])
        self.assertEqual(set(formats), {0x400 | 0x1000})  # PDH_FMT_LARGE | PDH_FMT_NOSCALE

    def test_handle_types_of_a_real_process(self) -> None:
        from tools._process_metrics import CounterUnavailable, process_handle_types

        kind = "pipe" if sys.platform != "win32" else "File"
        try:
            before = process_handle_types(os.getpid())
        except CounterUnavailable as exc:
            self.skipTest(str(exc))
        pipes = [os.pipe() for _ in range(5)]
        try:
            after = process_handle_types(os.getpid())
        finally:
            for fd in (fd for pair in pipes for fd in pair):
                os.close(fd)
        self.assertEqual(after.get(kind, 0) - before.get(kind, 0), 10, (before, after))

    def test_win32_handle_table_is_counted_by_type_name(self) -> None:
        from tools import _process_metrics as pm

        names = [(2, "Event"), (5, "File"), (9, "Mutant")]
        table = [2] * 3000 + [5] * 7 + [77]
        keep = []

        def _types(_handle: Any, _cls: int, buffer: Any, _size: int, _needed: Any) -> int:
            ctypes.c_uint32.from_buffer(buffer).value = len(names)
            offset = 8
            for index, name in names:
                info = pm._ObjectTypeInformation.from_buffer(buffer, offset)
                keep.append(ctypes.create_string_buffer(name.encode("utf-16-le")))
                info.TypeIndex = index
                info.TypeName.Length = 2 * len(name)
                info.TypeName.MaximumLength = 2 * len(name) + 2
                info.TypeName.Buffer = ctypes.addressof(keep[-1])
                offset += ctypes.sizeof(info) + info.TypeName.MaximumLength
                offset += -offset % 8
            return 0

        def _handles(_handle: Any, _cls: int, buffer: Any, size: int, needed: Any) -> int:
            needed._obj.value = 16 + 40 * len(table)
            if size < needed._obj.value:
                return pm._STATUS_INFO_LENGTH_MISMATCH
            ctypes.c_size_t.from_buffer(buffer).value = len(table)
            for i, index in enumerate(table):
                pm._ProcessHandleEntry.from_buffer(buffer, 16 + 40 * i).ObjectTypeIndex = index
            return 0

        ntdll = SimpleNamespace(NtQueryObject=_types, NtQueryInformationProcess=_handles)
        opened = mock.MagicMock()
        with (
            mock.patch.object(pm.sys, "platform", "win32"),
            mock.patch.object(pm, "_load_ntdll", lambda: ntdll),
            mock.patch.object(pm, "_load_kernel32"),
            mock.patch.object(pm, "_OpenedProcess", opened),
        ):
            self.assertEqual(pm.process_handle_types(1), {"Event": 3000, "File": 7, "type 77": 1})
            self.assertEqual(opened.call_args.args[1:], (1, 0x400))
            ntdll.NtQueryInformationProcess = lambda *_a: 0xC0000003
            with self.assertRaisesRegex(pm.CounterUnavailable, "0xC0000003"):
                pm.process_handle_types(1)

    def test_win32_structures_match_the_x64_abi(self) -> None:
        from tools import _process_metrics as pm

        self.assertEqual(ctypes.sizeof(pm._ProcessMemoryCountersEx), 80)
        self.assertEqual(pm._ProcessMemoryCountersEx.PrivateUsage.offset, 72)
        self.assertEqual(ctypes.sizeof(pm._ProcessEntry32W), 568)
        self.assertEqual(ctypes.sizeof(pm._ObjectTypeInformation), 104)
        self.assertEqual(pm._ObjectTypeInformation.TypeIndex.offset, 90)
        self.assertEqual(ctypes.sizeof(pm._ProcessHandleEntry), 40)
        self.assertEqual(pm._ProcessHandleEntry.ObjectTypeIndex.offset, 28)
        self.assertEqual(ctypes.sizeof(pm._PdhCounterValueItemW), 24)
        self.assertEqual(pm._PdhCounterValueItemW.FmtValue.offset, 8)
        self.assertEqual(pm._PdhCounterValue.value.offset, 8)

    def test_vram_is_summed_per_pid_over_gpu_instances(self) -> None:
        from tools import _process_metrics as pm

        rows = [
            ("pid_12_luid_0x00000000_0x0000E3B8_phys_0", 100),
            ("pid_12_luid_0x00000000_0x0000F000_phys_0", 11),
            ("pid_123_luid_0x00000000_0x0000E3B8_phys_0", 7),
            ("_total", 999),
        ]
        with mock.patch.object(pm, "pdh_instance_values", return_value=rows):
            self.assertEqual(pm.dedicated_vram_by_pid(), {12: 111, 123: 7})

    @unittest.skipIf(sys.platform == "win32", "Windows has the counter")
    def test_vram_is_unavailable_rather_than_zero_without_the_counter(self) -> None:
        from tools import _process_metrics as pm

        with self.assertRaises(pm.CounterUnavailable):
            pm.dedicated_vram_by_pid()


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
            [
                "parity", "barcode", "handle_soak", "watchdog_kill", "present", "present_barcode",
                "present_kill", "playable", "benchmark",
            ],
        )

    def test_verify_step2b_requires_both_adapters_and_tracks_all_pids(self) -> None:
        from tools import verify_phase2_step2b_win32 as verify_mod

        handle_queries: list[int] = []
        terminated_pids: list[int] = []

        class _StubSession(StubVerifySession):
            pass

        _StubSession.terminated_pids = terminated_pids

        stub_relay = SimpleNamespace(
            Session=_StubSession, Player=Player, open_presenter=StubPresenter.open
        )
        args = SimpleNamespace(
            godot="godot",
            soak_frames=4,
            watchdog_timeout_ms=100.0,
            kill_adapter="sun",
        )
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            with fake_process_metrics(
                verify_mod,
                handle_count=lambda pid: (handle_queries.append(int(pid)) or 120),
                terminated_pids=terminated_pids,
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
