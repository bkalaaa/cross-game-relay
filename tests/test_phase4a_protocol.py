"""Protocol v1.0 as written down and as spoken: schemas, every live message, and hostile input.

The fuzz tests use fixed seeds. Their adapters are threads that speak raw bytes, so that hundreds of
sessions take seconds. The live tests need Godot (the GODOT variable or .tools/) for the reference worlds.
"""

from __future__ import annotations

import contextlib
import copy
import functools
import io
import json
import math
import random
import re
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Callable, Iterator
from unittest import mock

import relay as app
import relay.graph as graph_module
from relay.graph import MultiWorldSession, PortalGraph, WorldNode, load_portal_graph
from relay.portal.transforms import CameraPose, PortalFrame, PortalLink
from relay.session import session as session_module
from relay.session.handshake import load_adapter_manifest, negotiate_hello
from relay.session.worlds import WorldInfo
from relay.transport import framing
from relay.transport.framing import FrameChannel, FrameDecoder, ProtocolError, encode_frame
from tests.test_phase2_step2a import SessionStep2ARoundTripTests
from tests.test_phase3_occlusion import _find_godot, mock_pair, running
from tools._json_schema import SCHEMA_DIR, load_schema, message_problems, problems
from tools.lock_schemas import LOCK_PATH, digests

_ROOT = Path(__file__).resolve().parents[1]
_DOC = _ROOT / "docs" / "protocol-v1.0.md"

_CAPS = {
    "transports": ["cpu_rgb8_tcp"],
    "sync_kinds": [],
    "depth_plane": True,
    "depth_formats": ["R32_SFLOAT"],
    "oblique_clip": ["matrix"],
    "origin": "top_left",
    "colorspace": "srgb_encoded_unorm",
    "control_mode": "host_locomotion",
    "platforms": ["windows", "linux"],
}
_RING = {
    "type": "surface_init", "surface_id": "w_color", "plane": "color", "transport": "gpu_win32_nt",
    "adapter_luid": "0x00000000_0x0000abcd", "device_uuid": None, "width": 4, "height": 2,
    "format": "R8G8B8A8_UNORM", "colorspace": "srgb_encoded_unorm", "origin": "top_left",
    "handoff_layout": "GENERAL", "allocation_size_bytes": 32, "dedicated_allocation": True, "slot_count": 1,
    "slots": [{"slot": 0, "handle": "0x00001A2C", "stride_bytes": 16, "offset_bytes": 0, "drm_modifier": None}],
    "sync_kind": "d3d12_fence", "sync": {"fence_handle": "0x00001A40"},
}
_DEPTH_RING = {
    **_RING, "surface_id": "w_depth", "plane": "depth", "color_surface_id": "w_color", "format": "R32_SFLOAT",
    "colorspace": "none", "sync": {},
}
# One right message of each type, with the fields that are not obvious from the schema's ``required``.
EXAMPLES: dict[str, dict[str, Any]] = {
    "hello": {
        "type": "hello", "protocol_version": "1.0.0", "adapter_id": "a", "token": "t", "pid": 7,
        "engine": {"name": "e", "version": "1"}, "capabilities": _CAPS, "theme": {"title": "A"},
    },
    "hello_ack": {
        "type": "hello_ack", "protocol_version": "1.0.0", "accepted": True, "selected_transport": "cpu_rgb8_tcp",
        "selected_sync_kind": None,
        "selected_features": {
            "depth_plane": True, "oblique_clip": [], "origin": "top_left", "colorspace": "srgb_encoded_unorm",
            "control_mode": "host_locomotion",
        },
    },
    "frame_req": {
        "type": "frame_req", "frame_id": 1, "sim_time_s": 0.0, "dt_s": 0.0, "active": True, "skip_render": False,
        "camera": CameraPose(0.0, 1.6, 4.3, 0.0, 0.0).to_wire(60.0),
    },
    "frame_resp": {"type": "frame_resp", "frame_id": 1, "status": "ok", "hud_kv": {}, "events": []},
    "surface_init": _RING,
    "surface_ack": {"type": "surface_ack", "surface_id": "w_color", "ok": True},
    "surface_teardown": {"type": "surface_teardown", "surface_id": "w_color"},
    "slot_release": {"type": "slot_release", "surface_id": "w_color", "slot": 0, "release_fence_value": 2},
    "heartbeat": {"type": "heartbeat", "seq": 1, "monotonic_ms": 5},
    "heartbeat_ack": {"type": "heartbeat_ack", "seq": 1, "monotonic_ms": 5},
    "shutdown": {"type": "shutdown", "reason": "session_close"},
    "error": {"type": "error", "code": 2004, "fatal": True, "detail": "why"},
}


