"""Pure-ctypes GL_EXT_memory_object_win32 and GL_EXT_semaphore_win32 import/sync helper."""

from __future__ import annotations

import ctypes
import sys
from typing import Any, Callable, Sequence

from relay.transport.handles import close_win32_handle
from relay.transport.ring import SharedSurfaceDesc

# OpenGL external memory/semaphore & core constants
GL_HANDLE_TYPE_OPAQUE_WIN32_EXT = 0x9587
GL_HANDLE_TYPE_D3D12_RESOURCE_EXT = 0x958A
GL_HANDLE_TYPE_D3D12_FENCE_EXT = 0x9594
GL_D3D12_FENCE_VALUE_EXT = 0x9595
GL_DEDICATED_MEMORY_OBJECT_EXT = 0x9581
GL_LAYOUT_GENERAL_EXT = 0x958D
GL_LAYOUT_SHADER_READ_ONLY_EXT = 0x958E

GL_RGBA8 = 0x8058
GL_R32F = 0x822E
GL_TEXTURE_2D = 0x0DE1
GL_READ_FRAMEBUFFER = 0x8CA8
GL_DRAW_FRAMEBUFFER = 0x8CA9
GL_COLOR_ATTACHMENT0 = 0x8CE0
GL_COLOR_BUFFER_BIT = 0x00004000
GL_NEAREST = 0x2600


def _parse_win32_handle(value: int | str | None) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"Invalid Win32 NT handle value: {value!r}")
    if isinstance(value, int):
        handle = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("Win32 NT handle string must be non-empty")
        handle = int(text, 0)
    else:
        raise ValueError(f"Unsupported Win32 NT handle type: {type(value).__name__}")
    if handle <= 0:
        raise ValueError(f"Win32 NT handle must be positive, got {handle!r}")
    return handle


