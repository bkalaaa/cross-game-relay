"""Standalone Left-Handed (LH) Y-up +Z-forward mock adapter (Protocol v1.0.0).

Simulates an engine using the Unity basis row from docs/SYSTEM_DESIGN_AGENTS.md §2.2:
  p_lh     = (x, y, -z)
  yaw_lh   = +yaw
  pitch_lh = -pitch
  forward  = +Z in LH space

The orientation comes from camera.rot_quat, converted with the same row:
  q_lh = (-qx, -qy, qz, qw)
Without that optional field the yaw and pitch above are used.

Verifies mathematically and visually that an LH third engine passes the exact
same Relay conformance suite and pairwise session with zero host edits.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import socket
import struct
import sys
import time
from typing import Any

import numpy as np

PROTOCOL_VERSION = "1.0.0"
MAX_CONTROL_MSG = 1_048_576
_HEADER = struct.Struct("<I")

BG_COLOR = np.array([28, 24, 38], dtype=np.uint8)
NEAR_M = 0.025  # Used until hello_ack.projection replaces them.
FAR_M = 200.0
# Test variants for the conformance checks: the normal scene plus opaque boxes, and a sky colour.
AXIS_MARKERS = "axis_markers"
FOREGROUND_PILLAR = "foreground_pillar"
EXIT_WALL = "exit_wall"
SKY_COLOR = np.array([0, 0, 255], dtype=np.uint8)
FOV_V_DEG = 60.0  # Used if a request has no camera.fov_v_deg.


def _send_frame(
    sock: socket.socket,
    msg: dict[str, Any],
    inline_payloads: list[bytes] | None = None,
) -> None:
    json_bytes = json.dumps(msg, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(json_bytes) == 0 or len(json_bytes) > MAX_CONTROL_MSG:
        raise ValueError(f"Control message length out of bounds: {len(json_bytes)}")
    packet = _HEADER.pack(len(json_bytes)) + json_bytes
    if inline_payloads:
        packet += b"".join(inline_payloads)
    sock.sendall(packet)


def _recv_exact(sock: socket.socket, size: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def _recv_frame(sock: socket.socket) -> tuple[dict[str, Any], list[bytes]] | None:
    hdr = _recv_exact(sock, _HEADER.size)
    if hdr is None:
        return None
    (payload_len,) = _HEADER.unpack(hdr)
    if payload_len == 0 or payload_len > MAX_CONTROL_MSG:
        raise ValueError(f"Incoming control frame length out of bounds: {payload_len}")
    raw_json = _recv_exact(sock, payload_len)
    if raw_json is None:
        return None
    msg = json.loads(raw_json.decode("utf-8"))
    if not isinstance(msg, dict):
        raise ValueError("Incoming control frame JSON must be an object")
    planes: list[bytes] = []
    for entry in msg.get("inline_planes") or []:
        raw_plane = _recv_exact(sock, int(entry["byte_len"]))
        if raw_plane is None:
            return None
        planes.append(raw_plane)
    return msg, planes


def _doorway_pose() -> tuple[float, float, float, float]:
    """Where the objects of the scene variants stand: the doorway's (x, y, z, yaw)."""
    return tuple(json.loads(os.environ.get("RELAY_SCENE_DOORWAY") or "[0, 0, 0, 0]"))


def relay_pose_to_lh(camera: dict[str, Any]) -> tuple[np.ndarray, float, float]:
    """Convert Relay RH Y-up -Z-forward camera pose to LH Y-up +Z-forward pose."""
    pos_lh = np.array(
        [float(camera.get("x", 0.0)), float(camera.get("y", 1.6)), -float(camera.get("z", 4.3))],
        dtype=np.float32,
    )
    yaw_lh = float(camera.get("yaw", 0.0))
    pitch_lh = -float(camera.get("pitch", 0.0))
    return pos_lh, yaw_lh, pitch_lh


