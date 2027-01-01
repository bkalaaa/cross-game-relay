"""GLSL 330 GPU shader compositor matching CpuRgbCompositor pixel-for-pixel."""

from __future__ import annotations

import ctypes
import ctypes.util
import sys
import time
from typing import Any, Mapping

import numpy as np

from relay.portal.depth import background_from_m
from relay.portal.geometry import H, W, Player, door_view, image_keys, make_grid
from relay.portal.theme import BASEBOARD, EMBLEM, RIB_LINE, RIB_STRIPE, PortalTheme
from relay.portal.transforms import PortalProjector

_VERT_SHADER = """#version 330

void main() {
    // Fullscreen triangle covering [-1, 1] without a vertex buffer.
    vec2 verts[3] = vec2[3](
        vec2(-1.0, -1.0),
        vec2( 3.0, -1.0),
        vec2(-1.0,  3.0)
    );
    gl_Position = vec4(verts[gl_VertexID], 0.0, 1.0);
}
"""

# Mirrors PlaneHits in relay/portal/transforms.py; DoorView.uniforms() fills the geometry uniforms.
_FRAG_SHADER = """#version 330

uniform sampler2D u_tex_active;
uniform sampler2D u_tex_remote;
uniform sampler2D u_tex_depth;
uniform sampler2D u_tex_portal_z;
uniform int u_active_bottom_up;
uniform int u_remote_bottom_up;
uniform int u_has_depth;
uniform int u_depth_bottom_up;
uniform float u_depth_far;  // From here on nothing was drawn, as in depth_without_background().
uniform int u_count_only;
uniform int u_has_portal_z;
uniform float u_depth_epsilon;

uniform vec2 u_res;
uniform float u_focal;
uniform float u_half;
uniform float u_height;
uniform float u_trim_half;
uniform float u_trim_height;
uniform float u_emblem_x;
uniform float u_px;
uniform float u_py;
uniform float u_pz;
uniform float u_cos_yaw;
uniform float u_sin_yaw;
uniform float u_cos_pitch;
uniform float u_sin_pitch;
uniform vec3 u_wall_base;
uniform vec3 u_wall_line;
uniform vec3 u_wall_light;
uniform vec3 u_trim_color;

out vec4 fragColor;

void main() {
    float col = floor(gl_FragCoord.x);
    float row = floor(gl_FragCoord.y);

    float u = (col + 0.5 - u_res.x * 0.5) / u_focal;
    float v = (u_res.y * 0.5 - row - 0.5) / u_focal;

    float level = u_cos_pitch - v * u_sin_pitch;
    float fwd = u_cos_yaw * level - u * u_sin_yaw;
    float dist = u_pz / max(fwd, 1e-9);
    float hit_x = u_px + dist * (u_sin_yaw * level + u * u_cos_yaw);
    float abs_x = abs(hit_x);
    float hit_y = u_py + (u_sin_pitch + v * u_cos_pitch) * dist;

    bool fwd_pos = fwd > 0.0 && u_pz > 0.0;
    bool inside_x = fwd_pos && (abs_x < u_half);
    bool aperture = inside_x && (hit_y >= 0.0) && (hit_y < u_height);
    bool trim = fwd_pos && (abs_x < u_trim_half) && (hit_y >= 0.0) && (hit_y < u_trim_height) && !aperture;
    bool wall = fwd_pos && (hit_y >= 0.0) && ((abs_x > u_half) || (hit_y >= u_height));

    vec2 base_uv = vec2((col + 0.5) / u_res.x, (row + 0.5) / u_res.y);
    vec2 active_uv = vec2(base_uv.x, u_active_bottom_up != 0 ? (1.0 - base_uv.y) : base_uv.y);
    vec2 remote_uv = vec2(base_uv.x, u_remote_bottom_up != 0 ? (1.0 - base_uv.y) : base_uv.y);

    bool has_depth = (u_has_depth != 0);
    bool has_portal_z = (u_has_portal_z != 0);
    float portal_z = has_portal_z ? texture(u_tex_portal_z, base_uv).r : dist;
    vec2 depth_uv = vec2(base_uv.x, u_depth_bottom_up != 0 ? (1.0 - base_uv.y) : base_uv.y);
    float z_local = has_depth ? texture(u_tex_depth, depth_uv).r : 0.0;
    has_depth = has_depth && !(z_local >= u_depth_far);
    bool occl_aperture = has_depth && ((z_local + u_depth_epsilon) < portal_z);
    float wall_z = (has_portal_z && !isinf(portal_z)) ? portal_z : dist;
    bool occl_wall = has_depth && ((z_local + u_depth_epsilon) < wall_z);
    bool occl_trim = has_depth && ((z_local + u_depth_epsilon) < portal_z);

    if (u_count_only != 0) {
        if (!aperture || occl_aperture) {
            discard;
        }
        fragColor = vec4(0.0);
        return;
    }

    vec3 color = (aperture && !occl_aperture)
        ? texture(u_tex_remote, remote_uv).rgb
        : texture(u_tex_active, active_uv).rgb;

    if (wall && !trim && !occl_wall) {
        float ribs = max(abs_x - u_half, hit_y - u_height);
        color = u_wall_base;
        if (mod(ribs, RIB_STRIPE_EVERY) < RIB_STRIPE_WIDTH) {
            color = u_wall_line;
        }
        if ((mod(ribs, RIB_LINE_EVERY) < RIB_LINE_WIDTH) || (abs(hit_y - BASEBOARD_Y) < BASEBOARD_HALF)) {
            color = u_wall_light;
        }
        float emblem = abs(abs_x - u_emblem_x) + abs(hit_y - EMBLEM_Y);
        if ((emblem < EMBLEM_CORE) || (abs(emblem - EMBLEM_RING) < EMBLEM_RING_HALF)) {
            color = u_wall_light;
        }
    }

    if (trim && !occl_trim) {
        color = u_trim_color;
    }

    fragColor = vec4(color, 1.0);
}
"""
_FRAG_SHADER = _FRAG_SHADER.replace(
    "#version 330\n",
    "#version 330\n"
    + "".join(
        f"#define {name} {float(value)!r}\n"
        for name, value in (
            ("RIB_STRIPE_EVERY", RIB_STRIPE.every_m),
            ("RIB_STRIPE_WIDTH", RIB_STRIPE.width_m),
            ("RIB_LINE_EVERY", RIB_LINE.every_m),
            ("RIB_LINE_WIDTH", RIB_LINE.width_m),
            ("BASEBOARD_Y", BASEBOARD.height_m),
            ("BASEBOARD_HALF", BASEBOARD.half_width_m),
            ("EMBLEM_Y", EMBLEM.height_m),
            ("EMBLEM_CORE", EMBLEM.core_m),
            ("EMBLEM_RING", EMBLEM.ring_m),
            ("EMBLEM_RING_HALF", EMBLEM.ring_half_width_m),
        )
    ),
    1,
)


