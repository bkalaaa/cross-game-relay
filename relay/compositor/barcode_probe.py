"""Barcode checks of shared source textures without making the CPU wait for the GPU (debug only).

A readback for the check would add the very wait whose absence has to be tested. The probe instead
queues everything in the frame's own command stream: it samples the 16 barcode cells of each source
texture before the compositor samples it, and again after it, still ahead of the release signal. A
vertex shader does that and transform feedback stores the cells in a buffer, without any pixel read:
``glReadPixels`` waits for all queued work on some drivers, even into a buffer. A fence follows. Later
frames ask that fence with a timeout of 0 and read the buffer only once the GPU is done with it.
"""

from __future__ import annotations

import ctypes
import time
from collections import deque
from typing import Any

import numpy as np

from relay.compositor.gpu_compositor import (
    _GL_CLAMP_TO_EDGE,
    _GL_NEAREST,
    _GL_TEXTURE0,
    _GL_TEXTURE_2D,
    _GL_TEXTURE_MAG_FILTER,
    _GL_TEXTURE_MIN_FILTER,
    _GL_TEXTURE_WRAP_S,
    _GL_TEXTURE_WRAP_T,
    _load_gl_proc,
    _resolve_external_bind_procs,
)
from relay.compositor.present import SYNC_DONE, load_sync_procs
from relay.transport.barcode import BARCODE_BITS, BARCODE_ROW_HEIGHT

# Frames whose checks may be outstanding. The presenter leaves at most one frame unfinished, so more
# than two in use means that the GPU is stuck; the check is then reported as missed.
PROBE_RING = 4
_STRIPS_PER_PEER = 4  # top and bottom, before and after the compositor's sampling
_STRIP_BYTES = BARCODE_BITS * 4  # one float per cell

_GL_ARRAY_BUFFER = 0x8892
_GL_STREAM_READ = 0x88E1

# The same cell centres and rows as ``relay.transport.barcode.decode_barcode``.
_SHADER = f"""#version 330

uniform sampler2D u_src;
uniform ivec2 u_src_size;

out float v_cell;

void main() {{
    int cell = gl_VertexID % {BARCODE_BITS};
    int x = ((cell * u_src_size.x) / {BARCODE_BITS} + ((cell + 1) * u_src_size.x) / {BARCODE_BITS}) / 2;
    int y = (gl_VertexID < {BARCODE_BITS})
        ? {BARCODE_ROW_HEIGHT // 2}
        : u_src_size.y - {BARCODE_ROW_HEIGHT} + {BARCODE_ROW_HEIGHT // 2};
    v_cell = dot(texelFetch(u_src, ivec2(x, y), 0).rgb, vec3(1.0 / 3.0));
    gl_Position = vec4(0.0);
}}
"""


class _Record:
    def __init__(self, buffer: Any) -> None:
        self.buffer = buffer
        self.frame_id = 0
        self.textures: dict[int, int] = {}
        self.fence: Any = None