def _set(msg: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    out = copy.deepcopy(msg)
    at: Any = out
    *parents, last = path.split(".")
    for key in parents:
        at = at[int(key)] if isinstance(at, list) else at[key]
    at[int(last) if isinstance(at, list) else last] = value
    return out


class SchemaTests(unittest.TestCase):
    def test_there_is_one_schema_per_message_and_manifest(self) -> None:
        self.assertEqual(
            {p.name.removesuffix(".schema.json") for p in SCHEMA_DIR.glob("*.schema.json")},
            {*EXAMPLES, "adapter", "graph"},
        )

    def test_examples_are_right_and_every_required_field_counts(self) -> None:
        for kind, msg in EXAMPLES.items():
            self.assertEqual(message_problems(msg, documented_only=True), [], kind)
            for name in load_schema(kind)["required"]:
                less = {k: v for k, v in msg.items() if k != name}
                self.assertTrue(problems(less, kind), f"{kind} without {name}")

    def test_wrong_values_are_found(self) -> None:
        for kind, path, value in (
            ("hello", "protocol_version", "1.1.0"),
            ("hello", "protocol_version", "1.0"),
            ("hello", "pid", True),
            ("hello", "capabilities.transports", []),
            ("hello", "capabilities.transports", ["gpu_win32_nt"]),
            ("hello", "capabilities.oblique_clip", [1]),
            ("hello", "capabilities.platforms", ["amiga"]),
            ("hello", "capabilities.native_control_handoff", True),
            ("hello", "capabilities.origin", "middle"),
            ("hello_ack", "selected_transport", None),
            ("hello_ack", "accepted", False),
            ("frame_req", "frame_id", 1.0),
            ("frame_req", "camera.rot_quat", [0, 0, 0]),
            ("frame_req", "camera.fov_v_deg", 180),
            ("frame_req", "surface_id", ""),
            ("frame_resp", "status", "fine"),
            ("frame_resp", "fence_value", 2**64),
            ("frame_resp", "events", [1]),
            ("frame_resp", "hud_kv", {"score": "3"}),
            ("frame_resp", "inline_planes", [{"plane": "color", "format": "RGB8", "byte_len": -1}]),
            ("frame_resp", "projection", {"near_m": 0, "far_m": 1}),
            ("surface_init", "slots.0.handle", "6700"),
            ("surface_init", "slots.0", {"slot": 0, "stride_bytes": 16, "offset_bytes": 0, "drm_modifier": None}),
            ("surface_init", "sync", {}),
            ("surface_init", "sync_kind", "timeline_fence"),
            ("surface_init", "format", "R32_SFLOAT"),
            ("surface_init", "colorspace", "none"),
            ("surface_init", "plane", "depth"),
            ("hello", "capabilities.depth_shared", 1),
            ("hello", "capabilities.depth_shared_reason", 1),
            ("hello_ack", "selected_features.depth_shared", "yes"),
            ("frame_req", "depth_surface_id", ""),
            ("frame_resp", "depth_surface_id", 3),
            ("surface_ack", "ok", False),
            ("slot_release", "slot", -1),
            ("heartbeat", "seq", "1"),
            ("error", "code", 42),
        ):
            with self.subTest(kind=kind, path=path, value=value):
                self.assertTrue(message_problems(_set(EXAMPLES[kind], path, value)))
        self.assertTrue(message_problems({"type": "configure_portal"}))
        self.assertTrue(message_problems({"type": "../hello"}))

    def test_a_depth_ring_names_its_colour_ring_and_has_no_fence(self) -> None:
        self.assertEqual(message_problems(_DEPTH_RING, documented_only=True), [])
        for name, value in (("format", "R8G8B8A8_UNORM"), ("colorspace", "srgb_encoded_unorm"), ("color_surface_id", "")):
            self.assertTrue(message_problems({**_DEPTH_RING, name: value}), name)
        self.assertTrue(message_problems({k: v for k, v in _DEPTH_RING.items() if k != "color_surface_id"}))

    def test_new_fields_are_allowed_but_reported_as_undocumented(self) -> None:
        for kind, msg in EXAMPLES.items():
            newer = {**msg, "from_a_later_minor_version": 1}
            self.assertEqual(message_problems(newer), [], kind)
            self.assertTrue(message_problems(newer, documented_only=True), kind)

    def test_no_object_of_a_message_or_manifest_is_closed(self) -> None:
        """A closed object would make a field of a later minor version an error. Graph files are the host's own."""
        def objects(node: Any) -> Iterator[dict[str, Any]]:
            if isinstance(node, dict):
                if "properties" in node and isinstance(node["properties"], dict) and node.get("type") == "object":
                    yield node
                for value in node.values():
                    yield from objects(value)
            elif isinstance(node, list):
                for value in node:
                    yield from objects(value)

        for kind in (*EXAMPLES, "adapter"):
            self.assertNotIn('"additionalProperties": false', json.dumps(load_schema(kind)), kind)
            for found in objects(load_schema(kind)):
                self.assertIs(found.get("additionalProperties"), True, f"{kind}: say it for {list(found['properties'])}")

    def test_new_fields_are_allowed_in_every_nested_object(self) -> None:
        full = {
            **EXAMPLES,
            "hello_ack": {**EXAMPLES["hello_ack"], "projection": {"near_m": 0.1, "far_m": 40.0}},
            "frame_resp": {
                **EXAMPLES["frame_resp"], "hud_kv": {"score": 1}, "events": [{"kind": "x"}],
                "telemetry": {"render_us": 1}, "projection": {"near_m": 0.1, "far_m": 40.0},
                "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": 0}],
            },
        }

        def widened(node: Any) -> Any:
            if isinstance(node, dict):
                return {**{key: widened(value) for key, value in node.items()}, "from_a_later_version": {"a": [None]}}
            return [widened(value) for value in node] if isinstance(node, list) else node

        for kind, msg in full.items():
            with self.subTest(kind):
                self.assertEqual(message_problems(msg, documented_only=True), [])
                newer = widened(msg)
                self.assertEqual(message_problems(newer), [])
                decoder = FrameDecoder()
                decoder.feed(encode_frame(newer, [b""] * len(msg.get("inline_planes", []))))
                self.assertEqual(decoder.pop_frame()[0], newer)
        manifest = json.loads((_ROOT / "sdk" / "adapter_template" / "adapter.json").read_text("utf-8"))
        manifest.update(
            theme={"base": [1, 2, 3]}, goal={"label": "GEMS", "target": 3}, gpu_args={"windows": ["--x"]},
            gpu_requires_file={"windows": "x"}, conformance={"requires_file": {"linux": "x"}},
        )
        newer = widened(manifest)
        newer["platforms"].append("plan9")
        newer["capabilities"]["platforms"].append("plan9")
        self.assertEqual(problems(newer, "adapter"), [])
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "adapter.json"
            file.write_text(json.dumps(newer), encoding="utf-8")
            WorldInfo.from_config(load_adapter_manifest(file))

    def test_validator_refuses_keywords_it_does_not_know(self) -> None:
        with self.assertRaises(NotImplementedError):
            problems(1, {"multipleOf": 2})

    def test_manifests_and_graphs_of_this_repository_fit(self) -> None:
        manifests = [
            _ROOT / "sdk" / "adapter_template" / "adapter.json", _ROOT / "tests" / "mock_lh_adapter.json",
            *_ROOT.glob("adapters/*/adapter.json"),
        ]
        for path in manifests:
            self.assertEqual(problems(json.loads(path.read_text("utf-8")), "adapter"), [], path)
            load_adapter_manifest(path)
        graphs = [*(_ROOT / "configs").glob("*.json"), _ROOT / "tests" / "pair_template_mock.json"]
        self.assertGreaterEqual(len(graphs), 3)
        for path in graphs:
            self.assertEqual(problems(json.loads(path.read_text("utf-8")), "graph"), [], path)
            graph = load_portal_graph(path)
            for world_id in graph.worlds:
                graph.world_config(world_id)

    def test_host_and_schema_refuse_the_same_graphs(self) -> None:
        good = json.loads((_ROOT / "configs" / "doorway_90.json").read_text("utf-8"))
        good["projection"] = {"near_m": 0.05, "far_m": 100}
        good["worlds"][0]["manifest_path"] = str(_ROOT / "sdk" / "adapter_template" / "adapter.json")
        for path, value in (
            ("worlds", []),
            ("worlds.0.world_id", ""),
            ("worlds.0.world_id", "a/b"),
            ("worlds.0.manifest", "x.json"),
            ("worlds.0.manifest_path", ""),
            ("worlds.0.bounds.min_y", 1),
            ("worlds.0.bounds.min_x", "1"),
            ("links.0.link", "x"),
            ("links.0.portal_a.yaw", None),
            ("links.0.portal_a.pitch", 0.1),
            ("links.0.portal_a.portal_id", ""),
            ("links.0.portal_a.width_m", 0),
            ("links.0.portal_a.trim_m", -1),
            ("projection.near", 1),
            ("projection.near_m", 0),
            ("scene_variant", 3),
            ("worlds.0.config", {"label": "A"}),
            ("worlds.0.config", {"command": {"linux": ["x"], "windows": ["x"]}}),
            ("worlds.0.config", {"title": ""}),
            ("worlds.0.config", {"goal": {"label": "GEMS"}}),
            ("portals", []),
        ):
            with self.subTest(path=path, value=value), tempfile.TemporaryDirectory() as tmp:
                bad = _set(good, path, value)
                self.assertTrue(problems(bad, "graph"))
                file = Path(tmp) / "graph.json"
                file.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(ValueError):
                    graph = load_portal_graph(file)
                    for world_id in graph.worlds:
                        WorldInfo.from_config({**graph.world_config(world_id), "id": world_id})

    def test_host_and_schema_refuse_the_same_manifests(self) -> None:
        good = json.loads((_ROOT / "sdk" / "adapter_template" / "adapter.json").read_text("utf-8"))
        for path, value in (
            ("id", "a b"),
            ("id", ""),
            ("title", ""),
            ("platforms", []),
            ("platforms", ["amiga"]),
            ("command", ["python"]),
            ("command.linux", []),
            ("capabilities.control_mode", "psychic"),
            ("capabilities.native_control_handoff", True),
            ("capabilities.oblique_clip", [1]),
            ("capabilities.transports", []),
        ):
            with self.subTest(path=path, value=value), tempfile.TemporaryDirectory() as tmp:
                bad = _set(good, path, value)
                self.assertTrue(problems(bad, "adapter"))
                file = Path(tmp) / "adapter.json"
                file.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(ProtocolError):
                    load_adapter_manifest(file)

    def test_schemas_match_the_lock_of_their_version(self) -> None:
        """Changing what a schema accepts needs a new protocol version: see tools/lock_schemas.py."""
        locked = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
        self.assertIn(framing.PROTOCOL_VERSION_V10, locked, "run tools/lock_schemas.py for the new version")
        self.assertEqual(digests(), locked[framing.PROTOCOL_VERSION_V10])

    def test_lock_notices_rules_but_not_wording(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for path in SCHEMA_DIR.glob("*.schema.json"):
                (Path(tmp) / path.name).write_bytes(path.read_bytes())
            file = Path(tmp) / "error.schema.json"
            schema = json.loads(file.read_text(encoding="utf-8"))
            schema["description"] = "Clearer words."
            schema["properties"]["code"]["description"] = "See the list."
            file.write_text(json.dumps(schema), encoding="utf-8")
            self.assertEqual(digests(Path(tmp)), digests())
            schema["properties"]["code"]["maximum"] = 6999
            file.write_text(json.dumps(schema), encoding="utf-8")
            self.assertNotEqual(digests(Path(tmp)), digests())


class DocumentTests(unittest.TestCase):
    """The document names everything a stranger meets on the wire."""

    def setUp(self) -> None:
        self.text = _DOC.read_text(encoding="utf-8")

    def test_every_message_and_field_is_described(self) -> None:
        for kind in EXAMPLES:
            self.assertRegex(self.text, rf"(?m)^#+ .*`{kind}`", kind)
            for name in load_schema(kind)["properties"]:
                self.assertIn(f"`{name}`", self.text, f"{kind}.{name}")
        for name in load_schema("frame_req")["properties"]["camera"]["properties"]:
            self.assertIn(f"`{name}`", self.text, f"camera.{name}")
        for name in load_schema("hello")["properties"]["capabilities"]["properties"]:
            self.assertIn(f"`{name}`", self.text, f"capabilities.{name}")
        for name in set(load_schema("graph")["properties"]) - {"$schema"}:
            self.assertIn(name, self.text, f"graph.{name}")

    def test_every_error_code_is_listed_with_its_number(self) -> None:
        codes = {name: value for name, value in vars(framing).items() if name.startswith("ERR_")}
        for name, value in codes.items():
            self.assertRegex(self.text, rf"\| `{value}` \| `{name}` \|")
        self.assertEqual(
            set(re.findall(r"\| `\d{4}` \| `(ERR_\w+)` \|", self.text)), set(codes), "a code without a constant"
        )

    def test_limits_and_environment_are_right(self) -> None:
        for value in (framing.MAX_CONTROL_MSG, framing.MAX_INLINE_BYTES):
            self.assertIn(f"{value:,}", self.text)
        source = (_ROOT / "relay" / "session" / "session.py").read_text(encoding="utf-8")
        source += (_ROOT / "relay" / "session" / "handshake.py").read_text(encoding="utf-8")
        for name in set(re.findall(r'env\["(RELAY_\w+)"\]', source)):
            self.assertIn(f"`{name}`", self.text)

    def test_examples_in_the_document_are_right(self) -> None:
        found = 0
        for block in re.findall(r"```json\n(.*?)```", self.text, re.DOTALL):
            data = json.loads(block)
            if "type" in data:
                self.assertEqual(message_problems(data, documented_only=True), [], block)
                found += 1
            elif "worlds" in data:
                self.assertEqual(problems(data, "graph"), [], block)
            elif "command" in data:
                self.assertEqual(problems(data, "adapter"), [], block)
        self.assertGreaterEqual(found, 5)


@contextlib.contextmanager
def recorded() -> Iterator[list[tuple[str, dict[str, Any]]]]:
    """Collect ("host" or "adapter", message) for everything that the host sends and receives."""
    log: list[tuple[str, dict[str, Any]]] = []
    send, pop = FrameChannel.send_frame, FrameChannel.pop_frame

    def spy_send(channel: FrameChannel, msg: dict[str, Any], *args: Any, **kwargs: Any) -> None:
        log.append(("host", copy.deepcopy(msg)))
        send(channel, msg, *args, **kwargs)

    def spy_pop(channel: FrameChannel) -> Any:
        frame = pop(channel)
        if frame is not None:
            log.append(("adapter", copy.deepcopy(frame[0])))
        return frame

    with mock.patch.object(FrameChannel, "send_frame", spy_send), mock.patch.object(FrameChannel, "pop_frame", spy_pop):
        yield log


class LiveMessageTests(unittest.TestCase):
    """Every message that the host and the adapters really exchange fits its schema and is documented."""

    def _assert_all_fit(self, log: list[tuple[str, dict[str, Any]]], expected: set[tuple[str, str]]) -> None:
        for sender, msg in log:
            self.assertEqual(message_problems(msg, documented_only=True), [], f"{sender} sent {msg}")
        self.assertLessEqual(expected, {(sender, msg["type"]) for sender, msg in log})

    def _run_pair(self, adapters: list[dict[str, Any]], godot: str = "", **kwargs: Any) -> None:
        with recorded() as log:
            with running(
                adapters, godot, telemetry=True, request_depth=True, exit_clip=True, debug_barcode=True,
                skip_hidden_render=True, scene_variant="foreground_pillar+exit_wall", **kwargs,
            ) as (session, _err, _sent):
                for pose in ({}, {"yaw": 0.3, "x": 0.5}, {"yaw": math.pi}):
                    session.frame(session.new_player(**pose), session.serial / 60)
                for channel in session.channels.values():
                    channel.send_frame({"type": "heartbeat", "seq": 3, "monotonic_ms": 1})
                for channel in session.channels.values():
                    self.assertEqual(channel.recv_frame()[0]["seq"], 3)
        self._assert_all_fit(
            log,
            {("adapter", "hello"), ("host", "hello_ack"), ("host", "frame_req"), ("adapter", "frame_resp"),
             ("adapter", "heartbeat_ack"), ("host", "shutdown")},
        )
        asked = [m for s, m in log if m["type"] == "frame_req"]
        for name in ("request_depth", "oblique_clip_plane", "telemetry", "debug_barcode"):
            self.assertTrue(any(name in m for m in asked), name)
        self.assertTrue(any(m["skip_render"] for m in asked))
        self.assertTrue(any(
            p["plane"] == "depth" for _, m in log if m["type"] == "frame_resp" for p in m.get("inline_planes") or []
        ))

    def test_template_and_left_handed_mock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._run_pair(mock_pair(Path(tmp)))

    @unittest.skipIf(sys.platform == "win32", "needs a software GL renderer, which Windows runners lack")
    @unittest.skipUnless(_find_godot(), "Godot not found: set GODOT")
    def test_reference_worlds(self) -> None:
        self._run_pair(json.loads((_ROOT / "adapters.json").read_text("utf-8")), _find_godot())

    def test_multi_world_session(self) -> None:
        graph = load_portal_graph(_ROOT / "tests" / "pair_template_mock.json")
        with recorded() as log, MultiWorldSession(graph, request_depth=True, exit_clip=True, telemetry=True) as s:
            with contextlib.redirect_stderr(io.StringIO()):
                s.launch()
            s.frame("studio", CameraPose(0.0, 1.6, 4.3, 0.0), 0.1)
            s.frame("annex", CameraPose(0.0, 1.6, 4.3, math.pi), 0.2)
            s.close()
        self._assert_all_fit(log, {("host", "hello_ack"), ("adapter", "frame_resp"), ("host", "shutdown")})

    def test_gpu_messages(self) -> None:
        """The host's ring messages and a reference adapter's producer, over doubles of the GPU calls."""
        for name in (
            "test_mixed_transport_round_trip_and_single_close_handles",
            "test_auto_fallback_vs_gpu_strict_error",
        ):
            result = unittest.TestResult()
            with recorded() as log, contextlib.redirect_stderr(io.StringIO()):
                SessionStep2ARoundTripTests(name).run(result)
            self.assertEqual(result.errors + result.failures, [])
            if result.skipped:
                self.skipTest(result.skipped[0][1])
            expected = {("host", "surface_init"), ("adapter", "surface_ack"), ("host", "surface_teardown")}
            if "round_trip" in name:
                expected.add(("host", "slot_release"))
                self.assertTrue(any("fence_value" in m for _, m in log))
            self._assert_all_fit(log, expected)


# --- Hostile input -------------------------------------------------------------------------------

W, H = 8, 4
_HEADER = struct.Struct("<I")


def _raw(body: bytes, length: int | None = None) -> bytes:
    return _HEADER.pack(len(body) if length is None else length) + body


def _reply(number: int, **changes: Any) -> bytes:
    msg = {
        **EXAMPLES["frame_resp"], "frame_id": number,
        "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": W * H * 3}], **changes,
    }
    msg = {k: v for k, v in msg.items() if v is not _LEFT_OUT}
    return _raw(json.dumps(msg).encode()) + bytes(W * H * 3)