def is_available() -> bool:
    """Return True if moderngl can create a standalone OpenGL 3.3+ context."""
    ctx = None
    try:
        import moderngl

        ctx = moderngl.create_standalone_context(require=330)
        return True
    except Exception:
        return False
    finally:
        if ctx is not None:
            try:
                ctx.release()
            except Exception:
                pass


_GL_TEXTURE_2D = 0x0DE1
_GL_TEXTURE0 = 0x84C0
_GL_TEXTURE_MIN_FILTER = 0x2801
_GL_TEXTURE_MAG_FILTER = 0x2800
_GL_TEXTURE_WRAP_S = 0x2802
_GL_TEXTURE_WRAP_T = 0x2803
_GL_NEAREST = 0x2600
_GL_CLAMP_TO_EDGE = 0x812F
_GL_READ_FRAMEBUFFER = 0x8CA8
_GL_READ_FRAMEBUFFER_BINDING = 0x8CAA
_GL_PACK_ALIGNMENT = 0x0D05
_GL_RGB = 0x1907
_GL_UNSIGNED_BYTE = 0x1401
_GL_RED = 0x1903
_GL_FLOAT = 0x1406
_GL_SAMPLES_PASSED = 0x8914
_GL_QUERY_RESULT = 0x8866
_GL_QUERY_RESULT_AVAILABLE = 0x8867

# A query object is only reused once the GPU is done with the frame that used it (the presenter leaves
# at most one unfinished), so that no driver has a reason to wait for it.
_QUERY_RING = 4


