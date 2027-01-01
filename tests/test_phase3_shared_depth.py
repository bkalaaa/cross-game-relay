"""W3.1: the shared GPU depth plane (ADR-027).

The live tests run the real host session and the real adapters on [SW: llvmpipe / lavapipe]. Only the
Windows calls are replaced (see ``shared_surface_doubles.py``), so they show what is negotiated, which
pixels arrive in which slot, and when. D3D12, real handles, queues and timing need the hardware runner
(``tools/verify_phase3_win32.py``).
"""

from __future__ import annotations

import contextlib
import copy
import ctypes
import functools
import io
import json
import math
import os
import random
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator
from unittest import mock

import numpy as np

import moon
from relay.compositor.cpu_rgb import CpuRgbCompositor
from relay.compositor.gpu_compositor import GpuShaderCompositor, is_available as gpu_is_available
from relay.portal.depth import ProjectionRange
from relay.portal.geometry import Player
from relay.session import session as session_module
from relay.session.handshake import apply_gpu_args, negotiate_hello
from relay.session.session import Session
from relay.transport import d3d12_ring, win32_gl_interop
from relay.transport.framing import FrameChannel, FrameDecoder, ProtocolError, encode_frame
from relay.transport.ring import SharedSurfaceDesc
from relay.transport.win32_gl_interop import Win32GLSharedRing
from tests.diff_frames import compare_arrays
from tests.shared_surface_doubles import LUID, FileD3D12Ring, FileGL, closed_handles, write_fence
from tests.test_phase2_win32_interop import _MockWin32GLApi
from tests.test_phase3_occlusion import _find_godot
from tests.test_phase3_verifier import _args as runner_args, load_root_cli, verify_mod
from tests.test_phase4a_protocol import recorded
from tools import relay_conformance as tool
from tools._json_schema import message_problems
from tools._phase3_checks import check_shared_depth

ROOT = Path(__file__).resolve().parents[1]
W, H = 320, 180
# A software renderer on a busy machine builds its shaders for seconds before it answers.
PATIENT = mock.patch.object(session_module, "_SURFACE_ACK_TIMEOUT_S", 30.0)
# The tool's negotiation as on Windows. Nothing else may be added here: what the tool forgets to pass must show.
AS_WINDOWS = functools.partial(negotiate_hello, platform_name="windows")
NEEDS_GL = unittest.skipUnless(gpu_is_available(), "needs an OpenGL 3.3 context")


def _hello(**caps: Any) -> dict[str, Any]:
    return {
        "type": "hello", "protocol_version": "1.0.0", "adapter_id": "w", "token": "t", "pid": 1,
        "engine": {"name": "e", "version": "1"}, "adapter_luid": LUID, "theme": {"title": "W"},
        "capabilities": {
            "transports": ["gpu_win32_nt", "cpu_rgb8_tcp"], "sync_kinds": ["d3d12_fence"], "origin": "top_left",
            "colorspace": "srgb_encoded_unorm", "depth_plane": True, "depth_formats": ["R32_SFLOAT"],
            "control_mode": "host_locomotion", "platforms": ["windows"], **caps,
        },
    }


def _answer(hello: dict[str, Any], transport: str = "auto", shared_depth: bool = True) -> dict[str, Any]:
    return negotiate_hello(
        hello, expected_token="t", connected_ids=set(), allowed_ids={"w"}, requested_transport=transport,
        host_adapter_luid=LUID, platform_name="windows", available_compositors={"gpu_win32_nt", "cpu_rgb8_tcp"},
        projection=ProjectionRange(), shared_depth=shared_depth,
    )


class NegotiationTests(unittest.TestCase):
    def test_both_sides_must_want_it(self) -> None:
        offer = {"depth_shared": True}
        for caps, kwargs, shared in (
            (offer, {}, True),
            ({}, {}, False),
            ({"depth_shared": False, "depth_shared_reason": "old build"}, {}, False),
            (offer, {"shared_depth": False}, False),
            (offer, {"transport": "cpu"}, False),
            ({**offer, "depth_plane": False}, {}, False),
            ({**offer, "depth_formats": ["D16_UNORM"]}, {}, False),
        ):
            with self.subTest(caps, **kwargs):
                ack = _answer(_hello(**caps), **kwargs)
                self.assertTrue(ack["accepted"], ack)
                self.assertEqual(ack["selected_features"].get("depth_shared", False), shared)
                # Otherwise the answer must be the one that hosts and adapters without the feature know.
                self.assertEqual("depth_shared" in ack["selected_features"], shared)

    def test_the_version_does_not_matter(self) -> None:
        for version in ("0.2.0", "1.0.0", "1.0.7"):
            ack = _answer({**_hello(depth_shared=True), "protocol_version": version})
            self.assertTrue(ack["selected_features"]["depth_shared"], version)

    def test_a_wrong_type_is_refused(self) -> None:
        for name, value in (("depth_shared", 1), ("depth_shared", "yes"), ("depth_shared_reason", ["x"])):
            ack = _answer(_hello(**{name: value}))
            self.assertEqual((ack["accepted"], ack["error_code"]), (False, 2004), (name, value))


def _depth_desc(ring: Any, **changes: Any) -> dict[str, Any]:
    return {**ring.create_depth_channel("d", "c", "bottom_left").surface_init_message(), **changes}


