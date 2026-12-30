"""GLSL 330 GPU shader compositor matching CpuRgbCompositor pixel-for-pixel."""

from __future__ import annotations

import math
import time
from typing import Any

import numpy as np

from relay.portal.geometry import HALF, H, W, Player, count_aperture_pixels, make_grid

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

_FRAG_SHADER = """#version 330

uniform sampler2D u_tex_active;
uniform sampler2D u_tex_remote;
uniform int u_active_bottom_up;
uniform int u_remote_bottom_up;

uniform vec2 u_res;
uniform float u_focal;
uniform float u_half;
uniform float u_px;
uniform float u_pz;
uniform float u_cos_yaw;
uniform float u_sin_yaw;
uniform int u_side;

out vec4 fragColor;

void main() {
    float col = floor(gl_FragCoord.x);
    float row = floor(gl_FragCoord.y);

    float u = (col + 0.5 - u_res.x * 0.5) / u_focal;
    float v = (u_res.y * 0.5 - row - 0.5) / u_focal;

    float fwd = u_cos_yaw - u * u_sin_yaw;
    float dist = u_pz / max(fwd, 1e-9);
    float hit_x = u_px + dist * (u_sin_yaw + u * u_cos_yaw);
    float abs_x = abs(hit_x);
    float hit_y = 1.6 + v * dist;

    bool fwd_pos = fwd > 0.0;
    bool inside_x = fwd_pos && (abs_x < u_half);
    bool aperture = inside_x && (hit_y >= 0.0) && (hit_y < 3.5);
    bool trim = fwd_pos && (abs_x < (u_half + 0.12)) && (hit_y >= 0.0) && (hit_y < 3.62) && !aperture;
    bool wall = fwd_pos && (hit_y >= 0.0) && ((abs_x > u_half) || (hit_y >= 3.5));

    vec2 base_uv = vec2((col + 0.5) / u_res.x, (row + 0.5) / u_res.y);
    vec2 active_uv = vec2(base_uv.x, u_active_bottom_up != 0 ? (1.0 - base_uv.y) : base_uv.y);
    vec2 remote_uv = vec2(base_uv.x, u_remote_bottom_up != 0 ? (1.0 - base_uv.y) : base_uv.y);

    vec3 color = aperture
        ? texture(u_tex_remote, remote_uv).rgb
        : texture(u_tex_active, active_uv).rgb;

    if (wall) {
        float ribs = max(abs_x - u_half, hit_y - 3.5);
        vec3 base_c = (u_side == 0)
            ? vec3(79.0, 32.0, 49.0) / 255.0
            : vec3(19.0, 24.0, 67.0) / 255.0;
        vec3 line_c = (u_side == 0)
            ? vec3(126.0, 50.0, 49.0) / 255.0
            : vec3(37.0, 45.0, 106.0) / 255.0;
        vec3 light_c = (u_side == 0)
            ? vec3(251.0, 156.0, 78.0) / 255.0
            : vec3(80.0, 151.0, 215.0) / 255.0;

        color = base_c;
        if (mod(ribs, 0.46) < 0.22) {
            color = line_c;
        }
        if ((mod(ribs, 0.92) < 0.023) || (abs(hit_y - 0.14) < 0.018)) {
            color = light_c;
        }
        float emblem = abs(abs_x - 2.52) + abs(hit_y - 1.72);
        if ((emblem < 0.14) || (abs(emblem - 0.34) < 0.027)) {
            color = light_c;
        }
    }

    if (trim) {
        color = (u_side != 0)
            ? vec3(255.0, 247.0, 178.0) / 255.0
            : vec3(101.0, 255.0, 240.0) / 255.0;
    }

    fragColor = vec4(color, 1.0);
}
"""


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