def _lh_camera_basis(yaw_lh: float, pitch_lh: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build orthonormal LH camera axes (+X right, +Y up, +Z forward)."""
    cy, sy = math.cos(yaw_lh), math.sin(yaw_lh)
    cp, sp = math.cos(pitch_lh), math.sin(pitch_lh)
    # In LH Y-up +Z-forward: Euler(pitch_lh, yaw_lh, 0) in YXZ order.
    forward_lh = np.array([sy * cp, -sp, cy * cp], dtype=np.float32)
    right_lh = np.array([cy, 0.0, -sy], dtype=np.float32)
    # Algebraic cross product: (+Z) x (+X) == (+Y).
    up_lh = np.cross(forward_lh, right_lh).astype(np.float32)
    return right_lh, up_lh, forward_lh


def _lh_basis_from_quaternion(rot_quat: list[float]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Convert Relay's camera quaternion to LH space and return the rotated axes (right, up, forward)."""
    x, y, z, w = -rot_quat[0], -rot_quat[1], rot_quat[2], rot_quat[3]
    right = [1 - 2 * (y * y + z * z), 2 * (x * y + w * z), 2 * (x * z - w * y)]
    up = [2 * (x * y - w * z), 1 - 2 * (x * x + z * z), 2 * (y * z + w * x)]
    forward = [2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y)]
    return tuple(np.array(axis, dtype=np.float32) for axis in (right, up, forward))


def _ray_aabb_hit(
    origin: np.ndarray,
    dirs: np.ndarray,
    box_min: np.ndarray,
    box_max: np.ndarray,
) -> np.ndarray:
    inv_d = np.where(np.abs(dirs) > 1e-8, 1.0 / np.where(np.abs(dirs) > 1e-8, dirs, 1.0), np.inf)
    t0 = (box_min - origin) * inv_d
    t1 = (box_max - origin) * inv_d
    t_near = np.maximum.reduce(np.minimum(t0, t1), axis=-1)
    t_far = np.minimum.reduce(np.maximum(t0, t1), axis=-1)
    hit = (t_far >= np.maximum(t_near, 0.0)) & (t_far > 0.0)
    return np.where(hit, np.where(t_near > 0.0, t_near, t_far), np.inf).astype(np.float32)