def _resolve_gl_proc(name: str, restype: Any, argtypes: list[Any]) -> Any:
    opengl32 = ctypes.windll.opengl32
    get_proc = opengl32.wglGetProcAddress
    get_proc.argtypes = [ctypes.c_char_p]
    get_proc.restype = ctypes.c_void_p

    invalid_ptrs = {0, 1, 2, 3, (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1}
    addr = int(get_proc(name.encode("ascii")) or 0)
    if addr not in invalid_ptrs:
        proto = ctypes.WINFUNCTYPE(restype, *argtypes)
        return proto(addr)

    fallback = getattr(opengl32, name, None)
    if fallback is None:
        raise RuntimeError(f"Required OpenGL entry point not available: {name}")
    fallback.argtypes = argtypes
    fallback.restype = restype
    return fallback


class Win32GLApi:
    """Thin ctypes wrapper resolving Win32 GL external-object and core entry points."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Win32GLApi requires Windows")

        c_uint_p = ctypes.POINTER(ctypes.c_uint32)
        c_int_p = ctypes.POINTER(ctypes.c_int32)
        c_u64_p = ctypes.POINTER(ctypes.c_uint64)

        self._glCreateMemoryObjectsEXT = _resolve_gl_proc(
            "glCreateMemoryObjectsEXT", None, [ctypes.c_int32, c_uint_p]
        )
        self._glDeleteMemoryObjectsEXT = _resolve_gl_proc(
            "glDeleteMemoryObjectsEXT", None, [ctypes.c_int32, c_uint_p]
        )
        self._glMemoryObjectParameterivEXT = _resolve_gl_proc(
            "glMemoryObjectParameterivEXT", None, [ctypes.c_uint32, ctypes.c_uint32, c_int_p]
        )
        self._glImportMemoryWin32HandleEXT = _resolve_gl_proc(
            "glImportMemoryWin32HandleEXT",
            None,
            [ctypes.c_uint32, ctypes.c_uint64, ctypes.c_uint32, ctypes.c_void_p],
        )
        self._glTexStorageMem2DEXT = _resolve_gl_proc(
            "glTexStorageMem2DEXT",
            None,
            [
                ctypes.c_uint32,
                ctypes.c_int32,
                ctypes.c_uint32,
                ctypes.c_int32,
                ctypes.c_int32,
                ctypes.c_uint32,
                ctypes.c_uint64,
            ],
        )

        self._glGenSemaphoresEXT = _resolve_gl_proc(
            "glGenSemaphoresEXT", None, [ctypes.c_int32, c_uint_p]
        )
        self._glDeleteSemaphoresEXT = _resolve_gl_proc(
            "glDeleteSemaphoresEXT", None, [ctypes.c_int32, c_uint_p]
        )
        self._glSemaphoreParameterui64vEXT = _resolve_gl_proc(
            "glSemaphoreParameterui64vEXT", None, [ctypes.c_uint32, ctypes.c_uint32, c_u64_p]
        )
        self._glImportSemaphoreWin32HandleEXT = _resolve_gl_proc(
            "glImportSemaphoreWin32HandleEXT",
            None,
            [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p],
        )
        self._glWaitSemaphoreEXT = _resolve_gl_proc(
            "glWaitSemaphoreEXT",
            None,
            [
                ctypes.c_uint32,
                ctypes.c_uint32,
                c_uint_p,
                ctypes.c_uint32,
                c_uint_p,
                c_uint_p,
            ],
        )
        self._glSignalSemaphoreEXT = _resolve_gl_proc(
            "glSignalSemaphoreEXT",
            None,
            [
                ctypes.c_uint32,
                ctypes.c_uint32,
                c_uint_p,
                ctypes.c_uint32,
                c_uint_p,
                c_uint_p,
            ],
        )

        self._glGenTextures = _resolve_gl_proc("glGenTextures", None, [ctypes.c_int32, c_uint_p])
        self._glDeleteTextures = _resolve_gl_proc("glDeleteTextures", None, [ctypes.c_int32, c_uint_p])
        self._glBindTexture = _resolve_gl_proc(
            "glBindTexture", None, [ctypes.c_uint32, ctypes.c_uint32]
        )
        self._glGenFramebuffers = _resolve_gl_proc(
            "glGenFramebuffers", None, [ctypes.c_int32, c_uint_p]
        )
        self._glDeleteFramebuffers = _resolve_gl_proc(
            "glDeleteFramebuffers", None, [ctypes.c_int32, c_uint_p]
        )
        self._glBindFramebuffer = _resolve_gl_proc(
            "glBindFramebuffer", None, [ctypes.c_uint32, ctypes.c_uint32]
        )
        self._glFramebufferTexture2D = _resolve_gl_proc(
            "glFramebufferTexture2D",
            None,
            [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int32],
        )
        self._glBlitFramebuffer = _resolve_gl_proc(
            "glBlitFramebuffer",
            None,
            [
                ctypes.c_int32,
                ctypes.c_int32,
                ctypes.c_int32,
                ctypes.c_int32,
                ctypes.c_int32,
                ctypes.c_int32,
                ctypes.c_int32,
                ctypes.c_int32,
                ctypes.c_uint32,
                ctypes.c_uint32,
            ],
        )
        self._glFlush = _resolve_gl_proc("glFlush", None, [])
        self._glGetError = _resolve_gl_proc("glGetError", ctypes.c_uint32, [])

    def glCreateMemoryObjectsEXT(self, count: int) -> list[int]:
        arr = (ctypes.c_uint32 * int(count))()
        self._glCreateMemoryObjectsEXT(int(count), arr)
        return [int(v) for v in arr]

    def glDeleteMemoryObjectsEXT(self, ids: Sequence[int]) -> None:
        if not ids:
            return
        arr = (ctypes.c_uint32 * len(ids))(*[int(v) for v in ids])
        self._glDeleteMemoryObjectsEXT(len(ids), arr)

    def glMemoryObjectParameterivEXT(self, memory_obj: int, pname: int, value: int) -> None:
        val = ctypes.c_int32(int(value))
        self._glMemoryObjectParameterivEXT(int(memory_obj), int(pname), ctypes.byref(val))

    def glImportMemoryWin32HandleEXT(
        self, memory_obj: int, size: int, handle_type: int, handle: int
    ) -> None:
        self._glImportMemoryWin32HandleEXT(
            int(memory_obj),
            int(size),
            int(handle_type),
            ctypes.c_void_p(int(handle)),
        )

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
        self._glTexStorageMem2DEXT(
            int(target),
            int(levels),
            int(internal_format),
            int(width),
            int(height),
            int(memory_obj),
            int(offset),
        )

    def glGenSemaphoresEXT(self, count: int) -> list[int]:
        arr = (ctypes.c_uint32 * int(count))()
        self._glGenSemaphoresEXT(int(count), arr)
        return [int(v) for v in arr]

    def glDeleteSemaphoresEXT(self, ids: Sequence[int]) -> None:
        if not ids:
            return
        arr = (ctypes.c_uint32 * len(ids))(*[int(v) for v in ids])
        self._glDeleteSemaphoresEXT(len(ids), arr)

    def glSemaphoreParameterui64vEXT(self, semaphore: int, pname: int, value: int) -> None:
        val = ctypes.c_uint64(int(value))
        self._glSemaphoreParameterui64vEXT(int(semaphore), int(pname), ctypes.byref(val))

    def glImportSemaphoreWin32HandleEXT(
        self, semaphore: int, handle_type: int, handle: int
    ) -> None:
        self._glImportSemaphoreWin32HandleEXT(
            int(semaphore),
            int(handle_type),
            ctypes.c_void_p(int(handle)),
        )

    def glWaitSemaphoreEXT(
        self, semaphore: int, textures: Sequence[int], src_layouts: Sequence[int]
    ) -> None:
        n = len(textures)
        tex_arr = (ctypes.c_uint32 * n)(*[int(t) for t in textures]) if n else None
        lay_arr = (ctypes.c_uint32 * n)(*[int(lay) for lay in src_layouts]) if n else None
        self._glWaitSemaphoreEXT(int(semaphore), 0, None, n, tex_arr, lay_arr)

    def glSignalSemaphoreEXT(
        self, semaphore: int, textures: Sequence[int], dst_layouts: Sequence[int]
    ) -> None:
        n = len(textures)
        tex_arr = (ctypes.c_uint32 * n)(*[int(t) for t in textures]) if n else None
        lay_arr = (ctypes.c_uint32 * n)(*[int(lay) for lay in dst_layouts]) if n else None
        self._glSignalSemaphoreEXT(int(semaphore), 0, None, n, tex_arr, lay_arr)

    def glGenTextures(self, count: int) -> list[int]:
        arr = (ctypes.c_uint32 * int(count))()
        self._glGenTextures(int(count), arr)
        return [int(v) for v in arr]

    def glDeleteTextures(self, ids: Sequence[int]) -> None:
        if not ids:
            return
        arr = (ctypes.c_uint32 * len(ids))(*[int(v) for v in ids])
        self._glDeleteTextures(len(ids), arr)

    def glBindTexture(self, target: int, texture: int) -> None:
        self._glBindTexture(int(target), int(texture))

    def glGenFramebuffers(self, count: int) -> list[int]:
        arr = (ctypes.c_uint32 * int(count))()
        self._glGenFramebuffers(int(count), arr)
        return [int(v) for v in arr]

    def glDeleteFramebuffers(self, ids: Sequence[int]) -> None:
        if not ids:
            return
        arr = (ctypes.c_uint32 * len(ids))(*[int(v) for v in ids])
        self._glDeleteFramebuffers(len(ids), arr)

    def glBindFramebuffer(self, target: int, framebuffer: int) -> None:
        self._glBindFramebuffer(int(target), int(framebuffer))

    def glFramebufferTexture2D(
        self, target: int, attachment: int, textarget: int, texture: int, level: int
    ) -> None:
        self._glFramebufferTexture2D(
            int(target), int(attachment), int(textarget), int(texture), int(level)
        )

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
        self._glBlitFramebuffer(
            int(src_x0),
            int(src_y0),
            int(src_x1),
            int(src_y1),
            int(dst_x0),
            int(dst_y0),
            int(dst_x1),
            int(dst_y1),
            int(mask),
            int(filt),
        )

    def glFlush(self) -> None:
        self._glFlush()

    def glGetError(self) -> int:
        return int(self._glGetError())


def clear_gl_errors(get_error: Callable[[], int], limit: int = 16) -> list[int]:
    """Read and return pending GL errors, so that later ones can be told apart from them.

    Bounded, because without a current context some drivers report an error on every call.
    """
    errors: list[int] = []
    while len(errors) < limit and (err := int(get_error())):
        errors.append(err)
    return errors


class _Plane:
    """The GL objects of one plane of the ring, by slot."""

    def __init__(self) -> None:
        self.memory_objects: list[int] = []
        self.textures: list[int] = []
        self.fbos: list[int] = []


class Win32GLSharedRing:
    """OpenGL importer/synchronizer for a host-allocated D3D12 shared texture ring."""

    def __init__(
        self,
        gl_api: Any | None = None,
        *,
        close_fn: Callable[[int], None] | None = None,
    ) -> None:
        if gl_api is None:
            if sys.platform != "win32":
                raise RuntimeError("Win32GLSharedRing requires Windows or an injected gl_api")
            gl_api = Win32GLApi()

        self._gl: Any = gl_api
        self._close_fn: Callable[[int], None] = close_fn or close_win32_handle

        self.color = _Plane()
        self.depth = _Plane()  # Empty unless import_depth() was called.
        self._depth_source_fbo = 0  # Made by blit_depth_from_texture().
        self.semaphore: int = 0
        self.width: int = 0
        self.height: int = 0
        self.slot_count: int = 0
        self.allocation_size_bytes: int = 0
        self.dedicated_allocation: bool = False
        self._imported: bool = False
        self._closed: bool = False

    @property
    def textures(self) -> list[int]:
        return self.color.textures

    @property
    def fbos(self) -> list[int]:
        return self.color.fbos

    @property
    def memory_objects(self) -> list[int]:
        return self.color.memory_objects

    def _check_gl_error(self, op: str) -> None:
        err = int(self._gl.glGetError())
        if err != 0:
            raise RuntimeError(f"OpenGL error 0x{err:04X} during {op}")

    def _require_ready(self, slot: int) -> None:
        if self._closed:
            raise RuntimeError("Win32GLSharedRing is closed")
        if not self._imported:
            raise RuntimeError("Win32GLSharedRing has not imported a surface_init ring yet")
        if isinstance(slot, bool) or not isinstance(slot, int) or slot < 0 or slot >= self.slot_count:
            raise IndexError(f"Slot index {slot!r} out of range 0..{self.slot_count - 1}")

    def import_from_surface_init(
        self,
        desc_dict: dict[str, Any],
        close_handles_after_import: bool = True,
    ) -> None:
        """Import shared D3D12 texture slots and fence from a Section 4.2 surface_init dict."""
        if self._closed:
            raise RuntimeError("Win32GLSharedRing is closed")
        if self._imported:
            raise RuntimeError("Win32GLSharedRing has already imported a surface_init ring")

        desc = SharedSurfaceDesc.from_wire(desc_dict)
        if desc.transport != "gpu_win32_nt":
            raise ValueError(f"Expected transport 'gpu_win32_nt', got {desc.transport!r}")
        if desc.sync_kind != "d3d12_fence":
            raise ValueError(f"Expected sync_kind 'd3d12_fence', got {desc.sync_kind!r}")
        if desc.format != "R8G8B8A8_UNORM":
            raise ValueError(
                f"Expected format 'R8G8B8A8_UNORM' for GL_RGBA8 import, got {desc.format!r}"
            )

        ordered_slots = sorted(desc.slots, key=lambda entry: entry.slot)
        slot_handles = [_parse_win32_handle(entry.handle) for entry in ordered_slots]
        fence_handle = _parse_win32_handle(desc.sync.get("fence_handle"))

        self.width = desc.width
        self.height = desc.height
        self.slot_count = desc.slot_count
        self.allocation_size_bytes = desc.allocation_size_bytes
        self.dedicated_allocation = desc.dedicated_allocation

        unclosed_handles: list[int] = list(slot_handles) + [fence_handle]
        try:
            earlier = clear_gl_errors(self._gl.glGetError)
            if earlier:
                codes = ", ".join(f"0x{err:04X}" for err in earlier)
                print(f"[relay] OpenGL errors from before the import: {codes}", file=sys.stderr)
            self._import_slots(desc, GL_RGBA8, self.color, close_handles_after_import, unclosed_handles)

            sem = int(self._gl.glGenSemaphoresEXT(1)[0])
            self.semaphore = sem
            self._gl.glImportSemaphoreWin32HandleEXT(
                sem, GL_HANDLE_TYPE_D3D12_FENCE_EXT, fence_handle
            )
            self._check_gl_error("glImportSemaphoreWin32HandleEXT")
            if close_handles_after_import:
                self._close_fn(fence_handle)
                unclosed_handles.remove(fence_handle)

            self._imported = True
        except BaseException:
            if close_handles_after_import:
                for handle in unclosed_handles:
                    try:
                        self._close_fn(handle)
                    except Exception:
                        pass
            self.close()
            raise

    def _import_slots(
        self,
        desc: SharedSurfaceDesc,
        internal_format: int,
        into: _Plane,
        close_handles_after_import: bool,
        unclosed: list[int],
    ) -> None:
        for entry in sorted(desc.slots, key=lambda slot: slot.slot):
            handle = _parse_win32_handle(entry.handle)
            mem = int(self._gl.glCreateMemoryObjectsEXT(1)[0])
            into.memory_objects.append(mem)
            if desc.dedicated_allocation:
                self._gl.glMemoryObjectParameterivEXT(mem, GL_DEDICATED_MEMORY_OBJECT_EXT, 1)
            self._gl.glImportMemoryWin32HandleEXT(
                mem,
                desc.allocation_size_bytes,
                GL_HANDLE_TYPE_D3D12_RESOURCE_EXT,
                handle,
            )
            self._check_gl_error(f"glImportMemoryWin32HandleEXT(slot={entry.slot})")

            tex = int(self._gl.glGenTextures(1)[0])
            into.textures.append(tex)
            self._gl.glBindTexture(GL_TEXTURE_2D, tex)
            self._gl.glTexStorageMem2DEXT(
                GL_TEXTURE_2D,
                1,
                internal_format,
                desc.width,
                desc.height,
                mem,
                entry.offset_bytes,
            )
            self._check_gl_error(f"glTexStorageMem2DEXT(slot={entry.slot})")
            self._gl.glBindTexture(GL_TEXTURE_2D, 0)

            fbo = int(self._gl.glGenFramebuffers(1)[0])
            into.fbos.append(fbo)
            self._gl.glBindFramebuffer(GL_DRAW_FRAMEBUFFER, fbo)
            self._gl.glFramebufferTexture2D(
                GL_DRAW_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, tex, 0
            )
            self._gl.glBindFramebuffer(GL_DRAW_FRAMEBUFFER, 0)

            if close_handles_after_import:
                self._close_fn(handle)
                unclosed.remove(handle)

    def import_depth(self, desc_dict: dict[str, Any], close_handles_after_import: bool = True) -> None:
        """Import the depth plane of the colour ring imported before. It has no fence of its own.

        From then on, waits and signals cover both textures of a slot. If this fails, the colour ring
        stays usable.
        """
        self._require_ready(0)
        if self.depth.textures:
            raise RuntimeError("Win32GLSharedRing has already imported a depth plane")
        desc = SharedSurfaceDesc.from_wire(desc_dict)
        if desc.plane != "depth":
            raise ValueError(f"Expected a depth surface, got plane {desc.plane!r}")
        unclosed = [_parse_win32_handle(entry.handle) for entry in desc.slots]
        try:
            if (desc.width, desc.height, desc.slot_count) != (self.width, self.height, self.slot_count):
                raise ValueError(
                    f"Depth surface of {desc.width}x{desc.height} with {desc.slot_count} slots does not "
                    f"match its colour surface of {self.width}x{self.height} with {self.slot_count}"
                )
            clear_gl_errors(self._gl.glGetError)
            self._import_slots(desc, GL_R32F, self.depth, close_handles_after_import, unclosed)
        except BaseException:
            if close_handles_after_import:
                for handle in unclosed:
                    try:
                        self._close_fn(handle)
                    except Exception:
                        pass
            self.close_depth()
            raise

    def close_depth(self) -> None:
        """Idempotently delete the depth plane alone."""
        self._delete_plane(self.depth)
        if self._depth_source_fbo:
            self._gl.glDeleteFramebuffers([self._depth_source_fbo])
            self._depth_source_fbo = 0

    def _delete_plane(self, plane: _Plane) -> None:
        if plane.fbos:
            self._gl.glDeleteFramebuffers(list(plane.fbos))
            plane.fbos.clear()
        if plane.textures:
            self._gl.glDeleteTextures(list(plane.textures))
            plane.textures.clear()
        if plane.memory_objects:
            self._gl.glDeleteMemoryObjectsEXT(list(plane.memory_objects))
            plane.memory_objects.clear()

    def _slot_textures(self, slot: int) -> list[int]:
        return [plane.textures[slot] for plane in (self.color, self.depth) if plane.textures]

    def wait_slot(
        self,
        slot: int,
        fence_value: int,
        src_layout: int = GL_LAYOUT_GENERAL_EXT,
    ) -> None:
        """Issue a GPU-side wait on the shared D3D12 fence before touching slot."""
        self._require_ready(slot)
        if isinstance(fence_value, bool) or not isinstance(fence_value, int) or fence_value < 0:
            raise ValueError(f"fence_value must be a non-negative integer, got {fence_value!r}")
        self._gl.glSemaphoreParameterui64vEXT(
            self.semaphore, GL_D3D12_FENCE_VALUE_EXT, fence_value
        )
        textures = self._slot_textures(slot)
        self._gl.glWaitSemaphoreEXT(self.semaphore, textures, [int(src_layout)] * len(textures))

    def blit_from_fbo(self, src_fbo: int, slot: int, width: int, height: int) -> None:
        """Execute 1 VRAM-to-VRAM glBlitFramebuffer copy from src_fbo into ring slot."""
        self._require_ready(slot)
        self._blit(src_fbo, self.fbos[slot], width, height)

    def blit_depth_from_texture(self, src_texture: int, slot: int, width: int, height: int) -> None:
        """Blit linear metres from an R32F colour texture into the slot's depth texture."""
        self._require_ready(slot)
        if not self.depth.fbos:
            raise RuntimeError("Win32GLSharedRing has no depth plane")
        if not self._depth_source_fbo:
            self._depth_source_fbo = int(self._gl.glGenFramebuffers(1)[0])
        self._gl.glBindFramebuffer(GL_DRAW_FRAMEBUFFER, self._depth_source_fbo)
        self._gl.glFramebufferTexture2D(
            GL_DRAW_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, int(src_texture), 0
        )
        self._blit(self._depth_source_fbo, self.depth.fbos[slot], width, height)

    def _blit(self, src_fbo: int, dst_fbo: int, width: int, height: int) -> None:
        w = int(width)
        h = int(height)
        if w < 1 or h < 1:
            raise ValueError(f"Invalid blit dimensions: {w}x{h}")
        self._gl.glBindFramebuffer(GL_READ_FRAMEBUFFER, int(src_fbo))
        self._gl.glBindFramebuffer(GL_DRAW_FRAMEBUFFER, dst_fbo)
        self._gl.glBlitFramebuffer(0, 0, w, h, 0, 0, w, h, GL_COLOR_BUFFER_BIT, GL_NEAREST)
        self._gl.glBindFramebuffer(GL_READ_FRAMEBUFFER, 0)
        self._gl.glBindFramebuffer(GL_DRAW_FRAMEBUFFER, 0)

    def signal_slot_and_flush(
        self,
        slot: int,
        fence_value: int,
        dst_layout: int = GL_LAYOUT_GENERAL_EXT,
    ) -> None:
        """Signal the shared D3D12 fence and mandatorily call glFlush() (Section 4.4)."""
        self._require_ready(slot)
        if isinstance(fence_value, bool) or not isinstance(fence_value, int) or fence_value < 0:
            raise ValueError(f"fence_value must be a non-negative integer, got {fence_value!r}")
        self._gl.glSemaphoreParameterui64vEXT(
            self.semaphore, GL_D3D12_FENCE_VALUE_EXT, fence_value
        )
        textures = self._slot_textures(slot)
        self._gl.glSignalSemaphoreEXT(self.semaphore, textures, [int(dst_layout)] * len(textures))
        self._gl.glFlush()

    def close(self) -> None:
        """Idempotently delete imported FBOs, textures, memory objects, and semaphore."""
        if self._closed:
            return
        self._closed = True

        self.close_depth()
        self._delete_plane(self.color)
        if self.semaphore:
            self._gl.glDeleteSemaphoresEXT([self.semaphore])
            self.semaphore = 0
        self._imported = False

    def __enter__(self) -> Win32GLSharedRing:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


__all__ = [
    "clear_gl_errors",
    "GL_HANDLE_TYPE_OPAQUE_WIN32_EXT",
    "GL_HANDLE_TYPE_D3D12_RESOURCE_EXT",
    "GL_HANDLE_TYPE_D3D12_FENCE_EXT",
    "GL_D3D12_FENCE_VALUE_EXT",
    "GL_DEDICATED_MEMORY_OBJECT_EXT",
    "GL_LAYOUT_GENERAL_EXT",
    "GL_LAYOUT_SHADER_READ_ONLY_EXT",
    "GL_RGBA8",
    "GL_TEXTURE_2D",
    "GL_READ_FRAMEBUFFER",
    "GL_DRAW_FRAMEBUFFER",
    "GL_COLOR_ATTACHMENT0",
    "GL_COLOR_BUFFER_BIT",
    "GL_NEAREST",
    "Win32GLApi",
    "Win32GLSharedRing",
]