_LEFT_OUT = object()


class _Thread:
    """Stands in for an adapter's process: ``talk`` runs in a thread with a connected socket."""

    pid = 1

    def __init__(self, talk: Callable[[socket.socket, str, str], None], env: dict[str, str]) -> None:
        def run() -> None:
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", int(env["RELAY_PORT"]))) as sock:
                sock.settimeout(8.0)
                talk(sock, env["RELAY_ADAPTER_ID"], env["RELAY_AUTH_TOKEN"])

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def poll(self) -> None:
        return None


def _hello(world_id: str, token: str, **changes: Any) -> bytes:
    return _raw(json.dumps({**EXAMPLES["hello"], "adapter_id": world_id, "token": token, **changes}).encode())


def _read(sock: socket.socket) -> dict[str, Any] | None:
    """Read one message of the host, None at the end of the connection."""
    data = b""
    want = 4
    while len(data) < want:
        try:
            chunk = sock.recv(want - len(data))
        except ConnectionError:
            return None
        if not chunk:
            return None
        data += chunk
        if len(data) == 4 and want == 4:
            want += _HEADER.unpack(data)[0]
    return json.loads(data[4:])


def _well_behaved(sock: socket.socket, world_id: str, token: str) -> None:
    sock.sendall(_hello(world_id, token))
    while (msg := _read(sock)) is not None and msg["type"] != "shutdown":
        if msg["type"] == "frame_req":
            sock.sendall(_reply(msg["frame_id"]))