def render_scene_lh(
    width: int,
    height: int,
    camera: dict[str, Any],
    sim_time_s: float,
    *,
    include_depth: bool = False,
    near_m: float = NEAR_M,
    far_m: float = FAR_M,
    variants: list[str] | None = None,
    clip_plane: list[float] | None = None,
    doorway: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0),
) -> tuple[bytes, bytes | None]:
    """Render asymmetric RGB axis markers authored directly in LH world coordinates."""
    focal = (height / 2.0) / math.tan(math.radians(float(camera.get("fov_v_deg", FOV_V_DEG))) / 2.0)
    u = ((np.arange(width, dtype=np.float32) + 0.5) - width / 2.0) / focal
    v = ((height / 2.0) - (np.arange(height, dtype=np.float32) + 0.5)) / focal

    origin_lh, yaw_lh, pitch_lh = relay_pose_to_lh(camera)
    if "rot_quat" in camera:
        right_lh, up_lh, forward_lh = _lh_basis_from_quaternion(camera["rot_quat"])
    else:
        right_lh, up_lh, forward_lh = _lh_camera_basis(yaw_lh, pitch_lh)
    dirs_lh = (
        forward_lh[None, None, :]
        + u[None, :, None] * right_lh[None, None, :]
        + v[:, None, None] * up_lh[None, None, :]
    )

    variants = variants or []
    # Only boxes are clipped. The sky is the image's background, so the clip plane never removes it.
    sky = SKY_COLOR if EXIT_WALL in variants else BG_COLOR
    img = np.broadcast_to(sky, (height, width, 3)).copy()
    best_t = np.full((height, width), np.inf, dtype=np.float32)

    # Markers authored in internal LH coordinates (p_lh = (x, y, -z)):
    anim_x = -1.25 + 0.22 * math.sin(sim_time_s * 2.0)
    anim_y = 0.75 + 0.14 * math.cos(sim_time_s * 2.0)
    boxes_lh = [
        # Red (+X right)
        (np.array([1.2, 1.6, -2.0], np.float32), np.array([0.25, 0.25, 0.25], np.float32), np.array([235, 45, 45], np.uint8)),
        # Green (+Y up)
        (np.array([0.0, 2.5, -2.0], np.float32), np.array([0.25, 0.25, 0.25], np.float32), np.array([45, 230, 60], np.uint8)),
        # Blue (forward into LH +Z from camera at z_lh = -4.3)
        (np.array([0.0, 1.6, -1.5], np.float32), np.array([0.25, 0.35, 0.25], np.float32), np.array([45, 105, 240], np.uint8)),
        # Subtle animated liveness marker in LH space
        (np.array([anim_x, anim_y, -2.8], np.float32), np.array([0.14, 0.14, 0.14], np.float32), np.array([205, 175, 75], np.uint8)),
    ]
    # The objects of the variants are described from the doorway.
    variant_boxes = []
    if AXIS_MARKERS in variants:
        variant_boxes += [
            (np.array([1.2, 1.6, -2.0], np.float32), np.array([0.25, 0.25, 0.25], np.float32), np.array([255, 0, 0], np.uint8)),
            (np.array([0.0, 2.5, -2.0], np.float32), np.array([0.25, 0.25, 0.25], np.float32), np.array([0, 255, 0], np.uint8)),
            (np.array([0.0, 1.6, -1.5], np.float32), np.array([0.25, 0.35, 0.25], np.float32), np.array([0, 0, 255], np.uint8)),
        ]
    if FOREGROUND_PILLAR in variants:
        variant_boxes.append(
            (np.array([0.7, 1.3, -2.0], np.float32), np.array([0.2, 1.3, 0.2], np.float32), np.array([225, 205, 150], np.uint8))
        )
    if EXIT_WALL in variants:
        variant_boxes += [
            # A wall behind the doorway, which exit clipping must remove.
            (np.array([0.0, 1.8, 0.8], np.float32), np.array([3.0, 1.8, 0.05], np.float32), np.array([255, 0, 255], np.uint8)),
            # A marker just in front of the doorway, which must stay.
            (np.array([-0.9, 1.0, -0.06], np.float32), np.array([0.5, 0.5, 0.05], np.float32), np.array([255, 255, 0], np.uint8)),
            # A backdrop far beyond the doorway, which must stay too.
            (np.array([0.0, 16.0, -35.0], np.float32), np.array([6.0, 5.0, 0.5], np.float32), np.array([0, 255, 255], np.uint8)),
        ]

    # Exit clipping: the plane arrives in Relay's view space, where forward is -z. This view space has
    # forward +z, so its normal's z changes sign.
    if clip_plane is not None:
        nx, ny, nz_lh, d = clip_plane[0], clip_plane[1], -clip_plane[2], clip_plane[3]
        slope = nx * u[None, :] + ny * v[:, None] + nz_lh

    placed = [(origin_lh, dirs_lh, *box) for box in boxes_lh]
    if variant_boxes:
        door_x, door_y, door_z, door_yaw = doorway
        c, s = math.cos(door_yaw), math.sin(door_yaw)
        # Rows are the doorway's axes in LH space: +x along it, +y up, and +z away from the room.
        to_door = np.array([[c, 0.0, -s], [0.0, 1.0, 0.0], [s, 0.0, c]], dtype=np.float32)
        from_door = to_door @ (origin_lh - np.array([door_x, door_y, -door_z], dtype=np.float32))
        # First, because the normal scene has dimmer markers in the same places.
        placed = [(from_door, dirs_lh @ to_door.T, *box) for box in variant_boxes] + placed

    for ray_origin, ray_dirs, center_lh, half_lh, color in placed:
        t_hit = _ray_aabb_hit(ray_origin, ray_dirs, center_lh - half_lh, center_lh + half_lh)
        t_hit[(t_hit < near_m) | (t_hit > far_m)] = np.inf
        if clip_plane is not None:
            t_hit[np.where(np.isfinite(t_hit), t_hit, 0.0) * slope + d < 0.0] = np.inf
        closer = t_hit < best_t
        if np.any(closer):
            best_t[closer] = t_hit[closer]
            img[closer] = color

    color_bytes = np.ascontiguousarray(img, dtype=np.uint8).tobytes()
    depth_bytes: bytes | None = None
    if include_depth:
        depth = np.where(np.isfinite(best_t), best_t, far_m).astype("<f4", copy=False)
        depth_bytes = depth.tobytes()
    return color_bytes, depth_bytes


