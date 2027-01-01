"""Direct GPU present: draw the composited picture into an OpenGL window without a CPU readback.

The window's own context also runs the compositor, so imported shared textures, their fences and the
present all live in one GL context. The pygame surface path stays the reference (ADR-021).
"""

from __future__ import annotations

import ctypes
import sys
import time
import warnings
from collections import deque
from typing import Any, Callable, Iterable

import numpy as np

from relay.compositor.gpu_compositor import _load_gl_proc
from relay.transport.win32_gl_interop import clear_gl_errors

Label = tuple[tuple[int, int], str]

# Finished-and-queued work the host may be ahead of the GPU by, counted when ``present`` returns.
# While the next frame is being drawn there are therefore at most two unfinished frames.
MAX_QUEUED_FRAMES = 1
# Bounds every wait for the host's own GPU work. It only expires if the GPU or driver hangs.
GPU_WAIT_TIMEOUT_MS = 2000.0
# Teardown of a dead peer must stay well inside the 500 ms recovery limit.
DRAIN_TIMEOUT_MS = 250.0

_GL_SYNC_GPU_COMMANDS_COMPLETE = 0x9117
_GL_SYNC_FLUSH_COMMANDS_BIT = 0x0001
# GL_ALREADY_SIGNALED and GL_CONDITION_SATISFIED
SYNC_DONE = (0x911A, 0x911C)

_VERT_SHADER = """#version 330

void main() {
    vec2 verts[3] = vec2[3](vec2(-1.0, -1.0), vec2(3.0, -1.0), vec2(-1.0, 3.0));
    gl_Position = vec4(verts[gl_VertexID], 0.0, 1.0);
}
"""

# Nearest-neighbour in integer arithmetic: the same texel that pygame.transform.scale picks at the
# resolutions Relay is measured at, so the presented picture can be compared exactly.
_FRAG_SHADER = """#version 330

uniform sampler2D u_src;
uniform ivec2 u_src_size;
uniform ivec2 u_dst_size;
uniform ivec2 u_dst_origin;

out vec4 fragColor;

void main() {
    ivec2 p = ivec2(gl_FragCoord.xy) - u_dst_origin;
    p.y = u_dst_size.y - 1 - p.y;  // Row 0 of every source texture is its top row.
    ivec2 texel = ((2 * p + 1) * u_src_size - 1) / (2 * u_dst_size);
    fragColor = vec4(texelFetch(u_src, texel, 0).rgb, 1.0);
}
"""


def load_sync_procs() -> tuple[Any, Any, Any]:
    """``fence()``, ``client_wait(fence, flags, timeout_ns)`` and ``delete(fence)`` of the context."""
    sync = ctypes.c_void_p
    fence = _load_gl_proc("glFenceSync", [ctypes.c_uint32, ctypes.c_uint32], sync)
    wait = _load_gl_proc("glClientWaitSync", [sync, ctypes.c_uint32, ctypes.c_uint64], ctypes.c_uint32)
    return lambda: fence(_GL_SYNC_GPU_COMMANDS_COMPLETE, 0), wait, _load_gl_proc("glDeleteSync", [sync])


class PresentError(RuntimeError):
    """The window cannot present from the GPU."""


class _NativeContext:
    """The window-system handles of the GL context that is current on creation."""

    def __init__(self) -> None:
        ptr = ctypes.c_void_p
        if sys.platform == "win32":
            gl = ctypes.windll.opengl32
            self._get = _fn(gl, "wglGetCurrentContext", ptr)
            handles = (_fn(gl, "wglGetCurrentDC", ptr)(), self._get())
            self._make = _fn(gl, "wglMakeCurrent", ctypes.c_int, ptr, ptr)
        else:
            gl = ctypes.CDLL("libGL.so.1")
            self._get = _fn(gl, "glXGetCurrentContext", ptr)
            handles = (
                _fn(gl, "glXGetCurrentDisplay", ptr)(),
                _fn(gl, "glXGetCurrentDrawable", ctypes.c_ulong)(),
                self._get(),
            )
            self._make = _fn(gl, "glXMakeCurrent", ctypes.c_int, ptr, ctypes.c_ulong, ptr)
        if not all(handles):
            raise PresentError("the window has no WGL or GLX context")
        self._handles = handles

    @property
    def current(self) -> bool:
        return self._get() == self._handles[-1]

    def make_current(self) -> None:
        if not self.current and not self._make(*self._handles):
            raise PresentError("could not make the window's GL context current")

    def swap_interval(self) -> int | None:
        """The interval the driver reports, or None. A driver control panel can still override it."""
        name = "wglGetSwapIntervalEXT" if sys.platform == "win32" else "glXGetSwapIntervalMESA"
        try:
            return int(_load_gl_proc(name, [], ctypes.c_int)())
        except Exception:
            return None