class GpuShaderCompositor:
    """OpenGL 3.3 fullscreen-shader compositor replicating geometry.py on the GPU."""

    def __init__(self, width: int = W, height: int = H) -> None:
        import moderngl

        self._moderngl = moderngl
        self.width = int(width)
        self.height = int(height)
        self.f, self.u, self.v = make_grid(self.width, self.height)
        self.last_stats: dict[str, Any] = {}
        self._closed = False

        self._ctx: Any = None
        self._prog: Any = None
        self._vao: Any = None
        self._tex_active: Any = None
        self._tex_remote: Any = None
        self._out_tex: Any = None
        self._fbo: Any = None

        try:
            ctx = moderngl.create_standalone_context(require=330)
            self._ctx = ctx
            self._prog = ctx.program(vertex_shader=_VERT_SHADER, fragment_shader=_FRAG_SHADER)
            self._vao = ctx.vertex_array(self._prog, [])

            self._tex_active = ctx.texture((self.width, self.height), 3)
            self._tex_remote = ctx.texture((self.width, self.height), 3)
            for tex in (self._tex_active, self._tex_remote):
                tex.filter = (moderngl.NEAREST, moderngl.NEAREST)
                tex.repeat_x = False
                tex.repeat_y = False

            # RGBA8 attachment is universally color-renderable across GL 3.3 drivers.
            self._out_tex = ctx.texture((self.width, self.height), 4)
            self._out_tex.filter = (moderngl.NEAREST, moderngl.NEAREST)
            self._fbo = ctx.framebuffer(color_attachments=[self._out_tex])

            self._prog["u_tex_active"].value = 0
            self._prog["u_tex_remote"].value = 1
            self._prog["u_res"].value = (float(self.width), float(self.height))
            self._prog["u_focal"].value = float(self.f)
            self._prog["u_half"].value = float(HALF)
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

    def composite(
        self,
        images: dict[int, np.ndarray],
        p: Player,
        bottom_up_by_side: dict[int, bool] | None = None,
    ) -> np.ndarray:
        """Run the fullscreen GPU portal shader and return an (H, W, 3) uint8 array."""
        if self._closed:
            raise RuntimeError("GpuShaderCompositor is closed")

        t0 = time.perf_counter_ns()
        active_side = int(p.side)
        remote_side = 1 - active_side

        active_arr = self._prepare_upload(images[active_side])
        remote_arr = self._prepare_upload(images[remote_side])

        active_bu = bool(bottom_up_by_side.get(active_side, False)) if bottom_up_by_side else False
        remote_bu = bool(bottom_up_by_side.get(remote_side, False)) if bottom_up_by_side else False

        with self._ctx:
            self._tex_active.write(active_arr, alignment=1)
            self._tex_remote.write(remote_arr, alignment=1)

            self._tex_active.use(location=0)
            self._tex_remote.use(location=1)

            self._prog["u_active_bottom_up"].value = 1 if active_bu else 0
            self._prog["u_remote_bottom_up"].value = 1 if remote_bu else 0
            self._prog["u_px"].value = float(p.x)
            self._prog["u_pz"].value = float(p.z)
            self._prog["u_cos_yaw"].value = float(math.cos(p.yaw))
            self._prog["u_sin_yaw"].value = float(math.sin(p.yaw))
            self._prog["u_side"].value = active_side

            self._fbo.use()
            self._ctx.viewport = (0, 0, self.width, self.height)
            self._vao.render(self._moderngl.TRIANGLES, vertices=3)

            out = np.empty((self.height, self.width, 3), dtype=np.uint8)
            self._fbo.read_into(out, components=3, alignment=1)
        t_after_gpu = time.perf_counter_ns()

        aperture_px = count_aperture_pixels(p, self.width, self.height, f=self.f, v=self.v)
        self.last_stats = {
            "aperture_px": aperture_px,
            "aperture_frac": aperture_px / float(self.width * self.height),
            "mask_ms": 0.0,
            "copy_blend_ms": 0.0,
            "facade_trim_ms": (t_after_gpu - t0) / 1e6,
        }
        return out

    def composite_with_stats(
        self,
        images: dict[int, np.ndarray],
        p: Player,
        bottom_up_by_side: dict[int, bool] | None = None,
    ) -> tuple[np.ndarray, dict[str, Any]]:
        """Composite on the GPU and return (image, stage_stats)."""
        out = self.composite(images, p, bottom_up_by_side=bottom_up_by_side)
        return out, dict(self.last_stats)

    def to_surface(self, out: np.ndarray) -> Any:
        """Convert an (H, W, 3) uint8 array into a pygame RGB Surface."""
        import pygame as pg

        return pg.image.frombuffer(out.tobytes(), (self.width, self.height), "RGB")

    def close(self) -> None:
        """Release all GL objects and the standalone OpenGL context."""
        if self._closed:
            return
        self._closed = True
        gl_attrs = ("_vao", "_prog", "_fbo", "_out_tex", "_tex_active", "_tex_remote")
        ctx = self._ctx
        if ctx is not None:
            try:
                with ctx:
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
