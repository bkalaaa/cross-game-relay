"""Shared GPU surfaces for tests on machines without D3D12: the "shared memory" is a directory of files.

Each texture and each fence is one file, and a handle is a number that names it. ``FileGL`` stands in for
``Win32GLApi``: textures, framebuffers and blits are real OpenGL, signalling a semaphore writes the slot's
textures to their files before the fence value, and waiting on one reads them back. ``FileD3D12Ring``
stands in for ``D3D12SharedRing``. So the host and a producer in another process exchange pixels through
their real ring, producer and session code, and a depth or colour frame that is signalled too early, in
the wrong slot or upside down shows in the picture.

What only hardware can show stays open: D3D12 itself, real handles, GPU queues and image layouts.
"""

from __future__ import annotations

import ctypes
import itertools
import os
import struct
import sys
import time
from pathlib import Path
from typing import Any, Callable, Sequence

if __name__ == "__main__":  # An adapter process, started by its path.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from relay.transport.gpu_win32 import Win32SharedSurfaceChannel

GL_TEXTURE_2D = 0x0DE1
GL_RGBA = 0x1908
GL_RED = 0x1903
GL_UNSIGNED_BYTE = 0x1401
GL_FLOAT = 0x1406
GL_R32F = 0x822E
GL_TEXTURE_MIN_FILTER = 0x2801
GL_NEAREST = 0x2600

_HOST = 1
_CHILD = 2
LUID = "0x00000000_0x00014a3c"


def _file(directory: Path, handle: int) -> Path:
    """The object of a handle. Its lowest hex digit says who owns the handle."""
    return directory / f"{handle >> 4:04x}.bin"


def _log_close(directory: Path, handle: int) -> None:
    with open(directory / "closed.log", "a", encoding="ascii") as log:
        log.write(f"{handle:#x}\n")


def closed_handles(directory: Path) -> list[int]:
    path = directory / "closed.log"
    return [int(line, 16) for line in path.read_text("ascii").split()] if path.is_file() else []


