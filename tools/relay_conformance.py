"""Automated Relay Protocol v1.0 / v0.2 adapter conformance harness.

Usage:
  python tools/relay_conformance.py --manifest <path/to/adapter.json> \
      [--width 160] [--height 90] [--out-dir <dir>]
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path
from typing import Any

import numpy as np

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from relay.portal.geometry import Player
from relay.session.handshake import (
    load_adapter_manifest,
    negotiate_hello,
    resolve_adapter_command,
)
from relay.session.supervision import ProcessSupervisor, SocketBuffer
from relay.transport.framing import FrameChannel, ProtocolError
from tools._process_metrics import process_private_bytes, process_tree

_CHECK_NAMES = (
    "manifest",
    "handshake_and_auth",
    "heartbeat",
    "axis_markers",
    "skip_render",
    "render_on_request",
    "memory_growth",
    "clean_shutdown",
)

# A per-frame leak grows in every window. Everything else has a window that does not: a one-off
# allocation (cache, pool) shows up in only one, and a garbage-collected heap (JVM, .NET, Unity) stops
# growing or shrinks once it is collected. So the check passes at the first window within the limit and
# fails only if none is. The limit is 55 KB per frame: this short check finds gross leaks only, and the
# 10,000-frame soak of the hardware verifiers finds smaller ones.
RENDER_CHECK_IDLE_S = 0.25  # long enough for a free-running engine to draw several frames
MEMORY_WARMUP_FRAMES = 60
MEMORY_WINDOW_FRAMES = 150
MEMORY_MAX_WINDOWS = 10
MEMORY_MAX_WINDOW_GROWTH_MB = 8.0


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


def _color_masks(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    r = rgb[:, :, 0].astype(np.int16)
    g = rgb[:, :, 1].astype(np.int16)
    b = rgb[:, :, 2].astype(np.int16)
    red = (r - g > 40) & (r - b > 40)
    green = (g - r > 40) & (g - b > 40)
    blue = (b - r > 40) & (b - g > 40)
    return red, green, blue


def _centroid(mask: np.ndarray) -> tuple[float, float]:
    ys, xs = np.nonzero(mask)
    if xs.size == 0:
        raise AssertionError("No matching pixels found to compute centroid")
    return float(xs.mean()), float(ys.mean())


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
    telemetry: bool = False,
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
            "camera": {
                "x": x,
                "y": y,
                "z": z,
                "yaw": yaw,
                "pitch": pitch,
            },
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
            raise AssertionError(f"Expected frame_resp, got {mtype!r}")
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


def run_conformance(
    manifest_path: Path,
    *,
    width: int = 160,
    height: int = 90,
    out_dir: Path | None = None,
    connect_timeout_s: float = 10.0,
) -> dict[str, Any]:
    results: dict[str, dict[str, Any]] = {
        name: {"passed": False, "detail": "skipped (prerequisite failed)"}
        for name in _CHECK_NAMES
    }

    manifest: dict[str, Any] | None = None
    cmd: list[str] = []

    # Check 1: manifest
    try:
        manifest = load_adapter_manifest(manifest_path)
        cmd = resolve_adapter_command(manifest)
        results["manifest"] = {
            "passed": True,
            "detail": f"id={manifest['id']} platforms={manifest['platforms']} cmd={Path(cmd[-1]).name}",
        }
    except Exception as exc:
        results["manifest"] = {"passed": False, "detail": str(exc)}
        return _finalize_report(manifest_path, width, height, results, out_dir)

    log_dir = (out_dir / "logs") if out_dir is not None else None
    supervisor = ProcessSupervisor(log_dir=log_dir)
    channel: FrameChannel | None = None
    conn: socket.socket | None = None
    proc: subprocess.Popen[Any] | None = None
    origin = str(manifest["capabilities"].get("origin", "top_left"))

    try:
        token = secrets.token_hex(12)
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
            if out_dir is not None:
                out_dir.mkdir(parents=True, exist_ok=True)
                env["RELAY_META_OUT"] = str(out_dir / f"env_{manifest['id']}.json")

            proc = supervisor.spawn(full_cmd, adapter_id=str(manifest["id"]), env=env)

            # Check 2: handshake_and_auth
            deadline = time.monotonic() + connect_timeout_s
            while conn is None:
                dead = supervisor.check_alive()
                if dead is not None:
                    _, rc = dead
                    raise RuntimeError(f"Adapter exited before connecting (rc={rc})")
                if time.monotonic() > deadline:
                    raise TimeoutError(f"Timed out waiting for adapter connection after {connect_timeout_s}s")
                try:
                    conn, _ = listener.accept()
                except socket.timeout:
                    continue

            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.setblocking(False)
            channel = FrameChannel(SocketBuffer(conn))
            conn = None  # ownership transferred to FrameChannel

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
            _verify_capabilities_match(manifest["capabilities"], hello_caps)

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
                ),
            }
    except Exception as exc:
        results["handshake_and_auth"] = {"passed": False, "detail": str(exc)}
        if channel is not None:
            channel.close()
        elif conn is not None:
            try:
                conn.close()
            except OSError:
                pass
        supervisor.close()
        return _finalize_report(manifest_path, width, height, results, out_dir)

    try:
        # Check 3: heartbeat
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

        # Check 4: axis_markers (+X red right, +Y green up, -Z blue forward, +yaw turns right, +pitch looks up)
        try:
            msg0, planes0 = _request_frame(
                channel, 1, x=0.0, y=1.6, z=4.3, yaw=0.0, pitch=0.0, sim_time_s=0.0
            )
            if msg0.get("status") != "ok":
                raise AssertionError(f"Neutral frame returned status {msg0.get('status')!r}")
            img0 = _extract_rgb_frame(msg0, planes0, width, height, origin)
            if out_dir is not None:
                _write_rgb_png(out_dir / "axis_neutral.png", img0)

            red0, green0, blue0 = _color_masks(img0)
            cols = np.arange(width)
            rows = np.arange(height)
            right_red = int(red0[:, cols > width / 2.0].sum())
            left_red = int(red0[:, cols < width / 2.0].sum())
            upper_green = int(green0[rows < height / 2.0, :].sum())
            lower_green = int(green0[rows > height / 2.0, :].sum())

            r0 = int(height * 0.25)
            r1 = int(height * 0.75)
            c0 = int(width * 0.30)
            c1 = int(width * 0.70)
            center_blue = int(blue0[r0:r1, c0:c1].sum())

            if right_red < 10 or right_red <= left_red * 3:
                raise AssertionError(
                    f"+X red right check failed: right_red={right_red}, left_red={left_red}"
                )
            if upper_green < 10 or upper_green <= lower_green * 3:
                raise AssertionError(
                    f"+Y green up check failed: upper_green={upper_green}, lower_green={lower_green}"
                )
            if center_blue < 10:
                raise AssertionError(f"-Z blue center check failed: center_blue={center_blue}")

            cx0, cy0 = _centroid(blue0[r0:r1, c0:c1])
            cx0 += c0
            cy0 += r0

            msg_yaw, planes_yaw = _request_frame(
                channel, 2, x=0.0, y=1.6, z=4.3, yaw=0.35, pitch=0.0, sim_time_s=0.1
            )
            img_yaw = _extract_rgb_frame(msg_yaw, planes_yaw, width, height, origin)
            if out_dir is not None:
                _write_rgb_png(out_dir / "axis_yaw_right.png", img_yaw)
            _, _, blue_yaw = _color_masks(img_yaw)
            if int(blue_yaw.sum()) < 10:
                raise AssertionError("Blue marker lost after yaw=+0.35")
            cx_yaw, _ = _centroid(blue_yaw)
            if not (cx_yaw < cx0 - 2.0):
                raise AssertionError(
                    f"+yaw turn-right sign check failed: blue centroid x {cx0:.1f} -> {cx_yaw:.1f} (expected left shift)"
                )

            msg_pitch, planes_pitch = _request_frame(
                channel, 3, x=0.0, y=1.6, z=4.3, yaw=0.0, pitch=0.25, sim_time_s=0.2
            )
            img_pitch = _extract_rgb_frame(msg_pitch, planes_pitch, width, height, origin)
            if out_dir is not None:
                _write_rgb_png(out_dir / "axis_pitch_up.png", img_pitch)
            _, _, blue_pitch = _color_masks(img_pitch)
            if int(blue_pitch.sum()) < 10:
                raise AssertionError("Blue marker lost after pitch=+0.25")
            _, cy_pitch = _centroid(blue_pitch)
            if not (cy_pitch > cy0 + 2.0):
                raise AssertionError(
                    f"+pitch look-up sign check failed: blue centroid y {cy0:.1f} -> {cy_pitch:.1f} (expected down shift)"
                )

            results["axis_markers"] = {
                "passed": True,
                "detail": (
                    f"R(r={right_red}/l={left_red}) G(u={upper_green}/d={lower_green}) "
                    f"B(c={center_blue}, yaw_dx={cx_yaw - cx0:+.1f}px, pitch_dy={cy_pitch - cy0:+.1f}px)"
                ),
            }
        except Exception as exc:
            results["axis_markers"] = {"passed": False, "detail": str(exc)}

        # Check 5: skip_render
        try:
            skip_msg, skip_planes = _request_frame(
                channel,
                4,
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

        # Check 6: render_on_request (ADR-022). Only an adapter that reports its engine's own frame count
        # can be checked. CPU use would not do: some engines have to poll for requests.
        frame_id = 4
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
            if all(n is None for n in drawn):
                detail = "not checked: the adapter does not report telemetry.frames_drawn"
            elif drawn != [drawn[0], drawn[0] + 1, drawn[0] + 2]:
                raise AssertionError(
                    f"the engine draws frames nobody requested: telemetry.frames_drawn went {drawn} over "
                    "3 rendered requests with a skipped one and pauses between them (expected +1 each)"
                )
            else:
                detail = "one engine frame per rendered request, none for skipped ones or in pauses"
            results["render_on_request"] = {"passed": True, "detail": detail}
        except Exception as exc:
            results["render_on_request"] = {"passed": False, "detail": str(exc)}

        # Check 7: memory_growth (rendered and skipped frames, over the adapter's process tree)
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

        # Check 8: clean_shutdown
        try:
            channel.send_frame(
                {"type": "shutdown", "reason": "conformance_complete"},
                timeout_s=2.0,
            )
            channel.close()
            channel = None
            assert proc is not None
            rc = proc.wait(timeout=3.0)
            if rc != 0:
                raise AssertionError(f"Adapter exited with non-zero status {rc} after shutdown")
            still_alive = [p.pid for p in supervisor.children if p.poll() is None]
            if still_alive:
                raise AssertionError(f"Orphaned child process(es) still running: {still_alive}")
            results["clean_shutdown"] = {"passed": True, "detail": "exit_code=0, 0 orphans"}
        except subprocess.TimeoutExpired:
            results["clean_shutdown"] = {
                "passed": False,
                "detail": "Adapter failed to exit within 3.0s after shutdown",
            }
        except Exception as exc:
            results["clean_shutdown"] = {"passed": False, "detail": str(exc)}
    finally:
        if channel is not None:
            channel.close()
        supervisor.close()

    return _finalize_report(manifest_path, width, height, results, out_dir)


def _finalize_report(
    manifest_path: Path,
    width: int,
    height: int,
    results: dict[str, dict[str, Any]],
    out_dir: Path | None,
) -> dict[str, Any]:
    all_passed = all(results[name]["passed"] for name in _CHECK_NAMES)
    report: dict[str, Any] = {
        "manifest": str(manifest_path),
        "width": width,
        "height": height,
        "passed": all_passed,
        "checks": results,
    }
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "conformance_report.json").write_text(
            json.dumps(report, indent=2),
            encoding="utf-8",
        )
    return report


def _print_table(report: dict[str, Any]) -> None:
    print(f"Relay Conformance Report: {report['manifest']} ({report['width']}x{report['height']})")
    print("-" * 78)
    print(f"{'CHECK':<22} {'STATUS':<8} DETAIL")
    print("-" * 78)
    for name in _CHECK_NAMES:
        entry = report["checks"][name]
        status = "PASS" if entry["passed"] else "FAIL"
        print(f"{name:<22} {status:<8} {entry['detail']}")
    print("-" * 78)
    overall = "PASS" if report["passed"] else "FAIL"
    print(f"OVERALL: {overall}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Relay Protocol v1.0 adapter conformance harness")
    parser.add_argument("--manifest", required=True, help="Path to adapter.json manifest")
    parser.add_argument("--width", type=int, default=160)
    parser.add_argument("--height", type=int, default=90)
    parser.add_argument("--out-dir", default="", help="Optional directory for logs/PNGs/report JSON")
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve() if args.out_dir else None
    report = run_conformance(
        Path(args.manifest),
        width=args.width,
        height=args.height,
        out_dir=out_dir,
    )
    _print_table(report)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
