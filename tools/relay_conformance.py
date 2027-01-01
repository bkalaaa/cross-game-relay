"""Automated Relay Protocol v1.0 / v0.2 adapter conformance harness.

Usage:
  python tools/relay_conformance.py --manifest <path/to/adapter.json> \
      [--width 160] [--height 90] [--out-dir <dir>] [--require-verified]

A manifest can also be a list of worlds, as in adapters.json; pick one with --id. Such an entry has no
capabilities of its own, so the ones in the adapter's hello count.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import re
import secrets
import socket
import struct
import subprocess
import sys
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

import numpy as np

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from relay.compositor.registry import registered_compositor_transports
from relay.console import allow_any_text
from relay.portal.depth import ProjectionRange
from relay.portal.geometry import Player
from relay.portal.oblique import exit_clip_plane
from relay.portal.transforms import CameraPose, PortalFrame
from relay.session.handshake import (
    SUPPORTED_PLATFORMS,
    VALID_OBLIQUE_CLIP_MODES,
    apply_gpu_args,
    load_adapter_manifest,
    negotiate_hello,
    resolve_adapter_command,
    set_variant_env,
)
from relay.session.supervision import AdapterFailure, ProcessSupervisor, SocketBuffer
from relay.transport.framing import (
    ERR_BAD_TOKEN,
    ERR_VERSION_MISMATCH,
    PROTOCOL_VERSION_V10,
    FrameChannel,
    ProtocolError,
)
from relay.transport.registry import KNOWN_TRANSPORTS
from relay.transport.ring import DEFAULT_FRAME_TIMEOUT_MS
from tools._json_schema import message_problems, problems as schema_problems
from tools._process_metrics import process_private_bytes, process_tree
from tools.analytic_depth import (
    AXIS_MARKERS,
    BACKDROP,
    EXIT_MARKER,
    MARKERS_VARIANT,
    PILLAR,
    PILLAR_VARIANT,
    WALL,
    WALL_VARIANT,
    interior,
    render_depth,
)

_CHECK_NAMES = (
    "manifest",
    "handshake_and_auth",
    "heartbeat",
    "axis_markers",
    "skip_render",
    "render_on_request",
    "camera_rotation",
    "memory_growth",
    "clean_shutdown",
    "depth_plane",
    "shared_depth",
    "exit_clip",
    "capability_fallback",
    "rejection",
    "disconnect",
    "newer_host",
    "messages",
)
# Each of these starts the adapter again. The first process answers the others.
_OWN_PROCESS = (
    "axis_markers", "depth_plane", "shared_depth", "exit_clip", "capability_fallback", "rejection", "disconnect",
    "newer_host",
)
CONNECT_TIMEOUT_S = 25.0  # the same as in a session, because a game may have to load first
SHUTDOWN_TIMEOUT_S = 3.0  # more than the second that a session gives
EXIT_TIMEOUT_S = 5.0  # for an adapter whose hello was rejected or whose host has gone

# Deliberately not the defaults, so an adapter that ignores hello_ack.projection fails.
DEPTH_CHECK_PROJECTION = ProjectionRange(near_m=0.1, far_m=40.0)
# The compositors' occlusion epsilon: a larger error would show up at contact edges.
DEPTH_MAX_ERROR_M = 0.005
# Share of the pillar's pixels that must be right in each view. The rest may show the world's own ground
# or other objects that cover a little of the pillar.
DEPTH_MIN_SHARE = 0.95
# Below this many pillar pixels in a view, a few covered ones would decide the result.
DEPTH_MIN_PIXELS = 100
# (yaw, pitch) at x=0, z=4.3. The second shows the pillar about 38 degrees off axis, where Euclidean
# distance is a quarter longer than planar depth. The others find a vertical flip or a wrong pitch sign.
DEPTH_CHECK_VIEWS = ((0.0, 0.0), (-0.35, 0.0), (0.1, 0.3), (0.1, -0.3))

# (x, y, z, yaw, pitch) to look at the axis markers from: straight, turned right, looking up, and moved.
MARKER_CHECK_VIEWS = (
    (0.0, 1.6, 4.3, 0.0, 0.0),
    (0.0, 1.6, 4.3, 0.35, 0.0),
    (0.0, 1.6, 4.3, 0.0, 0.25),
    (0.5, 2.0, 3.8, -0.2, -0.1),
)
# A pixel has a marker's colour if that channel is at least this bright and the other two at most half of it.
MARKER_MIN_LEVEL = 100
# Share of the markers' pixels that must be right in each view, and the least number of each to judge by.
MARKER_MIN_SHARE = 0.95
MARKER_MIN_PIXELS = 20

# (x, z, yaw, pitch) of cameras behind the doorway, as the host sends them for the world seen through it:
# straight, strafed, oblique, looking up, looking down.
CLIP_CHECK_VIEWS = (
    (0.0, -4.3, math.pi, 0.0),
    (1.6, -3.0, math.pi, 0.0),
    (-2.2, -2.6, math.pi - 0.5, 0.0),
    (0.0, -4.0, math.pi, 0.35),
    (-0.6, -3.0, math.pi + 0.2, -0.2),
)
# Share of the pixels of the wall, marker, backdrop and sky that must be right, and the least number to
# judge by.
CLIP_MIN_SHARE = 0.95
CLIP_MIN_PIXELS = 100
# Channel tolerance around the colour that an adapter was seen to give one of them.
CLIP_COLOR_TOLERANCE = 12
# How far the low channel of a colour must stay below the other two. Bright exposure washes colours out.
CLIP_MIN_HUE = 25
# Planes just behind and just in front of the wall (z from -0.85 to -0.75) find an offset or unit error. They
# lie outside the wall, so that a world may draw back faces too. Together with the doorway's own plane they
# reject a plane that lies about 2 cm too far beyond the doorway or, for a wall without back faces, about
# 12 cm too far behind it. Smaller errors pass.
CLIP_BEHIND_WALL_Z, CLIP_BEFORE_WALL_Z = -0.87, -0.73

# (x, z, yaw) to look around from, and (yaw offset, pitch) of each look. A picture taken from one spot
# turns with the camera in a way that follows from the angles alone, so this needs no special scene.
ROTATION_SPOTS = ((0.0, 4.3, 0.0), (-2.9, 2.0, math.pi / 2), (0.3, 0.3, 2.8))
ROTATION_LOOKS = ((0.0, 0.3), (0.0, -0.3), (0.3, 0.25), (-0.3, -0.25))
# Mistakes to tell apart from a right camera: name -> (yaw, pitch) to camera-to-world rotation.
ROTATION_MISTAKES = {
    "pitch is ignored": lambda yaw, pitch: _rotation(yaw, 0.0),
    "pitch has the wrong sign": lambda yaw, pitch: _rotation(yaw, -pitch),
    "pitch is too large or small": lambda yaw, pitch: _rotation(yaw, 1.2 * pitch),
    "yaw is ignored": lambda yaw, pitch: _rotation(0.0, pitch),
    "yaw has the wrong sign": lambda yaw, pitch: _rotation(-yaw, pitch),
    "yaw and pitch are applied in the wrong order, which tilts the horizon": lambda yaw, pitch: (
        _rotation(0.0, pitch) @ _rotation(yaw, 0.0)
    ),
    "the camera is rolled to the left": lambda yaw, pitch: _rotation(yaw, pitch) @ _roll(0.1),
    "the camera is rolled to the right": lambda yaw, pitch: _rotation(yaw, pitch) @ _roll(-0.1),
}
ROTATION_IGNORED = ("pitch is ignored", "yaw is ignored")
# Only detail is compared: each picture minus its own average over about a fifth of its height. That takes
# out most of what a camera adds by itself, such as a vignette, a flashlight or automatic exposure.
ROTATION_DETAIL_RADIUS = 0.1  # of the height
# A mistake counts as visible in a pair of pictures if it would change the detail of the second by this much
# on average (8-bit levels).
ROTATION_MIN_CONTRAST = 1.0
# Rest left unexplained by the right rotation, as a share of what the mistake leaves. At most this: right.
ROTATION_MAX_ERROR_RATIO = 0.6
# At least this, and the mistake itself explains the picture to this share of the difference between the
# two: the adapter makes that mistake. Anything in between is not verified.
ROTATION_MISTAKE_RATIO = 1.8
ROTATION_MISTAKE_REST = 0.6

RENDER_CHECK_IDLE_S = 0.25  # long enough for a free-running engine to draw several frames

# A per-frame leak grows in every window. Everything else has a window that does not: a one-off
# allocation (cache, pool) shows up in only one, and a garbage-collected heap (JVM, .NET, Unity) stops
# growing or shrinks once it is collected. So the check passes at the first window within the limit and
# fails only if none is. The limit is 55 KB per frame: this short check finds gross leaks only, and the
# 10,000-frame soak of the hardware verifiers finds smaller ones.
MEMORY_WARMUP_FRAMES = 60
MEMORY_WINDOW_FRAMES = 150
MEMORY_MAX_WINDOWS = 10
MEMORY_MAX_WINDOW_GROWTH_MB = 8.0

_NOT_ADVERTISED = {"passed": True, "not_run": True, "detail": "not advertised, nothing to check"}

_CLIP_SCENE_NOTE = (
    "If the clipping is right, check the exit_wall scene: the world's own objects must not hide its boxes or "
    "use their colours, and effects that change or spread colours over the screen must be off (bloom, "
    "vignette, fog, film grain, temporal antialiasing, motion blur)"
)
# name -> (index of the channel that is low, name in messages)
_CLIP_COLORS = {"wall": (1, "magenta wall"), "marker": (2, "yellow marker"), "backdrop": (0, "cyan backdrop")}


_ADAPTER_MESSAGES = ("hello", "frame_resp", "surface_ack", "heartbeat", "heartbeat_ack", "error")


class _CheckedChannel(FrameChannel):
    """A channel that compares every message of the adapter with its JSON Schema."""

    def __init__(self, sbuf: SocketBuffer, faults: list[str]) -> None:
        super().__init__(sbuf)
        self._faults = faults

    def pop_frame(self) -> tuple[dict[str, Any], list[bytes]] | None:
        frame = super().pop_frame()
        if frame is not None:
            kind = frame[0].get("type")
            found = message_problems(frame[0])
            if not found and kind not in _ADAPTER_MESSAGES:
                found = [f"{kind} is a message of the host"]
            self._faults.extend(text for text in found if text not in self._faults)
        return frame


def _write_rgb_png(path: Path, rgb: np.ndarray) -> None:
    """Minimal dependency-free RGB8 PNG writer for optional diagnostic captures."""
    height, width, _ = rgb.shape
    raw_rows = b"".join(b"\x00" + rgb[y].tobytes() for y in range(height))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw_rows, level=6))
        + _chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def _extract_rgb_frame(
    msg: dict[str, Any],
    planes: list[bytes],
    width: int,
    height: int,
    origin: str,
) -> np.ndarray:
    inline_meta = msg.get("inline_planes") or []
    if len(inline_meta) != len(planes):
        raise AssertionError("inline_planes metadata count does not match raw plane count")
    expected_bytes = width * height * 3
    for entry, payload in zip(inline_meta, planes):
        if entry.get("plane") == "color":
            if entry.get("format") != "RGB8":
                raise AssertionError(f"Expected RGB8 color plane, got {entry.get('format')!r}")
            if len(payload) != expected_bytes:
                raise AssertionError(
                    f"Color plane byte count mismatch: got {len(payload)}, expected {expected_bytes}"
                )
            arr = np.frombuffer(payload, dtype=np.uint8).reshape(height, width, 3)
            if origin == "bottom_left":
                arr = arr[::-1]
            return arr.copy()
    raise AssertionError("frame_resp missing inline 'color' plane")


def _is_valid_protocol_version(version: Any) -> bool:
    if not isinstance(version, str):
        return False
    parts = version.split(".")
    return (
        len(parts) == 3
        and (parts[0], parts[1]) in (("0", "2"), ("1", "0"))
        and parts[2].isascii()
        and parts[2].isdigit()
    )


def _request_frame(
    channel: FrameChannel,
    frame_id: int,
    *,
    x: float = 0.0,
    y: float = 1.6,
    z: float = 4.3,
    yaw: float = 0.0,
    pitch: float = 0.0,
    sim_time_s: float = 0.0,
    dt_s: float = 1.0 / 60.0,
    active: bool = True,
    skip_render: bool = False,
    request_depth: bool = False,
    clip_plane: list[float] | None = None,
    telemetry: bool = False,
    camera: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
    timeout_s: float = 10.0,
) -> tuple[dict[str, Any], list[bytes]]:
    channel.send_frame(
        {
            "type": "frame_req",
            "frame_id": frame_id,
            "sim_time_s": sim_time_s,
            "dt_s": dt_s,
            "active": active,
            "skip_render": skip_render,
            **({"telemetry": True} if telemetry else {}),
            "camera": camera or CameraPose(x, y, z, yaw, pitch).to_wire(60.0),
            **(extra or {}),
            **({"request_depth": True} if request_depth else {}),
            **({"oblique_clip_plane": clip_plane} if clip_plane is not None else {}),
        },
        timeout_s=5.0,
    )
    deadline = time.monotonic() + timeout_s
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError(f"Timed out waiting for frame_resp {frame_id}")
        msg, planes = channel.recv_frame(timeout_s=rem)
        mtype = msg.get("type")
        if mtype == "heartbeat":
            channel.send_frame(
                {
                    "type": "heartbeat_ack",
                    "seq": int(msg.get("seq", 0)),
                    "monotonic_ms": int(time.monotonic() * 1000),
                },
                timeout_s=1.0,
            )
            continue
        if mtype != "frame_resp":
            why = f": {msg.get('detail')}" if mtype == "error" else ""
            raise AssertionError(f"Expected frame_resp, got {mtype!r}{why}")
        if msg.get("frame_id") != frame_id:
            raise AssertionError(f"Expected frame_id={frame_id}, got {msg.get('frame_id')!r}")
        return msg, planes


_LIST_SET_TRAITS = frozenset(
    {"platforms", "transports", "sync_kinds", "depth_formats", "oblique_clip"}
)


def _exact_trait_equal(a: Any, b: Any) -> bool:
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_exact_trait_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_exact_trait_equal(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


def _verify_capabilities_match(
    manifest_caps: dict[str, Any],
    hello_caps: dict[str, Any],
) -> None:
    for trait, expected in manifest_caps.items():
        if trait not in hello_caps:
            raise AssertionError(
                f"Capability mismatch on {trait!r}: missing from hello.capabilities"
            )
        actual = hello_caps[trait]
        if trait in _LIST_SET_TRAITS:
            if not (
                isinstance(expected, list)
                and isinstance(actual, list)
                and all(isinstance(x, str) for x in expected)
                and all(isinstance(x, str) for x in actual)
                and set(expected) == set(actual)
            ):
                raise AssertionError(
                    f"Capability mismatch on {trait!r}: manifest={expected!r}, hello={actual!r}"
                )
        elif not _exact_trait_equal(expected, actual):
            raise AssertionError(
                f"Capability mismatch on {trait!r}: manifest={expected!r}, hello={actual!r}"
            )
    extra = sorted(set(hello_caps) - set(manifest_caps) - {"depth_shared_reason"})
    if manifest_caps and extra:
        raise AssertionError(f"Capability mismatch: hello has {', '.join(extra)}, the manifest does not")


def _without_missing_gpu(manifest_caps: dict[str, Any], hello_caps: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Return the manifest's capabilities as far as this computer can offer them, and a note.

    A GPU transport depends on the graphics driver, so an adapter leaves it out of ``hello`` where it does
    not work. So does a shared depth plane. Everything else must be the same everywhere.
    """
    if manifest_caps.get("depth_shared") is True and hello_caps.get("depth_shared") is not True:
        caps = {name: value for name, value in manifest_caps.items() if name != "depth_shared"}
        caps.update({name: hello_caps[name] for name in ("depth_shared",) if name in hello_caps})
        caps, note = _without_missing_gpu(caps, hello_caps)
        why = hello_caps.get("depth_shared_reason")
        return caps, f"{note}, no shared depth here{f' ({why})' if why else ''}"
    live = hello_caps.get("transports")
    promised = manifest_caps.get("transports")
    if not isinstance(live, list) or not isinstance(promised, list):
        return manifest_caps, ""
    missing = [name for name in promised if str(name).startswith("gpu_") and name not in live]
    if not missing:
        return manifest_caps, ""
    caps = {**manifest_caps, "transports": [name for name in promised if name not in missing]}
    if not any(str(name).startswith("gpu_") for name in caps["transports"]):
        caps["sync_kinds"] = hello_caps.get("sync_kinds", [])
    return caps, f", not available here: {', '.join(missing)}"


