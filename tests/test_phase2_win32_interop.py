"""Phase 2 W2.2-W2.5 tests: D3D12SharedRing ABI/watchdog, Win32GLSharedRing, external GL bind, --dump-frame, and INV-02."""

from __future__ import annotations

import contextlib
import ctypes
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np
import pygame as pg

from relay.compositor.cpu_rgb import CpuRgbCompositor
from relay.compositor.gpu_compositor import GpuShaderCompositor, is_available as gpu_is_available
from relay.portal.geometry import Player
from relay.session.session import Session
from relay.transport.d3d12_ring import (
    D3D12_HEAP_PROPERTIES,
    D3D12_RESOURCE_ALLOCATION_INFO,
    D3D12_RESOURCE_DESC,
    DEVICE_REMOVED_FENCE_VALUE,
    GUID,
    VT_D3D12_DEVICE_CREATE_COMMITTED_RESOURCE,
    VT_D3D12_DEVICE_CREATE_FENCE,
    VT_D3D12_DEVICE_CREATE_SHARED_HANDLE,
    VT_D3D12_DEVICE_GET_RESOURCE_ALLOCATION_INFO,
    VT_D3D12_FENCE_GET_COMPLETED_VALUE,
    VT_D3D12_FENCE_SIGNAL,
    VT_IUNKNOWN_RELEASE,
    D3D12SharedRing,
)
from relay.transport.win32_gl_interop import (
    GL_COLOR_ATTACHMENT0,
    GL_COLOR_BUFFER_BIT,
    GL_D3D12_FENCE_VALUE_EXT,
    GL_DEDICATED_MEMORY_OBJECT_EXT,
    GL_DRAW_FRAMEBUFFER,
    GL_HANDLE_TYPE_D3D12_FENCE_EXT,
    GL_HANDLE_TYPE_D3D12_RESOURCE_EXT,
    GL_LAYOUT_GENERAL_EXT,
    GL_NEAREST,
    GL_READ_FRAMEBUFFER,
    GL_RGBA8,
    GL_TEXTURE_2D,
    Win32GLSharedRing,
    clear_gl_errors,
)
from tests.diff_frames import compare_arrays

ROOT = Path(__file__).resolve().parent.parent
RELAY_PKG_DIR = ROOT / "relay"


def _load_root_relay_cli() -> Any:
    spec = importlib.util.spec_from_file_location("relay_root_cli", ROOT / "relay.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sample_surface_init(
    *,
    width: int = 640,
    height: int = 360,
    allocation_size_bytes: int = 1048576,
    dedicated_allocation: bool = True,
) -> dict[str, Any]:
    assert allocation_size_bytes > width * height * 4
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
        "dedicated_allocation": dedicated_allocation,
        "slot_count": 3,
        "slots": [
            {
                "slot": 0,
                "handle": "0x000003A4",
                "stride_bytes": width * 4,
                "offset_bytes": 0,
                "drm_modifier": None,
            },
            {
                "slot": 1,
                "handle": "0x000003A8",
                "stride_bytes": width * 4,
                "offset_bytes": 0,
                "drm_modifier": None,
            },
            {
                "slot": 2,
                "handle": "0x000003AC",
                "stride_bytes": width * 4,
                "offset_bytes": 0,
                "drm_modifier": None,
            },
        ],
        "sync_kind": "d3d12_fence",
        "sync": {"fence_handle": "0x000003B0"},
    }