class RingTests(unittest.TestCase):
    """The GL ring over recorded calls: both textures of a slot, one fence, every handle once."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.host = FileD3D12Ring(Path(tmp.name), 64, 36)
        self.gl, self.closed = _MockWin32GLApi(), []
        self.ring = Win32GLSharedRing(self.gl, close_fn=self.closed.append)
        self.ring.import_from_surface_init(self.host.to_win32_channel("c", "bottom_left").surface_init_message())

    def test_one_fence_value_covers_colour_and_depth(self) -> None:
        color = self.ring.textures[1]
        self.ring.wait_slot(1, 2)
        self.assertEqual(self.gl.calls[-1][2], (color,))
        self.ring.import_depth(_depth_desc(self.host))
        depth = self.ring.depth.textures[1]
        formats = [call[3] for call in self.gl.calls if call[0] == "glTexStorageMem2DEXT"]
        self.assertEqual(formats, [win32_gl_interop.GL_RGBA8] * 3 + [win32_gl_interop.GL_R32F] * 3)
        self.gl.calls.clear()
        self.ring.blit_from_fbo(7, 1, 64, 36)
        self.ring.blit_depth_from_texture(99, 1, 64, 36)
        self.ring.signal_slot_and_flush(1, 3)
        signals = [call for call in self.gl.calls if call[0] == "glSignalSemaphoreEXT"]
        self.assertEqual([call[2] for call in signals], [(color, depth)], "one signal, and it covers both")
        names = [call[0] for call in self.gl.calls]
        self.assertEqual(names.count("glBlitFramebuffer"), 2)
        self.assertLess(len(names) - names[::-1].index("glBlitFramebuffer"), names.index("glSignalSemaphoreEXT") + 1)
        self.ring.wait_slot(1, 4)
        self.assertEqual(self.gl.calls[-1][2], (color, depth))

    def test_a_refused_depth_plane_leaves_the_colour_ring(self) -> None:
        for change in ({"width": 32, "height": 18}, {"plane": "color", "format": "R8G8B8A8_UNORM"}):
            self.closed.clear()
            desc = _depth_desc(self.host)
            self.host.close_depth()
            broken = {**desc, **change, "sync": {"fence_handle": "0x1"} if "plane" in change else {}}
            with self.assertRaises((ValueError, ProtocolError)):
                self.ring.import_depth(broken)
            self.assertEqual(self.ring.depth.textures, [])
        self.gl.fail_on_import = 0x0502
        with self.assertRaises(RuntimeError):
            self.ring.import_depth(desc)
        self.assertEqual(sorted(self.closed), sorted(int(s["handle"], 16) for s in desc["slots"]))
        self.assertEqual((self.ring.depth.textures, self.ring.depth.memory_objects), ([], []))
        self.ring.wait_slot(0, 2)
        self.assertEqual(self.gl.calls[-1][2], (self.ring.textures[0],))

    def test_close_frees_every_object_once(self) -> None:
        self.ring.import_depth(_depth_desc(self.host))
        self.ring.blit_depth_from_texture(99, 0, 64, 36)
        self.ring.close_depth()
        self.ring.close_depth()
        self.ring.close()
        for made, freed in (
            ("glGenTextures", "glDeleteTextures"), ("glGenFramebuffers", "glDeleteFramebuffers"),
            ("glCreateMemoryObjectsEXT", "glDeleteMemoryObjectsEXT"),
        ):
            new = [name for call in self.gl.calls if call[0] == made for name in call[2]]
            gone = [name for call in self.gl.calls if call[0] == freed for name in call[1]]
            self.assertEqual(sorted(new), sorted(gone), made)

    def test_the_descriptor_rejects_what_has_no_meaning(self) -> None:
        good = _depth_desc(self.host)
        self.assertEqual({"type": "surface_init", **SharedSurfaceDesc.from_wire(good).to_wire()}, good)
        for change in (
            {"format": "R8G8B8A8_UNORM"}, {"color_surface_id": None}, {"color_surface_id": ""},
            {"sync": {"fence_handle": "0x20"}},
        ):
            with self.subTest(change), self.assertRaises(ProtocolError):
                SharedSurfaceDesc.from_wire({**good, **change})


class D3D12AllocationTests(unittest.TestCase):
    """``D3D12SharedRing`` with a device whose methods are Python functions."""

    def setUp(self) -> None:
        self.formats: list[int] = []
        self.released: list[int] = []
        self.closed: list[int] = []
        self.fail_at = 0
        numbers = iter(range(0x500, 0x600))

        def method(_obj: Any, index: int, _restype: Any, _argtypes: Any) -> Any:
            def size(_self: Any, out: Any, _mask: int, _count: int, _desc: Any) -> None:
                out._obj.SizeInBytes = 65536

            def texture(_self: Any, _heap: Any, flags: int, desc: Any, *_rest: Any) -> int:
                if self.fail_at and len(self.formats) + 1 == self.fail_at:
                    return -2147024882  # E_OUTOFMEMORY
                self.assertEqual(flags, d3d12_ring.D3D12_HEAP_FLAG_SHARED)
                self.formats.append(desc._obj.Format)
                _rest[-1]._obj.value = next(numbers)
                return 0

            def handle(*args: Any) -> int:
                args[-1]._obj.value = next(numbers)
                return 0

            return {
                d3d12_ring.VT_D3D12_DEVICE_GET_RESOURCE_ALLOCATION_INFO: size,
                d3d12_ring.VT_D3D12_DEVICE_CREATE_COMMITTED_RESOURCE: texture,
                d3d12_ring.VT_D3D12_DEVICE_CREATE_SHARED_HANDLE: handle,
            }[index]

        for name, value in (
            ("_com_vtable_fn", method), ("_release_com", lambda obj: obj and self.released.append(obj.value)),
        ):
            patch = mock.patch.object(d3d12_ring, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        ring = d3d12_ring.D3D12SharedRing.__new__(d3d12_ring.D3D12SharedRing)
        ring.__dict__.update(
            width=64, height=36, slot_count=3, frame_timeout_ms=100.0, adapter_luid=LUID, allocation_size_bytes=65536,
            slot_handles=[1, 2, 3], fence_handle=4, depth_handles=[], _depth_resources=[], _close_fn=self.closed.append,
            _resources=[], _fence=None, _device=ctypes.c_void_p(9), _adapter=None, _factory=None, _closed=False,
        )
        self.ring = ring

    def test_r32_float_textures_without_a_fence_of_their_own(self) -> None:
        channel = self.ring.create_depth_channel("d", "c", "bottom_left")
        self.assertEqual(self.formats, [d3d12_ring.DXGI_FORMAT_R32_FLOAT] * 3)
        wire = channel.surface_init_message()
        self.assertEqual(
            [wire[k] for k in ("plane", "format", "color_surface_id", "origin", "sync", "allocation_size_bytes")],
            ["depth", "R32_SFLOAT", "c", "bottom_left", {}, 65536],
        )
        with self.assertRaisesRegex(RuntimeError, "already has a depth plane"):
            self.ring.create_depth_channel("d", "c")
        handles = list(self.ring.depth_handles)
        channel.close_host_handles()
        channel.teardown()
        self.ring.close_depth()
        self.assertEqual(self.closed, handles, "each exactly once, and the colour ring keeps its own")
        self.assertEqual(len(self.released), 3)
        self.ring.close()
        self.assertEqual(self.closed, [*handles, 1, 2, 3, 4])

    def test_a_failure_leaves_nothing_behind(self) -> None:
        self.fail_at = 3
        with self.assertRaisesRegex(OSError, "slot=2"):
            self.ring.create_depth_channel("d", "c")
        self.assertEqual((len(self.closed), len(self.released)), (2, 2))
        self.assertEqual((self.ring.depth_handles, self.ring._depth_resources), ([], []))


@NEEDS_GL
class CompositorTests(unittest.TestCase):
    """A depth texture is sampled like the same values in an array."""

    def setUp(self) -> None:
        rng = np.random.default_rng(5)
        self.images = {side: rng.integers(0, 255, (90, 160, 3), dtype=np.uint8) for side in (0, 1)}
        depth = rng.uniform(0.2, 9.0, (90, 160)).astype(np.float32)
        depth[20:40, 30:90] = 200.0  # Nothing drawn there.
        depth[40:50, 60:100] = np.float32(200.0 * (1 - 2e-3))  # Just nearer than the background.
        depth[:10, :40] = np.nan
        depth[:10, 40:80] = np.inf
        self.depth = depth
        self.gpu = GpuShaderCompositor(width=160, height=90)
        self.addCleanup(self.gpu.close)

    def _texture(self, data: np.ndarray, components: int, dtype: str) -> Any:
        with self.gpu._ctx:
            tex = self.gpu._ctx.texture((160, 90), components, data.tobytes(), alignment=1, dtype=dtype)
        self.addCleanup(tex.release)
        return tex

    def test_texture_equals_array_in_both_row_orders(self) -> None:
        poses = (Player(z=3.0), Player(x=-0.6, z=3.2, yaw=-0.1), Player(z=0.4), Player(z=4.3, yaw=math.pi))
        for bottom_up in (False, True):
            step = -1 if bottom_up else 1
            depth = self._texture(np.ascontiguousarray(self.depth[::step]), 1, "f4")
            color = {s: self._texture(np.ascontiguousarray(img[::step]), 3, "f1") for s, img in self.images.items()}
            orders = {0: bottom_up, 1: bottom_up}
            for p in poses:
                with self.subTest(bottom_up=bottom_up, pose=p):
                    tex = {s: t.glo for s, t in color.items()}
                    want = self.gpu.composite_external_gl_textures(
                        tex, p, orders, z_local_m=self.depth, z_far_m=200.0
                    )
                    want_stats = {k: self.gpu.last_stats[k] for k in ("aperture_px", "aperture_frac", "aperture_exact")}
                    got = self.gpu.composite_external_gl_textures(tex, p, orders, z_local_tex=depth.glo, z_far_m=200.0)
                    np.testing.assert_array_equal(got, want)
                    self.assertEqual({k: self.gpu.last_stats[k] for k in want_stats}, want_stats)
                    plain = self.gpu.composite_external_gl_textures(tex, p, orders)
                    if p.yaw != math.pi:
                        self.assertTrue((plain != got).any(), "the depth must matter in this test")

    def test_texture_equals_the_cpu_reference(self) -> None:
        from relay.portal.depth import depth_without_background

        depth = np.nan_to_num(self.depth, nan=5.0, posinf=200.0)
        tex = self._texture(depth, 1, "f4")
        color = {s: self._texture(img, 3, "f1").glo for s, img in self.images.items()}
        # Along the wall, part of it is further away than the far plane. The background must not cover it.
        for p in (Player(x=-0.6, z=3.2, yaw=-0.1), Player(z=9.0, yaw=1.82)):
            ref, stats = CpuRgbCompositor(width=160, height=90).composite(
                self.images, p, z_local_m=depth_without_background(depth, 200.0)
            )
            got = self.gpu.composite_external_gl_textures(color, p, z_local_tex=tex.glo, z_far_m=200.0)
            self.assertEqual(self.gpu.last_stats["aperture_px"], stats["aperture_px"])
            self.assertTrue(compare_arrays(ref, got)["passed"], p)

    def test_a_presented_frame_does_not_wait_for_its_count(self) -> None:
        tex = self._texture(self.depth, 1, "f4")
        color = {s: self._texture(img, 3, "f1").glo for s, img in self.images.items()}
        names = ("aperture_px", "aperture_exact")

        def draw(p: Player, **kwargs: Any) -> tuple[Any, ...]:
            self.gpu.composite_external_gl_textures(color, p, z_far_m=200.0, **kwargs)
            return tuple(self.gpu.last_stats[name] for name in names)

        p = Player(x=-0.6, z=3.2, yaw=-0.1)
        whole, counted = draw(p), draw(p, z_local_tex=tex.glo)
        self.assertEqual((whole[1], counted[1]), (True, True))
        self.assertLess(counted[0], whole[0])
        self.gpu._keep_on_gpu = True  # As in a presented session.
        with mock.patch.object(self.gpu, "_take_count", lambda wait: None):
            self.assertEqual(draw(p, z_local_tex=tex.glo), (whole[0], False), "the doorway alone until it is counted")
            self.assertFalse(self.gpu.poll_aperture())
        with self.gpu._ctx:
            self.gpu._ctx.finish()
        self.assertTrue(self.gpu.poll_aperture())
        self.assertEqual(tuple(self.gpu.last_stats[name] for name in names), counted)
        self.assertEqual(draw(p), whole, "without depth nothing is counted")
        self.assertEqual(draw(Player(z=4.3, yaw=math.pi), z_local_tex=tex.glo), (0, True))

    def test_normal_drawing_never_reads_the_depth_back(self) -> None:
        tex = self._texture(self.depth, 1, "f4")
        color = {s: self._texture(img, 3, "f1").glo for s, img in self.images.items()}
        with mock.patch.object(self.gpu, "_read_fbo", side_effect=AssertionError("a readback")):
            self.gpu.composite_external_gl_textures(color, Player(z=3.0), z_local_tex=tex.glo, z_far_m=200.0)


class ConformanceTests(unittest.TestCase):
    def test_a_computer_without_shared_surfaces_is_not_the_adapters_fault(self) -> None:
        def no_gpu(_width: int, _height: int) -> Any:
            raise RuntimeError("no D3D12 adapter")

        entry = tool.check_shared_depth({"id": "w"}, ["never", "started"], surfaces_factory=no_gpu)
        self.assertEqual((entry["passed"], entry["not_run"]), (True, True))
        self.assertIn("no D3D12 adapter", entry["detail"])
        self.assertEqual(tool.asked_but_not_run({"not_run": ["shared_depth"]}, False), ["shared_depth"])

    def _entry(self, hello: dict[str, Any], luid: str = LUID) -> dict[str, Any]:
        """The report entry for an adapter that only says ``hello``, with the host's textures on card ``luid``."""
        channel = mock.Mock(recv_frame=lambda timeout_s: (hello, []))
        with (
            mock.patch.object(tool, "negotiate_hello", AS_WINDOWS),
            mock.patch.object(tool, "_launch_adapter", return_value=(None, channel)),
            mock.patch.object(tool.secrets, "token_hex", return_value="t"),
        ):
            return tool.check_shared_depth(
                {"id": "w"}, [], surfaces_factory=lambda *_size: mock.Mock(adapter_luid=luid)
            )

    def test_it_says_why_an_adapter_gets_no_shared_depth(self) -> None:
        offer = _hello(depth_shared=True)
        none = "the adapter does not offer one"
        for name, hello, luid, said in (
            ("not offered", _hello(), LUID, none),
            ("with a reason", _hello(depth_shared=False, depth_shared_reason="old build"), LUID, "old build"),
            ("another card", offer, "0x00000000_0x00000007", "adapter_luid mismatch"),
        ):
            with self.subTest(name):
                entry = self._entry(hello, luid)
                self.assertEqual((entry["passed"], entry["not_run"]), (True, True))
                self.assertIn(said, entry["detail"])
                self.assertEqual(none in entry["detail"], said == none)
        # If it is the host that cannot take the GPU transport, the adapter must not get the blame.
        with mock.patch.object(tool, "registered_compositor_transports", return_value={"cpu_rgb8_tcp"}):
            entry = self._entry(offer)
        self.assertTrue(entry["not_run"])
        self.assertIn("the host cannot use it: No compositor backend", entry["detail"])

    def test_an_offer_that_cannot_work_is_the_adapters_fault(self) -> None:
        for caps in ({"depth_plane": False}, {"depth_formats": []}, {"transports": ["cpu_rgb8_tcp"]}, {"sync_kinds": []}):
            with self.subTest(caps), self.assertRaisesRegex(AssertionError, "depth_shared is advertised without"):
                self._entry(_hello(**{"depth_shared": True, **caps}))
        for luid in (None, "0x0000_0x1234", LUID.replace("0x", "0X")):
            with self.subTest(luid), self.assertRaisesRegex(AssertionError, "adapter_luid must name the graphics card"):
                self._entry({**_hello(depth_shared=True), "adapter_luid": luid})
        with self.assertRaisesRegex(AssertionError, "hello_ack rejected: .*depth_shared must be a boolean"):
            self._entry(_hello(depth_shared="yes"))

    def test_only_this_check_starts_the_adapter_for_the_gpu(self) -> None:
        commands = {}

        def check(name: str) -> Any:
            return lambda _manifest, cmd, **_kwargs: commands.update({name: cmd}) or {"passed": True, "detail": ""}

        world = {"id": "w", "title": "W", "command": ["game", "--"], "gpu_args": {"windows": ["--driver", "{root}"]}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "adapters.json"
            path.write_text(json.dumps([world]), encoding="utf-8")
            with (
                mock.patch.object(tool, "apply_gpu_args", functools.partial(apply_gpu_args, platform_name="windows")),
                mock.patch.object(tool, "check_shared_depth", check("shared_depth")),
                mock.patch.object(tool, "check_depth_plane", check("depth_plane")),
            ):
                report = tool.run_conformance(path, adapter_id="w", checks=("depth_plane", "shared_depth"))
        self.assertTrue(report["passed"], report)
        self.assertEqual(
            commands, {"depth_plane": ["game", "--"], "shared_depth": ["game", "--driver", str(ROOT), "--"]}
        )


class ReceiveTests(unittest.TestCase):
    def test_planes_arrive_whole_however_the_bytes_are_cut(self) -> None:
        rng = random.Random(3)
        planes = [bytes(rng.randrange(256) for _ in range(n)) for n in (1500, 0, 7)]
        meta = [{"plane": f"p{i}", "format": "RGB8", "byte_len": len(p)} for i, p in enumerate(planes)]
        message = {"type": "frame_resp", "frame_id": 1, "status": "ok", "inline_planes": meta}
        data = encode_frame(message, planes) + encode_frame({"type": "heartbeat", "seq": 1})
        for cut in (1, 3, 64, 1000, len(data)):
            for direct in (False, True):
                decoder, got = FrameDecoder(), []
                at = 0
                while at < len(data):
                    room = decoder.writable() if direct else None
                    if room is None:
                        n = min(cut, len(data) - at)
                        decoder.feed(data[at : at + n])
                    else:
                        n = min(cut, len(room), len(data) - at)
                        room[:n] = data[at : at + n]
                        decoder.wrote(n)
                    at += n
                    while (frame := decoder.pop_frame()) is not None:
                        got.append(frame)
                self.assertEqual([m["type"] for m, _ in got], ["frame_resp", "heartbeat"], (cut, direct))
                self.assertEqual([bytes(p) for p in got[0][1]], planes)


class MoonProducerTests(unittest.TestCase):
    """The real producer class of the Panda3D adapter over recorded GL calls."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.host = FileD3D12Ring(Path(tmp.name), 64, 36)
        self.gl, self.closed = _MockWin32GLApi(), []
        self.producer = moon.Win32GpuProducer(lambda: Win32GLSharedRing(self.gl, close_fn=self.closed.append))
        self.color = self.host.to_win32_channel("c", "bottom_left").surface_init_message()
        self.assertTrue(self.producer.handle_surface_init(self.color)["ok"])
        self.depth = _depth_desc(self.host)

    def _frame(self, **kwargs: Any) -> dict[str, Any]:
        return self.producer.produce_and_commit(
            frame_id=1, slot=0, src_fbo=5, width=64, height=36, hud_kv={}, send_fn=lambda _msg: None, **kwargs
        )

    def test_depth_is_announced_only_when_written(self) -> None:
        self.assertEqual(
            self.producer.handle_surface_init(self.depth), {"type": "surface_ack", "surface_id": "d", "ok": True}
        )
        self.assertNotIn("depth_surface_id", self._frame())
        self.assertEqual(self._frame(depth_texture=9)["depth_surface_id"], "d")

    def test_teardown_of_the_depth_plane_keeps_the_colour(self) -> None:
        self.producer.handle_surface_init(self.depth)
        self.producer.handle_surface_teardown({"surface_id": "d"})
        self.assertTrue(self.producer.active)
        self.assertIsNone(self.producer.depth_surface_id)
        self.assertEqual(self._frame()["surface_slot"], 0)
        self.producer.handle_surface_teardown({"surface_id": "c"})
        self.assertFalse(self.producer.active)

    def test_a_broken_offer_is_refused_and_the_colour_goes_on(self) -> None:
        rng = random.Random(11)
        for i in range(300):
            msg = copy.deepcopy(self.depth)
            where = rng.choice((msg, msg["slots"][rng.randrange(3)], msg["sync"]))
            name = rng.choice([*where, "fence_handle"])
            if name in ("type", "plane"):  # Which of the two surfaces it is stays clear.
                continue
            where[name] = rng.choice((None, -1, 0, 3, "", "x", "0xzz", [], {}, True, 1.5, 2**70))
            with self.subTest(i, name=name, value=where[name]):
                ack = self.producer.handle_surface_init(msg)
                self.assertEqual(ack["type"], "surface_ack")
                self.assertTrue(self.producer.active)
                if ack["ok"]:
                    self.producer.handle_surface_teardown({"surface_id": self.producer.depth_surface_id})
                else:
                    self.assertTrue(ack["error"])
                self.assertEqual(self._frame()["surface_id"], "c")


class SolContractTests(unittest.TestCase):
    def test_script_and_extension_agree_on_the_version(self) -> None:
        source = (ROOT / "sun" / "gdext" / "relay_d3d12_interop.cpp").read_text(encoding="ascii")
        script = (ROOT / "sun" / "world.gd").read_text(encoding="utf-8")
        built = int(re.search(r"kInteropVersion = (\d+);", source)[1])
        needed = int(re.search(r"MIN_DEPTH_INTEROP_VERSION = (\d+)", script)[1])
        self.assertEqual(built, needed, "a method that the script needs must raise both")
        for method in ("get_interop_version", "open_depth_ring", "copy_frame_and_signal"):
            self.assertIn(f'        "{method}",\n        call_{method},\n        ptrcall_{method},', source)
            self.assertIn(f'"{method}"', script)

    def test_warp_test_copies_depth(self) -> None:
        test = (ROOT / "sun" / "gdext" / "test_interop_warp.cpp").read_text(encoding="ascii")
        for token in ("open_depth_ring", "copy_frame_and_signal", "DXGI_FORMAT_R32_FLOAT", "close_depth_ring"):
            self.assertIn(token, test)


def _command(world: str, folder: Path) -> list[str]:
    """Starts a real adapter with the doubles of its Windows calls."""
    if world == "moon":
        return [sys.executable, str(ROOT / "tests" / "shared_surface_doubles.py"), str(folder)]
    return [
        _find_godot(), "--path", str(ROOT / "sun"), "--audio-driver", "Dummy", "--rendering-method", "forward_plus",
        "--rendering-driver", "vulkan", "--script", str(ROOT / "tests" / "shared_surface_sun.gd"), "--",
    ]


@contextlib.contextmanager
def live(
    *worlds: str, size: tuple[int, int] = (W, H), problem: str = "", ring: type[FileD3D12Ring] = FileD3D12Ring,
    commands: dict[str, list[str]] | None = None, **kwargs: Any,
) -> Iterator[SimpleNamespace]:
    """A session with the real adapters, on the GPU transport over files. ``commands`` start other worlds."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        out = SimpleNamespace(folder=folder, rings=[], err=io.StringIO(), sent=[])

        def make_ring(*args: int) -> FileD3D12Ring:
            out.rings.append(ring(folder, *args))
            return out.rings[-1]

        env = {"RELAY_TEST_SHARED_DIR": tmp, "RELAY_TEST_DEPTH_PROBLEM": problem}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stderr(out.err), PATIENT:
            session = Session(
                width=size[0], height=size[1], out_dir=folder / "logs", protocol="v0.2", compositor="gpu",
                adapters=[
                    {"id": world, "title": world, "command": (commands or {}).get(world) or _command(world, folder)}
                    for world in worlds
                ],
                **{
                    "transport": "gpu", "request_depth": True, "platform_name": "windows", "gpu_ring_factory": make_ring,
                    "host_gl_ring_factory": lambda: Win32GLSharedRing(FileGL(folder), close_fn=lambda _handle: None),
                    **kwargs,
                },
            )
            out.session = session
            try:
                session.launch()
                yield out
            finally:
                session.close()
            out.closed = closed_handles(folder)


def _vulkan() -> bool:
    return any(Path(folder).glob("lvp_icd*.json") for folder in ("/usr/share/vulkan/icd.d", "/etc/vulkan/icd.d"))


def assert_every_handle_closed_once(test: unittest.TestCase, run: SimpleNamespace) -> None:
    # Per world and side: three colour slots, the fence and three depth slots.
    test.assertEqual(len(run.closed), len(set(run.closed)), "a handle was closed twice")
    test.assertEqual(len(run.closed), 2 * 7 * len(run.rings))
    test.assertEqual([ring.open_handles for ring in run.rings], [set()] * len(run.rings))


@unittest.skipIf(sys.platform == "win32", "the doubles replace Windows, and need a software GL renderer")
@unittest.skipUnless(_find_godot() and gpu_is_available() and _vulkan(), "needs Godot, OpenGL and lavapipe")
class LiveTests(unittest.TestCase):
    """Both real adapters. [SW: llvmpipe / lavapipe], never evidence for the hardware criterion."""

    def test_shared_depth_equals_inline_depth_frame_by_frame(self) -> None:
        from tools.analytic_depth import PILLAR_VARIANT

        with recorded() as log, live("sun", "moon", scene_variant=PILLAR_VARIANT, exit_clip=True) as run:
            self.assertEqual(run.session.shared_depth_worlds, {"sun", "moon"})
            problems, metrics = check_shared_depth(run.session, frames=42)
            self.assertEqual(problems, [], metrics)
            self.assertEqual(run.session.shared_depth_worlds, {"sun", "moon"})
            session = run.session
            session.frame(Player(z=3.0, side=0), 1.0)
            self.assertEqual(
                [session.last_metrics[k] for k in ("depth_transport", "has_depth", "bytes_rx_total", "aperture_exact")],
                ["shared", True, 0, True],
            )
            # Without a request the plane is neither asked for nor used.
            session.depth_worlds.clear()
            session.frame(Player(z=3.0, side=0), 1.0)
            self.assertEqual(session.last_metrics["depth_transport"], "")
        self.assertEqual(run.err.getvalue().count("no shared depth plane"), 0)
        assert_every_handle_closed_once(self, run)
        for sender, msg in log:
            self.assertEqual(message_problems(msg, documented_only=True), [], f"{sender} sent {msg}")
        self.assertEqual({m["plane"] for _, m in log if m["type"] == "surface_init"}, {"color", "depth"})

    def test_the_check_finds_depth_of_an_earlier_frame(self) -> None:
        from tools.analytic_depth import PILLAR_VARIANT

        late = FileGL._transfer
        kept: dict[int, bytes] = {}

        def transfer(gl: FileGL, name: int, *, to_file: bool) -> None:
            """The host sees the depth that the slot before this one got."""
            handle, fmt, *_ = gl._textures[name]
            path = gl._dir / f"{handle >> 4:04x}.bin"
            if fmt == win32_gl_interop.GL_R32F and not to_file:
                now = path.read_bytes()
                path.write_bytes(kept.get(0, now))
                late(gl, name, to_file=False)
                kept[0] = now
            else:
                late(gl, name, to_file=to_file)

        with live("moon", "sun", scene_variant=PILLAR_VARIANT) as run, mock.patch.object(FileGL, "_transfer", transfer):
            problems, _ = check_shared_depth(run.session, frames=14)
        self.assertRegex(" ".join(problems), "shared depth differs from the inline depth")

    def test_it_falls_back_to_inline_depth_and_says_so(self) -> None:
        class NoDepth(FileD3D12Ring):
            def create_depth_channel(self, *_args: Any, **_kwargs: Any) -> Any:
                raise RuntimeError("out of memory")

        for name, kwargs, inline, said in (
            ("old extension", {"problem": "old_build"}, {"sun"}, "version 1, shared depth needs version 2.*-BuildGdext"),
            ("import refused", {"problem": "import"}, {"sun", "moon"}, "surface_ack failed for 'sun_depth'"),
            ("copy fails later", {"problem": "copy"}, {"sun"}, "World 'sun': sent its depth inline"),
            ("no memory", {"ring": NoDepth}, {"sun", "moon"}, "out of memory"),
        ):
            freed = mock.patch.object(FileD3D12Ring, "close_depth", autospec=True, side_effect=FileD3D12Ring.close_depth)
            with self.subTest(name), freed as close_depth, live("sun", "moon", **kwargs) as run:
                session = run.session
                if name == "import refused":
                    self.assertEqual(close_depth.call_count, 2, "unused textures stay allocated")
                transports = {}
                for side, world in enumerate(("sun", "moon")):
                    for _ in range(2):
                        session.frame(Player(z=3.0, side=side), 1.0)
                    transports[world] = session.last_metrics["depth_transport"]
                    self.assertEqual(session.last_metrics["bytes_rx_total"], W * H * 4 if world in inline else 0)
                self.assertEqual({w for w, how in transports.items() if how == "inline"}, inline)
                self.assertEqual(session.shared_depth_worlds, {"sun", "moon"} - inline)
                self.assertEqual(session.depth_worlds, {"sun", "moon"}, "the occlusion stays on")
                self.assertRegex(run.err.getvalue(), said)
                self.assertEqual(
                    {ack["selected_transport"] for ack in session.negotiated.values()}, {"gpu_win32_nt"}
                )
            self.assertEqual([ring.open_handles for ring in run.rings], [set(), set()])

    def test_host_without_interest_gets_inline_depth(self) -> None:
        with live("sun", "moon", shared_depth=False) as run:
            run.session.frame(Player(z=3.0, side=1), 1.0)
            self.assertEqual(run.session.last_metrics["depth_transport"], "inline")
            self.assertEqual(run.err.getvalue().count("no shared depth plane"), 0, "it was asked for")
        self.assertEqual([ring.depth_handles for ring in run.rings], [[], []])

    def test_restart_at_another_size(self) -> None:
        for size in ((W, H), (200, 120), (W, H)):
            with live("sun", "moon", size=size) as run:
                run.session.capture_depth = True
                for side in (0, 1):
                    run.session.frame(Player(z=3.0, side=side), 1.0)
                    self.assertEqual(run.session.last_metrics["depth_transport"], "shared")
                    self.assertEqual(run.session.captured_depth.shape, size[::-1])
            assert_every_handle_closed_once(self, run)

    def test_only_the_reply_says_that_the_slot_has_depth(self) -> None:
        pop = FrameChannel.pop_frame
        change: Any = None

        def altered(channel: FrameChannel) -> Any:
            frame = pop(channel)
            if frame is not None and change is not None and "surface_slot" in frame[0]:
                change(frame[0])
            return frame

        with live("sun", "moon") as run, mock.patch.object(FrameChannel, "pop_frame", altered):
            session = run.session
            session.frame(Player(z=3.0, side=1), 1.0)
            change = lambda msg: msg.pop("depth_surface_id", None)  # noqa: E731
            session.frame(Player(z=3.0, side=1), 1.0)
            self.assertEqual(session.last_metrics["depth_transport"], "", "the slot may hold an older frame's depth")
            self.assertEqual(run.err.getvalue().count("World 'moon': advertises depth but sent none when asked"), 1)
            change = lambda msg: msg.update(projection={"near_m": 1.0, "far_m": 2.0})  # noqa: E731
            session.frame(Player(z=3.0, side=1), 1.0)
            self.assertEqual(session.last_metrics["depth_transport"], "", "another projection means other metres")
            self.assertNotIn("moon", session.depth_worlds)
        for value in ("sun_depth", "moon_color", 7, [], {}, True):
            with self.subTest(value), live("sun", "moon") as run:
                session = run.session
                with mock.patch.object(FrameChannel, "pop_frame", altered):
                    change = lambda msg, v=value: msg.update(depth_surface_id=v)  # noqa: E731
                    with self.assertRaisesRegex(Exception, "depth_surface_id mismatch"):
                        session.frame(Player(z=3.0, side=1), 1.0)
                    change = None

    def test_a_silent_gpu_seals_the_world_with_both_planes(self) -> None:
        with live("moon", "sun") as run:
            session = run.session
            session.frame(Player(z=3.0, side=0), 1.0)
            self.assertEqual(session.last_metrics["depth_transport"], "shared")
            run.rings[0].fence_ready = False
            sealed = next(w for w, surf in session._gpu_surfaces.items() if surf["d3d_ring"] is run.rings[0])
            gl_ring = session._gpu_surfaces[sealed]["gl_ring"]
            side = session.world_ids.index(sealed)
            session.frame(Player(z=3.0, side=side), 1.1)
            self.assertEqual(session.peer_states[sealed], "SEALED_FALLBACK")
            self.assertEqual(session.last_metrics["depth_transport"], "", "nothing may sample the unfinished slot")
            self.assertNotIn(sealed, session.shared_depth_worlds)
            self.assertEqual((gl_ring.textures, gl_ring.depth.textures), ([], []))
            self.assertEqual(run.rings[0].depth_handles, [])
            session.frame(Player(z=3.0, side=1 - side), 1.2)
            self.assertEqual(session.last_metrics["depth_transport"], "shared", "the other world goes on")

    def test_conformance_covers_it(self) -> None:
        for world in ("sun", "moon"):
            for problem, passes, said in (
                ("", True, "of the pillar right in 4 views"), ("import", False, "depth surface_init was not accepted"),
            ):
                with self.subTest(world, problem=problem):
                    entry = _conformance(world, problem)
                    self.assertEqual((entry["passed"], said in entry["detail"]), (passes, True), entry)
                    if passes:
                        self.assertTrue(entry["verified"], entry)

    def test_conformance_on_a_host_that_cannot_import_its_own_textures(self) -> None:
        class NoImport(FileGL):
            def glTexStorageMem2DEXT(self, *_args: Any) -> None:
                raise RuntimeError("OpenGL error 0x0502")

        entry = _conformance("moon", "", gl=NoImport)
        self.assertTrue(entry.get("not_run"), entry)
        self.assertIn("the host cannot use its own surfaces on this computer (OpenGL error 0x0502)", entry["detail"])

    def test_conformance_waits_for_its_release_signal(self) -> None:
        """A busy GPU signals late. If the adapter has signalled a higher value by then, the fence goes back down."""
        late: list[int] = []

        class LateSignal(FileGL):
            def glSignalSemaphoreEXT(self, semaphore: int, textures: Any, layouts: Any) -> None:
                value = self._fence_value[semaphore]
                late.append(value)
                for name in textures:
                    self._transfer(name, to_file=True)

                def signal() -> None:
                    late.remove(value)
                    write_fence(self._dir, self._fences[semaphore], value)

                threading.Timer(0.1, signal).start()

        request = tool._request_frame

        def requested(*args: Any, **kwargs: Any) -> Any:
            self.assertEqual(late, [], "a request while release signals are still to come")
            return request(*args, **kwargs)

        with mock.patch.object(tool, "_request_frame", requested):
            entry = _conformance("moon", "", gl=LateSignal)
        self.assertTrue(entry["passed"] and entry["verified"], entry)


@unittest.skipIf(sys.platform == "win32", "the doubles replace Windows, and need a software GL renderer")
@unittest.skipUnless(_find_godot() and gpu_is_available() and _vulkan(), "needs Godot, OpenGL and lavapipe")
class HardwareRunnerTests(unittest.TestCase):
    """The gates of -VerifyPhase3 on the GPU transport over doubles, so into a window. [SW], no [HW] result."""

    def _run(self, gate_ids: tuple[str, ...], problem: str = "") -> dict[str, dict[str, Any]]:
        import pygame as pg

        pg.init()
        self.addCleanup(pg.quit)
        relay = load_root_cli()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)

            def make_session(**kwargs: Any) -> Session:
                if kwargs["transport"] != "gpu":
                    return relay.Session(**kwargs)
                return relay.Session(**{
                    **kwargs,
                    "adapters": [{"id": w, "title": w, "command": _command(w, folder)} for w in ("sun", "moon")],
                    "platform_name": "windows",
                    "gpu_ring_factory": lambda *args: FileD3D12Ring(folder, *args),
                    "host_gl_ring_factory": lambda: Win32GLSharedRing(FileGL(folder), close_fn=lambda _handle: None),
                })

            args = runner_args(folder, godot=_find_godot(), bench_frames=8, soak_frames=60, watchdog_timeout_ms=2000.0)
            cli = SimpleNamespace(**{**vars(relay), "Session": make_session})
            runner = verify_mod.Runner(cli, args, [(W, H)], "software")
            plan = {gate["id"]: gate for gate in verify_mod._build_plan(args, [(W, H)])["gates"]}
            env = {"RELAY_TEST_SHARED_DIR": tmp, "RELAY_TEST_DEPTH_PROBLEM": problem}
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()):
                with contextlib.redirect_stderr(io.StringIO()), PATIENT:
                    return {gate_id: runner.run(plan[gate_id]) for gate_id in gate_ids}

    def test_gates_with_shared_depth(self) -> None:
        fewer = functools.partial(check_shared_depth, frames=28)
        with mock.patch.object(verify_mod, "check_shared_depth", fewer):
            results = self._run(("shared_depth", "frame_times"))
        for result in results.values():
            self.assertTrue(result["passed"], result)
        found = results["shared_depth"]["metrics"]
        self.assertEqual([found[size]["judged_frames"] for size in (f"{W}x{H}", f"{W}x{H} again")], [8, 8])
        cost = results["frame_times"]["metrics"]["resolutions"][f"{W}x{H}"]["cost_over_off"]
        self.assertEqual(cost["shared depth"]["bytes"], 0)
        self.assertEqual(cost["inline depth"]["bytes"], W * H * 4)

    def test_an_old_extension_fails_the_gate(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "No shared depth plane in sun.*-BuildGdext"):
            self._run(("shared_depth",), "old_build")


def _conformance(
    world: str, problem: str, command: list[str] | None = None, *, gl: type[FileGL] = FileGL,
) -> dict[str, Any]:
    """The report entry of the conformance check ``shared_depth``, over files."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)

        def surfaces(width: int, height: int) -> Any:
            return tool._SharedSurfaces(
                width, height, lambda *args: FileD3D12Ring(folder, *args),
                lambda: Win32GLSharedRing(gl(folder), close_fn=lambda _handle: None),
            )

        env = {"RELAY_TEST_SHARED_DIR": tmp, "RELAY_TEST_DEPTH_PROBLEM": problem}
        faults: list[str] = []
        with mock.patch.dict(os.environ, env), mock.patch.object(tool, "negotiate_hello", AS_WINDOWS):
            try:
                entry = tool.check_shared_depth(
                    {"id": world}, command or _command(world, folder), surfaces_factory=surfaces, log_dir=folder / "logs", faults=faults
                )
            except AssertionError as exc:
                entry = {"passed": False, "detail": str(exc)}
        if faults:
            entry = {"passed": False, "detail": f"messages: {faults}"}
        return entry


if __name__ == "__main__":
    unittest.main()