def _launch_adapter(
    supervisor: ProcessSupervisor,
    manifest: dict[str, Any],
    cmd: list[str],
    token: str,
    width: int,
    height: int,
    connect_timeout_s: float,
    out_dir: Path | None,
    scene_variant: str = "",
    faults: list[str] | None = None,
) -> tuple[subprocess.Popen[Any], FrameChannel]:
    """Start the adapter process and return it with the channel it connected."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(0.25)
        port = str(listener.getsockname()[1])

        full_cmd = cmd + ["--port", port, "--width", str(width), "--height", str(height)]
        if any(token in arg for arg in full_cmd):
            raise AssertionError("Auth token leaked into command argv")

        env = dict(os.environ)
        env["RELAY_AUTH_TOKEN"] = token
        env["RELAY_HOST"] = "127.0.0.1"
        env["RELAY_PORT"] = port
        env["RELAY_ADAPTER_ID"] = str(manifest["id"])
        set_variant_env(env, scene_variant)
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            env["RELAY_META_OUT"] = str(out_dir / f"env_{manifest['id']}.json")

        proc = supervisor.spawn(full_cmd, adapter_id=str(manifest["id"]), env=env)
        deadline = time.monotonic() + connect_timeout_s
        while True:
            dead = supervisor.check_alive()
            if dead is not None:
                raise AdapterFailure(
                    f"Adapter exited before connecting (rc={dead[1]})"
                    + supervisor.log_excerpt(str(manifest["id"]))
                )
            if time.monotonic() > deadline:
                raise TimeoutError(f"Timed out waiting for adapter connection after {connect_timeout_s}s")
            try:
                conn, _ = listener.accept()
                break
            except socket.timeout:
                continue
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    conn.setblocking(False)
    return proc, _CheckedChannel(SocketBuffer(conn), faults if faults is not None else [])


def _extract_depth(
    msg: dict[str, Any], planes: list[bytes], width: int, height: int, origin: str
) -> np.ndarray:
    meta = msg.get("inline_planes") or []
    entries = [(e, p) for e, p in zip(meta, planes) if e.get("plane") == "depth"]
    if len(entries) != 1:
        raise AssertionError(f"Expected one inline 'depth' plane, got {len(entries)}")
    entry, payload = entries[0]
    if entry.get("format") != "R32_SFLOAT" or len(payload) != width * height * 4:
        raise AssertionError(
            f"Expected {width * height * 4} bytes of R32_SFLOAT depth, got {len(payload)} bytes of "
            f"{entry.get('format')!r}"
        )
    depth = np.frombuffer(payload, dtype="<f4").reshape(height, width)
    return depth[::-1] if origin == "bottom_left" else depth


def _depth_error(got: np.ndarray, want: np.ndarray, inside: np.ndarray) -> np.ndarray:
    """Return how far each pillar pixel lies outside the analytic depth of its 3x3 neighbourhood.

    The neighbourhood allows for a sample that is not at the pixel centre, as with the jitter of
    temporal antialiasing.
    """
    pad = np.pad(want, 1, mode="edge")
    near = np.lib.stride_tricks.sliding_window_view(pad, (3, 3))[inside]
    values = got[inside]
    return np.maximum(near.min(axis=(1, 2)) - values, values - near.max(axis=(1, 2))).clip(min=0.0)


class _NoSharedDepth(Exception):
    """Shared depth cannot be checked here, and that is not a fault of the adapter. The text says why."""


class _SharedSurfaces:
    """The host's side of a colour and a depth surface, for one adapter.

    The two factories are for tests without a GPU; the defaults are the real Windows classes.
    """

    def __init__(
        self,
        width: int,
        height: int,
        ring_factory: Callable[[int, int, int], Any] | None = None,
        gl_ring_factory: Callable[[], Any] | None = None,
    ) -> None:
        from relay.compositor.gpu_compositor import GpuShaderCompositor

        if ring_factory is None or gl_ring_factory is None:
            from relay.transport.d3d12_ring import D3D12SharedRing
            from relay.transport.win32_gl_interop import Win32GLSharedRing

            ring_factory, gl_ring_factory = D3D12SharedRing, Win32GLSharedRing
        self._compositor = GpuShaderCompositor(width=width, height=height)
        self._ring: Any = None
        self._gl_ring: Any = None
        self._fence_value = 0
        try:
            self._ring = ring_factory(width, height, 3)
            with self._compositor._ctx:
                self._gl_ring = gl_ring_factory()
        except BaseException:
            self.close()
            raise

    @property
    def adapter_luid(self) -> str:
        """The graphics card that the textures are on."""
        return self._ring.adapter_luid

    def offer(self, channel: FrameChannel, origin: str, child_pid: int) -> None:
        try:
            color = self._ring.to_win32_channel(surface_id="conformance_color", origin=origin)
            depth = self._ring.create_depth_channel(
                surface_id="conformance_depth", color_surface_id="conformance_color", origin=origin
            )
            with self._compositor._ctx:
                self._gl_ring.import_from_surface_init(color.surface_init_message(), close_handles_after_import=False)
                self._gl_ring.import_depth(depth.surface_init_message(), close_handles_after_import=False)
        except Exception as exc:  # The adapter has no part in this.
            raise _NoSharedDepth(f"the host cannot use its own surfaces on this computer ({exc})") from exc
        for surface in (color, depth):
            offer = surface.export_to_child(child_pid)
            surface.close_host_handles()
            channel.send_frame(offer, timeout_s=5.0)
            reply, _ = channel.recv_frame(timeout_s=15.0)
            if (reply.get("type"), reply.get("surface_id"), reply.get("ok")) != (
                "surface_ack", offer["surface_id"], True,
            ):
                raise AssertionError(f"{offer['plane']} surface_init was not accepted: {reply!r}")

    def request(self, channel: FrameChannel, frame_id: int, *, depth: bool, **pose: float) -> dict[str, Any]:
        """Render one frame into a slot and return the reply. Call ``read_depth`` and ``release`` next."""
        extra = {"surface_id": "conformance_color", "surface_slot": frame_id % 3}
        if depth:
            extra["depth_surface_id"] = "conformance_depth"
        msg, planes = _request_frame(channel, frame_id, request_depth=depth, extra=extra, **pose)
        if msg.get("surface_id") != "conformance_color" or msg.get("surface_slot") != frame_id % 3 or planes:
            raise AssertionError(f"expected the frame in slot {frame_id % 3} and nothing inline, got {msg!r}")
        value = msg.get("fence_value")
        if not isinstance(value, int) or value <= self._fence_value:
            raise AssertionError(f"fence_value must rise above {self._fence_value}, got {value!r}")
        self._fence_value = value
        self._await_fence(value, "the adapter's")
        with self._compositor._ctx:
            self._gl_ring.wait_slot(frame_id % 3, value)
        return msg

    def _await_fence(self, value: int, whose: str) -> None:
        if not self._ring.wait_fence_bounded(value, DEFAULT_FRAME_TIMEOUT_MS):
            raise AssertionError(
                f"the GPU did not reach {whose} fence value {value} within {DEFAULT_FRAME_TIMEOUT_MS / 1000:g} s, "
                "or the GPU device was lost"
            )

    def read_depth(self, frame_id: int, origin: str) -> np.ndarray:
        depth = self._compositor.read_fbo_depth(self._gl_ring.depth.fbos[frame_id % 3])
        return depth[::-1] if origin == "bottom_left" else depth

    def release(self, channel: FrameChannel, frame_id: int) -> None:
        self._fence_value += 1
        with self._compositor._ctx:
            self._gl_ring.signal_slot_and_flush(frame_id % 3, self._fence_value)
        # Before the next request, or a late signal could set the fence back below the adapter's (ADR-021).
        self._await_fence(self._fence_value, "the host's own")
        channel.send_frame(
            {
                "type": "slot_release",
                "surface_id": "conformance_color",
                "slot": frame_id % 3,
                "release_fence_value": self._fence_value,
            },
            timeout_s=5.0,
        )

    def close(self) -> None:
        if self._gl_ring is not None:
            with self._compositor._ctx:
                self._gl_ring.close()
        if self._ring is not None:
            self._ring.close()
        self._compositor.close()


def _explain_no_shared_depth(hello: dict[str, Any], ack: dict[str, Any]) -> None:
    """Raise with the reason why an accepted adapter got no shared depth."""
    caps = hello["capabilities"]
    if not caps.get("depth_shared"):
        raise _NoSharedDepth(caps.get("depth_shared_reason") or "the adapter does not offer one here")
    luid = hello.get("adapter_luid")
    if not re.fullmatch("0x[0-9a-f]{8}_0x[0-9a-f]{8}", str(luid)):
        raise AssertionError(f"hello.adapter_luid must name the graphics card as 0x00000000_0x0000abcd, got {luid!r}")
    if "fallback_reason" in ack:  # The host cannot take it, or the adapter is on another graphics card.
        raise _NoSharedDepth(f"the adapter offers one, but the host cannot use it: {ack['detail']}")
    raise AssertionError(
        "depth_shared is advertised without all that it needs: depth_plane, the R32_SFLOAT format, the "
        "gpu_win32_nt transport and d3d12_fence"
    )


@contextlib.contextmanager
def _variant_session(
    manifest: dict[str, Any],
    cmd: list[str],
    variant: str,
    projection: ProjectionRange,
    width: int,
    height: int,
    connect_timeout_s: float,
    log_dir: Path | None,
    faults: list[str] | None = None,
    surfaces: _SharedSurfaces | None = None,
) -> Iterator[tuple[FrameChannel, dict[str, Any], bool]]:
    """Run the adapter with a scene variant; yield (channel, selected features, has the variant).

    With ``surfaces`` the GPU transport is used and they are offered to the adapter first. Raises
    _NoSharedDepth if that cannot be, unless it is the adapter's fault.
    """
    supervisor = ProcessSupervisor(log_dir=log_dir)
    channel: FrameChannel | None = None
    try:
        token = secrets.token_hex(12)
        _, channel = _launch_adapter(
            supervisor, manifest, cmd, token, width, height, connect_timeout_s, None, variant, faults
        )
        hello, _ = channel.recv_frame(timeout_s=5.0)
        ack = negotiate_hello(
            hello,
            expected_token=token,
            connected_ids=set(),
            allowed_ids={manifest["id"]},
            requested_transport="cpu" if surfaces is None else "auto",
            host_adapter_luid=None if surfaces is None else surfaces.adapter_luid,
            available_compositors=registered_compositor_transports(
                compositor_mode="gpu", win32_gpu_enabled=surfaces is not None
            ),
            projection=projection,
            shared_depth=surfaces is not None,
        )
        if surfaces is not None and ack["accepted"] and not ack["selected_features"].get("depth_shared"):
            _explain_no_shared_depth(hello, ack)
        channel.send_frame(ack, timeout_s=5.0)
        if not ack.get("accepted"):
            raise AssertionError(f"hello_ack rejected: {ack.get('detail')}")
        if surfaces is not None:
            surfaces.offer(channel, str(ack["selected_features"]["origin"]), int(hello["pid"]))
        has_variant = variant in str(hello.get("scene_variant", "")).split("+")
        yield channel, ack["selected_features"], has_variant
        channel.send_frame({"type": "shutdown", "reason": "conformance_complete"}, timeout_s=2.0)
    finally:
        if channel is not None:
            channel.close()
        supervisor.close()


def _marker_share(rgb: np.ndarray, index: np.ndarray, inside: np.ndarray) -> float:
    """Share of the markers' pixels that have their marker's colour. ``index`` is the marker in each pixel."""
    image = rgb.astype(np.int16)
    want = np.clip(index, 0, 2)[..., None]
    own = np.take_along_axis(image, want, axis=-1)[..., 0]
    others = image.copy()
    np.put_along_axis(others, want, 0, axis=-1)
    right = (own >= MARKER_MIN_LEVEL) & (2 * others.max(axis=-1) <= own)
    return float(right[inside].mean())


# What a wrong picture looks like -> how to undo it.
_MARKER_MISTAKES: dict[str, Callable[[np.ndarray], np.ndarray]] = {
    "the picture is mirrored left to right": lambda rgb: rgb[:, ::-1],
    "the picture is upside down; check capabilities.origin and the order of the rows": lambda rgb: rgb[::-1],
    "the picture is turned by half a circle": lambda rgb: rgb[::-1, ::-1],
    "red and blue are swapped; the pixels must be RGB, not BGR": lambda rgb: rgb[..., ::-1],
}


def check_axis_markers(
    manifest: dict[str, Any],
    cmd: list[str],
    *,
    width: int = 160,
    height: int = 90,
    connect_timeout_s: float = CONNECT_TIMEOUT_S,
    log_dir: Path | None = None,
    faults: list[str] | None = None,
) -> dict[str, Any]:
    """Compare pictures with the three boxes of the ``axis_markers`` variant and return the report entry.

    Without the variant or a suitable size the entry has ``verified: False``. Raises AssertionError on a
    wrong picture.
    """
    expected = []
    for view in MARKER_CHECK_VIEWS:
        index = render_depth(list(AXIS_MARKERS.values()), CameraPose(*view), width, height)[1]
        expected.append((index, interior(index)))
    unverified = ""
    if min(int((inside & (index == i)).sum()) for index, inside in expected for i in range(3)) < MARKER_MIN_PIXELS:
        unverified = f"{width}x{height} shows too little of the markers; use a landscape size of at least 160x90"

    with _variant_session(
        manifest, cmd, MARKERS_VARIANT, ProjectionRange(), width, height, connect_timeout_s, log_dir, faults
    ) as (channel, features, has_variant):
        if not has_variant:
            unverified = (
                f"the adapter does not have the scene variant {MARKERS_VARIANT!r}. camera_rotation finds "
                "wrong turns, but a mirrored picture or swapped colours only show with the markers"
            )
        origin = str(features.get("origin", "top_left"))
        pictures = []
        for i, (x, y, z, yaw, pitch) in enumerate(MARKER_CHECK_VIEWS):
            msg, planes = _request_frame(channel, 1 + i, x=x, y=y, z=z, yaw=yaw, pitch=pitch)
            if msg.get("status") != "ok":
                raise AssertionError(f"the frame has status {msg.get('status')!r}")
            pictures.append(_extract_rgb_frame(msg, planes, width, height, origin))
            if log_dir is not None:
                _write_rgb_png(log_dir.parent / f"axis_markers_{i + 1}.png", pictures[-1])
        if unverified:
            return {"passed": True, "verified": False, "detail": f"not verified: {unverified}"}

    shares = [_marker_share(image, *view) for image, view in zip(pictures, expected)]
    if min(shares) < MARKER_MIN_SHARE:
        for mistake, undo in _MARKER_MISTAKES.items():
            if all(_marker_share(undo(image), *view) >= MARKER_MIN_SHARE for image, view in zip(pictures, expected)):
                raise AssertionError(mistake)
        worst = shares.index(min(shares))
        x, y, z, yaw, pitch = MARKER_CHECK_VIEWS[worst]
        colors = ", ".join(
            f"{name} {_marker_share(pictures[worst], expected[worst][0], expected[worst][1] & (expected[worst][0] == i)):.0%}"
            for i, name in enumerate(AXIS_MARKERS)
        )
        straight = "" if worst == 0 or shares[0] < MARKER_MIN_SHARE else (
            " The view straight ahead is right, so check the signs and units of what differs"
        )
        raise AssertionError(
            f"x={x:g} y={y:g} z={z:g} yaw={yaw:g} pitch={pitch:g}: the markers are not where they should be, or "
            f"something hides them or changes their colours. Right pixels: {colors}; {MARKER_MIN_SHARE:.0%} are "
            f"needed. +X is right (red), +Y up (green), -Z ahead (blue).{straight}"
        )
    return {
        "passed": True,
        "verified": True,
        "detail": f"red right, green up, blue ahead: at least {min(shares):.1%} of them right in {len(shares)} views",
    }


def check_depth_plane(
    manifest: dict[str, Any],
    cmd: list[str],
    *,
    width: int = 160,
    height: int = 90,
    connect_timeout_s: float = CONNECT_TIMEOUT_S,
    log_dir: Path | None = None,
    faults: list[str] | None = None,
) -> dict[str, Any]:
    """Check an adapter's depth in a process of its own and return the report entry.

    Depth on request only, value range and reported planes are checked in every world. The depth values
    are compared with the analytic pillar, which needs the ``foreground_pillar`` variant and a size that
    shows it; without them the entry has ``verified: False``. Raises AssertionError on a wrong reply.
    """
    judge = _DepthJudge(width, height)  # Before the launch, so that the adapter never waits for it.
    with _variant_session(
        manifest, cmd, PILLAR_VARIANT, judge.range, width, height, connect_timeout_s, log_dir, faults
    ) as (channel, features, has_variant):
        if not features["depth_plane"]:
            if manifest.get("capabilities", {}).get("depth_plane"):
                raise AssertionError("depth_plane is advertised without the R32_SFLOAT format")
            return dict(_NOT_ADVERTISED)
        judge.require_variant(has_variant)
        origin = str(features.get("origin", "top_left"))

        msg, _ = _request_frame(channel, 1)
        if any(e.get("plane") == "depth" for e in msg.get("inline_planes") or []):
            raise AssertionError("sent depth although frame_req did not request it")

        for i, (yaw, pitch) in enumerate(DEPTH_CHECK_VIEWS):
            msg, planes = _request_frame(channel, 2 + i, yaw=yaw, pitch=pitch, request_depth=True)
            judge.judge(i, msg, _extract_depth(msg, planes, width, height, origin))
        return judge.result()


def check_shared_depth(
    manifest: dict[str, Any],
    cmd: list[str],
    *,
    width: int = 160,
    height: int = 90,
    connect_timeout_s: float = CONNECT_TIMEOUT_S,
    log_dir: Path | None = None,
    faults: list[str] | None = None,
    surfaces_factory: Callable[[int, int], _SharedSurfaces] | None = None,
) -> dict[str, Any]:
    """Check the depth that an adapter writes to a shared surface, with the limits of the inline depth.

    Runs only where the adapter offers it: on Windows with its GPU. The camera moves with every frame, so
    the depth of an earlier frame fails too.
    """
    if surfaces_factory is None:
        if sys.platform != "win32":
            return {"passed": True, "not_run": True, "detail": "not run: shared surfaces need Windows and a GPU"}
        surfaces_factory = _SharedSurfaces
    judge = _DepthJudge(width, height)
    try:
        surfaces = surfaces_factory(width, height)
    except Exception as exc:  # A computer without a usable GPU is not the adapter's fault.
        return {"passed": True, "not_run": True, "detail": f"not run: no shared surfaces on this computer ({exc})"}
    try:
        with _variant_session(
            manifest, cmd, PILLAR_VARIANT, judge.range, width, height, connect_timeout_s, log_dir, faults, surfaces
        ) as (channel, features, has_variant):
            judge.require_variant(has_variant)
            origin = str(features.get("origin", "top_left"))
            msg = surfaces.request(channel, 1, depth=False)
            surfaces.release(channel, 1)
            if "depth_surface_id" in msg:
                raise AssertionError("sent depth although frame_req did not request it")
            for i, (yaw, pitch) in enumerate(DEPTH_CHECK_VIEWS):
                msg = surfaces.request(channel, 2 + i, depth=True, yaw=yaw, pitch=pitch)
                if msg.get("depth_surface_id") != "conformance_depth":
                    raise AssertionError("frame_resp does not say that the depth is in the shared surface")
                got = surfaces.read_depth(2 + i, origin)
                surfaces.release(channel, 2 + i)
                judge.judge(i, msg, got)
            # A host may ask for the inline plane at any time.
            yaw, pitch = DEPTH_CHECK_VIEWS[0]
            slot = (2 + len(DEPTH_CHECK_VIEWS)) % 3
            msg, planes = _request_frame(
                channel,
                2 + len(DEPTH_CHECK_VIEWS),
                yaw=yaw,
                pitch=pitch,
                request_depth=True,
                extra={"surface_id": "conformance_color", "surface_slot": slot},
            )
            if "depth_surface_id" in msg:
                raise AssertionError("wrote shared depth although frame_req did not name the surface")
            judge.judge(0, msg, _extract_depth(msg, planes, width, height, origin))
            return judge.result()
    except _NoSharedDepth as exc:
        return {"passed": True, "not_run": True, "detail": f"no shared depth: {exc}"}
    finally:
        surfaces.close()


class _DepthJudge:
    """Compares depth planes with the analytic pillar."""

    def __init__(self, width: int, height: int) -> None:
        self.range = DEPTH_CHECK_PROJECTION
        self._expected = []
        for yaw, pitch in DEPTH_CHECK_VIEWS:
            want, index = render_depth([PILLAR], CameraPose(0.0, 1.6, 4.3, yaw, pitch), width, height)
            self._expected.append((want, interior(index)))
        self._unverified = ""
        if min(np.count_nonzero(inside) for _, inside in self._expected) < DEPTH_MIN_PIXELS:
            self._unverified = (
                f"{width}x{height} is unsuitable for this check, because its views show too little of the "
                "pillar; use a landscape size of at least 160x90"
            )
        self._lowest_share, self._worst = 1.0, 0.0

    def require_variant(self, has_variant: bool) -> None:
        if not has_variant:
            self._unverified = f"the adapter does not have the scene variant {PILLAR_VARIANT!r}"

    def judge(self, view: int, msg: dict[str, Any], got: np.ndarray) -> None:
        """Judge the depth (row 0 on top) of a frame seen from ``DEPTH_CHECK_VIEWS[view]``."""
        yaw, pitch = DEPTH_CHECK_VIEWS[view]
        want, inside = self._expected[view]
        where = f"yaw={yaw:g} pitch={pitch:g}"
        got = got.astype(np.float64)
        if "projection" not in msg:
            raise AssertionError("frame_resp with depth does not report 'projection'")
        problem = self.range.mismatch(msg["projection"])
        if problem:
            raise AssertionError(f"near/far planes were not applied: {problem}")
        if not np.isfinite(got).all() or got.min() <= 0 or got.max() > self.range.far_m * (1 + 1e-5):
            raise AssertionError(
                f"{where}: depth must lie in (0, {self.range.far_m:g}] m, got [{got.min():g}, {got.max():g}]"
            )
        if self._unverified:
            return
        error = _depth_error(got, want, inside)
        right = error <= DEPTH_MAX_ERROR_M
        share = float(right.mean())
        self._lowest_share = min(self._lowest_share, share)
        self._worst = max(self._worst, float(error[right].max(initial=0.0)))
        if share < DEPTH_MIN_SHARE:
            raise AssertionError(
                f"{where}: {share:.1%} of the pillar's {right.size} pixels have the expected planar "
                f"depth within {DEPTH_MAX_ERROR_M * 1000:g} mm, {DEPTH_MIN_SHARE:.0%} are needed. "
                f"Error: median {np.median(error):.3f} m, worst {error.max():.3f} m"
            )

    def result(self) -> dict[str, Any]:
        planes_ok = f"near/far {self.range.near_m:g}/{self.range.far_m:g} m applied"
        if self._unverified:
            detail = f"content not verified: {self._unverified}. Passed: depth on request only, range, {planes_ok}"
        else:
            detail = (
                f"at least {self._lowest_share:.1%} of the pillar right in {len(DEPTH_CHECK_VIEWS)} views, "
                f"those within {self._worst * 1000:.3f} mm, {planes_ok}"
            )
        return {"passed": True, "verified": not self._unverified, "detail": detail}


def _rotation(yaw: float, pitch: float) -> np.ndarray:
    return CameraPose(0.0, 0.0, 0.0, yaw, pitch).world_matrix()[:3, :3]


def _roll(angle: float) -> np.ndarray:
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def _smooth(rgb: np.ndarray) -> np.ndarray:
    """Return the image averaged over 3x3 pixels, which hides the jaggies of differently sampled edges."""
    pad = np.pad(rgb.astype(np.float32), ((1, 1), (1, 1), (0, 0)), mode="edge")
    return np.lib.stride_tricks.sliding_window_view(pad, (3, 3), axis=(0, 1)).mean(axis=(-2, -1))


def _turned(image: np.ndarray, turn: np.ndarray) -> np.ndarray:
    """Return ``image`` as seen after the camera turned by ``turn``; NaN where it shows nothing.

    ``turn`` maps directions in the new view to directions in the view of ``image``.
    """
    height, width = image.shape[:2]
    focal = height / 2 / math.tan(math.pi / 6)
    cols, rows = np.meshgrid(np.arange(width), np.arange(height))
    rays = np.stack([cols + 0.5 - width / 2, height / 2 - rows - 0.5, np.full(cols.shape, -focal)], axis=-1)
    x, y, z = np.moveaxis(rays @ turn.T, -1, 0)
    ahead = np.where(z < -1e-6, -z, np.inf)
    px = np.where(z < -1e-6, x / ahead * focal + width / 2 - 0.5, -1.0)
    py = np.where(z < -1e-6, height / 2 - y / ahead * focal - 0.5, -1.0)
    seen = (px >= 0) & (px <= width - 1) & (py >= 0) & (py <= height - 1)
    x0 = np.clip(px.astype(np.int64), 0, width - 2)
    y0 = np.clip(py.astype(np.int64), 0, height - 2)
    fx, fy = (px - x0)[..., None], (py - y0)[..., None]
    top = image[y0, x0] * (1 - fx) + image[y0, x0 + 1] * fx
    bottom = image[y0 + 1, x0] * (1 - fx) + image[y0 + 1, x0 + 1] * fx
    return np.where(seen[..., None], top * (1 - fy) + bottom * fy, np.nan)


def _detail(image: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Return ``image`` minus the average of the ``valid`` pixels around each pixel."""
    radius = max(3, round(ROTATION_DETAIL_RADIUS * image.shape[0]))

    def box_sum(a: np.ndarray) -> np.ndarray:
        for axis in (0, 1):
            total = np.cumsum(a, axis=axis)
            total = np.concatenate([np.zeros_like(total.take([0], axis)), total], axis)
            at = np.arange(a.shape[axis])
            last = np.minimum(at + radius + 1, a.shape[axis])
            a = total.take(last, axis) - total.take(np.maximum(at - radius, 0), axis)
        return a

    count = box_sum(valid[..., None].astype(np.float64))
    return image - box_sum(np.where(valid[..., None], image, 0.0)) / np.maximum(count, 1.0)