class _MockWin32GLApi:
    """In-memory mock matching Win32GLApi's Pythonic GL method contract."""

    def __init__(self, *, fail_on_import: int = 0) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self._next_mem = 100
        self._next_tex = 200
        self._next_fbo = 300
        self._next_sem = 400
        self.fail_on_import = fail_on_import
        self.pending_error = 0

    def glCreateMemoryObjectsEXT(self, count: int) -> list[int]:
        ids = [self._next_mem + i for i in range(count)]
        self._next_mem += count
        self.calls.append(("glCreateMemoryObjectsEXT", count, tuple(ids)))
        return ids

    def glDeleteMemoryObjectsEXT(self, ids: list[int]) -> None:
        self.calls.append(("glDeleteMemoryObjectsEXT", tuple(ids)))

    def glMemoryObjectParameterivEXT(self, memory_obj: int, pname: int, value: int) -> None:
        self.calls.append(("glMemoryObjectParameterivEXT", memory_obj, pname, value))

    def glImportMemoryWin32HandleEXT(
        self, memory_obj: int, size: int, handle_type: int, handle: int
    ) -> None:
        self.calls.append(("glImportMemoryWin32HandleEXT", memory_obj, size, handle_type, handle))
        if self.fail_on_import:
            self.pending_error = self.fail_on_import

    def glTexStorageMem2DEXT(
        self,
        target: int,
        levels: int,
        internal_format: int,
        width: int,
        height: int,
        memory_obj: int,
        offset: int,
    ) -> None:
        self.calls.append(
            (
                "glTexStorageMem2DEXT",
                target,
                levels,
                internal_format,
                width,
                height,
                memory_obj,
                offset,
            )
        )

    def glGenSemaphoresEXT(self, count: int) -> list[int]:
        ids = [self._next_sem + i for i in range(count)]
        self._next_sem += count
        self.calls.append(("glGenSemaphoresEXT", count, tuple(ids)))
        return ids

    def glDeleteSemaphoresEXT(self, ids: list[int]) -> None:
        self.calls.append(("glDeleteSemaphoresEXT", tuple(ids)))

    def glSemaphoreParameterui64vEXT(self, semaphore: int, pname: int, value: int) -> None:
        self.calls.append(("glSemaphoreParameterui64vEXT", semaphore, pname, value))

    def glImportSemaphoreWin32HandleEXT(
        self, semaphore: int, handle_type: int, handle: int
    ) -> None:
        self.calls.append(("glImportSemaphoreWin32HandleEXT", semaphore, handle_type, handle))

    def glWaitSemaphoreEXT(
        self, semaphore: int, textures: list[int], src_layouts: list[int]
    ) -> None:
        self.calls.append(("glWaitSemaphoreEXT", semaphore, tuple(textures), tuple(src_layouts)))

    def glSignalSemaphoreEXT(
        self, semaphore: int, textures: list[int], dst_layouts: list[int]
    ) -> None:
        self.calls.append(("glSignalSemaphoreEXT", semaphore, tuple(textures), tuple(dst_layouts)))

    def glGenTextures(self, count: int) -> list[int]:
        ids = [self._next_tex + i for i in range(count)]
        self._next_tex += count
        self.calls.append(("glGenTextures", count, tuple(ids)))
        return ids

    def glDeleteTextures(self, ids: list[int]) -> None:
        self.calls.append(("glDeleteTextures", tuple(ids)))

    def glBindTexture(self, target: int, texture: int) -> None:
        self.calls.append(("glBindTexture", target, texture))

    def glGenFramebuffers(self, count: int) -> list[int]:
        ids = [self._next_fbo + i for i in range(count)]
        self._next_fbo += count
        self.calls.append(("glGenFramebuffers", count, tuple(ids)))
        return ids

    def glDeleteFramebuffers(self, ids: list[int]) -> None:
        self.calls.append(("glDeleteFramebuffers", tuple(ids)))

    def glBindFramebuffer(self, target: int, framebuffer: int) -> None:
        self.calls.append(("glBindFramebuffer", target, framebuffer))

    def glFramebufferTexture2D(
        self, target: int, attachment: int, textarget: int, texture: int, level: int
    ) -> None:
        self.calls.append(("glFramebufferTexture2D", target, attachment, textarget, texture, level))

    def glBlitFramebuffer(
        self,
        src_x0: int,
        src_y0: int,
        src_x1: int,
        src_y1: int,
        dst_x0: int,
        dst_y0: int,
        dst_x1: int,
        dst_y1: int,
        mask: int,
        filt: int,
    ) -> None:
        self.calls.append(
            (
                "glBlitFramebuffer",
                src_x0,
                src_y0,
                src_x1,
                src_y1,
                dst_x0,
                dst_y0,
                dst_x1,
                dst_y1,
                mask,
                filt,
            )
        )

    def glFlush(self) -> None:
        self.calls.append(("glFlush",))

    def glGetError(self) -> int:
        err = self.pending_error
        self.pending_error = 0
        return err


