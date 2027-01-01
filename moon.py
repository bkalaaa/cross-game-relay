"""Independent Panda3D adapter. Map (x,y,z) to Panda (x,-z,y)."""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import platform
import socket
import struct
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from relay.portal.depth import linearize_depth_std
from relay.transport.barcode import BARCODE_BITS, BARCODE_ROW_HEIGHT, _cell_bounds

MAX_CONTROL_MSG = 1_048_576
_HDR_STRUCT = struct.Struct("<I")
NEAR_M = 0.025
FAR_M = 200.0
# Test variants of the scene, defined in docs/SYSTEM_DESIGN_AGENTS.md Sections 5.3 and 5.4.
FOREGROUND_PILLAR = "foreground_pillar"
EXIT_WALL = "exit_wall"
AXIS_MARKERS = "axis_markers"
CLEAR_DOORWAY = "clear_doorway"

REQUIRED_WIN32_GL_INTEROP_EXTS = (
    "GL_EXT_memory_object",
    "GL_EXT_memory_object_win32",
    "GL_EXT_semaphore",
    "GL_EXT_semaphore_win32",
)
_ALL_PROBE_EXTS = (
    "GL_EXT_memory_object",
    "GL_EXT_memory_object_win32",
    "GL_EXT_semaphore",
    "GL_EXT_semaphore_win32",
    "GL_EXT_memory_object_fd",
    "GL_EXT_semaphore_fd",
    "WGL_NV_DX_interop",
    "WGL_NV_DX_interop2",
)

_GL_DRAW_FRAMEBUFFER = 0x8CA9
_GL_READ_FRAMEBUFFER = 0x8CA8
_GL_DRAW_FRAMEBUFFER_BINDING = 0x8CA6
_GL_READ_FRAMEBUFFER_BINDING = 0x8CAA
_GL_SCISSOR_TEST = 0x0C11
_GL_SCISSOR_BOX = 0x0C10
_GL_COLOR_CLEAR_VALUE = 0x0C22
_GL_COLOR_BUFFER_BIT = 0x00004000


def probe_win32_gl_interop(
    gsg: Any = None,
    *,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    proc_resolver: Callable[[], Any] | None = None,
) -> tuple[bool, dict[str, bool]]:
    """Probe whether Win32 GL external-object interop is usable in the active GL context."""
    environ = os.environ if env is None else env
    plat = sys.platform if platform_name is None else platform_name
    ext_status = {ext: False for ext in REQUIRED_WIN32_GL_INTEROP_EXTS}
    if environ.get("RELAY_FORCE_CPU") == "1" or plat != "win32" or gsg is None:
        return False, ext_status

    for ext in REQUIRED_WIN32_GL_INTEROP_EXTS:
        try:
            ext_status[ext] = bool(gsg.hasExtension(ext))
        except Exception:
            ext_status[ext] = False

    if not all(ext_status.values()):
        return False, ext_status

    try:
        if proc_resolver is not None:
            proc_resolver()
        else:
            from relay.transport.win32_gl_interop import Win32GLApi

            Win32GLApi()
    except Exception:
        return False, ext_status

    return True, ext_status


def _send_v02(sock: socket.socket, msg: dict[str, Any], payload: bytes = b"") -> None:
    jb = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    header = _HDR_STRUCT.pack(len(jb))
    if payload:
        sock.sendall(header + jb + payload)
    else:
        sock.sendall(header + jb)