def _drawn_over(images: list[np.ndarray]) -> np.ndarray:
    """Pixels that are the same in all ``images``, and their neighbours: a HUD, a view model, a border."""
    fixed = np.all([(image == images[0]).all(axis=-1) for image in images], axis=0)
    return np.lib.stride_tricks.sliding_window_view(np.pad(fixed, 1), (3, 3)).any(axis=(-2, -1))


@dataclass(frozen=True)
class RotationVerdict:
    mistake: str  # The known mistake that explains the pictures, or "".
    unclear: str  # Why the pictures neither confirm the camera nor show a known mistake, or "".
    ratio: float  # Largest unexplained rest, as a share of what a known mistake leaves.


_LookPair = tuple[np.ndarray, np.ndarray, float, float, float]


def _rotation_rests(pairs: list[_LookPair], fixed: np.ndarray) -> dict[str, tuple[float, float]]:
    """For each mistake that the pictures can show, what the right rotation and the mistake leave unexplained.

    Both are shares: the first of what the mistake leaves, the second of the difference between the two.
    """
    right, wrong, differ = (dict.fromkeys(ROTATION_MISTAKES, 0.0) for _ in range(3))
    for level, turned, yaw, new_yaw, pitch in pairs:
        level = np.where(fixed[..., None], np.nan, level)
        expected = _turned(level, _rotation(yaw, 0.0).T @ _rotation(new_yaw, pitch))
        for name, rotation in ROTATION_MISTAKES.items():
            mistaken = _turned(level, rotation(yaw, 0.0).T @ rotation(new_yaw, pitch))
            both = np.isfinite(expected[..., 0]) & np.isfinite(mistaken[..., 0]) & ~fixed
            if both.mean() < 0.1:
                continue
            want, other, got = (_detail(image, both)[both] for image in (expected, mistaken, turned))
            contrast = float(np.abs(want - other).mean())
            if contrast < ROTATION_MIN_CONTRAST:
                continue
            differ[name] += contrast
            right[name] += float(np.abs(got - want).mean())
            wrong[name] += float(np.abs(got - other).mean())
    return {
        name: (right[name] / max(wrong[name], 1e-9), wrong[name] / differ[name])
        for name in differ
        if differ[name]
    }