class D3D12SharedRingTests(unittest.TestCase):
    def test_com_struct_sizes_alignments_and_vtable_indices(self) -> None:
        self.assertEqual(ctypes.sizeof(GUID), 16)
        self.assertEqual(GUID.Data1.offset, 0)
        self.assertEqual(GUID.Data2.offset, 4)
        self.assertEqual(GUID.Data3.offset, 6)
        self.assertEqual(GUID.Data4.offset, 8)
        parsed = GUID.from_str("{189819f1-1db6-4b57-be54-1821339b85f7}")
        self.assertEqual(parsed.Data1, 0x189819F1)
        self.assertEqual(parsed.Data2, 0x1DB6)
        self.assertEqual(parsed.Data3, 0x4B57)

        self.assertEqual(ctypes.sizeof(D3D12_HEAP_PROPERTIES), 20)
        self.assertEqual(ctypes.alignment(D3D12_HEAP_PROPERTIES), 4)
        self.assertEqual(D3D12_HEAP_PROPERTIES.Type.offset, 0)
        self.assertEqual(D3D12_HEAP_PROPERTIES.CPUPageProperties.offset, 4)
        self.assertEqual(D3D12_HEAP_PROPERTIES.MemoryPoolPreference.offset, 8)
        self.assertEqual(D3D12_HEAP_PROPERTIES.CreationNodeMask.offset, 12)
        self.assertEqual(D3D12_HEAP_PROPERTIES.VisibleNodeMask.offset, 16)

        self.assertEqual(ctypes.sizeof(D3D12_RESOURCE_DESC), 56)
        self.assertEqual(ctypes.alignment(D3D12_RESOURCE_DESC), 8)
        self.assertEqual(D3D12_RESOURCE_DESC.Dimension.offset, 0)
        self.assertEqual(D3D12_RESOURCE_DESC.Alignment.offset, 8)
        self.assertEqual(D3D12_RESOURCE_DESC.Width.offset, 16)
        self.assertEqual(D3D12_RESOURCE_DESC.Height.offset, 24)
        self.assertEqual(D3D12_RESOURCE_DESC.DepthOrArraySize.offset, 28)
        self.assertEqual(D3D12_RESOURCE_DESC.MipLevels.offset, 30)
        self.assertEqual(D3D12_RESOURCE_DESC.Format.offset, 32)
        self.assertEqual(D3D12_RESOURCE_DESC.SampleDesc.offset, 36)
        self.assertEqual(D3D12_RESOURCE_DESC.Layout.offset, 44)
        self.assertEqual(D3D12_RESOURCE_DESC.Flags.offset, 48)

        self.assertEqual(ctypes.sizeof(D3D12_RESOURCE_ALLOCATION_INFO), 16)
        self.assertEqual(ctypes.alignment(D3D12_RESOURCE_ALLOCATION_INFO), 8)
        self.assertEqual(D3D12_RESOURCE_ALLOCATION_INFO.SizeInBytes.offset, 0)
        self.assertEqual(D3D12_RESOURCE_ALLOCATION_INFO.Alignment.offset, 8)

        # Official Windows SDK d3d12.h / d3d12.idl vtable indices.
        self.assertEqual(VT_IUNKNOWN_RELEASE, 2)
        self.assertEqual(VT_D3D12_DEVICE_GET_RESOURCE_ALLOCATION_INFO, 25)
        self.assertEqual(VT_D3D12_DEVICE_CREATE_COMMITTED_RESOURCE, 27)
        self.assertEqual(VT_D3D12_DEVICE_CREATE_SHARED_HANDLE, 31)
        self.assertEqual(VT_D3D12_DEVICE_CREATE_FENCE, 36)
        self.assertEqual(VT_D3D12_FENCE_GET_COMPLETED_VALUE, 8)
        self.assertEqual(VT_D3D12_FENCE_SIGNAL, 10)

    def test_non_windows_guard(self) -> None:
        with mock.patch.object(sys, "platform", "linux"):
            with self.assertRaisesRegex(RuntimeError, "D3D12 shared ring requires Windows"):
                D3D12SharedRing(640, 360)

    def test_wait_fence_bounded_signaled_timeout_and_device_removed(self) -> None:
        ring = D3D12SharedRing.__new__(D3D12SharedRing)
        ring._closed = False

        seq = iter([1, 2, 5])
        with mock.patch.object(ring, "fence_completed_value", side_effect=lambda: next(seq)):
            self.assertTrue(ring.wait_fence_bounded(target_value=5, timeout_ms=50.0))

        with mock.patch.object(ring, "fence_completed_value", return_value=2):
            self.assertFalse(ring.wait_fence_bounded(target_value=5, timeout_ms=10.0))

        with mock.patch.object(
            ring, "fence_completed_value", return_value=DEVICE_REMOVED_FENCE_VALUE
        ):
            self.assertFalse(ring.wait_fence_bounded(target_value=1, timeout_ms=50.0))

    def test_a_fence_that_is_almost_done_is_not_slept_on(self) -> None:
        ring = D3D12SharedRing.__new__(D3D12SharedRing)
        ring._closed = False
        clock = [0.0]
        sleeps: list[float] = []

        def _sleep(seconds: float) -> None:
            sleeps.append(seconds)
            clock[0] += seconds or 0.0001

        # time.monotonic() stands still for 15.6 ms on Windows before Python 3.13.
        time_module = mock.Mock(monotonic=lambda: 0.0, perf_counter=lambda: clock[0], sleep=_sleep)
        for polls, slept in ((3, False), (12, True)):
            values = iter([1] * (polls - 1) + [2])
            clock[0] = 0.0
            sleeps.clear()
            with (
                mock.patch("relay.transport.d3d12_ring.time", time_module),
                mock.patch.object(ring, "fence_completed_value", side_effect=lambda: next(values)),
            ):
                self.assertTrue(ring.wait_fence_bounded(target_value=2, timeout_ms=50.0))
            self.assertEqual(any(sleeps), slept, sleeps)  # A long wait does not burn a core.

    def test_to_win32_channel_preserves_exact_allocation_size_and_schema(self) -> None:
        ring = D3D12SharedRing.__new__(D3D12SharedRing)
        ring.width = 640
        ring.height = 360
        ring.slot_count = 3
        ring.frame_timeout_ms = 2000.0
        ring.adapter_luid = "0x00000000_0x00014a3c"
        ring.allocation_size_bytes = 1048576
        ring.slot_handles = [0x3A4, 0x3A8, 0x3AC]
        ring.fence_handle = 0x3B0
        ring._closed = False

        ch = ring.to_win32_channel("world_a_color", origin="bottom_left")
        wire = ch.surface_init_message()
        self.assertEqual(wire["allocation_size_bytes"], 1048576)
        self.assertNotEqual(wire["allocation_size_bytes"], 640 * 360 * 4)
        self.assertTrue(wire["dedicated_allocation"])
        self.assertEqual(wire["sync_kind"], "d3d12_fence")
        self.assertEqual(wire["origin"], "bottom_left")
        self.assertEqual(len(wire["slots"]), 3)
        for s in wire["slots"]:
            self.assertEqual(s["stride_bytes"], 640 * 4)
            self.assertEqual(s["offset_bytes"], 0)

    def test_handle_closed_exactly_once_across_teardown_orders(self) -> None:
        expected_handles = [0x3A4, 0x3A8, 0x3AC, 0x3B0]

        def _make_fake_ring(closed: list[int]) -> D3D12SharedRing:
            ring = D3D12SharedRing.__new__(D3D12SharedRing)
            ring.width = 640
            ring.height = 360
            ring.slot_count = 3
            ring.frame_timeout_ms = 2000.0
            ring.adapter_luid = "0x00000000_0x00014a3c"
            ring.allocation_size_bytes = 1048576
            ring.slot_handles = [0x3A4, 0x3A8, 0x3AC]
            ring.fence_handle = 0x3B0
            ring._close_fn = closed.append
            ring._resources = []
            ring._fence = None
            ring._device = None
            ring._adapter = None
            ring._factory = None
            ring._closed = False
            return ring

        closed_a: list[int] = []
        ring_a = _make_fake_ring(closed_a)
        ch_a = ring_a.to_win32_channel("world_a_color")
        ch_a.teardown()
        ring_a.close()
        self.assertEqual(closed_a, expected_handles)

        closed_b: list[int] = []
        ring_b = _make_fake_ring(closed_b)
        ch_b = ring_b.to_win32_channel("world_a_color")
        ring_b.close()
        ch_b.teardown()
        self.assertEqual(closed_b, expected_handles)