class _Answers:
    """Says hello and then sends ``answer(frame_id)`` to the first request; keeps what the host says next."""

    def __init__(self, answer: Callable[[int], bytes]) -> None:
        self.answer = answer
        self.heard: list[dict[str, Any] | None] = []
        self.done = threading.Event()

    def __call__(self, sock: socket.socket, world_id: str, token: str) -> None:
        try:
            sock.sendall(_hello(world_id, token))
            _read(sock)
            request = _read(sock)
            if request is None or request["type"] != "frame_req":
                return
            sock.sendall(self.answer(request["frame_id"]))
            while (msg := _read(sock)) is not None:
                self.heard.append(msg)
                if msg["type"] == "frame_req":
                    sock.sendall(_reply(msg["frame_id"]))
            self.heard.append(None)
        finally:
            self.done.set()


def _two_world_session(talkers: list[Any], frame_timeout_s: float = 2.0) -> Any:
    session = app.Session(
        width=W, height=H, protocol="v0.2", transport="cpu", compositor="cpu", request_depth=True,
        adapters=[{"id": f"w{i}", "command": ["none"]} for i in range(2)],
    )
    session._receive_all_frames_v02 = functools.partial(session._receive_all_frames_v02, timeout_s=frame_timeout_s)
    return _with_threads(session, talkers)