def judge_rotation(pairs: list[_LookPair]) -> RotationVerdict:
    """Judge pictures taken from one spot each: (level picture, turned picture, yaw, turned yaw, pitch)."""
    images = [image for level, turned, *_ in pairs for image in (level, turned)]
    fixed = _drawn_over(images)
    if fixed.all():
        return RotationVerdict("", "the pictures are all the same: the scene is empty or ignores the camera", 0.0)
    smooth = [(_smooth(level), _smooth(turned), *angles) for level, turned, *angles in pairs]
    rests = _rotation_rests(smooth, fixed)
    worst = max(rests, key=lambda name: rests[name][0], default="")
    ratio, rest = rests.get(worst, (0.0, 0.0))

    def is_mistake(ratio: float, rest: float) -> bool:
        return ratio >= ROTATION_MISTAKE_RATIO and rest <= ROTATION_MISTAKE_REST

    if is_mistake(ratio, rest):
        if worst not in ROTATION_IGNORED:
            return RotationVerdict(worst, "", ratio)
        # A vignette over a nearly empty scene stays in place too, like a camera that does not turn. It then
        # looks as if pitch and yaw were both ignored, unlike an adapter that ignores only its yaw. To prove
        # an ignored pitch, the mistake must also explain what is left without the part all pictures share.
        # That would prove nothing about yaw: without it every spot shows the same view.
        if worst == "yaw is ignored":
            proven = rests.get("pitch is ignored", (0.0, 0.0))[1] > ROTATION_MISTAKE_REST
        else:
            shared = np.median([image for level, turned, *_ in smooth for image in (level, turned)], axis=0)
            own = [(level - shared, turned - shared, *angles) for level, turned, *angles in smooth]
            proven = is_mistake(*_rotation_rests(own, fixed).get(worst, (0.0, 1.0)))
        if proven:
            return RotationVerdict(worst, "", ratio)
    if ratio > ROTATION_MAX_ERROR_RATIO:
        return RotationVerdict(
            "",
            "the pictures do not turn like those of a camera on the spot, and no known mistake clearly "
            f"explains them (closest: {worst}). Something drawn over the picture (HUD, view model), a "
            "vignette, a light on the camera, automatic exposure, film grain or very fine textures can cause "
            "that; so can a wrong field of view, a camera that moves as it turns, or a scene that does not "
            "follow sim_time_s",
            ratio,
        )
    hidden = [name for name in ROTATION_MISTAKES if name not in rests]
    if hidden:
        return RotationVerdict("", f"the scene shows too little to tell whether {'; '.join(hidden)}", ratio)
    return RotationVerdict("", "", ratio)