def _recv_exact(sock: socket.socket, count: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < count:
        chunk = sock.recv(count - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def _recv_v02(sock: socket.socket) -> dict[str, Any] | None:
    hdr = _recv_exact(sock, 4)
    if hdr is None:
        return None
    (payload_len,) = _HDR_STRUCT.unpack(hdr)
    if payload_len == 0 or payload_len > MAX_CONTROL_MSG:
        raise ValueError(f"Invalid v0.2 control frame length: {payload_len}")
    raw = _recv_exact(sock, payload_len)
    if raw is None:
        return None
    msg = json.loads(raw.decode("utf-8"))
    if not isinstance(msg, dict):
        raise ValueError("v0.2 control message root must be a JSON object")
    return msg


def _resolve_win32_state_gl_procs() -> dict[str, Any]:
    """Resolve GL state/scissor/clear entry points for FBO save/restore and GPU barcode."""
    opengl32 = ctypes.windll.opengl32
    get_proc = opengl32.wglGetProcAddress
    get_proc.argtypes = [ctypes.c_char_p]
    get_proc.restype = ctypes.c_void_p
    invalid_ptrs = {0, 1, 2, 3, (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1}

    def _load(name: str, argtypes: list[Any], restype: Any = None) -> Any:
        addr = int(get_proc(name.encode("ascii")) or 0)
        if addr not in invalid_ptrs:
            return ctypes.WINFUNCTYPE(restype, *argtypes)(addr)
        fn = getattr(opengl32, name, None)
        if fn is None:
            raise RuntimeError(f"Required OpenGL entry point not available: {name}")
        fn.argtypes = argtypes
        fn.restype = restype
        return fn

    return {
        "glGetIntegerv": _load("glGetIntegerv", [ctypes.c_uint32, ctypes.POINTER(ctypes.c_int32)]),
        "glGetFloatv": _load("glGetFloatv", [ctypes.c_uint32, ctypes.POINTER(ctypes.c_float)]),
        "glIsEnabled": _load("glIsEnabled", [ctypes.c_uint32], ctypes.c_uint8),
        "glEnable": _load("glEnable", [ctypes.c_uint32]),
        "glDisable": _load("glDisable", [ctypes.c_uint32]),
        "glScissor": _load(
            "glScissor", [ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32]
        ),
        "glClearColor": _load(
            "glClearColor", [ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float]
        ),
        "glClear": _load("glClear", [ctypes.c_uint32]),
        "glBindFramebuffer": _load("glBindFramebuffer", [ctypes.c_uint32, ctypes.c_uint32]),
    }


def _stamp_barcode_gl_scissor(
    gl_procs: dict[str, Any],
    dst_fbo: int,
    frame_id: int,
    width: int,
    height: int,
) -> None:
    """Stamp the 16-bit MSB-first frame_id barcode onto dst_fbo using pure GPU clears."""
    masked = frame_id & ((1 << BARCODE_BITS) - 1)
    prev_draw = ctypes.c_int32(0)
    gl_procs["glGetIntegerv"](_GL_DRAW_FRAMEBUFFER_BINDING, ctypes.byref(prev_draw))
    scissor_was_enabled = bool(gl_procs["glIsEnabled"](_GL_SCISSOR_TEST))
    prev_box = (ctypes.c_int32 * 4)()
    gl_procs["glGetIntegerv"](_GL_SCISSOR_BOX, prev_box)
    prev_clear = (ctypes.c_float * 4)()
    gl_procs["glGetFloatv"](_GL_COLOR_CLEAR_VALUE, prev_clear)
    try:
        gl_procs["glBindFramebuffer"](_GL_DRAW_FRAMEBUFFER, int(dst_fbo))
        gl_procs["glEnable"](_GL_SCISSOR_TEST)
        for bit_idx in range(BARCODE_BITS):
            bit = (masked >> (BARCODE_BITS - 1 - bit_idx)) & 1
            val = 1.0 if bit else 0.0
            x0, x1 = _cell_bounds(bit_idx, width)
            cell_w = max(1, x1 - x0)
            gl_procs["glClearColor"](val, val, val, 1.0)
            gl_procs["glScissor"](x0, 0, cell_w, BARCODE_ROW_HEIGHT)
            gl_procs["glClear"](_GL_COLOR_BUFFER_BIT)
            gl_procs["glScissor"](x0, height - BARCODE_ROW_HEIGHT, cell_w, BARCODE_ROW_HEIGHT)
            gl_procs["glClear"](_GL_COLOR_BUFFER_BIT)
    finally:
        gl_procs["glClearColor"](prev_clear[0], prev_clear[1], prev_clear[2], prev_clear[3])
        gl_procs["glScissor"](prev_box[0], prev_box[1], prev_box[2], prev_box[3])
        if not scissor_was_enabled:
            gl_procs["glDisable"](_GL_SCISSOR_TEST)
        gl_procs["glBindFramebuffer"](_GL_DRAW_FRAMEBUFFER, prev_draw.value)


# The depth buffer holds d = far * (z - near) / (z * (far - near)). Solved for z with 1 - d, because float32
# then loses nothing in the subtraction. It is 0 where nothing was drawn, which gives far.
_LINEAR_DEPTH_VERTEX = """#version 130
in vec4 p3d_Vertex;
void main() { gl_Position = vec4(p3d_Vertex.x, p3d_Vertex.z, 0.0, 1.0); }
"""
_LINEAR_DEPTH_FRAGMENT = """#version 130
uniform sampler2D depth;
uniform vec2 near_far;
out vec4 metres;
void main() {
    float d = clamp(texelFetch(depth, ivec2(gl_FragCoord.xy), 0).r, 0.0, 1.0);
    float near = near_far.x, far = near_far.y;
    metres = vec4(near * far / (near + (1.0 - d) * (far - near)), 0.0, 0.0, 1.0);
}
"""


class Win32GpuProducer:
    """Zero-copy Win32 GL shared-ring producer enforcing submit-before-commit ordering."""

    def __init__(self, ring_factory: Callable[[], Any] | None = None) -> None:
        self._ring_factory = ring_factory
        self.ring: Any = None
        self.surface_id: str | None = None
        self.depth_surface_id: str | None = None  # Set while the ring has a depth plane.
        self.slot_count: int = 0
        self.width: int = 0
        self.height: int = 0
        self.release_fences: dict[int, int] = {}
        self._waited_fences: dict[int, int] = {}
        self._next_write_fence: int = 1  # Odd monotonic values: 1, 3, 5, ...

    @property
    def active(self) -> bool:
        return self.ring is not None

    def handle_surface_init(self, msg: dict[str, Any]) -> dict[str, Any]:
        """Import a host-allocated SurfaceDescriptor and return surface_ack."""
        surface_id = str(msg.get("surface_id", ""))
        if msg.get("plane") == "depth":
            return self._handle_depth_surface_init(surface_id, msg)
        self.close()
        ring: Any = None
        try:
            if self._ring_factory is None:
                from relay.transport.win32_gl_interop import Win32GLSharedRing

                ring = Win32GLSharedRing()
            else:
                ring = self._ring_factory()
            ring.import_from_surface_init(msg, close_handles_after_import=True)
            self.ring = ring
            self.surface_id = surface_id
            self.slot_count = int(msg.get("slot_count", 0))
            self.width = int(msg.get("width", 0))
            self.height = int(msg.get("height", 0))
            self.release_fences = {}
            self._waited_fences = {}
            self._next_write_fence = 1
            return {
                "type": "surface_ack",
                "surface_id": surface_id,
                "ok": True,
            }
        except Exception as exc:
            if ring is not None and self.ring is not ring:
                try:
                    ring.close()
                except Exception:
                    pass
            self.close()
            return {
                "type": "surface_ack",
                "surface_id": surface_id,
                "ok": False,
                "error": str(exc),
            }

    def _handle_depth_surface_init(self, surface_id: str, msg: dict[str, Any]) -> dict[str, Any]:
        """Add a depth plane to the open colour ring. If that fails, the colour ring goes on alone."""
        ack: dict[str, Any] = {"type": "surface_ack", "surface_id": surface_id, "ok": True}
        try:
            if self.ring is None or msg.get("color_surface_id") != self.surface_id:
                raise ValueError("color_surface_id does not name the open colour surface")
            self.ring.import_depth(msg, close_handles_after_import=True)
            self.depth_surface_id = surface_id
        except Exception as exc:
            ack.update(ok=False, error=str(exc))
        return ack

    def handle_slot_release(self, msg: dict[str, Any], *, defer_slot_wait: bool = False) -> None:
        """Record (and optionally immediately GPU-wait on) a host slot_release fence."""
        if self.ring is None:
            return
        sid = msg.get("surface_id")
        if sid is not None and self.surface_id is not None and str(sid) != self.surface_id:
            return
        slot = int(msg["slot"])
        fence_value = int(msg.get("release_fence_value", msg.get("fence_value", 0)))
        if fence_value > self.release_fences.get(slot, 0):
            self.release_fences[slot] = fence_value
        if not defer_slot_wait and fence_value > self._waited_fences.get(slot, 0):
            self.ring.wait_slot(slot, fence_value)
            self._waited_fences[slot] = fence_value

    def produce_and_commit(
        self,
        *,
        frame_id: int,
        slot: int,
        src_fbo: int,
        width: int,
        height: int,
        hud_kv: dict[str, Any],
        send_fn: Callable[[dict[str, Any]], None],
        events: list[dict[str, Any]] | None = None,
        telemetry: dict[str, Any] | None = None,
        inline_planes: list[dict[str, Any]] | None = None,
        barcode_fn: Callable[[int, int, int, int], None] | None = None,
        render_fn: Callable[[], None] | None = None,
        after_flush_fn: Callable[[], None] | None = None,
        depth_texture: int | None = None,
    ) -> dict[str, Any]:
        """Blit src_fbo into slot, signal + glFlush STRICTLY before calling send_fn(frame_resp).

        ``depth_texture`` holds this frame's depth in linear metres (R32F). It goes into the same slot,
        before the same fence value.
        """
        if self.ring is None or self.surface_id is None:
            raise RuntimeError("Win32GpuProducer has no active shared surface ring")
        if render_fn is not None:
            render_fn()

        pending_rel = self.release_fences.get(slot, 0)
        if pending_rel > self._waited_fences.get(slot, 0):
            self.ring.wait_slot(slot, pending_rel)
            self._waited_fences[slot] = pending_rel

        if self._next_write_fence <= pending_rel:
            next_odd = pending_rel + 1
            if next_odd % 2 == 0:
                next_odd += 1
            self._next_write_fence = next_odd
        write_fence = self._next_write_fence
        self._next_write_fence += 2

        self.ring.blit_from_fbo(src_fbo=src_fbo, slot=slot, width=width, height=height)
        if barcode_fn is not None:
            barcode_fn(slot, frame_id, width, height)
        if depth_texture is not None:
            self.ring.blit_depth_from_texture(depth_texture, slot=slot, width=width, height=height)
        # Mandatory submit-before-commit invariant (Section 4.4): glSignalSemaphoreEXT + glFlush
        # MUST complete before frame_resp is written to the control socket.
        self.ring.signal_slot_and_flush(slot, write_fence)
        if after_flush_fn is not None:
            after_flush_fn()

        resp: dict[str, Any] = {
            "type": "frame_resp",
            "frame_id": int(frame_id),
            "status": "ok",
            "transport": "gpu_win32_nt",
            "surface_id": self.surface_id,
            "surface_slot": int(slot),
            "fence_value": int(write_fence),
            "hud_kv": dict(hud_kv),
            "events": list(events) if events is not None else [],
        }
        if depth_texture is not None:
            resp["depth_surface_id"] = self.depth_surface_id
        if inline_planes:
            resp["inline_planes"] = list(inline_planes)
        if telemetry is not None:
            resp["telemetry"] = dict(telemetry)
        send_fn(resp)
        return resp

    def handle_surface_teardown(self, msg: dict[str, Any] | None = None) -> None:
        if msg is not None and self.surface_id is not None:
            sid = msg.get("surface_id")
            if sid is not None and self.depth_surface_id is not None and str(sid) == self.depth_surface_id:
                self.depth_surface_id = None
                self.ring.close_depth()
                return
            if sid is not None and str(sid) != self.surface_id:
                return
        self.close()

    def close(self) -> None:
        ring = self.ring
        self.ring = None
        self.surface_id = None
        self.depth_surface_id = None
        self.slot_count = 0
        self.width = 0
        self.height = 0
        self.release_fences.clear()
        self._waited_fences.clear()
        if ring is not None:
            try:
                ring.close()
            except Exception:
                pass


def main(argv: list[str] | None = None) -> None:
    from panda3d.core import (
        AmbientLight,
        Camera,
        CardMaker,
        ClockObject,
        DirectionalLight,
        FrameBufferProperties,
        GraphicsOutput,
        GraphicsPipe,
        NodePath,
        OrthographicLens,
        Plane,
        PlaneNode,
        PythonCallbackObject,
        RenderState,
        Shader,
        Texture,
        TransformState,
        WindowProperties,
        loadPrcFileData,
    )

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--width", type=int, default=640)
    parser.add_argument("--height", type=int, default=360)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--meta-out", default="")
    opts, positional = parser.parse_known_args(sys.argv[1:] if argv is None else argv)

    auth_token = os.environ.get("RELAY_AUTH_TOKEN", "")
    v02_mode = bool(auth_token)
    adapter_id = os.environ.get("RELAY_ADAPTER_ID", "moon") if v02_mode else "moon"
    meta_out = opts.meta_out or (os.environ.get("RELAY_META_OUT", "") if v02_mode else "")

    W, H = opts.width, opts.height

    loadPrcFileData(
        "",
        f"""window-type offscreen
win-size {W} {H}
audio-library-name null
sync-video false
notify-level warning
framebuffer-srgb false""",
    )
    from direct.showbase.ShowBase import ShowBase

    app = ShowBase(windowType="offscreen")
    app.disableMouse()
    app.setBackgroundColor(0.045, 0.051, 0.16)
    aspect = W / H
    fov_v_deg = 0.0

    def _set_fov(vertical_deg: float) -> None:
        nonlocal fov_v_deg
        if vertical_deg != fov_v_deg:
            fov_v_deg = vertical_deg
            across = 2 * math.atan(aspect * math.tan(math.radians(vertical_deg) / 2))
            app.camLens.setFov(math.degrees(across), vertical_deg)

    _set_fov(60.0)
    app.camLens.setNearFar(NEAR_M, FAR_M)

    def _projection() -> dict[str, float]:
        """Report the near and far planes that the camera really uses."""
        return {"near_m": app.camLens.getNear(), "far_m": app.camLens.getFar()}

    color_tex = None
    depth_buf = None
    depth_tex = None
    depth_cam = None
    depth_shared_mode = False
    linear_buf = None
    linear_tex = None
    linear_quad = None
    clip_node = None
    clip_np = None

    def _ensure_cpu_color_texture() -> None:
        nonlocal color_tex
        if color_tex is None:
            color_tex = Texture()
            app.win.addRenderTexture(color_tex, GraphicsOutput.RTMCopyRam, GraphicsOutput.RTPColor)

    # Legacy v0.1 attaches RTMCopyRam eagerly; v0.2 waits until transport negotiation finishes
    # so zero-copy gpu_win32_nt never triggers CPU RAM readbacks.
    if not v02_mode:
        _ensure_cpu_color_texture()

    def _safe_str(fn: Callable[[], Any], fallback: str = "unknown") -> str:
        try:
            val = fn()
            return str(val) if val is not None else fallback
        except Exception:
            return fallback

    def _collect_meta(gsg: Any) -> dict[str, Any]:
        pipe = app.pipe
        extensions: dict[str, bool] = {}
        if gsg is not None:
            for ext in _ALL_PROBE_EXTS:
                try:
                    extensions[ext] = bool(gsg.hasExtension(ext))
                except Exception:
                    extensions[ext] = False
        return {
            "adapter_id": adapter_id,
            "engine": "panda3d",
            "os": platform.system(),
            "pipe_interface": _safe_str(pipe.getInterfaceName) if pipe else "unknown",
            "driver_renderer": _safe_str(gsg.getDriverRenderer) if gsg else "unknown",
            "driver_vendor": _safe_str(gsg.getDriverVendor) if gsg else "unknown",
            "driver_version": _safe_str(gsg.getDriverVersion) if gsg else "unknown",
            "width": W,
            "height": H,
            "interop_extensions": extensions,
        }

    if meta_out:
        Path(meta_out).parent.mkdir(parents=True, exist_ok=True)
        Path(meta_out).write_text(json.dumps(_collect_meta(app.win.getGsg()), indent=2), encoding="utf-8")

    for light, c in [
        (DirectionalLight("key"), (0.55, 0.77, 1, 1)),
        (AmbientLight("fill"), (0.52, 0.47, 0.76, 1)),
    ]:
        light.setColor(c)
        path = app.render.attachNewNode(light)
        path.setHpr(30, -50, 0)
        app.render.setLight(path)
    cube = app.loader.loadModel("models/box")

    def box(x: float, y: float, z: float, w: float, h: float, d: float, color: str) -> Any:
        anchor = app.render.attachNewNode("block")
        anchor.setPos(x, -z, y)
        obj = cube.copyTo(anchor)
        obj.setScale(w, d, h)
        obj.setPos(-w / 2, -d / 2, -h / 2)
        obj.setTextureOff(1)
        obj.setColor(*(int(color[i : i + 2], 16) / 255 for i in (0, 2, 4)), 1)
        return anchor

    ground = box(0, -0.1, 15, 55, 0.19, 30, "182458")
    for x in range(-6, 7):
        box(x, 0, 14, 0.017, 0.015, 28, "537ee8")
    for z in range(1, 29):
        box(0, 0, z, 12, 0.015, 0.018, "537ee8")
    for side in (-1, 1):
        for i in range(20):
            h = 3 + 2 * math.sin(i * 1.6)
            x = side * (5.2 + 1.2 * math.sin(i))
            box(x, h / 2, i + 1, 1.55, h, 0.94, "343576")
            box(x, h, i + 1, 1.58, 0.075, 0.97, "55eaea")
        box(side * 3.4, 0.035, 9, 0.075, 0.055, 18, "39fff5")
    rings = []
    for j in range(3):
        ring = app.render.attachNewNode("orbit")
        ring.setPos(0, -14 - j, 3)
        for i in range(32):
            a = math.tau * i / 32
            part = box(
                (3 - j * 0.6) * math.cos(a),
                (3 - j * 0.6) * math.sin(a),
                0,
                0.28,
                0.28,
                0.28,
                ["ef63da", "65fff2", "fff6aa"][j],
            )
            part.reparentTo(ring)
        rings.append(ring)
    gems = [box(x, 1, 6 + abs(x), 0.48, 0.48, 0.48, "ffac41") for x in (-1.8, 0, 1.8)]

    def _add_sky(color: tuple[float, float, float]) -> None:
        """Add a sky: a small box around the camera, drawn first and without depth."""
        sky = cube.copyTo(app.camera)
        sky.setScale(2)
        sky.setPos(-1, -1, -1)
        sky.setTextureOff(1)
        sky.setColor(*color, 1)
        sky.setLightOff()
        sky.setTwoSided(True)
        sky.setBin("background", 0)
        sky.setDepthTest(False)
        sky.setDepthWrite(False)
        # The box stands between the camera and the doorway, so the exit clip plane would remove it.
        sky.setClipPlaneOff()

    def _clear_doorway() -> None:
        """Make room around a doorway that does not stand at the edge of this scene.

        There is floor on both sides of it, and none of the scene's own objects stand behind it.
        """
        for obj in app.render.findAllMatches("block"):
            if obj != ground and obj not in gems and obj.getY(door) > 0.01:
                obj.hide()  # Not removed: the world may still animate it.
        ground.setSy(2)
        ground.setY(0)

    # The objects of the variants are described from the doorway, whose pose the host sends.
    door = app.render.attachNewNode("doorway")
    door_x, door_y, door_z, door_yaw = json.loads(os.environ.get("RELAY_SCENE_DOORWAY") or "[0, 0, 0, 0]")
    door.setPosHpr(door_x, -door_z, door_y, -math.degrees(door_yaw), 0, 0)

    known_variants: list[str] = []
    for variant in os.environ.get("RELAY_SCENE_VARIANT", "").split("+") if v02_mode else ():
        if variant == FOREGROUND_PILLAR:
            box(0.7, 1.3, 2.0, 0.4, 2.6, 0.4, "f2b33d").reparentTo(door)
        elif variant == EXIT_WALL:
            for unlit in (
                box(0, 1.8, -0.8, 6, 3.6, 0.1, "ff00ff"),
                box(-0.9, 1.0, 0.06, 1, 1, 0.1, "ffff00"),
                box(0, 16, 35, 12, 10, 1, "00ffff"),
            ):
                unlit.setLightOff()
                unlit.reparentTo(door)
            _add_sky((0, 0, 1))
        elif variant == AXIS_MARKERS:
            for unlit in (
                box(1.2, 1.6, 2.0, 0.5, 0.5, 0.5, "ff0000"),
                box(0, 2.5, 2.0, 0.5, 0.5, 0.5, "00ff00"),
                box(0, 1.6, 1.5, 0.5, 0.7, 0.5, "0000ff"),
            ):
                unlit.setLightOff()
                unlit.reparentTo(door)
        elif variant == CLEAR_DOORWAY:
            _clear_doorway()
        else:
            continue
        known_variants.append(variant)
    scene_variant = "+".join(known_variants)
    frame_clock = ClockObject.getGlobalClock()  # the engine counts every frame that it draws

    def _tick_scene(
        x: float,
        z: float,
        yaw: float,
        t: float,
        active: bool,
        score: int,
        pitch: float = 0.0,
        y: float = 1.6,
    ) -> int:
        app.camera.setPos(x, -z, y)
        app.camera.setHpr(-math.degrees(yaw), math.degrees(pitch), 0)
        for j, ring in enumerate(rings):
            ring.setHpr(28 * math.sin(t + j), 18 * math.cos(t + j), t * 23)
        for gem in gems:
            gem.setHpr(t * 90, 45, 45)
            gem.setZ(1.15 + 0.13 * math.sin(t * 2 + gem.getX()))
            if (
                active
                and not gem.isHidden()
                and math.hypot(x - gem.getX(), z + gem.getY()) < 0.8
            ):
                score += 1
                gem.hide()
        return score

    def _collect_unused_states() -> None:
        """Free the transform and render states that this frame's scene updates left unused.

        ShowBase does this in a taskMgr task, which never runs here because the host drives the
        frames. Without it every frame leaks memory and the state tables stall whenever they grow.
        """
        TransformState.garbageCollect()
        RenderState.garbageCollect()

    def _make_offscreen(name: str, sort: int, fb: Any) -> Any:
        return app.graphicsEngine.makeOutput(
            app.pipe,
            name,
            sort,
            fb,
            WindowProperties.size(W, H),
            GraphicsPipe.BFRefuseWindow,
            app.win.getGsg(),
            app.win,
        )

    def _ensure_depth_buffer(shared: bool = False) -> None:
        """Make the pass that renders the depth: into RAM, or with ``shared`` into a texture on the GPU."""
        nonlocal depth_buf, depth_tex, depth_cam, depth_shared_mode
        if depth_buf is not None:
            if shared != depth_shared_mode:
                depth_shared_mode = shared
                depth_buf.clearRenderTextures()
                _attach_depth_texture()
            return
        depth_shared_mode = shared
        # Panda3D glxGraphicsBuffer returns cleared 1.0 depth for RTMCopyRam on app.win;
        # attach RTPDepth to a dedicated offscreen GraphicsBuffer sharing app.camLens/app.camera.
        for rgb_color in (False, True):
            fb = FrameBufferProperties()
            fb.setRgbColor(rgb_color)
            if not rgb_color:
                fb.setAlphaBits(0)
            fb.setDepthBits(24)
            buf = _make_offscreen("depth_buf", -2, fb)
            if buf is not None:
                depth_buf = buf
                break
        if depth_buf is None:
            raise RuntimeError("Failed to create the offscreen buffer for the depth plane")
        depth_cam = app.makeCamera(depth_buf, lens=app.camLens)
        depth_cam.reparentTo(app.camera)
        _attach_depth_texture()

    def _attach_depth_texture() -> None:
        nonlocal depth_tex
        depth_tex = Texture()
        depth_tex.setFormat(Texture.F_depth_component24)
        mode = GraphicsOutput.RTMBindOrCopy if depth_shared_mode else GraphicsOutput.RTMCopyRam
        depth_buf.addRenderTexture(depth_tex, mode, GraphicsOutput.RTPDepth)
        if linear_quad is not None:
            linear_quad.setShaderInput("depth", depth_tex)

    def _ensure_linear_depth() -> None:
        """Make the pass that turns the depth texture into metres, in an R32F texture on the GPU."""
        nonlocal linear_buf, linear_tex, linear_quad
        if linear_buf is not None:
            return
        fb = FrameBufferProperties()
        fb.setFloatColor(True)
        fb.setRgbaBits(32, 0, 0, 0)
        buf = _make_offscreen("linear_depth_buf", -1, fb)  # After the depth pass, before the window.
        if buf is None:
            raise RuntimeError("Failed to create the R32F offscreen buffer for the shared depth plane")
        linear_buf = buf
        linear_tex = Texture("linear_depth")
        linear_tex.setFormat(Texture.F_r32)
        linear_tex.setComponentType(Texture.T_float)
        buf.addRenderTexture(linear_tex, GraphicsOutput.RTMBindOrCopy, GraphicsOutput.RTPColor)
        card = CardMaker("linear_depth_quad")
        card.setFrameFullscreenQuad()
        scene = NodePath("linear_depth_scene")
        linear_quad = scene.attachNewNode(card.generate())
        linear_quad.setShader(Shader.make(Shader.SL_GLSL, _LINEAR_DEPTH_VERTEX, _LINEAR_DEPTH_FRAGMENT))
        linear_quad.setDepthTest(False)
        linear_quad.setDepthWrite(False)
        if depth_tex is not None:
            linear_quad.setShaderInput("depth", depth_tex)
        camera = Camera("linear_depth_camera", OrthographicLens())
        camera.getLens().setFilmSize(2, 2)
        camera.getLens().setNearFar(-1, 1)
        region = buf.makeDisplayRegion()
        region.setCamera(scene.attachNewNode(camera))

    def _set_depth_passes(depth: bool, linear: bool) -> None:
        """Choose the passes that the next frame draws besides the window."""
        if depth:
            _ensure_depth_buffer(shared=linear)
        if linear:
            _ensure_linear_depth()
            linear_quad.setShaderInput("near_far", app.camLens.getNear(), app.camLens.getFar())
        for buf, wanted in ((depth_buf, depth), (linear_buf, linear)):
            if buf is not None:
                buf.setActive(wanted)

    def _linear_depth_gl_texture() -> int:
        """The GL name of the texture with this frame's metres. Call it in the GL context."""
        gsg = app.win.getGsg()
        name = linear_tex.prepareNow(0, gsg.getPreparedObjects(), gsg).getNativeId()
        if not name:
            raise RuntimeError("Panda3D has no GL texture for the linear depth")
        return int(name)

    def _read_depth_r32f() -> bytes:
        import numpy as np

        ram = memoryview(depth_tex.getRamImage())
        comp_type = depth_tex.getComponentType()
        comp_width = depth_tex.getComponentWidth()
        expected_len = W * H * comp_width
        if len(ram) != expected_len:
            raise RuntimeError(
                f"Unexpected depth buffer size: got {len(ram)} bytes, expected {expected_len} "
                f"(w={W}, h={H}, component_type={comp_type}, component_width={comp_width})"
            )
        if comp_type == Texture.T_float and comp_width == 4:
            d_norm = np.frombuffer(ram, dtype=np.float32).reshape(H, W).astype(np.float64)
        elif comp_type == Texture.T_unsigned_int_24_8 and comp_width == 4:
            d_norm = (
                np.frombuffer(ram, dtype=np.uint32).reshape(H, W) >> 8
            ).astype(np.float64) / 16777215.0
        elif comp_type == Texture.T_unsigned_int and comp_width == 4:
            d_norm = np.frombuffer(ram, dtype=np.uint32).reshape(H, W).astype(np.float64) / 4294967295.0
        elif comp_type == Texture.T_unsigned_short and comp_width == 2:
            d_norm = np.frombuffer(ram, dtype=np.uint16).reshape(H, W).astype(np.float64) / 65535.0
        else:
            raise RuntimeError(
                f"Unsupported depth texture component layout: type={comp_type}, width={comp_width}"
            )
        # Sampled depth is already in [0, 1]; never apply d * 0.5 + 0.5.
        d_norm = np.clip(d_norm, 0.0, 1.0)
        z_m = linearize_depth_std(d_norm, app.camLens.getNear(), app.camLens.getFar())
        return np.ascontiguousarray(z_m, dtype=np.float32).tobytes()

    def _apply_oblique_clip(plane_vals: Any) -> None:
        nonlocal clip_node, clip_np
        if plane_vals is None:
            if clip_np is not None:
                app.render.clearClipPlane(clip_np)
            return
        if not isinstance(plane_vals, (list, tuple)) or len(plane_vals) != 4:
            raise ValueError(f"Expected 4-element oblique_clip_plane, got {plane_vals!r}")
        nx, ny, nz, d = (float(v) for v in plane_vals)
        n2 = nx * nx + ny * ny + nz * nz
        if not all(math.isfinite(v) for v in (nx, ny, nz, d)) or n2 <= 1e-12:
            raise ValueError(f"Invalid oblique_clip_plane coefficients: {plane_vals!r}")
        inv_len = 1.0 / math.sqrt(n2)
        # Map Relay view space (RH +X right, +Y up, -Z forward) to Panda3D camera local (x, -z, y).
        # Plane(a, b, c, d) evaluates a*x + b*y + c*z + d >= 0 (unlike Plane(LVector3, float)).
        panda_plane = Plane(nx * inv_len, -nz * inv_len, ny * inv_len, d * inv_len)
        if clip_np is None:
            clip_node = PlaneNode("oblique_clip", panda_plane)
            clip_np = app.camera.attachNewNode(clip_node)
        else:
            clip_node.setPlane(panda_plane)
        app.render.setClipPlane(clip_np)

    def _run_v02() -> None:
        import panda3d

        host = os.environ.get("RELAY_HOST", "127.0.0.1")
        port = int(os.environ.get("RELAY_PORT") or opts.port)
        panda_ver = getattr(panda3d, "__version__", "unknown")

        post_dr: Any = None
        state_gl_procs: dict[str, Any] | None = None
        pending_gl_fn: list[Callable[[], Any]] = []
        pending_gl_out: dict[str, Any] = {}

        def _ensure_post_dr() -> Any:
            nonlocal post_dr
            if post_dr is not None:
                return post_dr

            def _on_gl_callback(_cbdata: Any) -> None:
                if not pending_gl_fn:
                    return
                fn = pending_gl_fn.pop(0)
                try:
                    pending_gl_out["result"] = fn()
                    pending_gl_out["error"] = None
                except BaseException as exc:
                    pending_gl_out["result"] = None
                    pending_gl_out["error"] = exc

            post_dr = app.win.makeDisplayRegion()
            post_dr.setSort(1000)
            post_dr.setClearColorActive(False)
            post_dr.setClearDepthActive(False)
            post_dr.setDrawCallback(PythonCallbackObject(_on_gl_callback))
            return post_dr

        def _run_standalone_gl_op(fn: Callable[[], Any]) -> Any:
            dr = _ensure_post_dr()
            prev_active: list[tuple[Any, bool]] = []
            for i in range(app.win.getNumDisplayRegions()):
                other = app.win.getDisplayRegion(i)
                if other != dr:
                    prev_active.append((other, bool(other.isActive())))
                    other.setActive(False)
            for buf in (depth_buf, linear_buf):
                if buf is not None:
                    prev_active.append((buf, bool(buf.isActive())))
                    buf.setActive(False)
            pending_gl_out.clear()
            pending_gl_fn.clear()
            pending_gl_fn.append(fn)
            try:
                app.graphicsEngine.renderFrame()
            finally:
                pending_gl_fn.clear()
                for other, was_active in prev_active:
                    other.setActive(was_active)
            err = pending_gl_out.get("error")
            if err is not None:
                raise err
            return pending_gl_out.get("result")

        gpu_capable = False
        adapter_luid: str | None = None
        if sys.platform == "win32" and os.environ.get("RELAY_FORCE_CPU") != "1":
            try:
                def _probe_in_context() -> tuple[bool, dict[str, bool]]:
                    return probe_win32_gl_interop(app.win.getGsg())

                gpu_capable, _ = _run_standalone_gl_op(_probe_in_context)
                if gpu_capable:
                    from relay.transport.gpu_win32 import query_dxgi_primary_adapter_luid

                    adapter_luid = query_dxgi_primary_adapter_luid()
                    if not adapter_luid:
                        gpu_capable = False
            except Exception:
                gpu_capable = False

        transports = ["gpu_win32_nt", "cpu_rgb8_tcp"] if gpu_capable else ["cpu_rgb8_tcp"]
        sync_kinds = ["d3d12_fence"] if gpu_capable else []
        hello_msg: dict[str, Any] = {
            "type": "hello",
            "protocol_version": "0.2.0",
            "adapter_id": adapter_id,
            "token": auth_token,
            "pid": os.getpid(),
            "engine": {"name": "panda3d", "version": str(panda_ver)},
            "capabilities": {
                "transports": transports,
                "sync_kinds": sync_kinds,
                "origin": "bottom_left",
                "colorspace": "srgb_encoded_unorm",
                "depth_plane": True,
                "depth_formats": ["R32_SFLOAT"],
                "depth_shared": gpu_capable,
                "oblique_clip": ["clip_plane"],
                "control_mode": "host_locomotion",
                "platforms": ["windows", "linux"],
                "max_resolution": [1920, 1080],
            },
            "theme": {"title": "LUNE   /   PANDA3D"},
        }
        if adapter_luid is not None:
            hello_msg["adapter_luid"] = adapter_luid
        if scene_variant:
            hello_msg["scene_variant"] = scene_variant

        gpu_producer = Win32GpuProducer()
        sock = socket.create_connection((host, port))
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            _send_v02(sock, hello_msg)
            ack = _recv_v02(sock)
            if not ack or not ack.get("accepted"):
                sys.exit(1)

            projection = ack.get("projection")
            if projection is not None:
                app.camLens.setNearFar(float(projection["near_m"]), float(projection["far_m"]))
            selected_transport = ack.get("selected_transport", "cpu_rgb8_tcp")
            if selected_transport != "gpu_win32_nt":
                _ensure_cpu_color_texture()

            score = 0
            last_ipc_send_us = 0
            mtype: Any = None
            while True:
                # After the reply, whichever path sent it, so the added frame latency is negligible
                # (about 0.15 ms [SW: llvmpipe]).
                if mtype == "frame_req":
                    _collect_unused_states()
                msg = _recv_v02(sock)
                if msg is None:
                    break
                mtype = msg.get("type")
                if mtype == "heartbeat":
                    _send_v02(
                        sock,
                        {
                            "type": "heartbeat_ack",
                            "seq": int(msg.get("seq", 0)),
                            "monotonic_ms": int(time.monotonic() * 1000),
                        },
                    )
                    continue
                if mtype == "surface_init":
                    def _open_surface(m: dict[str, Any] = msg) -> dict[str, Any]:
                        return gpu_producer.handle_surface_init(m)

                    ack_msg = _run_standalone_gl_op(_open_surface)
                    if ack_msg.get("ok") and msg.get("plane") == "depth":
                        # Everything that can fail is made before the host hears that the plane works.
                        try:
                            _set_depth_passes(True, True)
                            app.graphicsEngine.renderFrame()
                            _run_standalone_gl_op(_linear_depth_gl_texture)
                        except Exception as exc:
                            _run_standalone_gl_op(lambda m=msg: gpu_producer.handle_surface_teardown(m))
                            ack_msg.update(ok=False, error=f"Failed to set up the linear depth pass: {exc}")
                        _set_depth_passes(False, False)
                    if ack_msg.get("ok") and state_gl_procs is None and sys.platform == "win32":
                        try:
                            state_gl_procs = _run_standalone_gl_op(_resolve_win32_state_gl_procs)
                        except Exception as exc:
                            try:
                                _run_standalone_gl_op(gpu_producer.close)
                            except Exception:
                                gpu_producer.close()
                            ack_msg = {
                                "type": "surface_ack",
                                "surface_id": str(msg.get("surface_id", "")),
                                "ok": False,
                                "error": f"Failed to resolve Win32 GL state entry points: {exc}",
                            }
                    _send_v02(sock, ack_msg)
                    continue
                if mtype == "slot_release":
                    gpu_producer.handle_slot_release(msg, defer_slot_wait=True)
                    continue
                if mtype == "surface_teardown":
                    if gpu_producer.active:
                        _run_standalone_gl_op(lambda m=msg: gpu_producer.handle_surface_teardown(m))
                    else:
                        gpu_producer.handle_surface_teardown(msg)
                    continue
                if mtype == "shutdown":
                    break
                if mtype != "frame_req":
                    continue

                t0 = time.perf_counter_ns()
                frame_id = int(msg["frame_id"])
                sim_t = float(msg.get("sim_time_s", 0.0))
                active = bool(msg.get("active", False))
                skip_render = bool(msg.get("skip_render", False))
                cam = msg.get("camera", {})
                x = float(cam.get("x", 0.0))
                y = float(cam.get("y", 1.6))
                z = float(cam.get("z", 0.0))
                yaw = float(cam.get("yaw", 0.0))
                pitch = float(cam.get("pitch", 0.0))
                _set_fov(float(cam.get("fov_v_deg", 60.0)))

                score = _tick_scene(x, z, yaw, sim_t, active, score, pitch=pitch, y=y)

                if skip_render:
                    _set_depth_passes(False, False)
                    _send_v02(
                        sock,
                        {
                            "type": "frame_resp",
                            "frame_id": frame_id,
                            "status": "ok",
                            "hud_kv": {"score": score},
                            "events": [],
                            "inline_planes": [],
                        },
                    )
                    continue

                request_depth = bool(msg.get("request_depth", False))
                _apply_oblique_clip(msg.get("oblique_clip_plane"))
                use_gpu = (
                    gpu_producer.active
                    and "surface_slot" in msg
                    and msg["surface_slot"] is not None
                )
                share_depth = (
                    use_gpu
                    and request_depth
                    and gpu_producer.depth_surface_id is not None
                    and msg.get("depth_surface_id") == gpu_producer.depth_surface_id
                )
                _set_depth_passes(request_depth, share_depth)
                if use_gpu:
                    slot_idx = int(msg["surface_slot"])
                    want_barcode = bool(msg.get("debug_barcode", False))
                    deferred_resp: dict[str, Any] = {}
                    t_render_end = [0]

                    def _gpu_commit_in_context() -> None:
                        assert state_gl_procs is not None
                        t_render_end[0] = time.perf_counter_ns()
                        prev_draw = ctypes.c_int32(0)
                        prev_read = ctypes.c_int32(0)
                        state_gl_procs["glGetIntegerv"](
                            _GL_DRAW_FRAMEBUFFER_BINDING, ctypes.byref(prev_draw)
                        )
                        state_gl_procs["glGetIntegerv"](
                            _GL_READ_FRAMEBUFFER_BINDING, ctypes.byref(prev_read)
                        )
                        scissor_was_enabled = bool(state_gl_procs["glIsEnabled"](_GL_SCISSOR_TEST))
                        if scissor_was_enabled:
                            state_gl_procs["glDisable"](_GL_SCISSOR_TEST)
                        barcode_cb = None
                        if want_barcode:
                            def _bc(s: int, fid: int, w: int, h: int) -> None:
                                _stamp_barcode_gl_scissor(
                                    state_gl_procs,
                                    gpu_producer.ring.fbos[s],
                                    fid,
                                    w,
                                    h,
                                )
                            barcode_cb = _bc

                        def _restore_fbos() -> None:
                            if scissor_was_enabled:
                                state_gl_procs["glEnable"](_GL_SCISSOR_TEST)
                            state_gl_procs["glBindFramebuffer"](
                                _GL_READ_FRAMEBUFFER, prev_read.value
                            )
                            state_gl_procs["glBindFramebuffer"](
                                _GL_DRAW_FRAMEBUFFER, prev_draw.value
                            )

                        try:
                            gpu_producer.produce_and_commit(
                                frame_id=frame_id,
                                slot=slot_idx,
                                src_fbo=prev_draw.value,
                                width=W,
                                height=H,
                                hud_kv={"score": score},
                                events=[],
                                barcode_fn=barcode_cb,
                                after_flush_fn=_restore_fbos,
                                depth_texture=_linear_depth_gl_texture() if share_depth else None,
                                send_fn=lambda resp: deferred_resp.update(resp),
                            )
                        except BaseException:
                            _restore_fbos()
                            raise

                    _ensure_post_dr()
                    pending_gl_out.clear()
                    pending_gl_fn.clear()
                    pending_gl_fn.append(_gpu_commit_in_context)
                    try:
                        app.graphicsEngine.renderFrame()
                    finally:
                        pending_gl_fn.clear()
                    err = pending_gl_out.get("error")
                    if err is not None:
                        raise err
                    if not deferred_resp:
                        raise RuntimeError("post_dr GL commit callback did not execute")

                    t_after_gpu = t_render_end[0] or time.perf_counter_ns()
                    payload = b""
                    t_depth = time.perf_counter_ns()
                    if request_depth and not share_depth:
                        depth_bytes = _read_depth_r32f()
                        deferred_resp["inline_planes"] = [
                            {"plane": "depth", "format": "R32_SFLOAT", "byte_len": len(depth_bytes)}
                        ]
                        payload = depth_bytes
                    if request_depth:
                        deferred_resp["projection"] = _projection()
                    if msg.get("telemetry"):
                        deferred_resp["telemetry"] = {
                            "render_us": (t_after_gpu - t0) // 1000,
                            "readback_us": (
                                (time.perf_counter_ns() - t_depth) // 1000 if payload else 0
                            ),
                            "convert_us": 0,
                            "ipc_send_us": last_ipc_send_us,
                            "frames_drawn": frame_clock.getFrameCount(),
                        }
                    t4 = time.perf_counter_ns()
                    _send_v02(sock, deferred_resp, payload)
                    last_ipc_send_us = (time.perf_counter_ns() - t4) // 1000
                    continue

                # CPU RGB8 path (permanent golden reference or auto-mode fallback)
                _ensure_cpu_color_texture()
                app.graphicsEngine.renderFrame()
                t1 = time.perf_counter_ns()
                ram = color_tex.getRamImageAs("RGB")
                t2 = time.perf_counter_ns()
                rgb = memoryview(ram).tobytes()
                if msg.get("debug_barcode"):
                    import numpy as np
                    from relay.transport.barcode import stamp_barcode

                    # Panda3D stores pixels bottom-up; top and bottom barcode strips are
                    # symmetric, so flipping vertically on the host preserves the MSB-first code.
                    arr = np.frombuffer(rgb, dtype=np.uint8).reshape(H, W, 3).copy()
                    stamp_barcode(arr, frame_id)
                    rgb = arr.tobytes()
                inline_planes = [{"plane": "color", "format": "RGB8", "byte_len": len(rgb)}]
                payload = rgb
                if request_depth:
                    depth_bytes = _read_depth_r32f()
                    inline_planes.append(
                        {"plane": "depth", "format": "R32_SFLOAT", "byte_len": len(depth_bytes)}
                    )
                    payload = rgb + depth_bytes
                t3 = time.perf_counter_ns()
                resp = {
                    "type": "frame_resp",
                    "frame_id": frame_id,
                    "status": "ok",
                    "hud_kv": {"score": score},
                    "events": [],
                    "inline_planes": inline_planes,
                }
                if request_depth:
                    resp["projection"] = _projection()
                if msg.get("telemetry"):
                    resp["telemetry"] = {
                        "render_us": (t1 - t0) // 1000,
                        "readback_us": (t2 - t1) // 1000,
                        "convert_us": (t3 - t2) // 1000,
                        "ipc_send_us": last_ipc_send_us,
                        "frames_drawn": frame_clock.getFrameCount(),
                    }
                t4 = time.perf_counter_ns()
                _send_v02(sock, resp, payload)
                last_ipc_send_us = (time.perf_counter_ns() - t4) // 1000
        finally:
            if gpu_producer.active and post_dr is not None:
                try:
                    _run_standalone_gl_op(gpu_producer.close)
                except Exception:
                    gpu_producer.close()
            else:
                gpu_producer.close()
            sock.close()

    try:
        if v02_mode:
            _run_v02()
        else:
            s = socket.create_connection(("127.0.0.1", int(positional[0])))
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.sendall(f"moon {positional[1]}\n".encode())
            score = 0
            last_ipc_send_us = 0
            for line in s.makefile("rb"):
                r = json.loads(line)
                t0 = time.perf_counter_ns()
                score = _tick_scene(
                    r["x"],
                    r["z"],
                    r["yaw"],
                    r["t"],
                    r["active"],
                    score,
                    pitch=float(r.get("pitch", 0.0)),
                )
                app.graphicsEngine.renderFrame()
                t1 = time.perf_counter_ns()
                ram = color_tex.getRamImageAs("RGB")
                t2 = time.perf_counter_ns()
                rgb = memoryview(ram).tobytes()
                t3 = time.perf_counter_ns()
                if r.get("telemetry"):
                    header = (
                        f"{r['id']} {score} {len(rgb)} "
                        f"{(t1 - t0) // 1000} {(t2 - t1) // 1000} {(t3 - t2) // 1000} {last_ipc_send_us}\n"
                    ).encode()
                else:
                    header = f"{r['id']} {score} {len(rgb)}\n".encode()
                t4 = time.perf_counter_ns()
                s.sendall(header + rgb)
                last_ipc_send_us = (time.perf_counter_ns() - t4) // 1000
                _collect_unused_states()
    finally:
        try:
            app.destroy()
        except Exception:
            pass


if __name__ == "__main__":
    main()