def _multi_world_session(talkers: list[Any], frame_timeout_s: float = 2.0) -> Any:
    link = PortalLink("l", PortalFrame("w0", "d", 0, 0, 0, 0), PortalFrame("w1", "d", 0, 0, 0, 0))
    graph = PortalGraph({w: WorldNode(w, config={"command": ["none"]}) for w in ("w0", "w1")}, [link])
    session = MultiWorldSession(graph, width=W, height=H, request_depth=True)
    session.frame = functools.partial(session.frame, timeout_s=frame_timeout_s)
    return _with_threads(session, talkers)


def _with_threads(session: Any, talkers: list[Any]) -> Any:
    waiting = iter(talkers)
    session.supervisor.spawn = lambda _cmd, adapter_id, env: _Thread(next(waiting), env)
    return session


def _one_frame(session: Any) -> None:
    if isinstance(session, MultiWorldSession):
        session.frame("w0", CameraPose(0.0, 1.6, 4.3, 0.0), 0.0)
        return
    session.frame(session.new_player(), 0.0)
    session.frame(session.new_player(), 0.1)
    sys.modules[app.Session.__module__]._current_scores(session)


_JUNK: tuple[Any, ...] = (
    None, True, -1, 0, 1, 1.5, 1e308, 10**30, 2**64, "", "x" * 3000, "\x00", "\ud800", [], {}, [[]], [None], {"a": []},
    ["color"], "ok", "skipped", "RGB8", "inf",
)