def _check_camera_rotation(shot: Callable[..., np.ndarray]) -> dict[str, Any]:
    """Look around from a few spots with ``shot(x=, z=, yaw=, pitch=)`` and return the report entry.

    Every picture is compared with the level one taken from the same spot.
    """
    pairs = []
    for x, z, yaw in ROTATION_SPOTS:
        level = shot(x=x, z=z, yaw=yaw, pitch=0.0)
        for turn, pitch in ROTATION_LOOKS:
            pairs.append((level, shot(x=x, z=z, yaw=yaw + turn, pitch=pitch), yaw, yaw + turn, pitch))
    verdict = judge_rotation(pairs)
    if verdict.mistake:
        raise AssertionError(
            f"the picture moves as if {verdict.mistake}. Relay's camera looks up with +pitch and right with "
            "+yaw, and its horizon stays level"
        )
    detail = f"not verified: {verdict.unclear}" if verdict.unclear else (
        f"{len(pairs)} looks up, down and around turn as they should; unexplained rest at most "
        f"{verdict.ratio:.0%} of that of any known mistake"
    )
    return {"passed": True, "verified": not verdict.unclear, "detail": detail}


def _near_color(rgb: np.ndarray, color: np.ndarray) -> np.ndarray:
    return (np.abs(rgb.astype(np.int16) - color) <= CLIP_COLOR_TOLERANCE).all(axis=-1)


def _seen_color(rgb: np.ndarray, where: np.ndarray, name: str) -> np.ndarray:
    """Return the colour an adapter gives one of the variant's boxes, whatever its tone mapping makes of it.

    Raises AssertionError if the pixels do not evenly have the right hue.
    """
    low, title = _CLIP_COLORS[name]
    color = np.median(rgb[where], axis=0).astype(np.int16)
    right_hue = np.delete(color, low).min() - color[low] >= CLIP_MIN_HUE
    share = float(_near_color(rgb, color)[where].mean())
    if not right_hue or share < CLIP_MIN_SHARE:
        raise AssertionError(
            f"the {title} should fill {int(where.sum())} pixels, but their median colour is "
            f"{tuple(int(c) for c in color)}, in {share:.0%} of them"
        )
    return color