def _fn(lib: Any, name: str, restype: Any, *argtypes: Any) -> Any:
    fn = getattr(lib, name)
    fn.restype = restype
    fn.argtypes = list(argtypes)
    return fn


class WindowContext:
    """The window's moderngl context, made current by ``with``.

    ``with`` on a moderngl context that was attached to an existing window does nothing, and creating
    or releasing any other context changes the current one. The window stays current after the block.
    """

    def __init__(self, ctx: Any, native: _NativeContext) -> None:
        object.__setattr__(self, "_ctx", ctx)
        object.__setattr__(self, "_native", native)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ctx, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._ctx, name, value)

    def __enter__(self) -> WindowContext:
        self._native.make_current()
        return self

    def __exit__(self, *_exc: Any) -> None:
        pass

    def release(self) -> None:
        """Compositors come and go in this context; only the presenter ends it."""


class GlWindowPresenter:
    """An OpenGL window that scales a texture and draws text labels on the GPU.

    Create it before the ``Session`` that uses it and close it after that session. The window stays
    hidden until ``show``, so that it opens on top of the windows of adapters launched meanwhile.
    """

    def __init__(
        self,
        size: tuple[int, int],
        *,
        caption: str = "",
        vsync: bool = True,
        render_label: Callable[[str], Any] | None = None,
    ) -> None:
        import pygame as pg

        self._pg = pg
        # The only way pygame offers to show a hidden display window. Without it, open visibly.
        self._window = getattr(getattr(pg, "Window", None), "from_display_module", None)
        self._render_label = render_label
        self._labels: dict[int, tuple[str, Any]] = {}
        self._fences: deque[int] = deque()
        self._closed = False
        self.frames = 0
        self.readbacks = 0
        self.label_uploads = 0
        self.context: Any = None
        self._ctx: Any = None
        try:
            import moderngl

            pg.display.init()
            for attr, value in (
                (pg.GL_CONTEXT_MAJOR_VERSION, 3),
                (pg.GL_CONTEXT_MINOR_VERSION, 3),
                (pg.GL_CONTEXT_PROFILE_MASK, pg.GL_CONTEXT_PROFILE_CORE),
                (pg.GL_DEPTH_SIZE, 0),
            ):
                pg.display.gl_set_attribute(attr, value)
            self._open_window(size, vsync)
            pg.display.set_caption(caption)
            native = _NativeContext()
            self._ctx = moderngl.create_context(require=330)
            self.context = WindowContext(self._ctx, native)
            self._gl_get_error = _load_gl_proc("glGetError", [], ctypes.c_uint32)
            self.renderer = str(self._ctx.info["GL_RENDERER"])
            # A query that this driver rejects would otherwise be blamed on a later GL call.
            clear_gl_errors(self._gl_get_error)
            self.vsync_requested = bool(vsync)
            self.swap_interval = native.swap_interval()
            self._triangles = moderngl.TRIANGLES
            self._prog = self._ctx.program(vertex_shader=_VERT_SHADER, fragment_shader=_FRAG_SHADER)
            self._prog["u_src"].value = 0
            self._vao = self._ctx.vertex_array(self._prog, [])
            self._gl_fence, self._gl_wait, self._gl_delete = load_sync_procs()
        except BaseException as exc:
            self.close()
            if isinstance(exc, PresentError) or not isinstance(exc, Exception):
                raise
            raise PresentError(f"no OpenGL 3.3 window: {exc}") from exc

    def _open_window(self, size: tuple[int, int], vsync: bool) -> None:
        pg = self._pg
        flags = pg.OPENGL | pg.DOUBLEBUF
        if self._window is not None:
            flags |= pg.HIDDEN
        if vsync:
            try:
                pg.display.set_mode(size, flags, vsync=1)
                return
            except pg.error:
                pass  # Some drivers have no vsync; ``swap_interval`` reports what is in effect.
        pg.display.set_mode(size, flags, vsync=0)

    def show(self) -> None:
        """Show the window (again) in front."""
        if self._window is None:
            return
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            window = self._window()
        window.show()
        window.focus()

    @property
    def size(self) -> tuple[int, int]:
        """Current window size: read per frame, so a resize needs no other handling."""
        return self._pg.display.get_window_size()

    @property
    def queued_frames(self) -> int:
        return len(self._fences)

    def describe(self) -> str:
        interval = "unknown" if self.swap_interval is None else str(self.swap_interval)
        requested = "on" if self.vsync_requested else "off"
        return f"OpenGL window on {self.renderer}, vsync requested {requested}, swap interval {interval}"

    def present(
        self,
        texture: Any,
        labels: Iterable[Label] = (),
        *,
        wait_complete: bool = False,
        capture: bool = False,
    ) -> tuple[dict[str, float], np.ndarray | None]:
        """Scale ``texture`` to the window, draw ``labels``, swap, and bound the frames in flight.

        ``scale_ms`` is the CPU time to submit the drawing and ``present_ms`` that of the buffer swap;
        neither says that the GPU is done. ``gpu_wait_ms`` is the wait for the GPU afterwards: with
        ``wait_complete`` for all work of this frame, otherwise for the frame before it. When the
        picture reaches the screen is not measured. ``capture`` reads the back buffer before the swap.
        """
        picture = None
        with self.context:
            t0 = time.perf_counter_ns()
            width, height = self.size
            if width > 0 and height > 0:
                self._ctx.screen.use()
                self._draw(texture, (0, 0), (width, height), height)
                self._draw_labels(labels, height)
            t1 = time.perf_counter_ns()
            if capture:
                raw = self._ctx.screen.read(viewport=(0, 0, width, height), components=3, alignment=1)
                # moderngl selects a colour attachment, which the window does not have.
                clear_gl_errors(self._gl_get_error)
                self.readbacks += 1
                picture = np.frombuffer(raw, np.uint8).reshape(height, width, 3)[::-1].copy()
            t2 = time.perf_counter_ns()
            self._pg.display.flip()
            t3 = time.perf_counter_ns()
            self._add_fence()
            if not self._wait_fences(0 if wait_complete else MAX_QUEUED_FRAMES, GPU_WAIT_TIMEOUT_MS):
                raise PresentError(f"the GPU did not finish a frame within {GPU_WAIT_TIMEOUT_MS:.0f} ms")
            t4 = time.perf_counter_ns()
        self.frames += 1
        return {
            "scale_ms": (t1 - t0) / 1e6,
            "present_ms": (t3 - t2) / 1e6,
            "gpu_wait_ms": (t4 - t3) / 1e6,
        }, picture

    def _draw(self, texture: Any, pos: tuple[int, int], size: tuple[int, int], win_h: int) -> None:
        origin = (pos[0], win_h - pos[1] - size[1])
        self._ctx.viewport = (*origin, *size)
        texture.use(location=0)
        self._prog["u_src_size"].value = texture.size
        self._prog["u_dst_size"].value = size
        self._prog["u_dst_origin"].value = origin
        self._vao.render(self._triangles, vertices=3)

    def _draw_labels(self, labels: Iterable[Label], win_h: int) -> None:
        for index, (pos, text) in enumerate(labels):
            cached = self._labels.get(index)
            if cached is None or cached[0] != text:
                if self._render_label is None:
                    raise ValueError("this presenter was created without render_label")
                image = self._render_label(text)
                data = self._pg.image.tobytes(image, "RGB")
                if cached is not None:
                    cached[1].release()
                cached = (text, self._ctx.texture(image.get_size(), 3, data=data, alignment=1))
                self._labels[index] = cached
                self.label_uploads += 1
            self._draw(cached[1], pos, cached[1].size, win_h)

    def _add_fence(self) -> None:
        fence = self._gl_fence()
        if not fence:
            raise PresentError("glFenceSync failed")
        self._fences.append(fence)

    def _wait_fences(self, keep: int, timeout_ms: float) -> bool:
        """Wait until at most ``keep`` fences are unfinished. False on timeout or a failed wait."""
        deadline = time.perf_counter_ns() + int(timeout_ms * 1e6)
        while len(self._fences) > keep:
            remaining = max(0, deadline - time.perf_counter_ns())
            status = self._gl_wait(self._fences[0], _GL_SYNC_FLUSH_COMMANDS_BIT, remaining)
            if status not in SYNC_DONE:
                return False
            self._gl_delete(self._fences.popleft())
        return True

    def drain(self, timeout_ms: float = DRAIN_TIMEOUT_MS) -> bool:
        """Wait (bounded) for everything submitted so far, before the objects it uses are deleted."""
        if self._closed:
            return True
        with self.context:
            self._add_fence()
            return self._wait_fences(0, timeout_ms)

    def close(self) -> None:
        """Release this presenter's GL objects and close the window."""
        if self._closed:
            return
        if self.context is not None:
            try:
                self.drain()
                with self.context:
                    while self._fences:
                        self._gl_delete(self._fences.popleft())
                    for _, texture in self._labels.values():
                        texture.release()
                    self._vao.release()
                    self._prog.release()
            except Exception:
                pass  # Also reached from a half-built presenter; closing the window frees the rest.
        self._closed = True
        self._labels.clear()
        if self._ctx is not None:
            self._ctx.release()
            self._ctx = None
        self._pg.display.quit()

    def __enter__(self) -> GlWindowPresenter:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()