def main() -> int:
    parser = argparse.ArgumentParser(description="Relay LH-basis mock adapter (Protocol v1.0.0)")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--width", type=int, default=160)
    parser.add_argument("--height", type=int, default=90)
    args = parser.parse_args()

    host = os.environ.get("RELAY_HOST", "127.0.0.1")
    port = args.port or int(os.environ.get("RELAY_PORT", "0"))
    token = os.environ.get("RELAY_AUTH_TOKEN", "")
    adapter_id = os.environ.get("RELAY_ADAPTER_ID", "mock_lh")
    if port <= 0 or not token:
        print("Missing RELAY_PORT/--port or RELAY_AUTH_TOKEN", file=sys.stderr)
        return 2

    sock = socket.create_connection((host, port), timeout=5.0)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sim_ticks = 0
    frames_drawn = 0
    requested = os.environ.get("RELAY_SCENE_VARIANT", "").split("+")
    variants = [name for name in requested if name in (AXIS_MARKERS, FOREGROUND_PILLAR, EXIT_WALL)]
    doorway = _doorway_pose()
    try:
        _send_frame(
            sock,
            {
                "type": "hello",
                "protocol_version": PROTOCOL_VERSION,
                "adapter_id": adapter_id,
                "token": token,
                "pid": os.getpid(),
                "engine": {"name": "mock_lh_engine", "version": "1.0.0"},
                "capabilities": {
                    "transports": ["cpu_rgb8_tcp"],
                    "sync_kinds": [],
                    "depth_plane": True,
                    "depth_formats": ["R32_SFLOAT"],
                    "oblique_clip": ["shader_discard"],
                    "origin": "top_left",
                    "colorspace": "srgb_encoded_unorm",
                    "control_mode": "host_locomotion",
                    "platforms": ["windows", "linux"],
                    "native_control_handoff": False,
                    "rigid_body_transfer": False,
                    "audio_stream": False,
                    "multi_portal": False,
                    "max_resolution": [1920, 1080],
                },
                # Echo only the variants that this scene has.
                **({"scene_variant": "+".join(variants)} if variants else {}),
                "theme": {"title": "MOCK LH / BASIS"},
            },
        )
        ack_pair = _recv_frame(sock)
        if ack_pair is None or not ack_pair[0].get("accepted"):
            return 2
        sock.settimeout(None)
        # Give these planes to the engine camera, and report what the camera then really uses.
        projection = ack_pair[0].get("projection") or {}
        near_m = float(projection.get("near_m", NEAR_M))
        far_m = float(projection.get("far_m", FAR_M))

        while True:
            incoming = _recv_frame(sock)
            if incoming is None:
                return 0
            msg, _ = incoming
            mtype = msg.get("type")

            if mtype == "heartbeat":
                _send_frame(
                    sock,
                    {
                        "type": "heartbeat_ack",
                        "seq": int(msg.get("seq", 0)),
                        "monotonic_ms": int(time.monotonic() * 1000),
                    },
                )
            elif mtype == "shutdown":
                return 0
            elif mtype == "frame_req":
                sim_ticks += 1
                frame_id = int(msg["frame_id"])
                sim_time_s = float(msg.get("sim_time_s", 0.0))
                if bool(msg.get("skip_render", False)):
                    _send_frame(
                        sock,
                        {
                            "type": "frame_resp",
                            "frame_id": frame_id,
                            "status": "ok",
                            "hud_kv": {"sim_ticks": sim_ticks, "basis": "LH", "skipped": True},
                            "events": [],
                            "inline_planes": [],
                        },
                    )
                    continue

                t0 = time.perf_counter_ns()
                include_depth = bool(msg.get("request_depth", False))
                color_bytes, depth_bytes = render_scene_lh(
                    args.width,
                    args.height,
                    msg.get("camera") or {},
                    sim_time_s,
                    include_depth=include_depth,
                    near_m=near_m,
                    far_m=far_m,
                    variants=variants,
                    # Read it from every request: without the field nothing may be clipped.
                    clip_plane=msg.get("oblique_clip_plane"),
                    doorway=doorway,
                )
                frames_drawn += 1
                t1 = time.perf_counter_ns()

                inline_meta = [{"plane": "color", "format": "RGB8", "byte_len": len(color_bytes)}]
                payloads = [color_bytes]
                if depth_bytes is not None:
                    inline_meta.append(
                        {"plane": "depth", "format": "R32_SFLOAT", "byte_len": len(depth_bytes)}
                    )
                    payloads.append(depth_bytes)

                _send_frame(
                    sock,
                    {
                        "type": "frame_resp",
                        "frame_id": frame_id,
                        "status": "ok",
                        "hud_kv": {"sim_ticks": sim_ticks, "basis": "LH"},
                        "events": [],
                        "telemetry": {
                            "render_us": (t1 - t0) // 1000,
                            "readback_us": 0,
                            "convert_us": 0,
                            "ipc_send_us": 0,
                            "frames_drawn": frames_drawn,
                        },
                        **(
                            {"projection": {"near_m": near_m, "far_m": far_m}} if include_depth else {}
                        ),
                        "inline_planes": inline_meta,
                    },
                    payloads,
                )
    finally:
        sock.close()


if __name__ == "__main__":
    raise SystemExit(main())