def check_exit_clip(
    manifest: dict[str, Any],
    cmd: list[str],
    *,
    width: int = 160,
    height: int = 90,
    connect_timeout_s: float = CONNECT_TIMEOUT_S,
    log_dir: Path | None = None,
    faults: list[str] | None = None,
) -> dict[str, Any]:
    """Check exit clipping in a process of its own and return the report entry.

    Every frame is judged on its own, so a plane that arrives a frame late or stays a frame too long
    fails. The images are compared with the analytic boxes of the ``exit_wall`` variant.
    Without the variant, a suitable size or a visible sky the entry has ``verified: False``. Raises
    AssertionError on a wrong image.
    """
    projection = ProjectionRange()
    fov_y = math.pi / 3
    fov_x = 2 * math.atan(width / height * math.tan(fov_y / 2))
    expected = []
    for x, z, yaw, pitch in CLIP_CHECK_VIEWS:
        cam = CameraPose(x, 1.6, z, yaw, pitch)
        planes = [
            exit_clip_plane(PortalFrame("", "", 0.0, 0.0, door_z, 0.0), cam, projection, fov_x, fov_y)
            for door_z in (0.0, CLIP_BEHIND_WALL_Z, CLIP_BEFORE_WALL_Z)
        ]
        assert None not in planes
        wall = render_depth([WALL], cam, width, height)[1]
        index = render_depth([EXIT_MARKER, BACKDROP], cam, width, height)[1]
        inside = interior(index)
        areas = {"wall": interior(wall), "marker": inside & (index == 0), "backdrop": inside & (index == 1)}
        # Below the horizon a world's own blue ground or water could be taken for the sky.
        v = (height / 2 - np.arange(height) - 0.5) / (height / 2) * math.tan(fov_y / 2)
        above_horizon = (cam.forward()[1] + v * cam.up()[1] > 0)[:, None]
        expected.append((cam, planes, wall == 0, areas, above_horizon))
    unverified = ""
    if min(int(m.sum()) for *_, areas, _ in expected for m in areas.values()) < CLIP_MIN_PIXELS:
        unverified = (
            f"{width}x{height} is unsuitable for this check, because its views show too little of the "
            "wall, marker or backdrop; use a landscape size of at least 160x90"
        )

    with _variant_session(
        manifest, cmd, WALL_VARIANT, projection, width, height, connect_timeout_s, log_dir, faults
    ) as (channel, features, has_variant):
        if not features.get("oblique_clip"):
            return dict(_NOT_ADVERTISED)
        if not has_variant:
            unverified = f"the adapter does not have the scene variant {WALL_VARIANT!r}"
        origin = str(features.get("origin", "top_left"))
        frame_id = 0

        def shot(cam: CameraPose, plane: list[float] | None, skip: bool = False) -> np.ndarray | None:
            nonlocal frame_id
            frame_id += 1
            msg, raw = _request_frame(
                channel,
                frame_id,
                x=cam.x,
                y=cam.y,
                z=cam.z,
                yaw=cam.yaw,
                pitch=cam.pitch,
                active=False,
                skip_render=skip,
                clip_plane=plane,
            )
            return None if skip else _extract_rgb_frame(msg, raw, width, height, origin)

        sky_pixels = 0
        for cam, (door, behind, before), wall_area, areas, above_horizon in expected:
            view = f"x={cam.x:g} z={cam.z:g} yaw={cam.yaw:.2f} pitch={cam.pitch:g}"
            control = shot(cam, None)
            clipped = shot(cam, door)
            shot(cam, door, skip=True)
            after = shot(cam, None)
            with_wall = shot(cam, behind)
            without_wall = shot(cam, before)
            if unverified:
                continue
            try:
                magenta = _seen_color(control, areas["wall"], "wall")
                for image, state in (
                    (clipped, "with the plane at the doorway"),
                    (without_wall, f"with the plane at z={CLIP_BEFORE_WALL_Z:g}"),
                ):
                    left = int((_near_color(image, magenta) & wall_area).sum())
                    if left:
                        raise AssertionError(
                            f"{state}, {left} pixels still show the wall behind it. Check the plane's "
                            "sign, space (view space, forward -z) and units, and that it applies to "
                            "the frame that carries it"
                        )
                _seen_color(clipped, areas["marker"], "marker")
                try:
                    _seen_color(clipped, areas["backdrop"], "backdrop")
                except AssertionError as exc:
                    raise AssertionError(
                        f"far scenery is missing or changed: {exc}. In 'matrix' mode the far plane moves "
                        "with the near plane; check the far corner Q and its signs"
                    ) from exc
                for image, state in (
                    (after, "without a plane, after clipped and skipped frames"),
                    (with_wall, f"with the plane at z={CLIP_BEHIND_WALL_Z:g}"),
                ):
                    share = float(_near_color(image, magenta)[areas["wall"]].mean())
                    if share < CLIP_MIN_SHARE:
                        raise AssertionError(
                            f"{state}, only {share:.0%} of the wall is visible. A request without "
                            "oblique_clip_plane must not be clipped"
                        )
                # Where the sky shows without clipping, nothing is in front of it that clipping could remove.
                r, g, b = (control[..., c].astype(np.int16) for c in range(3))
                sky = (b - np.maximum(r, g) > 120) & above_horizon
                if sky.sum() >= CLIP_MIN_PIXELS:
                    color = np.median(control[sky], axis=0).astype(np.int16)
                    sky &= _near_color(control, color)
                    sky_pixels += int(sky.sum())
                    share = float(_near_color(clipped, color)[sky].mean())
                    if share < CLIP_MIN_SHARE:
                        raise AssertionError(
                            f"clipping changed the sky: {share:.0%} of its {int(sky.sum())} pixels kept "
                            "their colour. Exempt the sky and background from the clip plane"
                        )
            except AssertionError as exc:
                raise AssertionError(f"{view}: {exc}. {_CLIP_SCENE_NOTE}") from exc
        if not unverified and not sky_pixels:
            unverified = "no view shows the blue sky, so it is unknown whether clipping spares it"
        if unverified:
            detail = f"content not verified: {unverified}. Passed: replies to clipped requests"
        else:
            detail = (
                f"{'/'.join(features['oblique_clip'])}: wall removed; marker, backdrop and sky kept in "
                f"{len(expected)} views, no plane left over"
            )
        return {"passed": True, "verified": not unverified, "detail": detail}