class FileGL:
    """The ``Win32GLApi`` methods over the OpenGL context that is current on this thread."""

    def __init__(self, directory: Path) -> None:
        self._dir = Path(directory)
        self._lib = ctypes.CDLL("libGL.so.1")
        self._names = itertools.count(1)
        self._memory: dict[int, int] = {}  # memory object -> handle
        self._fences: dict[int, int] = {}  # semaphore -> handle
        self._fence_value: dict[int, int] = {}
        self._textures: dict[int, tuple[int, int, int, int]] = {}  # name -> (handle, format, w, h)
        self.calls: list[tuple[Any, ...]] = []

    def __getattr__(self, name: str) -> Callable[..., Any]:
        """Everything that is ordinary OpenGL with plain integer arguments."""
        if not name.startswith("gl"):
            raise AttributeError(name)
        function = getattr(self._lib, name)
        return lambda *args: function(*(int(a) for a in args))

    def _gen(self, name: str, count: int) -> list[int]:
        ids = (ctypes.c_uint32 * count)()
        getattr(self._lib, name)(count, ids)
        return list(ids)

    def _delete(self, name: str, ids: Sequence[int]) -> None:
        getattr(self._lib, name)(len(ids), (ctypes.c_uint32 * len(ids))(*ids))

    def glGenTextures(self, count: int) -> list[int]:
        return self._gen("glGenTextures", count)

    def glGenFramebuffers(self, count: int) -> list[int]:
        return self._gen("glGenFramebuffers", count)

    def glDeleteTextures(self, ids: Sequence[int]) -> None:
        for name in ids:
            self._textures.pop(name, None)
        self._delete("glDeleteTextures", ids)

    def glDeleteFramebuffers(self, ids: Sequence[int]) -> None:
        self._delete("glDeleteFramebuffers", ids)

    def glCreateMemoryObjectsEXT(self, count: int) -> list[int]:
        return [next(self._names) for _ in range(count)]

    def glDeleteMemoryObjectsEXT(self, ids: Sequence[int]) -> None:
        for name in ids:
            self._memory.pop(name, None)

    def glMemoryObjectParameterivEXT(self, memory_obj: int, pname: int, value: int) -> None:
        pass

    def glImportMemoryWin32HandleEXT(self, memory_obj: int, size: int, handle_type: int, handle: int) -> None:
        if not _file(self._dir, handle).is_file():
            raise RuntimeError(f"no such shared object: {handle:#x}")
        self._memory[memory_obj] = handle

    def glTexStorageMem2DEXT(
        self, target: int, levels: int, fmt: int, width: int, height: int, memory_obj: int, offset: int
    ) -> None:
        bound = ctypes.c_int32()
        self._lib.glGetIntegerv(0x8069, ctypes.byref(bound))  # GL_TEXTURE_BINDING_2D
        transfer = (GL_RED, GL_FLOAT) if fmt == GL_R32F else (GL_RGBA, GL_UNSIGNED_BYTE)
        self._lib.glTexImage2D(target, 0, fmt, width, height, 0, *transfer, None)
        self._lib.glTexParameteri(target, GL_TEXTURE_MIN_FILTER, GL_NEAREST)
        self._textures[bound.value] = (self._memory[memory_obj], fmt, width, height)

    def glGenSemaphoresEXT(self, count: int) -> list[int]:
        return [next(self._names) for _ in range(count)]

    def glDeleteSemaphoresEXT(self, ids: Sequence[int]) -> None:
        pass

    def glImportSemaphoreWin32HandleEXT(self, semaphore: int, handle_type: int, handle: int) -> None:
        self._fences[semaphore] = handle

    def glSemaphoreParameterui64vEXT(self, semaphore: int, pname: int, value: int) -> None:
        self._fence_value[semaphore] = value

    def _transfer(self, name: int, *, to_file: bool) -> None:
        handle, fmt, width, height = self._textures[name]
        path = _file(self._dir, handle)
        transfer = (GL_RED, GL_FLOAT) if fmt == GL_R32F else (GL_RGBA, GL_UNSIGNED_BYTE)
        previous = ctypes.c_int32()
        self._lib.glGetIntegerv(0x8069, ctypes.byref(previous))
        self._lib.glBindTexture(GL_TEXTURE_2D, name)
        # Alignment and row length for reading and writing. SDL's window surface leaves others behind.
        for name_and_value in ((0x0D05, 1), (0x0CF5, 1), (0x0D02, 0), (0x0CF2, 0)):
            self._lib.glPixelStorei(*name_and_value)
        if to_file:
            pixels = ctypes.create_string_buffer(width * height * 4)
            self._lib.glGetTexImage(GL_TEXTURE_2D, 0, *transfer, pixels)
            path.write_bytes(pixels.raw)
        else:
            pixels = path.read_bytes()
            if len(pixels) != width * height * 4:  # Otherwise OpenGL reads behind the end.
                raise RuntimeError(f"{path.name} has {len(pixels)} bytes, not those of {width}x{height}")
            self._lib.glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, width, height, *transfer, pixels)
        self._lib.glBindTexture(GL_TEXTURE_2D, previous.value)

    def glWaitSemaphoreEXT(self, semaphore: int, textures: Sequence[int], layouts: Sequence[int]) -> None:
        value = self._fence_value[semaphore]
        if read_fence(self._dir, self._fences[semaphore]) < value:
            raise RuntimeError(f"a GPU wait on fence value {value} would block this test")
        self.calls.append(("wait", value, tuple(textures)))
        for name in textures:
            self._transfer(name, to_file=False)

    def glSignalSemaphoreEXT(self, semaphore: int, textures: Sequence[int], layouts: Sequence[int]) -> None:
        value = self._fence_value[semaphore]
        self.calls.append(("signal", value, tuple(textures)))
        for name in textures:
            self._transfer(name, to_file=True)
        write_fence(self._dir, self._fences[semaphore], value)


def read_fence(directory: Path, handle: int) -> int:
    return struct.unpack("<Q", _file(directory, handle).read_bytes())[0]


def write_fence(directory: Path, handle: int, value: int) -> None:
    fd = os.open(_file(directory, handle), os.O_WRONLY)
    try:
        os.pwrite(fd, struct.pack("<Q", value), 0)
    finally:
        os.close(fd)