def _load_gl_proc(name: str, argtypes: list[Any], restype: Any = None) -> Any:
    """Resolve an OpenGL entry point on the active context (Win32 or Linux)."""
    if sys.platform == "win32":
        opengl32 = ctypes.windll.opengl32
        get_proc = opengl32.wglGetProcAddress
        get_proc.argtypes = [ctypes.c_char_p]
        get_proc.restype = ctypes.c_void_p
        invalid_ptrs = {0, 1, 2, 3, (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1}
        addr = int(get_proc(name.encode("ascii")) or 0)
        if addr not in invalid_ptrs:
            return ctypes.WINFUNCTYPE(restype, *argtypes)(addr)
        fn = getattr(opengl32, name, None)
        if fn is None:
            raise RuntimeError(f"Required OpenGL entry point not available: {name}")
        fn.argtypes = argtypes
        fn.restype = restype
        return fn

    lib_name = ctypes.util.find_library("GL") or "libGL.so.1"
    libgl = ctypes.CDLL(lib_name)
    fn = getattr(libgl, name, None)
    if fn is None:
        raise RuntimeError(f"Required OpenGL entry point not available: {name}")
    fn.argtypes = argtypes
    fn.restype = restype
    return fn


def _resolve_external_bind_procs() -> tuple[Any, Any, Any]:
    """Resolve glActiveTexture, glBindTexture, and glTexParameteri on the active GL context."""
    gl_active_texture = _load_gl_proc("glActiveTexture", [ctypes.c_uint32])
    gl_bind_texture = _load_gl_proc("glBindTexture", [ctypes.c_uint32, ctypes.c_uint32])
    gl_tex_parameter_i = _load_gl_proc(
        "glTexParameteri", [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int32]
    )
    return gl_active_texture, gl_bind_texture, gl_tex_parameter_i


def _resolve_fbo_read_procs() -> tuple[Any, Any, Any, Any]:
    """Resolve GL entry points used only by debug verification FBO readback."""
    gl_get_integerv = _load_gl_proc(
        "glGetIntegerv", [ctypes.c_uint32, ctypes.POINTER(ctypes.c_int32)]
    )
    gl_bind_framebuffer = _load_gl_proc("glBindFramebuffer", [ctypes.c_uint32, ctypes.c_uint32])
    gl_pixel_store_i = _load_gl_proc("glPixelStorei", [ctypes.c_uint32, ctypes.c_int32])
    gl_read_pixels = _load_gl_proc(
        "glReadPixels",
        [
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ],
    )
    return gl_get_integerv, gl_bind_framebuffer, gl_pixel_store_i, gl_read_pixels


def _resolve_query_procs() -> tuple[Any, ...]:
    """Resolve glGenQueries, glBeginQuery, glEndQuery, glGetQueryObjectuiv and glDeleteQueries."""
    uint, ids = ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)
    return (
        _load_gl_proc("glGenQueries", [ctypes.c_int32, ids]),
        _load_gl_proc("glBeginQuery", [uint, uint]),
        _load_gl_proc("glEndQuery", [uint]),
        _load_gl_proc("glGetQueryObjectuiv", [uint, uint, ids]),
        _load_gl_proc("glDeleteQueries", [ctypes.c_int32, ids]),
    )


def _far_limit(far_m: float | None) -> float:
    """The smallest depth at which nothing was drawn, as a float32; without ``far_m`` none that is finite."""
    return float(np.finfo(np.float32).max if far_m is None else background_from_m(far_m))