def _exit_code(proc: subprocess.Popen[Any], event: str) -> int:
    try:
        return proc.wait(timeout=EXIT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise AssertionError(f"the adapter still runs {EXIT_TIMEOUT_S:g} s after {event}") from None


def check_rejection(
    manifest: dict[str, Any],
    cmd: list[str],
    *,
    width: int = 160,
    height: int = 90,
    connect_timeout_s: float = CONNECT_TIMEOUT_S,
    log_dir: Path | None = None,
    faults: list[str] | None = None,
) -> dict[str, Any]:
    """Refuse the adapter's hello, once for its token and once for its version. It must exit with an error."""
    codes = []
    for name, code, detail in (
        ("token", ERR_BAD_TOKEN, "Invalid auth token"),
        ("version", ERR_VERSION_MISMATCH, "Unsupported protocol version"),
    ):
        supervisor = ProcessSupervisor(log_dir=log_dir)
        channel: FrameChannel | None = None
        try:
            proc, channel = _launch_adapter(
                supervisor, manifest, cmd, secrets.token_hex(12), width, height, connect_timeout_s, None, "", faults
            )
            channel.recv_frame(timeout_s=5.0)
            channel.send_frame(
                {
                    "type": "hello_ack",
                    "protocol_version": PROTOCOL_VERSION_V10,
                    "accepted": False,
                    "selected_transport": None,
                    "selected_sync_kind": None,
                    "selected_features": {},
                    "error_code": code,
                    "detail": detail,
                },
                timeout_s=5.0,
            )
            rc = _exit_code(proc, f"its {name} was rejected")
            if rc == 0:
                raise AssertionError(f"exit code 0 although its {name} was rejected; use another one")
            codes.append(rc)
        finally:
            if channel is not None:
                channel.close()
            supervisor.close()
    return {"passed": True, "detail": f"exits after a rejected token and version (exit codes {codes[0]}, {codes[1]})"}


def check_disconnect(
    manifest: dict[str, Any],
    cmd: list[str],
    *,
    width: int = 160,
    height: int = 90,
    connect_timeout_s: float = CONNECT_TIMEOUT_S,
    log_dir: Path | None = None,
    faults: list[str] | None = None,
) -> dict[str, Any]:
    """Close the connection without a shutdown message, as when the host is killed. The adapter must exit."""
    with _plain_session(
        manifest, cmd, width, height, connect_timeout_s, log_dir, faults
    ) as (proc, channel, _hello, ack):
        channel.send_frame(ack, timeout_s=5.0)
        _request_frame(channel, 1)
        channel.close()
        began = time.monotonic()
        _exit_code(proc, "the connection was closed without a shutdown message")
        return {"passed": True, "detail": f"exits {time.monotonic() - began:.1f} s after the connection was lost"}


def check_newer_host(
    manifest: dict[str, Any],
    cmd: list[str],
    *,
    width: int = 160,
    height: int = 90,
    connect_timeout_s: float = CONNECT_TIMEOUT_S,
    log_dir: Path | None = None,
    faults: list[str] | None = None,
) -> dict[str, Any]:
    """Send what a host of a later 1.x may send: unknown fields at every level and an unknown message.

    The adapter must ignore them and go on.
    """
    new: dict[str, Any] = {"from_a_later_version": {"level": 1, "list": [None, True, "x"]}}
    with _plain_session(
        manifest, cmd, width, height, connect_timeout_s, log_dir, faults
    ) as (proc, channel, _hello, ack):
        origin = str(ack["selected_features"].get("origin", "top_left"))
        ack["selected_features"].update(new)
        ack["projection"] = {**ProjectionRange().to_wire(), **new}
        camera = {**CameraPose(0.0, 1.6, 4.3, 0.0, 0.0).to_wire(60.0), **new}
        steps: tuple[tuple[str, tuple[dict[str, Any], ...]], ...] = (
            ("hello_ack with unknown fields", ({**ack, **new},)),
            ("a message of an unknown type", ({"type": "message_from_a_later_version", **new},)),
            ("frame_req with unknown fields", ()),
            ("heartbeat with an unknown field", ({"type": "heartbeat", "seq": 7, "monotonic_ms": 1, **new},)),
        )
        for number, (what, messages) in enumerate(steps, 1):
            try:
                for msg in messages:
                    channel.send_frame(msg, timeout_s=5.0)
                if messages and messages[0]["type"] == "heartbeat":
                    reply, _ = channel.recv_frame(timeout_s=5.0)
                    if reply.get("type") != "heartbeat_ack" or reply.get("seq") != 7:
                        raise AssertionError(f"expected heartbeat_ack(seq=7), got {reply!r}")
                extra = new if what.startswith("frame_req") else {}
                reply, planes = _request_frame(channel, number, extra=extra, camera=camera if extra else None)
                if reply.get("status") != "ok":
                    raise AssertionError(f"the next frame has status {reply.get('status')!r}")
                _extract_rgb_frame(reply, planes, width, height, origin)
            except Exception as exc:
                raise AssertionError(
                    f"the adapter does not go on after {what}: {exc}. Ignore what you do not know, so that later "
                    "hosts can offer more"
                ) from exc
        channel.send_frame({"type": "shutdown", "reason": "conformance_complete", **new}, timeout_s=2.0)
        if _exit_code(proc, "a shutdown with an unknown field") != 0:
            raise AssertionError("exit code other than 0 after a shutdown with an unknown field")
        return {"passed": True, "detail": "unknown fields and an unknown message type are ignored"}


@contextlib.contextmanager
def _plain_session(
    manifest: dict[str, Any],
    cmd: list[str],
    width: int,
    height: int,
    connect_timeout_s: float,
    log_dir: Path | None,
    faults: list[str] | None,
) -> Iterator[tuple[subprocess.Popen[Any], FrameChannel, dict[str, Any], dict[str, Any]]]:
    """Run the adapter up to its hello; yield (process, channel, hello, an accepting hello_ack not yet sent)."""
    supervisor = ProcessSupervisor(log_dir=log_dir)
    channel: FrameChannel | None = None
    try:
        token = secrets.token_hex(12)
        proc, channel = _launch_adapter(
            supervisor, manifest, cmd, token, width, height, connect_timeout_s, None, "", faults
        )
        hello, _ = channel.recv_frame(timeout_s=5.0)
        ack = negotiate_hello(
            hello,
            expected_token=token,
            connected_ids=set(),
            allowed_ids={manifest["id"]},
            requested_transport="cpu",
        )
        if not ack.get("accepted"):
            raise AssertionError(f"hello_ack rejected: {ack.get('detail')}")
        yield proc, channel, hello, ack
    finally:
        if channel is not None:
            channel.close()
        supervisor.close()


def check_capability_fallback(
    manifest: dict[str, Any],
    cmd: list[str],
    *,
    width: int = 160,
    height: int = 90,
    connect_timeout_s: float = CONNECT_TIMEOUT_S,
    log_dir: Path | None = None,
    faults: list[str] | None = None,
) -> dict[str, Any]:
    """Use none of the optional features. If the adapter offers the GPU here, also let its setup fail.

    The picture must come inline and alone in both cases.
    """
    with _plain_session(
        manifest, cmd, width, height, connect_timeout_s, log_dir, faults
    ) as (_proc, channel, hello, ack):
        ack["selected_features"].update(depth_plane=False, oblique_clip=[])
        ack.pop("projection", None)
        origin = str(ack["selected_features"].get("origin", "top_left"))
        gpu = "gpu_win32_nt" in hello["capabilities"]["transports"]
        if gpu:
            ack.update(selected_transport="gpu_win32_nt", selected_sync_kind="d3d12_fence")
        channel.send_frame(ack, timeout_s=5.0)
        done = "without optional features the picture comes inline and alone"
        if gpu:
            # Null handles cannot be opened on any computer.
            null = "0x00000000"
            slots = [
                {"slot": i, "handle": null, "stride_bytes": width * 4, "offset_bytes": 0, "drm_modifier": None}
                for i in range(3)
            ]
            channel.send_frame(
                {
                    "type": "surface_init",
                    "surface_id": "conformance_color",
                    "plane": "color",
                    "transport": "gpu_win32_nt",
                    "adapter_luid": None,
                    "device_uuid": None,
                    "width": width,
                    "height": height,
                    "format": "R8G8B8A8_UNORM",
                    "colorspace": "srgb_encoded_unorm",
                    "origin": "top_left",
                    "handoff_layout": "GENERAL",
                    "allocation_size_bytes": width * height * 4,
                    "dedicated_allocation": True,
                    "slot_count": len(slots),
                    "slots": slots,
                    "sync_kind": "d3d12_fence",
                    "sync": {"fence_handle": null},
                },
                timeout_s=5.0,
            )
            reply, _ = channel.recv_frame(timeout_s=15.0)
            if reply.get("type") != "surface_ack" or reply.get("ok") is not False:
                raise AssertionError(f"surface_init with null handles must be answered with ok: false, got {reply!r}")
            channel.send_frame({"type": "surface_teardown", "surface_id": "conformance_color"}, timeout_s=5.0)
            done += ", also after a failed GPU setup"
        for frame_id in (1, 2):
            msg, planes = _request_frame(channel, frame_id)
            _extract_rgb_frame(msg, planes, width, height, origin)
            if len(planes) != 1 or msg.get("surface_slot") is not None:
                raise AssertionError("the reply has more than the inline colour plane")
        channel.send_frame({"type": "shutdown", "reason": "conformance_complete"}, timeout_s=2.0)
        return {"passed": True, "detail": done}


def run_conformance(
    manifest_path: Path,
    *,
    width: int = 160,
    height: int = 90,
    out_dir: Path | None = None,
    connect_timeout_s: float = CONNECT_TIMEOUT_S,
    adapter_id: str = "",
    command_vars: dict[str, str] | None = None,
    checks: tuple[str, ...] = _CHECK_NAMES,
) -> dict[str, Any]:
    """Run the named ``checks`` (default: all) and return the report.

    ``adapter_id`` picks a world from a manifest that is a list; ``command_vars`` fills placeholders of
    the command other than {python}, {adapter_dir} and {root}.
    """
    unknown = set(checks) - set(_CHECK_NAMES)
    if unknown or not checks:
        raise ValueError(f"Unknown or no checks: {sorted(unknown)}; known are {', '.join(_CHECK_NAMES)}")
    results: dict[str, dict[str, Any]] = {
        name: {"passed": False, "detail": "skipped (prerequisite failed)"}
        for name in _CHECK_NAMES
        if name == "manifest" or name in checks
    }

    manifest: dict[str, Any] | None = None
    cmd: list[str] = []
    gpu_cmd: list[str] = []
    template_vars = {"root": str(_REPO_ROOT), **(command_vars or {})}

    note = ""
    try:
        manifest = _load_manifest(manifest_path, adapter_id)
        # The entries of a list such as adapters.json have no schema.
        if "_adapter_dir" in manifest:
            raw = json.loads(Path(manifest_path).read_text(encoding="utf-8-sig"))
            wrong = schema_problems(raw, "adapter")
            if wrong:
                raise AssertionError(f"adapter.json does not fit its schema: {'; '.join(wrong)}")
            note = _unknown_here(raw)
        cmd = resolve_adapter_command(manifest, template_vars=template_vars)
        # As a session that may use the GPU starts it. Some engines share textures only with other options.
        gpu_cmd = apply_gpu_args(
            cmd, manifest, requested_transport="auto", root_dir=_REPO_ROOT, template_vars=template_vars
        )
        platforms = manifest.get("platforms", "not declared")
        results["manifest"] = {
            "passed": True,
            "detail": f"id={manifest['id']} platforms={platforms} cmd={Path(cmd[-1]).name}{note}",
        }
    except Exception as exc:
        results["manifest"] = {"passed": False, "detail": str(exc)}
        return _finalize_report(manifest_path, width, height, results, out_dir)

    log_dir = (out_dir / "logs") if out_dir is not None else None
    faults: list[str] = []
    if set(results) - {"manifest", *_OWN_PROCESS}:
        first_ok = _run_first_process(
            manifest, cmd, width, height, connect_timeout_s, out_dir, log_dir, results, faults
        )
        # It always runs all of its checks. Those nobody asked for must not decide the result.
        for name in set(results) - set(checks) - {"manifest", "handshake_and_auth"}:
            del results[name]
        if not first_ok:
            return _finalize_report(manifest_path, width, height, results, out_dir)

    # They run once the first process has exited: some games allow only one instance, and an idle adapter
    # may give up on a silent host.
    for name, trait, check in (
        ("axis_markers", "", check_axis_markers),
        ("depth_plane", "depth_plane", check_depth_plane),
        ("shared_depth", "depth_shared", check_shared_depth),
        ("exit_clip", "oblique_clip", check_exit_clip),
        ("capability_fallback", "", check_capability_fallback),
        ("rejection", "", check_rejection),
        ("disconnect", "", check_disconnect),
        ("newer_host", "", check_newer_host),
    ):
        if name not in results:
            continue
        try:
            if trait and "capabilities" in manifest and not manifest["capabilities"].get(trait):
                results[name] = dict(_NOT_ADVERTISED)
            else:
                results[name] = check(
                    manifest,
                    gpu_cmd if name == "shared_depth" else cmd,
                    width=width,
                    height=height,
                    connect_timeout_s=connect_timeout_s,
                    log_dir=out_dir / f"logs_{name}" if out_dir is not None else None,
                    faults=faults,
                )
        except Exception as exc:
            results[name] = {"passed": False, "detail": str(exc)}
    if "messages" in results:
        results["messages"] = {
            "passed": not faults,
            "detail": "; ".join(faults[:5]) or "all messages fit the JSON Schemas",
        }

    return _finalize_report(manifest_path, width, height, results, out_dir)


def _load_manifest(path: Path, adapter_id: str) -> dict[str, Any]:
    """Load an adapter.json, or the entry ``adapter_id`` of a list such as adapters.json."""
    entries = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(entries, list):
        manifest = load_adapter_manifest(path)
        if adapter_id and manifest["id"] != adapter_id:
            raise ValueError(f"manifest id is {manifest['id']!r}, not {adapter_id!r}")
        return manifest
    ids = [e.get("id") for e in entries]
    if ids.count(adapter_id) != 1:
        raise ValueError(f"the manifest lists several worlds; choose one with --id: {ids}")
    return entries[ids.index(adapter_id)]


def _unknown_here(manifest: dict[str, Any]) -> str:
    """Note what version 1.0 does not know in a manifest. The host ignores it, so it may be a typing error."""
    new = schema_problems(manifest, "adapter", documented_only=True)
    caps = manifest["capabilities"]
    for where, values, known in (
        ("platforms", manifest["platforms"], SUPPORTED_PLATFORMS),
        ("capabilities.oblique_clip", caps.get("oblique_clip", []), VALID_OBLIQUE_CLIP_MODES),
        ("capabilities.transports", caps["transports"], KNOWN_TRANSPORTS),
    ):
        new += [f"$.{where}: {value!r}" for value in values if value not in known]
    return f". Unknown to version 1.0 and ignored (a typing error?): {'; '.join(new)}" if new else ""


def _run_first_process(
    manifest: dict[str, Any],
    cmd: list[str],
    width: int,
    height: int,
    connect_timeout_s: float,
    out_dir: Path | None,
    log_dir: Path | None,
    results: dict[str, dict[str, Any]],
    faults: list[str],
) -> bool:
    """Run the checks that share one process and fill in ``results``. False if the handshake failed."""
    supervisor = ProcessSupervisor(log_dir=log_dir)
    channel: FrameChannel | None = None
    proc: subprocess.Popen[Any] | None = None
    manifest_caps = manifest.get("capabilities", {})
    origin = str(manifest_caps.get("origin", "top_left"))

    try:
        token = secrets.token_hex(12)
        proc, channel = _launch_adapter(
            supervisor, manifest, cmd, token, width, height, connect_timeout_s, out_dir, "", faults
        )

        # handshake_and_auth
        hello, _ = channel.recv_frame(timeout_s=5.0)
        if hello.get("type") != "hello":
            raise AssertionError(f"Expected hello message, got {hello.get('type')!r}")
        hello_ver = hello.get("protocol_version")
        if not _is_valid_protocol_version(hello_ver):
            raise AssertionError(f"Unsupported hello.protocol_version {hello_ver!r}")
        if hello.get("adapter_id") != manifest["id"]:
            raise AssertionError(
                f"hello.adapter_id {hello.get('adapter_id')!r} != manifest id {manifest['id']!r}"
            )

        hello_caps = hello.get("capabilities")
        if not isinstance(hello_caps, dict):
            raise AssertionError("hello.capabilities must be an object")
        expected_caps, gpu_note = _without_missing_gpu(manifest_caps, hello_caps)
        _verify_capabilities_match(expected_caps, hello_caps)

        ack = negotiate_hello(
            hello,
            expected_token=token,
            connected_ids=set(),
            allowed_ids={manifest["id"]},
            requested_transport="cpu",
        )
        channel.send_frame(ack, timeout_s=5.0)
        if not ack.get("accepted"):
            raise AssertionError(f"hello_ack rejected: {ack.get('detail')}")
        if not _is_valid_protocol_version(ack.get("protocol_version")):
            raise AssertionError(f"Unexpected hello_ack.protocol_version {ack.get('protocol_version')!r}")
        origin = str(ack["selected_features"].get("origin", origin))

        results["handshake_and_auth"] = {
            "passed": True,
            "detail": (
                f"protocol={ack['protocol_version']} transport={ack['selected_transport']} "
                f"depth_plane={ack['selected_features'].get('depth_plane')} token_env_only=True"
                f"{gpu_note}"
            ),
        }
    except Exception as exc:
        results["handshake_and_auth"] = {"passed": False, "detail": str(exc)}
        if channel is not None:
            channel.close()
        supervisor.close()
        return False

    try:
        # heartbeat
        try:
            channel.send_frame(
                {
                    "type": "heartbeat",
                    "seq": 1,
                    "monotonic_ms": int(time.monotonic() * 1000),
                },
                timeout_s=5.0,
            )
            hb_msg, _ = channel.recv_frame(timeout_s=5.0)
            if hb_msg.get("type") != "heartbeat_ack" or hb_msg.get("seq") != 1:
                raise AssertionError(f"Expected heartbeat_ack(seq=1), got {hb_msg!r}")
            results["heartbeat"] = {"passed": True, "detail": "heartbeat_ack(seq=1) received"}
        except Exception as exc:
            results["heartbeat"] = {"passed": False, "detail": str(exc)}

        # skip_render
        try:
            skip_msg, skip_planes = _request_frame(
                channel,
                1,
                x=0.0,
                y=1.6,
                z=4.3,
                yaw=0.0,
                pitch=0.0,
                sim_time_s=0.3,
                active=False,
                skip_render=True,
            )
            inline_list = skip_msg.get("inline_planes")
            if inline_list is None:
                inline_list = []
            if skip_msg.get("status") not in ("ok", "skipped"):
                raise AssertionError(f"Unexpected skip_render status {skip_msg.get('status')!r}")
            if inline_list != [] or len(skip_planes) != 0:
                raise AssertionError(
                    f"skip_render returned non-empty inline planes: meta={inline_list!r}, raw={len(skip_planes)}"
                )
            results["skip_render"] = {"passed": True, "detail": "inline_planes=[] (0 image bytes)"}
        except Exception as exc:
            results["skip_render"] = {"passed": False, "detail": str(exc)}

        # render_on_request (ADR-022). Only an adapter that reports its engine's own frame count
        # can be checked. CPU use would not do: some engines have to poll for requests.
        frame_id = 1
        try:
            drawn: list[Any] = []
            for skip in (False, True, False, False):
                frame_id += 1
                msg, _ = _request_frame(
                    channel, frame_id, sim_time_s=frame_id / 60.0, skip_render=skip, telemetry=True
                )
                if not skip:
                    drawn.append((msg.get("telemetry") or {}).get("frames_drawn"))
                time.sleep(RENDER_CHECK_IDLE_S)
            counted = any(n is not None for n in drawn)
            if not counted:
                detail = "not verified: the adapter does not report telemetry.frames_drawn"
            elif None in drawn or drawn != [drawn[0], drawn[0] + 1, drawn[0] + 2]:
                raise AssertionError(
                    f"the engine draws frames nobody requested: telemetry.frames_drawn went {drawn} over "
                    "3 rendered requests with a skipped one and pauses between them (expected +1 each)"
                )
            else:
                detail = "one engine frame per rendered request, none for skipped ones or in pauses"
            results["render_on_request"] = {"passed": True, "verified": counted, "detail": detail}
        except Exception as exc:
            results["render_on_request"] = {"passed": False, "detail": str(exc)}

        # camera_rotation (yaw and pitch, without marker objects)
        def _shot(**pose: float) -> np.ndarray:
            nonlocal frame_id
            frame_id += 1
            msg, planes = _request_frame(channel, frame_id, sim_time_s=1.0, **pose)
            return _extract_rgb_frame(msg, planes, width, height, origin)

        try:
            results["camera_rotation"] = _check_camera_rotation(_shot)
        except Exception as exc:
            results["camera_rotation"] = {"passed": False, "detail": str(exc)}

        # memory_growth (rendered and skipped frames, over the adapter's process tree)
        try:
            assert proc is not None

            def _private_mb_after(frames: int) -> float:
                nonlocal frame_id
                for _ in range(frames):
                    frame_id += 1
                    # Alternate the visitor's view and the view through the doorway: each can face an
                    # empty part of the world, where an engine does little work and leaks little.
                    visitor = Player(z=4.3, yaw=0.3 * float(np.sin(frame_id / 10.0)))
                    _request_frame(
                        channel,
                        frame_id,
                        **visitor.view(frame_id % 2),
                        sim_time_s=frame_id / 60.0,
                        skip_render=frame_id % 4 == 0,
                    )
                return sum(process_private_bytes(pid) for pid in process_tree(proc.pid)) / 2**20

            growth: list[float] = []
            before = _private_mb_after(MEMORY_WARMUP_FRAMES)
            while len(growth) < MEMORY_MAX_WINDOWS:
                after = _private_mb_after(MEMORY_WINDOW_FRAMES)
                growth.append(after - before)
                before = after
                if growth[-1] <= MEMORY_MAX_WINDOW_GROWTH_MB:
                    break
            detail = (
                f"private memory per {MEMORY_WINDOW_FRAMES} frames: "
                f"{', '.join(f'{mb:+.1f}' for mb in growth)} MB"
            )
            if growth[-1] > MEMORY_MAX_WINDOW_GROWTH_MB:
                raise AssertionError(
                    f"possible leak: {detail} (more than {MEMORY_MAX_WINDOW_GROWTH_MB:.0f} MB in every "
                    "window). Check per-frame allocations and the engine's per-frame housekeeping, or "
                    "whether a managed heap simply was not collected yet"
                )
            results["memory_growth"] = {"passed": True, "detail": detail}
        except Exception as exc:
            results["memory_growth"] = {"passed": False, "detail": str(exc)}

        # clean_shutdown
        try:
            channel.send_frame(
                {"type": "shutdown", "reason": "conformance_complete"},
                timeout_s=2.0,
            )
            channel.close()
            channel = None
            assert proc is not None
            rc = proc.wait(timeout=SHUTDOWN_TIMEOUT_S)
            if rc != 0:
                raise AssertionError(f"Adapter exited with non-zero status {rc} after shutdown")
            still_alive = [p.pid for p in supervisor.children if p.poll() is None]
            if still_alive:
                raise AssertionError(f"Orphaned child process(es) still running: {still_alive}")
            results["clean_shutdown"] = {"passed": True, "detail": "exit_code=0, 0 orphans"}
        except subprocess.TimeoutExpired:
            results["clean_shutdown"] = {
                "passed": False,
                "detail": f"Adapter failed to exit within {SHUTDOWN_TIMEOUT_S:g} s after shutdown",
            }
        except Exception as exc:
            results["clean_shutdown"] = {"passed": False, "detail": str(exc)}
    finally:
        if channel is not None:
            channel.close()
        supervisor.close()
    return True


def _finalize_report(
    manifest_path: Path,
    width: int,
    height: int,
    results: dict[str, dict[str, Any]],
    out_dir: Path | None,
) -> dict[str, Any]:
    results = {name: results[name] for name in _CHECK_NAMES if name in results}
    all_passed = all(entry["passed"] for entry in results.values())
    report: dict[str, Any] = {
        "manifest": str(manifest_path),
        "width": width,
        "height": height,
        "passed": all_passed,
        "unverified": [name for name, entry in results.items() if entry.get("verified") is False],
        "not_run": [name for name, entry in results.items() if entry.get("not_run")],
        "checks": results,
    }
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "conformance_report.json").write_text(
            json.dumps(report, indent=2),
            encoding="utf-8",
        )
    return report