class Win32GLSharedRingTests(unittest.TestCase):
    def test_full_import_wait_blit_signal_flush_close_lifecycle(self) -> None:
        mock_gl = _MockWin32GLApi()
        closed_handles: list[tuple[int, int]] = []

        def record_close(handle: int) -> None:
            closed_handles.append((handle, len(mock_gl.calls)))
            mock_gl.calls.append(("CloseHandle", handle))

        desc = _sample_surface_init(width=640, height=360, allocation_size_bytes=1048576)
        ring = Win32GLSharedRing(gl_api=mock_gl, close_fn=record_close)
        ring.import_from_surface_init(desc, close_handles_after_import=True)

        # Verify dedicated flag set BEFORE glImportMemoryWin32HandleEXT with aligned allocation size.
        slot_handles = [0x3A4, 0x3A8, 0x3AC]
        import_indices: dict[int, int] = {}
        for idx, call in enumerate(mock_gl.calls):
            if call[0] == "glImportMemoryWin32HandleEXT":
                _, mem_id, size, handle_type, handle = call
                self.assertEqual(size, 1048576)
                self.assertNotEqual(size, 640 * 360 * 4)
                self.assertEqual(handle_type, GL_HANDLE_TYPE_D3D12_RESOURCE_EXT)
                prev_call = mock_gl.calls[idx - 1]
                self.assertEqual(
                    prev_call,
                    ("glMemoryObjectParameterivEXT", mem_id, GL_DEDICATED_MEMORY_OBJECT_EXT, 1),
                )
                import_indices[handle] = idx

        self.assertEqual(sorted(import_indices.keys()), slot_handles)
        tex_calls = [c for c in mock_gl.calls if c[0] == "glTexStorageMem2DEXT"]
        self.assertEqual(len(tex_calls), 3)
        for tex_call, mem_id in zip(tex_calls, ring.memory_objects):
            self.assertEqual(
                tex_call,
                ("glTexStorageMem2DEXT", GL_TEXTURE_2D, 1, GL_RGBA8, 640, 360, mem_id, 0),
            )

        sem_import_idx = next(
            i for i, c in enumerate(mock_gl.calls) if c[0] == "glImportSemaphoreWin32HandleEXT"
        )
        self.assertEqual(
            mock_gl.calls[sem_import_idx],
            ("glImportSemaphoreWin32HandleEXT", ring.semaphore, GL_HANDLE_TYPE_D3D12_FENCE_EXT, 0x3B0),
        )
        import_indices[0x3B0] = sem_import_idx

        # All 3 slot handles + fence handle must be closed strictly AFTER import (0 handle leaks).
        self.assertEqual([h for h, _ in closed_handles], [0x3A4, 0x3A8, 0x3AC, 0x3B0])
        for handle, close_idx in closed_handles:
            self.assertGreater(close_idx, import_indices[handle])

        # Verify wait_slot() + blit_from_fbo() + signal_slot_and_flush() ordering.
        mock_gl.calls.clear()
        ring.wait_slot(1, fence_value=42)
        self.assertEqual(
            mock_gl.calls,
            [
                ("glSemaphoreParameterui64vEXT", ring.semaphore, GL_D3D12_FENCE_VALUE_EXT, 42),
                ("glWaitSemaphoreEXT", ring.semaphore, (ring.textures[1],), (GL_LAYOUT_GENERAL_EXT,)),
            ],
        )

        mock_gl.calls.clear()
        ring.blit_from_fbo(src_fbo=77, slot=1, width=640, height=360)
        self.assertEqual(
            mock_gl.calls,
            [
                ("glBindFramebuffer", GL_READ_FRAMEBUFFER, 77),
                ("glBindFramebuffer", GL_DRAW_FRAMEBUFFER, ring.fbos[1]),
                ("glBlitFramebuffer", 0, 0, 640, 360, 0, 0, 640, 360, GL_COLOR_BUFFER_BIT, GL_NEAREST),
                ("glBindFramebuffer", GL_READ_FRAMEBUFFER, 0),
                ("glBindFramebuffer", GL_DRAW_FRAMEBUFFER, 0),
            ],
        )

        # Mandatory submit-before-commit ordering: fence value -> signal -> glFlush().
        mock_gl.calls.clear()
        ring.signal_slot_and_flush(1, fence_value=43)
        self.assertEqual(
            mock_gl.calls,
            [
                ("glSemaphoreParameterui64vEXT", ring.semaphore, GL_D3D12_FENCE_VALUE_EXT, 43),
                ("glSignalSemaphoreEXT", ring.semaphore, (ring.textures[1],), (GL_LAYOUT_GENERAL_EXT,)),
                ("glFlush",),
            ],
        )

        # Verify resource cleanup on close() and idempotency.
        expected_fbos = tuple(ring.fbos)
        expected_texs = tuple(ring.textures)
        expected_mems = tuple(ring.memory_objects)
        expected_sem = ring.semaphore
        mock_gl.calls.clear()
        ring.close()
        ring.close()
        self.assertEqual(
            mock_gl.calls,
            [
                ("glDeleteFramebuffers", expected_fbos),
                ("glDeleteTextures", expected_texs),
                ("glDeleteMemoryObjectsEXT", expected_mems),
                ("glDeleteSemaphoresEXT", (expected_sem,)),
            ],
        )

    def test_import_failure_closes_remaining_handles_and_cleans_gl_objects(self) -> None:
        mock_gl = _MockWin32GLApi(fail_on_import=0x0502)
        closed_handles: list[int] = []
        desc = _sample_surface_init(width=64, height=64, allocation_size_bytes=65536)
        ring = Win32GLSharedRing(gl_api=mock_gl, close_fn=closed_handles.append)
        with self.assertRaisesRegex(RuntimeError, "0x0502"):
            ring.import_from_surface_init(desc, close_handles_after_import=True)
        self.assertEqual(sorted(closed_handles), [0x3A4, 0x3A8, 0x3AC, 0x3B0])
        self.assertEqual(ring.fbos, [])
        self.assertEqual(ring.textures, [])
        self.assertEqual(ring.memory_objects, [])
        self.assertEqual(ring.semaphore, 0)

    def test_an_earlier_gl_error_is_not_blamed_on_the_import(self) -> None:
        desc = _sample_surface_init(width=64, height=64, allocation_size_bytes=65536)
        mock_gl = _MockWin32GLApi()
        mock_gl.pending_error = 0x0502
        ring = Win32GLSharedRing(gl_api=mock_gl, close_fn=lambda _h: None)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            ring.import_from_surface_init(desc)
        self.assertEqual(len(ring.textures), 3)
        self.assertIn("errors from before the import: 0x0502", err.getvalue())

        # An error of the import itself is still reported, also with an earlier one pending.
        mock_gl = _MockWin32GLApi(fail_on_import=0x0501)
        mock_gl.pending_error = 0x0502
        ring = Win32GLSharedRing(gl_api=mock_gl, close_fn=lambda _h: None)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(RuntimeError, "0x0501"):
            ring.import_from_surface_init(desc)

        # Without a current context glGetError may never return 0.
        self.assertEqual(len(clear_gl_errors(lambda: 0x0502)), 16)

    def test_rejects_non_rgba8_format_before_gl_calls(self) -> None:
        mock_gl = _MockWin32GLApi()
        closed_handles: list[int] = []
        desc = _sample_surface_init(width=64, height=64, allocation_size_bytes=65536)
        desc["format"] = "R32_SFLOAT"
        ring = Win32GLSharedRing(gl_api=mock_gl, close_fn=closed_handles.append)
        with self.assertRaisesRegex(ValueError, "R8G8B8A8_UNORM"):
            ring.import_from_surface_init(desc, close_handles_after_import=True)
        self.assertEqual(mock_gl.calls, [])
        self.assertEqual(closed_handles, [])

    def test_composite_external_gl_textures_matches_cpu_reference(self) -> None:
        if not gpu_is_available():
            self.skipTest("moderngl standalone OpenGL 3.3+ context unavailable")

        width, height = 160, 90
        xs = np.linspace(0, 255, width, dtype=np.uint8)
        ys = np.linspace(0, 255, height, dtype=np.uint8)
        gx = np.broadcast_to(xs[None, :], (height, width))
        gy = np.broadcast_to(ys[:, None], (height, width))
        img0 = np.ascontiguousarray(np.stack([gx, gy, 255 - gx], axis=-1))
        img1 = np.ascontiguousarray(np.stack([255 - gy, gx, gy], axis=-1))

        cpu = CpuRgbCompositor(width=width, height=height)
        player = Player(x=0.35, z=3.4, yaw=-0.18, side=0)
        ref, cpu_stats = cpu.composite({0: img0, 1: img1}, player)

        with GpuShaderCompositor(width=width, height=height) as gpu:
            with gpu._ctx:
                tex0 = gpu._ctx.texture((width, height), 3, data=img0.tobytes(), alignment=1)
                tex1 = gpu._ctx.texture((width, height), 3, data=img1.tobytes(), alignment=1)
            try:
                got = gpu.composite_external_gl_textures(
                    {0: tex0.glo, 1: tex1.glo},
                    player,
                )
            finally:
                with gpu._ctx:
                    tex0.release()
                    tex1.release()

            self.assertEqual(got.shape, ref.shape)
            self.assertEqual(gpu.last_stats["aperture_px"], cpu_stats["aperture_px"])
            metrics = compare_arrays(ref, got)
            self.assertLessEqual(metrics["mae"], 1.5, str(metrics))
            self.assertLessEqual(metrics["p99"], 6.0, str(metrics))
            self.assertGreaterEqual(metrics["ssim"], 0.995, str(metrics))
            self.assertTrue(metrics["passed"], str(metrics))