def _mutant(rng: random.Random, frame_id: int) -> bytes:
    """A reply with one to three random faults in its fields or its bytes."""
    msg: Any = {
        **copy.deepcopy(EXAMPLES["frame_resp"]), "frame_id": frame_id, "hud_kv": {"score": 1},
        "telemetry": {"render_us": 1}, "projection": {"near_m": 0.025, "far_m": 200.0},
        "inline_planes": [
            {"plane": "color", "format": "RGB8", "byte_len": W * H * 3},
            {"plane": "depth", "format": "R32_SFLOAT", "byte_len": W * H * 4},
        ],
    }
    payload = bytes(W * H * 7)
    for _ in range(rng.randint(1, 3)):
        at: Any = msg
        while True:
            keys = list(at) if isinstance(at, dict) else list(range(len(at)))
            if not keys:
                break
            key = rng.choice(keys)
            if isinstance(at[key], (dict, list)) and at[key] and rng.random() < 0.7:
                at = at[key]
                continue
            if rng.random() < 0.3:
                del at[key]
            else:
                at[key] = copy.deepcopy(rng.choice(_JUNK))
            break
    body = bytearray(json.dumps(msg).encode())
    kind = rng.random()
    if kind < 0.15:
        for _ in range(rng.randint(1, 4)):
            body[rng.randrange(len(body))] = rng.randrange(256)
    elif kind < 0.25:
        body = body[: rng.randrange(1, len(body))]
    length = rng.choice([0, 2**20 + 1, 2**32 - 1, len(body) // 2]) if rng.random() < 0.05 else None
    return _raw(bytes(body), length) + payload[: rng.choice([len(payload)] * 4 + [rng.randrange(len(payload))])]


class FuzzTests(unittest.TestCase):
    """The host stays in time, and ends a session only with a documented error code."""

    # (what the adapter sends instead of a right reply, code)
    BAD_REPLIES: dict[str, tuple[Callable[[int], bytes], int]] = {
        "length 0": (lambda i: _raw(b"", 0), 1003),
        "length over 1 MiB": (lambda i: _raw(b"", 2**20 + 1), 1003),
        "length 4 GiB": (lambda i: _raw(b"x", 2**32 - 1), 1003),
        "bad UTF-8": (lambda i: _raw(b'{"type":"\xff\xfe"}'), 2004),
        "no JSON": (lambda i: _raw(b"hello there"), 2004),
        "half a JSON object": (lambda i: _raw(b'{"type":"frame_resp"'), 2004),
        "a list": (lambda i: _raw(b"[1,2]"), 2004),
        "NaN": (lambda i: _raw(b'{"type":"frame_resp","frame_id":NaN}'), 2004),
        "NaN in an ignored field": (lambda i: _reply(i, later=math.nan), 2004),
        "Infinity in an ignored field": (lambda i: _reply(i, later=-math.inf), 2004),
        "deep nesting": (lambda i: _raw(b'{"a":' + b"[" * 200_000 + b"]" * 200_000 + b"}"), 2004),
        "a number of 5000 digits": (lambda i: _raw(b'{"frame_id":' + b"9" * 5000 + b"}"), 2004),
        "no type": (lambda i: _raw(b"{}"), 2004),
        "unknown type": (lambda i: _raw(b'{"type":"frame_commit"}'), 2004),
        "type is a list": (lambda i: _raw(b'{"type":["frame_resp"]}'), 2004),
        "no frame_id": (lambda i: _reply(i, frame_id=_LEFT_OUT), 2004),
        "frame_id is text": (lambda i: _reply(i, frame_id="1"), 2004),
        "frame_id of the future": (lambda i: _reply(i + 1), 2004),
        "frame_id is huge": (lambda i: _reply(10**400), 2004),
        "unknown status": (lambda i: _reply(i, status="fine"), 2004),
        "status is an object": (lambda i: _reply(i, status={}), 2004),
        "skipped although asked": (lambda i: _reply(i, status="skipped"), 2004),
        "no planes": (lambda i: _reply(i, inline_planes=[]), 2004),
        "planes are an object": (lambda i: _reply(i, inline_planes={"plane": 1}), 2004),
        "wrong format": (lambda i: _reply(i, inline_planes=[{"plane": "color", "format": "BGRA8", "byte_len": 96}]), 2004),
        "wrong size": (lambda i: _reply(i, inline_planes=[{"plane": "color", "format": "RGB8", "byte_len": 95}]), 2004),
        "negative size": (lambda i: _reply(i, inline_planes=[{"plane": "color", "format": "RGB8", "byte_len": -1}]), 2004),
        "planes over 64 MiB": (
            lambda i: _reply(i, inline_planes=[{"plane": "color", "format": "RGB8", "byte_len": 2**25}] * 3), 1003
        ),
        "heartbeat without a number": (lambda i: _raw(b'{"type":"heartbeat","seq":"\\ud800"}'), 2004),
        "own error": (lambda i: _raw(b'{"type":"error","code":2003,"fatal":true,"detail":"device lost"}'), 2003),
        "own error without a code": (lambda i: _raw(b'{"type":"error","code":[],"detail":{}}'), 2004),
        "plane never completed": (
            lambda i: _reply(i, inline_planes=[{"plane": "color", "format": "RGB8", "byte_len": 2**25}]), 4002
        ),
        "nothing": (lambda i: b"", 4002),
        "half a header": (lambda i: b"\x10\x00", 4002),
    }

    def test_bad_replies_end_the_session_with_their_code(self) -> None:
        for make in (_two_world_session, _multi_world_session):
            for name, (answer, code) in self.BAD_REPLIES.items():
                with self.subTest(name, session=make.__name__):
                    bad = _Answers(answer)
                    session = make([bad, _well_behaved], frame_timeout_s=0.4 if code == 4002 else 5.0)
                    began = time.monotonic()
                    try:
                        session.launch()
                        with self.assertRaises(ProtocolError) as ctx:
                            _one_frame(session)
                    finally:
                        session.close()
                    self.assertLess(time.monotonic() - began, 3.0)
                    self.assertEqual(ctx.exception.code, code)
                    self.assertTrue(bad.done.wait(3.0))
                    said = [m for m in bad.heard if m is not None]
                    self.assertEqual([m["code"] for m in said if m["type"] == "error"], [code])
                    for msg in said:
                        self.assertEqual(message_problems(msg, documented_only=True), [])
                    self.assertIsNone(bad.heard[-1], "the connection was not closed")

    def test_harmless_oddities_are_tolerated(self) -> None:
        for name, answer in {
            "late reply first": lambda i: _reply(i - 1) + _reply(i),
            "heartbeat first": lambda i: _raw(b'{"type":"heartbeat","seq":9,"monotonic_ms":1}') + _reply(i),
            "unknown fields": lambda i: _reply(
                i, later={"a": 1}, telemetry={"later": {}}, events=[{"later": 1}],
                inline_planes=[{"plane": "color", "format": "RGB8", "byte_len": W * H * 3, "later": [1]}],
            ),
            "no status": lambda i: _reply(i, status=_LEFT_OUT),
            "telemetry of text": lambda i: _reply(i, telemetry={"render_us": "fast", "readback_us": None}),
            "telemetry out of range": lambda i: _reply(i, telemetry={"render_us": 10**400}),
            "score of text": lambda i: _reply(i, hud_kv={"score": "three"}),
            "score of infinity": lambda i: _raw(
                _reply(i, hud_kv={"score": 0})[4:-96].replace(b'"score": 0', b'"score": 1e999')
            ) + bytes(96),
            "hud is a list": lambda i: _reply(i, hud_kv=[1]),
            "split into single bytes": None,
        }.items():
            for make in (_two_world_session, _multi_world_session):
                with self.subTest(name, session=make.__name__):
                    talk = _Answers(answer) if answer is not None else _byte_by_byte
                    session = make([talk, _well_behaved])
                    try:
                        session.launch()
                        _one_frame(session)
                    finally:
                        session.close()

    def test_a_score_that_is_no_whole_number_is_left_out(self) -> None:
        for score, kept in ((3, True), (3.0, True), (1.5, False), ("three", False), (True, False), ([], False)):
            for make in (_two_world_session, _multi_world_session):
                with self.subTest(score=score, session=make.__name__):
                    session = make([_Answers(lambda i: _reply(i, hud_kv={"score": score, "gems": 1})), _well_behaved])
                    try:
                        session.launch()
                        if isinstance(session, MultiWorldSession):
                            _one_frame(session)
                        else:
                            session.frame(session.new_player(), 0.0)
                        want = {"score": score, "gems": 1} if kept else {"gems": 1}
                        self.assertEqual(session.hud_kv["w0"], want)
                    finally:
                        session.close()

    def test_features_of_a_later_version_are_ignored_and_not_confirmed(self) -> None:
        """An adapter may offer what this host does not know. It says 1.0.0 if it can do without."""
        caps = {
            **_CAPS, "transports": ["gpu_from_later", "cpu_rgb8_tcp"], "sync_kinds": ["sync_from_later"],
            "depth_formats": ["R32_SFLOAT", "D24_FROM_LATER"], "oblique_clip": ["clip_from_later", "matrix"],
            "platforms": ["linux", "windows", "system_from_later"], "weather_from_later": {"rain": [True]},
        }
        self.assertEqual(message_problems({**EXAMPLES["hello"], "capabilities": caps}), [])
        for make in (_two_world_session, _multi_world_session):
            with self.subTest(make.__name__):
                heard: list[Any] = []

                # Bound here: the thread can still hear "shutdown" when the next session has begun.
                def newer(sock: socket.socket, world_id: str, token: str, heard: list[Any] = heard) -> None:
                    sock.sendall(_hello(world_id, token, capabilities=caps, later={"a": 1}))
                    while (msg := _read(sock)) is not None:
                        heard.append(msg)
                        if msg["type"] == "frame_req":
                            sock.sendall(_reply(msg["frame_id"]))

                session = make([newer, _well_behaved])
                try:
                    session.launch()
                    _one_frame(session)
                finally:
                    session.close()
                self.assertTrue(heard[0]["accepted"], heard[0])
                self.assertEqual(heard[0]["selected_features"]["oblique_clip"], ["matrix"])
                self.assertTrue(heard[0]["selected_features"]["depth_plane"])
                self.assertNotIn("from_later", json.dumps(heard[0]))
                self.assertIn("frame_req", [msg["type"] for msg in heard])
        only_later = {**_CAPS, "oblique_clip": ["clip_from_later"], "depth_formats": ["D24_FROM_LATER"]}
        hello = {**EXAMPLES["hello"], "capabilities": only_later}
        ack = negotiate_hello(hello, "t", set(), {"a"}, requested_transport="cpu")
        self.assertEqual((ack["accepted"], ack["selected_features"]["oblique_clip"]), (True, []), ack)
        self.assertFalse(ack["selected_features"]["depth_plane"])
        # These say what every picture is. One that the host does not know cannot be left out.
        for name in ("origin", "colorspace", "control_mode"):
            hello = {**EXAMPLES["hello"], "capabilities": {**_CAPS, name: "from_later"}}
            ack = negotiate_hello(hello, "t", set(), {"a"}, requested_transport="cpu")
            self.assertEqual((ack["accepted"], ack["error_code"]), (False, 2004), name)

    def test_random_replies(self) -> None:
        outcomes: dict[Any, int] = {}
        for seed in range(150):
            make = _two_world_session if seed % 2 else _multi_world_session
            bad = _Answers(functools.partial(_mutant, random.Random(seed)))
            session = make([bad, _well_behaved], frame_timeout_s=0.3)
            began = time.monotonic()
            try:
                with self.subTest(seed=seed), contextlib.redirect_stderr(io.StringIO()):
                    session.launch()
                    code = None
                    try:
                        _one_frame(session)
                    except ProtocolError as exc:
                        code = exc.code
                        self.assertIn(code, (1003, 2004, 4002))
                    outcomes[code] = outcomes.get(code, 0) + 1
            finally:
                session.close()
            self.assertLess(time.monotonic() - began, 3.0, f"seed {seed}")
        self.assertGreater(outcomes.get(2004, 0), 20, outcomes)
        self.assertGreater(outcomes.get(None, 0), 20, outcomes)

    def test_bad_clients_do_not_stop_the_launch(self) -> None:
        """Whoever connects first and misbehaves is told why, and the real adapter still gets in."""
        cases: dict[str, tuple[Callable[[str, str], bytes], str, int]] = {
            "garbage": (lambda w, t: b"GET / HTTP/1.1\r\n\r\n", "error", 1003),
            "length 0": (lambda w, t: _raw(b"", 0), "error", 1003),
            "bad UTF-8": (lambda w, t: _raw(b"\xff"), "error", 2004),
            "deep nesting": (lambda w, t: _raw(b"[" * 100_000), "error", 2004),
            "wrong type": (lambda w, t: _hello(w, t, type="frame_resp"), "hello_ack", 2004),
            "wrong token": (lambda w, t: _hello(w, "guess"), "hello_ack", 1001),
            "token is a number": (lambda w, t: _hello(w, 5), "hello_ack", 1001),
            "token is half a character": (lambda w, t: _hello(w, "\ud800"), "hello_ack", 1001),
            "unknown id": (lambda w, t: _hello("stranger", t), "hello_ack", 1001),
            "id is a list": (lambda w, t: _hello(["w0"], t), "hello_ack", 1001),
            "version 2": (lambda w, t: _hello(w, t, protocol_version="2.0.0"), "hello_ack", 1002),
            "version 1.1": (lambda w, t: _hello(w, t, protocol_version="1.1.0"), "hello_ack", 1002),
            "version is a number": (lambda w, t: _hello(w, t, protocol_version=1.0), "hello_ack", 1002),
            "no capabilities": (lambda w, t: _hello(w, t, capabilities=None), "hello_ack", 2004),
            "no CPU transport": (
                lambda w, t: _hello(w, t, capabilities={**_CAPS, "transports": ["gpu_win32_nt"]}), "hello_ack", 2004
            ),
            "transports are numbers": (
                lambda w, t: _hello(w, t, capabilities={**_CAPS, "transports": [1]}), "hello_ack", 2004
            ),
            "other platform only": (
                lambda w, t: _hello(
                    w, t, capabilities={**_CAPS, "platforms": ["linux" if sys.platform == "win32" else "windows"]}
                ),
                "hello_ack", 2004,
            ),
            "never finished": (lambda w, t: _hello(w, t)[:20], "error", 4001),
            "nothing": (lambda w, t: b"", "error", 4001),
        }
        for make, module in ((_two_world_session, session_module), (_multi_world_session, graph_module)):
            for name, (first_words, kind, code) in cases.items():
                with self.subTest(name, session=make.__name__):
                    heard: list[Any] = []

                    def talk(sock: socket.socket, world_id: str, token: str) -> None:
                        sock.sendall(first_words(world_id, token))
                        heard.extend([_read(sock), _read(sock)])
                        with socket.create_connection(sock.getpeername()) as again:
                            again.settimeout(8.0)
                            _well_behaved(again, world_id, token)

                    session = make([talk, _well_behaved])
                    began = time.monotonic()
                    with mock.patch.object(module, "HELLO_TIMEOUT_S", 0.4 if code == 4001 else 5.0):
                        try:
                            session.launch(connect_timeout_s=5.0)
                            _one_frame(session)
                        finally:
                            session.close()
                    self.assertLess(time.monotonic() - began, 3.0)
                    self.assertEqual((heard[0]["type"], heard[1]), (kind, None))
                    self.assertEqual(heard[0].get("code", heard[0].get("error_code")), code)
                    self.assertEqual(message_problems(heard[0], documented_only=True), [])

    def test_second_connection_of_the_same_world_is_refused(self) -> None:
        for make in (_two_world_session, _multi_world_session):
            heard: list[Any] = []
            refused = threading.Event()

            def first(sock: socket.socket, world_id: str, token: str) -> None:
                sock.sendall(_hello(world_id, token))
                heard.append(_read(sock))
                with socket.create_connection(sock.getpeername()) as again:
                    again.settimeout(8.0)
                    again.sendall(_hello(world_id, token))
                    heard.extend([_read(again), _read(again)])
                refused.set()
                while (msg := _read(sock)) is not None and msg["type"] == "frame_req":
                    sock.sendall(_reply(msg["frame_id"]))

            def second(sock: socket.socket, world_id: str, token: str) -> None:
                port = sock.getpeername()
                sock.close()  # Makes room, so that the duplicate is served while this world is still missing.
                refused.wait(5.0)
                with socket.create_connection(port) as again:
                    again.settimeout(8.0)
                    _well_behaved(again, world_id, token)

            session = make([first, second])
            try:
                session.launch(connect_timeout_s=8.0)
                _one_frame(session)
            finally:
                session.close()
            self.assertEqual([heard[0]["accepted"], heard[1]["accepted"], heard[2]], [True, False, None])
            self.assertEqual(heard[1]["error_code"], framing.ERR_DUPLICATE_ID)

    def test_a_trickling_hello_is_cut_off_in_time(self) -> None:
        """Every byte arrives in time, but the whole hello does not."""
        heard: list[Any] = []

        def trickle(sock: socket.socket, world_id: str, token: str) -> None:
            hello = _hello(world_id, token)
            for i in range(len(hello)):
                try:
                    sock.sendall(hello[i : i + 1])
                except OSError:
                    break
                time.sleep(0.05)
            with contextlib.suppress(OSError):
                heard.append(_read(sock))

        session = _two_world_session([trickle, _well_behaved])
        began = time.monotonic()
        with mock.patch.object(session_module, "HELLO_TIMEOUT_S", 0.5), self.assertRaises(TimeoutError):
            session.launch(connect_timeout_s=1.0)
        self.assertLess(time.monotonic() - began, 4.0)

    def test_decoder_survives_random_bytes(self) -> None:
        good = encode_frame(
            {"type": "frame_resp", "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": 30}]}, [bytes(30)]
        )
        began = time.monotonic()
        codes = set()
        for seed in range(3000):
            rng = random.Random(seed)
            data = bytearray(good * 2)
            for _ in range(rng.randint(0, 5)):
                spot = rng.randrange(len(data))
                if rng.random() < 0.5:
                    data[spot] = rng.randrange(256)
                else:
                    data[spot : spot + rng.randint(0, 9)] = rng.randbytes(rng.randint(0, 9))
            decoder = FrameDecoder()
            at = 0
            try:
                while at < len(data):
                    step = rng.choice((1, 3, 50, 10_000))
                    decoder.feed(data[at : at + step])
                    at += step
                    while (frame := decoder.pop_frame()) is not None:
                        self.assertIsInstance(frame[0], dict)
            except ProtocolError as exc:
                codes.add(exc.code)
                decoder.feed(good)
                with self.assertRaises(ProtocolError):
                    decoder.pop_frame()
        self.assertEqual(codes, {1003, 2004})
        self.assertLess(time.monotonic() - began, 20.0)

    def test_hello_negotiation_survives_random_messages(self) -> None:
        refused = 0
        for seed in range(2000):
            rng = random.Random(seed)
            msg: Any = copy.deepcopy(EXAMPLES["hello"])
            for _ in range(rng.randint(1, 3)):
                at = msg if rng.random() < 0.5 else msg.get("capabilities")
                if isinstance(at, dict) and at:
                    at[rng.choice(list(at))] = copy.deepcopy(rng.choice(_JUNK))
            ack = negotiate_hello(msg, "t", set(), {"a"}, rng.choice(("auto", "gpu", "cpu")))
            self.assertEqual(message_problems(ack, documented_only=True), [], f"seed {seed}: {msg}")
            refused += not ack["accepted"]
        self.assertGreater(refused, 1000)


def _byte_by_byte(sock: socket.socket, world_id: str, token: str) -> None:
    for byte in _hello(world_id, token):
        sock.sendall(bytes([byte]))
    while (msg := _read(sock)) is not None and msg["type"] != "shutdown":
        if msg["type"] == "frame_req":
            for byte in _reply(msg["frame_id"]):
                sock.sendall(bytes([byte]))


if __name__ == "__main__":
    unittest.main()