def asked_but_not_run(report: dict[str, Any], all_checks: bool) -> list[str]:
    """The checks that did not run although someone asked for them, by name or with ``all_checks``.

    "all" does not ask for shared depth: it changes only the speed, and few computers can check it.
    """
    return [name for name in report["not_run"] if not all_checks or name != "shared_depth"]


def _print_table(report: dict[str, Any]) -> None:
    print(f"Relay Conformance Report: {report['manifest']} ({report['width']}x{report['height']})")
    print("-" * 78)
    print(f"{'CHECK':<22} {'STATUS':<8} DETAIL")
    print("-" * 78)
    for name, entry in report["checks"].items():
        status = "PASS" if entry["passed"] else "FAIL"
        if name in report["unverified"]:
            status = "PARTIAL"
        print(f"{name:<22} {status:<8} {entry['detail']}")
    print("-" * 78)
    overall = "PASS" if report["passed"] else "FAIL"
    if report["passed"] and report["unverified"]:
        overall += f" (content not verified: {', '.join(report['unverified'])})"
    print(f"OVERALL: {overall}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Relay Protocol v1.0 adapter conformance harness")
    parser.add_argument("--manifest", required=True, help="Path to adapter.json manifest")
    parser.add_argument("--id", default="", help="World to check if the manifest is a list of worlds")
    parser.add_argument(
        "--var",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="Value for a {NAME} placeholder in the manifest's command (repeatable)",
    )
    parser.add_argument(
        "--checks",
        default="",
        help=f"Comma-separated checks to run, or 'all' (default: all): {', '.join(_CHECK_NAMES)}",
    )
    parser.add_argument(
        "--require-verified",
        action="store_true",
        help="Also fail if a check is PARTIAL, that is, if it could not verify the content, or if a check "
        "named with --checks did not run because the adapter does not advertise the feature ('all' does not "
        "count shared_depth)",
    )
    parser.add_argument("--width", type=int, default=160)
    parser.add_argument("--height", type=int, default=90)
    parser.add_argument("--out-dir", default="", help="Optional directory for logs/PNGs/report JSON")
    args = parser.parse_args()
    checks = _CHECK_NAMES
    if args.checks not in ("", "all"):
        checks = tuple(name for name in args.checks.split(",") if name)
        if not checks or set(checks) - set(_CHECK_NAMES):
            parser.error(f"--checks takes 'all' or a comma-separated list of: {', '.join(_CHECK_NAMES)}")
    if not all("=" in item for item in args.var):
        parser.error("--var takes NAME=VALUE")

    out_dir = Path(args.out_dir).resolve() if args.out_dir else None
    report = run_conformance(
        Path(args.manifest),
        width=args.width,
        height=args.height,
        out_dir=out_dir,
        adapter_id=args.id,
        command_vars=dict(item.split("=", 1) for item in args.var),
        checks=checks,
    )
    allow_any_text()
    _print_table(report)
    # Without --checks an adapter may leave out optional features. A check that is asked for must run.
    missing = report["unverified"] + (asked_but_not_run(report, args.checks == "all") if args.checks else [])
    if args.require_verified and missing:
        print(f"FAIL: --require-verified is set, but these checks verified nothing: {', '.join(missing)}")
        return 1
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