class DumpFrameTests(unittest.TestCase):
    def test_parse_dump_frame_validation(self) -> None:
        relay_cli = _load_root_relay_cli()
        self.assertIsNone(relay_cli._parse_dump_frame(None))
        parsed = relay_cli._parse_dump_frame(["5", "artifacts/nested/frame5.png"])
        self.assertEqual(parsed, (5, Path("artifacts/nested/frame5.png")))

        for bad in (["0", "a.png"], ["-2", "a.png"], ["abc", "a.png"], ["3", "   "], ["3"]):
            with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                relay_cli._parse_dump_frame(bad)

    def test_cli_dump_frame_with_mock_v02_session(self) -> None:
        mock_script = r"""
import json, os, socket, struct, sys
from pathlib import Path

port = int(sys.argv[sys.argv.index("--port") + 1])
width = int(sys.argv[sys.argv.index("--width") + 1])
height = int(sys.argv[sys.argv.index("--height") + 1])
adapter_id = os.environ["RELAY_ADAPTER_ID"]
token = os.environ["RELAY_AUTH_TOKEN"]
rgb_len = width * height * 3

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

sock = socket.create_connection(("127.0.0.1", port), timeout=5.0)
try:
    send_frame(sock, {
        "type": "hello",
        "protocol_version": "0.2.0",
        "adapter_id": adapter_id,
        "token": token,
        "pid": os.getpid(),
        "engine": {"name": "mock_dump", "version": "1.0"},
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
            fid = int(msg["frame_id"])
            if adapter_id == "world_a":
                px = bytes([min(255, fid * 30), 60, 180])
            else:
                px = bytes([40, min(255, fid * 30), 210])
            send_frame(sock, {
                "type": "frame_resp",
                "frame_id": fid,
                "status": "ok",
                "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": rgb_len}],
            }, [px * (width * height)])
finally:
    sock.close()
"""
        relay_cli = _load_root_relay_cli()
        env_overrides = {"SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy"}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, env_overrides):
            out_dir = Path(tmp)
            script = out_dir / "mock_dump.py"
            script.write_text(mock_script, encoding="utf-8")
            dump_path = out_dir / "nested" / "sub" / "frame3.png"
            adapters = [
                {
                    "id": "world_a",
                    "title": "WORLD A",
                    "platforms": ["windows", "linux"],
                    "command": {"windows": ["{python}", str(script)], "linux": ["{python}", str(script)]},
                },
                {
                    "id": "world_b",
                    "title": "WORLD B",
                    "platforms": ["windows", "linux"],
                    "command": {"windows": ["{python}", str(script)], "linux": ["{python}", str(script)]},
                },
            ]

            real_session_cls = relay_cli.Session

            class _MockSession(real_session_cls):
                def __init__(self, *args: Any, **kwargs: Any) -> None:
                    kwargs["adapters"] = adapters
                    super().__init__(*args, **kwargs)

            orig_play = relay_cli.play

            def _limited_play(session: Session, frame_limit: int | None = None, dump_frame: Any = None) -> None:
                orig_play(session, frame_limit=5, dump_frame=dump_frame)

            argv = [
                "relay.py",
                "--protocol",
                "v0.2",
                "--transport",
                "cpu",
                "--compositor",
                "cpu",
                "--width",
                "32",
                "--height",
                "18",
                "--out-dir",
                str(out_dir / "logs_root"),
                "--dump-frame",
                "3",
                str(dump_path),
            ]
            with (
                mock.patch.object(sys, "argv", argv),
                mock.patch.object(relay_cli, "Session", _MockSession),
                mock.patch.object(relay_cli, "play", _limited_play),
            ):
                relay_cli.main()

            self.assertTrue(dump_path.is_file(), f"Expected dumped frame at {dump_path}")
            loaded = pg.image.load(str(dump_path))
            self.assertEqual(loaded.get_size(), (32, 18))
            # On frame_id=3 from spawn (0, 4.3, yaw=0), (0, 17) is below the wall horizon
            # (active world_a RGB=(90, 60, 180)) and (16, 9) is inside the portal aperture
            # (remote world_b RGB=(40, 90, 210)).
            self.assertEqual(tuple(loaded.get_at((0, 17))[:3]), (90, 60, 180))
            self.assertEqual(tuple(loaded.get_at((16, 9))[:3]), (40, 90, 210))


class Inv02Win32InteropLintTests(unittest.TestCase):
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