class GpuShaderCompositor:
    """OpenGL 3.3 fullscreen-shader compositor replicating geometry.py on the GPU."""

    def __init__(self, width: int = W, height: int = H, context: Any = None) -> None:
        """Use an own standalone context, or the window's ``context`` to present from the GPU.

        In a window's context the composited picture stays on the GPU: ``composite*`` return None and
        ``read_output`` reads it back on demand.
        """
        import moderngl

        self._moderngl = moderngl
        self.width = int(width)
        self.height = int(height)
        self.f, self.u, self.v = make_grid(self.width, self.height)
        self.projector = PortalProjector(self.width, self.height)
        # The doorway colours of each world; a world without an entry gets the neutral ones.
        self.themes: dict[str, PortalTheme] = {}
        self.last_stats: dict[str, Any] = {}
        self._closed = False
        self._keep_on_gpu = context is not None
        self.readbacks = 0  # Every GPU to CPU copy made by this compositor.
        self._external_gl_procs: tuple[Any, Any, Any] | None = None
        self._fbo_read_procs: tuple[Any, Any, Any, Any] | None = None

        # Occlusion queries that count the visible aperture, see _count_visible_on_gpu().
        self._queries: tuple[Any, ...] | None = None
        self._query_at = 0
        self._count_pending = False

        self._ctx: Any = None
        self._prog: Any = None
        self._vao: Any = None
        self._tex_active: Any = None
        self._tex_remote: Any = None
        self._tex_depth: Any = None
        self._tex_portal_z: Any = None
        self._out_tex: Any = None
        self._fbo: Any = None

        try:
            ctx = context if context is not None else moderngl.create_standalone_context(require=330)
            self._ctx = ctx
            if self._keep_on_gpu:
                ctx.__enter__()  # Unlike a new context, the window's may not be current here.
            self._prog = ctx.program(vertex_shader=_VERT_SHADER, fragment_shader=_FRAG_SHADER)
            self._vao = ctx.vertex_array(self._prog, [])

            self._tex_active = ctx.texture((self.width, self.height), 3)
            self._tex_remote = ctx.texture((self.width, self.height), 3)
            self._tex_depth = ctx.texture((self.width, self.height), 1, dtype="f4")
            self._tex_portal_z = ctx.texture((self.width, self.height), 1, dtype="f4")
            for tex in (self._tex_active, self._tex_remote, self._tex_depth, self._tex_portal_z):
                tex.filter = (moderngl.NEAREST, moderngl.NEAREST)
                tex.repeat_x = False
                tex.repeat_y = False

            # RGBA8 attachment is universally color-renderable across GL 3.3 drivers.
            self._out_tex = ctx.texture((self.width, self.height), 4)
            self._out_tex.filter = (moderngl.NEAREST, moderngl.NEAREST)
            self._fbo = ctx.framebuffer(color_attachments=[self._out_tex])

            self._prog["u_tex_active"].value = 0
            self._prog["u_tex_remote"].value = 1
            self._prog["u_tex_depth"].value = 2
            self._prog["u_tex_portal_z"].value = 3
            self._prog["u_res"].value = (float(self.width), float(self.height))
            self._prog["u_focal"].value = float(self.f)
        except BaseException:
            self.close()
            raise

    def normalize_buffer(self, raw: bytes, *, bottom_up: bool = False) -> np.ndarray:
        """View packed RGB8 bytes as (H, W, 3) uint8 without CPU vertical flip."""
        del bottom_up  # Vertical flip is executed in the GPU fragment shader.
        return np.frombuffer(raw, np.uint8).reshape(self.height, self.width, 3)

    def _prepare_upload(self, img: np.ndarray) -> np.ndarray:
        arr = np.asarray(img, dtype=np.uint8)
        expected = (self.height, self.width, 3)
        if arr.shape != expected:
            raise ValueError(f"Expected image shape {expected}, got {arr.shape}")
        if not arr.flags.c_contiguous:
            arr = np.ascontiguousarray(arr)
        return arr

    def _local_depth(self, depth: np.ndarray | None) -> tuple[np.ndarray | None, bool]:
        """Return the array to upload and whether the shader has to read its rows from the bottom up.

        A bottom-up world's depth arrives as an upside-down view. Its memory is uploaded as it is.
        """
        if depth is None:
            return None, False
        bottom_up = depth.ndim == 2 and depth.strides[0] < 0
        return self._prepare_depth_upload(depth[::-1] if bottom_up else depth, "z_local_m"), bottom_up

    def _prepare_depth_upload(self, depth: np.ndarray, name: str) -> np.ndarray:
        arr = np.asarray(depth, dtype=np.float32)
        expected = (self.height, self.width)
        if arr.shape != expected:
            raise ValueError(f"Expected {name} shape {expected}, got {arr.shape}")
        if not arr.flags.c_contiguous:
            arr = np.ascontiguousarray(arr)
        return arr

    def _set_doorway_uniforms(self, p: Player) -> None:
        """Hand the shader the doorway as the player sees it, and the colours of their world."""
        for name, value in door_view(p).uniforms().items():
            self._prog[name].value = float(value)
        theme = self.themes.get(p.world_id, PortalTheme())
        for name, rgb in (
            ("u_wall_base", theme.base),
            ("u_wall_line", theme.line),
            ("u_wall_light", theme.light),
            ("u_trim_color", theme.trim),
        ):
            self._prog[name].value = tuple(c / 255.0 for c in rgb)

    def _count_visible_on_gpu(self) -> None:
        """Queue a count of the pixels that will show the other world, from the picture's own shader.

        An occlusion query counts the pixels that the shader does not discard, so no depth is read back.
        The picture is drawn over this pass afterwards.
        """
        if self._queries is None:
            gen, begin, end, get, delete = _resolve_query_procs()
            ids = (ctypes.c_uint32 * _QUERY_RING)()
            gen(_QUERY_RING, ids)
            self._queries = (list(ids), begin, end, get, delete)
        ids, begin, end, *_ = self._queries
        self._query_at = (self._query_at + 1) % _QUERY_RING
        self._prog["u_count_only"].value = 1
        begin(_GL_SAMPLES_PASSED, ids[self._query_at])
        try:
            self._vao.render(self._moderngl.TRIANGLES, vertices=3)
        finally:
            end(_GL_SAMPLES_PASSED)
            self._prog["u_count_only"].value = 0
        self._count_pending = True

    def _aperture_stats(self, p: Player, has_depth: bool, wait: bool) -> dict[str, Any]:
        """``aperture_px`` of the frame just drawn: the pixels that show the other world.

        Without depth this is geometry. With depth the GPU counts, and a presented frame does not wait for
        it: until ``poll_aperture`` has the count, ``aperture_px`` is that of the doorway without anything
        in front of it, and ``aperture_exact`` is False.
        """
        whole = self.projector.count_aperture(door_view(p))
        exact = not has_depth or whole == 0
        if exact:
            self._count_pending = False
        px = whole
        if not exact and (counted := self._take_count(wait)) is not None:
            px, exact = counted, True
        return {"aperture_px": px, "aperture_frac": px / float(self.width * self.height), "aperture_exact": exact}

    def _take_count(self, wait: bool) -> int | None:
        if not self._count_pending or self._queries is None:
            return None
        ids, _, _, get, _ = self._queries
        value = ctypes.c_uint32(0)
        with self._ctx:
            if not wait:
                get(ids[self._query_at], _GL_QUERY_RESULT_AVAILABLE, ctypes.byref(value))
                if not value.value:
                    return None
            get(ids[self._query_at], _GL_QUERY_RESULT, ctypes.byref(value))
        self._count_pending = False
        return int(value.value)

    def poll_aperture(self) -> bool:
        """Complete ``last_stats`` once the GPU has counted the last frame's pixels. Does not wait."""
        if not self.last_stats.get("aperture_exact", True) and (px := self._take_count(False)) is not None:
            self.last_stats.update(
                aperture_px=px, aperture_frac=px / float(self.width * self.height), aperture_exact=True
            )
        return bool(self.last_stats.get("aperture_exact", True))

    def composite(
        self,
        images: Mapping[int | str, np.ndarray],
        p: Player,
        bottom_up_by_side: Mapping[int | str, bool] | None = None,
        z_local_m: np.ndarray | None = None,
        z_portal_hit_m: np.ndarray | None = None,
        depth_epsilon_m: float = 0.005,
        z_far_m: float | None = None,
    ) -> np.ndarray | None:
        """Run the fullscreen GPU portal shader and return an (H, W, 3) uint8 array."""
        if self._closed:
            raise RuntimeError("GpuShaderCompositor is closed")

        t0 = time.perf_counter_ns()
        active_side, remote_side = image_keys(p, images)

        active_arr = self._prepare_upload(images[active_side])
        remote_arr = self._prepare_upload(images[remote_side])
        depth_arr, depth_bu = self._local_depth(z_local_m)
        has_depth = depth_arr is not None
        depth_far = _far_limit(z_far_m)
        portal_z_arr = (
            self._prepare_depth_upload(z_portal_hit_m, "z_portal_hit_m")
            if has_depth and z_portal_hit_m is not None
            else None
        )

        active_bu = bool(bottom_up_by_side.get(active_side, False)) if bottom_up_by_side else False
        remote_bu = bool(bottom_up_by_side.get(remote_side, False)) if bottom_up_by_side else False

        with self._ctx:
            self._tex_active.write(active_arr, alignment=1)
            self._tex_remote.write(remote_arr, alignment=1)
            if depth_arr is not None:
                self._tex_depth.write(depth_arr, alignment=1)
            if portal_z_arr is not None:
                self._tex_portal_z.write(portal_z_arr, alignment=1)

            self._tex_active.use(location=0)
            self._tex_remote.use(location=1)
            self._tex_depth.use(location=2)
            self._tex_portal_z.use(location=3)

            self._prog["u_active_bottom_up"].value = 1 if active_bu else 0
            self._prog["u_remote_bottom_up"].value = 1 if remote_bu else 0
            self._prog["u_has_depth"].value = 1 if has_depth else 0
            self._prog["u_depth_bottom_up"].value = 1 if depth_bu else 0
            self._prog["u_depth_far"].value = depth_far
            self._prog["u_has_portal_z"].value = 1 if portal_z_arr is not None else 0
            self._prog["u_depth_epsilon"].value = float(depth_epsilon_m)
            self._set_doorway_uniforms(p)

            self._fbo.use()
            self._ctx.viewport = (0, 0, self.width, self.height)
            if has_depth:
                self._count_visible_on_gpu()
            self._vao.render(self._moderngl.TRIANGLES, vertices=3)

            t_submitted = time.perf_counter_ns()
            out = None if self._keep_on_gpu else self._copy_output()
        t_after_gpu = time.perf_counter_ns()

        self.last_stats = {
            **self._aperture_stats(p, has_depth, wait=out is not None),
            "mask_ms": 0.0,
            "copy_blend_ms": 0.0,
            "facade_trim_ms": (t_after_gpu - t0) / 1e6,
            "composite_ms": (t_submitted - t0) / 1e6,
            "readback_ms": (t_after_gpu - t_submitted) / 1e6 if out is not None else 0.0,
        }
        return out

    def composite_external_gl_textures(
        self,
        tex_ids: Mapping[int | str, int],
        p: Player,
        bottom_up_by_side: Mapping[int | str, bool] | None = None,
        cpu_images: Mapping[int | str, np.ndarray] | None = None,
        z_local_m: np.ndarray | None = None,
        z_local_tex: int | None = None,
        z_portal_hit_m: np.ndarray | None = None,
        depth_epsilon_m: float = 0.005,
        z_far_m: float | None = None,
    ) -> np.ndarray | None:
        """Composite external GL texture IDs and/or CPU-uploaded RGB8 arrays (mixed transport).

        ``z_local_tex`` is the active world's depth as an external R32F texture, in the row order of that
        world's colour. It is sampled where it is: nothing is copied or read back.
        """
        if self._closed:
            raise RuntimeError("GpuShaderCompositor is closed")

        t0 = time.perf_counter_ns()
        active_side, remote_side = image_keys(p, tex_ids, cpu_images)

        ext_ids: dict[int | str, int] = {}
        cpu_arrs: dict[int | str, np.ndarray] = {}
        for side, label in ((active_side, "active"), (remote_side, "remote")):
            if side in tex_ids:
                tid = int(tex_ids[side])
                if tid <= 0:
                    raise ValueError(
                        f"External GL texture ID for {label} side {side} must be positive, got {tid}"
                    )
                ext_ids[side] = tid
            elif cpu_images is not None and side in cpu_images:
                cpu_arrs[side] = self._prepare_upload(cpu_images[side])
            else:
                raise KeyError(
                    f"Missing {label} side {side}: provide it in tex_ids or cpu_images"
                )

        depth_arr, depth_bu = self._local_depth(z_local_m)
        if z_local_tex is not None:
            if z_local_m is not None or int(z_local_tex) <= 0:
                raise ValueError("Give the local depth as one array or one positive GL texture ID")
            depth_bu = bool(bottom_up_by_side.get(active_side, False)) if bottom_up_by_side else False
        has_depth = depth_arr is not None or z_local_tex is not None
        depth_far = _far_limit(z_far_m)
        portal_z_arr = (
            self._prepare_depth_upload(z_portal_hit_m, "z_portal_hit_m")
            if has_depth and z_portal_hit_m is not None
            else None
        )

        active_bu = bool(bottom_up_by_side.get(active_side, False)) if bottom_up_by_side else False
        remote_bu = bool(bottom_up_by_side.get(remote_side, False)) if bottom_up_by_side else False

        with self._ctx:
            if active_side in cpu_arrs:
                self._tex_active.write(cpu_arrs[active_side], alignment=1)
            if remote_side in cpu_arrs:
                self._tex_remote.write(cpu_arrs[remote_side], alignment=1)
            if depth_arr is not None:
                self._tex_depth.write(depth_arr, alignment=1)
            if portal_z_arr is not None:
                self._tex_portal_z.write(portal_z_arr, alignment=1)

            gl_active_texture = gl_bind_texture = gl_tex_parameter_i = None
            if ext_ids or z_local_tex is not None:
                if self._external_gl_procs is None:
                    self._external_gl_procs = _resolve_external_bind_procs()
                gl_active_texture, gl_bind_texture, gl_tex_parameter_i = self._external_gl_procs

            bound_external_units: list[int] = []
            try:
                for unit, external, internal_tex in (
                    (0, ext_ids.get(active_side), self._tex_active),
                    (1, ext_ids.get(remote_side), self._tex_remote),
                    (2, z_local_tex, self._tex_depth),
                ):
                    if external is not None:
                        assert gl_active_texture is not None
                        assert gl_bind_texture is not None
                        assert gl_tex_parameter_i is not None
                        gl_active_texture(_GL_TEXTURE0 + unit)
                        gl_bind_texture(_GL_TEXTURE_2D, int(external))
                        gl_tex_parameter_i(_GL_TEXTURE_2D, _GL_TEXTURE_MIN_FILTER, _GL_NEAREST)
                        gl_tex_parameter_i(_GL_TEXTURE_2D, _GL_TEXTURE_MAG_FILTER, _GL_NEAREST)
                        gl_tex_parameter_i(_GL_TEXTURE_2D, _GL_TEXTURE_WRAP_S, _GL_CLAMP_TO_EDGE)
                        gl_tex_parameter_i(_GL_TEXTURE_2D, _GL_TEXTURE_WRAP_T, _GL_CLAMP_TO_EDGE)
                        bound_external_units.append(unit)
                    else:
                        internal_tex.use(location=unit)

                self._tex_portal_z.use(location=3)

                self._prog["u_active_bottom_up"].value = 1 if active_bu else 0
                self._prog["u_remote_bottom_up"].value = 1 if remote_bu else 0
                self._prog["u_has_depth"].value = 1 if has_depth else 0
                self._prog["u_depth_bottom_up"].value = 1 if depth_bu else 0
                self._prog["u_depth_far"].value = depth_far
                self._prog["u_has_portal_z"].value = 1 if portal_z_arr is not None else 0
                self._prog["u_depth_epsilon"].value = float(depth_epsilon_m)
                self._set_doorway_uniforms(p)

                self._fbo.use()
                self._ctx.viewport = (0, 0, self.width, self.height)
                if has_depth:
                    self._count_visible_on_gpu()
                self._vao.render(self._moderngl.TRIANGLES, vertices=3)

                t_submitted = time.perf_counter_ns()
                out = None if self._keep_on_gpu else self._copy_output()
            finally:
                if bound_external_units:
                    assert gl_active_texture is not None
                    assert gl_bind_texture is not None
                    for unit in reversed(bound_external_units):
                        gl_active_texture(_GL_TEXTURE0 + unit)
                        gl_bind_texture(_GL_TEXTURE_2D, 0)
        t_after_gpu = time.perf_counter_ns()

        self.last_stats = {
            **self._aperture_stats(p, has_depth, wait=out is not None),
            "mask_ms": 0.0,
            "copy_blend_ms": 0.0,
            "facade_trim_ms": (t_after_gpu - t0) / 1e6,
            "composite_ms": (t_submitted - t0) / 1e6,
            "readback_ms": (t_after_gpu - t_submitted) / 1e6 if out is not None else 0.0,
        }
        return out

    @property
    def output_texture(self) -> Any:
        """The composited RGBA8 picture; its row 0 is the top row."""
        return self._out_tex

    def read_output(self) -> np.ndarray:
        """Copy the last composited picture to the CPU. This waits until the GPU has drawn it."""
        if self._closed:
            raise RuntimeError("GpuShaderCompositor is closed")
        with self._ctx:
            return self._copy_output()

    def _copy_output(self) -> np.ndarray:
        """``read_output`` for a caller that already made the context current."""
        out = np.empty((self.height, self.width, 3), dtype=np.uint8)
        self._fbo.read_into(out, components=3, alignment=1)
        self.readbacks += 1
        return out

    def read_fbo_rgb(self, fbo_id: int) -> np.ndarray:
        """Read RGB8 pixels from an FBO in this compositor's GL context (debug barcode only)."""
        if self._closed:
            raise RuntimeError("GpuShaderCompositor is closed")
        out = np.empty((self.height, self.width, 3), dtype=np.uint8)
        self._read_fbo(fbo_id, out, _GL_RGB, _GL_UNSIGNED_BYTE)
        return out

    def read_fbo_depth(self, fbo_id: int) -> np.ndarray:
        """Read an R32F colour attachment as (H, W) float32, its row 0 first (verification only)."""
        if self._closed:
            raise RuntimeError("GpuShaderCompositor is closed")
        out = np.empty((self.height, self.width), dtype=np.float32)
        self._read_fbo(fbo_id, out, _GL_RED, _GL_FLOAT)
        return out

    def _read_fbo(self, fbo_id: int, out: np.ndarray, gl_format: int, gl_type: int) -> None:
        with self._ctx:
            if self._fbo_read_procs is None:
                self._fbo_read_procs = _resolve_fbo_read_procs()
            gl_get_integerv, gl_bind_framebuffer, gl_pixel_store_i, gl_read_pixels = (
                self._fbo_read_procs
            )
            prev_read = ctypes.c_int32(0)
            gl_get_integerv(_GL_READ_FRAMEBUFFER_BINDING, ctypes.byref(prev_read))
            prev_align = ctypes.c_int32(4)
            gl_get_integerv(_GL_PACK_ALIGNMENT, ctypes.byref(prev_align))
            try:
                gl_bind_framebuffer(_GL_READ_FRAMEBUFFER, int(fbo_id))
                gl_pixel_store_i(_GL_PACK_ALIGNMENT, 1)
                gl_read_pixels(
                    0,
                    0,
                    self.width,
                    self.height,
                    gl_format,
                    gl_type,
                    out.ctypes.data_as(ctypes.c_void_p),
                )
            finally:
                gl_pixel_store_i(_GL_PACK_ALIGNMENT, prev_align.value)
                gl_bind_framebuffer(_GL_READ_FRAMEBUFFER, prev_read.value)
        self.readbacks += 1

    def composite_with_stats(
        self,
        images: Mapping[int | str, np.ndarray],
        p: Player,
        bottom_up_by_side: Mapping[int | str, bool] | None = None,
        z_local_m: np.ndarray | None = None,
        z_portal_hit_m: np.ndarray | None = None,
        depth_epsilon_m: float = 0.005,
        z_far_m: float | None = None,
    ) -> tuple[np.ndarray | None, dict[str, Any]]:
        """Composite on the GPU and return (image, stage_stats)."""
        out = self.composite(
            images,
            p,
            bottom_up_by_side=bottom_up_by_side,
            z_local_m=z_local_m,
            z_portal_hit_m=z_portal_hit_m,
            depth_epsilon_m=depth_epsilon_m,
            z_far_m=z_far_m,
        )
        return out, dict(self.last_stats)

    def to_surface(self, out: np.ndarray) -> Any:
        """Convert an (H, W, 3) uint8 array into a pygame RGB Surface."""
        import pygame as pg

        return pg.image.frombuffer(out.tobytes(), (self.width, self.height), "RGB")

    def close(self) -> None:
        """Release all GL objects and the standalone context (a window's context stays open)."""
        if self._closed:
            return
        self._closed = True
        gl_attrs = (
            "_vao",
            "_prog",
            "_fbo",
            "_out_tex",
            "_tex_active",
            "_tex_remote",
            "_tex_depth",
            "_tex_portal_z",
        )
        ctx = self._ctx
        if ctx is not None:
            try:
                with ctx:
                    if self._queries is not None:
                        ids, *_, delete = self._queries
                        delete(_QUERY_RING, (ctypes.c_uint32 * _QUERY_RING)(*ids))
                        self._queries = None
                    for attr in gl_attrs:
                        obj = getattr(self, attr, None)
                        if obj is not None:
                            try:
                                obj.release()
                            except Exception:
                                pass
                            setattr(self, attr, None)
            finally:
                self._ctx = None
                try:
                    ctx.release()
                except Exception:
                    pass
        else:
            for attr in gl_attrs:
                obj = getattr(self, attr, None)
                if obj is not None:
                    try:
                        obj.release()
                    except Exception:
                        pass
                    setattr(self, attr, None)

    def __enter__(self) -> GpuShaderCompositor:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