class FileD3D12Ring:
    """The ``D3D12SharedRing`` methods that a ``Session`` uses."""

    _numbers = itertools.count(1)

    def __init__(self, directory: Path, width: int, height: int, slot_count: int = 3) -> None:
        self._dir = Path(directory)
        self.width = width
        self.height = height
        self.slot_count = slot_count
        self.adapter_luid = LUID
        self.allocation_size_bytes = max(width * height * 4, 65536)
        self.open_handles: set[int] = set()
        self.slot_handles = [self._create(bytes(width * height * 4)) for _ in range(slot_count)]
        self.fence_handle = self._create(bytes(8))
        self._fence = self.fence_handle
        self.depth_handles: list[int] = []
        self.fence_ready = True

    def _create(self, content: bytes) -> int:
        handle = (next(self._numbers) << 4) | _HOST
        _file(self._dir, handle).write_bytes(content)
        self.open_handles.add(handle)
        return handle

    def _close(self, handle: int) -> None:
        self.open_handles.remove(handle)  # KeyError: closed twice
        _log_close(self._dir, handle)

    def _channel(self, handles: list[int], **kwargs: Any) -> Win32SharedSurfaceChannel:
        return Win32SharedSurfaceChannel(
            width=self.width,
            height=self.height,
            adapter_luid=self.adapter_luid,
            source_handles=list(handles),
            slot_count=self.slot_count,
            allocation_size_bytes=self.allocation_size_bytes,
            stride_bytes=self.width * 4,
            dedicated_allocation=True,
            frame_timeout_ms=100.0,
            dup_fn=lambda handle, pid: (handle >> 4 << 4) | _CHILD,
            close_fn=self._close,
            **kwargs,
        )

    def to_win32_channel(self, surface_id: str, origin: str = "top_left") -> Win32SharedSurfaceChannel:
        return self._channel(
            self.slot_handles, surface_id=surface_id, origin=origin, fence_handle=self.fence_handle
        )

    def create_depth_channel(
        self, surface_id: str, color_surface_id: str, origin: str = "top_left"
    ) -> Win32SharedSurfaceChannel:
        self.depth_handles = [self._create(bytes(self.width * self.height * 4)) for _ in range(self.slot_count)]
        return self._channel(
            self.depth_handles, surface_id=surface_id, origin=origin, color_surface_id=color_surface_id
        )

    def close_depth(self) -> None:
        for handle in self.depth_handles:
            if handle in self.open_handles:
                self._close(handle)
        self.depth_handles = []

    def wait_fence_bounded(self, target_value: int, timeout_ms: float) -> bool:
        deadline = time.monotonic() + timeout_ms / 1000
        while self.fence_ready:
            if read_fence(self._dir, self._fence) >= target_value:
                return True
            if time.monotonic() >= deadline:
                break
            time.sleep(0.001)
        return False

    def close(self) -> None:
        self.close_depth()
        for handle in (*self.slot_handles, self.fence_handle):
            if handle in self.open_handles:
                self._close(handle)


def run_moon(directory: Path) -> None:
    """Run the real Panda3D adapter as if it were on Windows, with its ring over ``directory``."""
    import types

    import moon
    from relay.transport import gpu_win32, win32_gl_interop

    def resolve(*_: Any) -> dict[str, Any]:
        lib = ctypes.CDLL("libGL.so.1")
        names = ("glGetIntegerv", "glIsEnabled", "glDisable", "glEnable", "glBindFramebuffer", "glScissor",
                 "glClearColor", "glClear", "glGetFloatv")
        procs = {name: getattr(lib, name) for name in names}
        procs["glClearColor"].argtypes = [ctypes.c_float] * 4
        return procs

    problem = os.environ.get("RELAY_TEST_DEPTH_PROBLEM", "")

    class Ring(win32_gl_interop.Win32GLSharedRing):
        def __init__(self) -> None:
            super().__init__(FileGL(directory), close_fn=lambda handle: _log_close(directory, handle))

        def import_depth(self, desc: dict[str, Any], close_handles_after_import: bool = True) -> None:
            if problem == "import":
                desc = {**desc, "width": desc["width"] + 1}
            super().import_depth(desc, close_handles_after_import)

    win32_gl_interop.Win32GLSharedRing = Ring  # type: ignore[misc]
    gpu_win32.query_dxgi_primary_adapter_luid = lambda: LUID
    moon.sys = types.SimpleNamespace(**{**vars(moon.sys), "platform": "win32"})  # type: ignore[assignment]
    moon.probe_win32_gl_interop = lambda gsg: (True, {})
    moon._resolve_win32_state_gl_procs = resolve
    moon.main(moon.sys.argv[2:])


if __name__ == "__main__":
    run_moon(Path(sys.argv[1]))