class BarcodeProbe:
    """Call every method with the GL context current. Only ``finish`` may wait."""

    def __init__(self, ctx: Any, width: int, height: int, max_peers: int) -> None:
        import moderngl

        self._points = moderngl.POINTS
        self._prog = ctx.program(vertex_shader=_SHADER, varyings=["v_cell"])
        self._prog["u_src"].value = 0
        self._prog["u_src_size"].value = (int(width), int(height))
        self._vao = ctx.vertex_array(self._prog, [])
        self._gl_active_texture, self._gl_bind_texture, self._gl_tex_parameter = (
            _resolve_external_bind_procs()
        )
        self._gl_fence, self._gl_wait, self._gl_delete = load_sync_procs()
        size = max_peers * _STRIPS_PER_PEER * _STRIP_BYTES
        self._free = [_Record(self._read_buffer(ctx, size)) for _ in range(PROBE_RING)]
        self._pending: deque[_Record] = deque()
        self._current: _Record | None = None
        self._results: list[dict[str, Any]] = []

    @staticmethod
    def _read_buffer(ctx: Any, size: int) -> Any:
        """A buffer in memory that the CPU reads directly.

        moderngl's own hint is for data that the CPU writes. A driver may then keep the buffer in video
        memory, where reading it queues one more copy and waits for everything ahead of that copy.
        """
        buffer = ctx.buffer(reserve=size)
        bind = _load_gl_proc("glBindBuffer", [ctypes.c_uint32, ctypes.c_uint32])
        data = _load_gl_proc(
            "glBufferData", [ctypes.c_uint32, ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint32]
        )
        bind(_GL_ARRAY_BUFFER, buffer.glo)
        data(_GL_ARRAY_BUFFER, size, None, _GL_STREAM_READ)
        bind(_GL_ARRAY_BUFFER, 0)
        return buffer

    def before_sampling(self, frame_id: int, textures: dict[int, int]) -> None:
        """Queue the first check of ``textures`` (GL name by side), which show ``frame_id``."""
        if self._current is not None:  # The compositor failed between the two checks.
            self._miss(self._current)
            self._free.append(self._current)
            self._current = None
        if not self._free:
            self._results += [self._result(frame_id, side, None) for side in sorted(textures)]
            return
        self._current = self._free.pop()
        self._current.frame_id = frame_id
        self._current.textures = dict(sorted(textures.items()))
        self._sample(self._current, 0)

    def after_sampling(self) -> None:
        """Queue the second check. The caller signals the release after this."""
        record, self._current = self._current, None
        if record is None:
            return
        self._sample(record, 1)
        record.fence = self._gl_fence()
        self._pending.append(record)

    def _sample(self, record: _Record, phase: int) -> None:
        for index, texture in enumerate(record.textures.values()):
            strip = index * _STRIPS_PER_PEER + phase * 2
            self._gl_active_texture(_GL_TEXTURE0)
            self._gl_bind_texture(_GL_TEXTURE_2D, texture)
            for name, value in (
                (_GL_TEXTURE_MIN_FILTER, _GL_NEAREST),
                (_GL_TEXTURE_MAG_FILTER, _GL_NEAREST),
                (_GL_TEXTURE_WRAP_S, _GL_CLAMP_TO_EDGE),
                (_GL_TEXTURE_WRAP_T, _GL_CLAMP_TO_EDGE),
            ):
                self._gl_tex_parameter(_GL_TEXTURE_2D, name, value)
            self._vao.transform(
                record.buffer, self._points, vertices=2 * BARCODE_BITS, buffer_offset=strip * _STRIP_BYTES
            )
        self._gl_bind_texture(_GL_TEXTURE_2D, 0)

    def newest_unfinished(self) -> bool:
        """Whether the GPU is still busy with the newest frame. Does not wait."""
        return bool(self._pending) and not self._done(self._pending[-1], 0)

    def _done(self, record: _Record, timeout_ns: int) -> bool:
        return self._gl_wait(record.fence, 0, timeout_ns) in SYNC_DONE

    def collect(self) -> list[dict[str, Any]]:
        """Results that the GPU has finished, oldest first. Does not wait."""
        while self._pending and self._done(self._pending[0], 0):
            self._read(self._pending.popleft())
        results, self._results = self._results, []
        return results

    def finish(self, timeout_ms: float) -> list[dict[str, Any]]:
        """All outstanding results, after a bounded wait; what is still unfinished counts as missed."""
        deadline = time.perf_counter_ns() + int(timeout_ms * 1e6)
        while self._pending:
            record = self._pending.popleft()
            if self._done(record, max(0, deadline - time.perf_counter_ns())):
                self._read(record)
            else:
                self._miss(record)
                self._recycle(record)
        return self.collect()

    def _read(self, record: _Record) -> None:
        cells = np.frombuffer(record.buffer.read(), np.float32).reshape(-1, BARCODE_BITS)
        ids = [int(v) for v in (cells > 127.0 / 255.0) @ (1 << np.arange(BARCODE_BITS - 1, -1, -1))]
        for index, side in enumerate(record.textures):
            first = index * _STRIPS_PER_PEER
            self._results.append(self._result(record.frame_id, side, ids[first : first + _STRIPS_PER_PEER]))
        self._recycle(record)

    def _recycle(self, record: _Record) -> None:
        self._gl_delete(record.fence)
        record.fence = None
        self._free.append(record)

    def _miss(self, record: _Record) -> None:
        self._results += [self._result(record.frame_id, side, None) for side in record.textures]

    @staticmethod
    def _result(frame_id: int, side: int, ids: list[int] | None) -> dict[str, Any]:
        """``ids``: top and bottom before the compositor's sampling, then after it."""
        expected = frame_id & ((1 << BARCODE_BITS) - 1)
        return {
            "frame_id": frame_id,
            "side": side,
            "source": "gpu",
            "ids": ids,
            "missed": ids is None,
            "tearing": ids is not None and len(set(ids)) > 1,
            "stale": ids is not None and any(i != expected for i in ids),
        }

    def close(self) -> None:
        for record in self._pending:
            self._gl_delete(record.fence)
        for record in (*self._pending, *self._free, *filter(None, [self._current])):
            record.buffer.release()
        self._pending.clear()
        self._free.clear()
        self._current = None
        self._vao.release()
        self._prog.release()
