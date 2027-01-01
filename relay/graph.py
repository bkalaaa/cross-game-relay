"""Multi-world N-node portal graph, depth-1 visibility culling, and Protocol v1.0 orchestrator."""

from __future__ import annotations

import json
import math
import os
import secrets
import selectors
import socket
import sys
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from relay.compositor.registry import registered_compositor_transports
from relay.portal.depth import ProjectionRange
from relay.portal.geometry import H, W
from relay.portal.oblique import exit_clip_plane
from relay.portal.transforms import (
    EYE_HEIGHT_M,
    PLAYER_RADIUS_M,
    CameraPose,
    PortalFrame,
    PortalLink,
    PortalProjector,
    RoomBounds,
    move_through_doorways,
)
from relay.session.discovery import find_manifest
from relay.session.handshake import (
    ID_PATTERN,
    load_adapter_manifest,
    join_variants,
    negotiate_hello,
    report_feature,
    report_missing_variants,
    resolve_adapter_command,
    set_variant_env,
)
from relay.session.replies import hud_values, heartbeat_ack, is_for_frame, reported_error
from relay.session.supervision import AdapterFailure, AdapterStartTimeout, ProcessSupervisor, SocketBuffer
from relay.transport.framing import (
    ERR_CONNECT_TIMEOUT,
    ERR_FORMAT_UNSUPPORTED,
    ERR_FRAME_TIMEOUT,
    HELLO_TIMEOUT_S,
    FrameChannel,
    PeerError,
    PeerTimeout,
    ProtocolError,
)

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _as_finite_float(val: Any, field_name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{field_name} must be a finite number, got {val!r}")
    out = float(val)
    if not math.isfinite(out):
        raise ValueError(f"{field_name} must be finite, got {val!r}")
    return out


# Fields of a manifest that a graph file can replace.
_PRESENTATION = ("title", "name", "theme", "goal")


def _only_known(raw: dict[str, Any], known: set[str], label: str) -> None:
    """A misspelt key must not be ignored: the session would run with a default instead."""
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ValueError(f"{label} has unknown key(s) {unknown}")


def _parse_portal_frame(raw: Any, label: str) -> PortalFrame:
    if not isinstance(raw, dict):
        raise ValueError(f"{label} must be a JSON object")
    _only_known(
        raw, {"world_id", "portal_id", "x", "y", "z", "yaw", "width_m", "height_m", "trim_m"}, label
    )
    for req in ("world_id", "portal_id", "x", "z", "yaw"):
        if req not in raw:
            raise ValueError(f"{label} missing required field {req!r}")
    world_id = raw["world_id"]
    portal_id = raw["portal_id"]
    if not isinstance(world_id, str) or not world_id.strip():
        raise ValueError(f"{label}.world_id must be a non-empty string")
    if not isinstance(portal_id, str) or not portal_id.strip():
        raise ValueError(f"{label}.portal_id must be a non-empty string")
    return PortalFrame(
        world_id=world_id,
        portal_id=portal_id,
        x=_as_finite_float(raw["x"], f"{label}.x"),
        y=_as_finite_float(raw.get("y", 0.0), f"{label}.y"),
        z=_as_finite_float(raw["z"], f"{label}.z"),
        yaw=_as_finite_float(raw["yaw"], f"{label}.yaw"),
        width_m=_as_finite_float(raw.get("width_m", 3.3), f"{label}.width_m"),
        height_m=_as_finite_float(raw.get("height_m", 3.5), f"{label}.height_m"),
        trim_m=_as_finite_float(raw.get("trim_m", 0.12), f"{label}.trim_m"),
    )


def _parse_bounds(raw: Any, label: str) -> RoomBounds | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"{label} must be a JSON object")
    _only_known(raw, {"min_x", "max_x", "min_z", "max_z"}, label)
    return RoomBounds(**{key: _as_finite_float(val, f"{label}.{key}") for key, val in raw.items()})


@dataclass(frozen=True)
class WorldNode:
    """Declarative graph node representing one independently simulated world process.

    ``config`` is the adapter manifest itself if it has a ``command``. Otherwise its ``title``, ``name``,
    ``theme`` and ``goal`` replace those of the manifest. That is the file at ``manifest_path``, or else the
    drop-in adapter ``adapter_id`` (see ``relay.session.discovery``). ``adapter_id`` also picks the entry of a
    manifest that lists several adapters. It is ``world_id`` unless set.
    ``bounds`` is the room that players walk in; None is unlimited.
    """

    world_id: str
    manifest_path: str | None = None
    config: dict[str, Any] | None = None
    adapter_id: str | None = None
    bounds: RoomBounds | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.world_id, str) or not self.world_id.strip():
            raise ValueError(f"world_id must be a non-empty string, got {self.world_id!r}")
        if not ID_PATTERN.fullmatch(self.world_id):
            raise ValueError(f"world_id may hold letters, digits, '_', '.' and '-', got {self.world_id!r}")
        if self.manifest_path is not None and (
            not isinstance(self.manifest_path, str) or not self.manifest_path.strip()
        ):
            raise ValueError(
                f"manifest_path must be a non-empty string or None, got {self.manifest_path!r}"
            )
        if self.config is not None and not isinstance(self.config, dict):
            raise ValueError(f"config must be a dict or None, got {type(self.config).__name__}")


class PortalGraph:
    """N-world bidirectional portal graph with non-recursive depth-1 visibility routing (INV-10)."""

    def __init__(
        self,
        worlds: dict[str, WorldNode],
        links: list[PortalLink],
        *,
        projection: ProjectionRange | None = None,
        scene_variant: str = "",
        _base_dir: Path | None = None,
    ) -> None:
        if not isinstance(worlds, dict) or not worlds:
            raise ValueError("PortalGraph requires a non-empty worlds mapping")

        validated_worlds: dict[str, WorldNode] = {}
        for world_id, node in worlds.items():
            if not isinstance(world_id, str) or not world_id.strip():
                raise ValueError(f"Invalid world_id key {world_id!r}")
            if not isinstance(node, WorldNode):
                raise ValueError(f"World entry for {world_id!r} must be a WorldNode")
            if node.world_id != world_id:
                raise ValueError(
                    f"World key {world_id!r} does not match WorldNode.world_id {node.world_id!r}"
                )
            validated_worlds[world_id] = node

        seen_link_ids: set[str] = set()
        seen_portals: set[tuple[str, str]] = set()
        adj: dict[str, list[tuple[PortalLink, bool]]] = {wid: [] for wid in validated_worlds}
        validated_links: list[PortalLink] = []

        for link in links:
            if not isinstance(link, PortalLink):
                raise ValueError(f"Expected PortalLink, got {type(link).__name__}")
            if not isinstance(link.link_id, str) or not link.link_id.strip():
                raise ValueError(f"Invalid link_id {link.link_id!r}")
            if link.link_id in seen_link_ids:
                raise ValueError(f"Duplicate link_id {link.link_id!r}")
            seen_link_ids.add(link.link_id)

            pa = link.portal_a
            pb = link.portal_b
            if not isinstance(pa.portal_id, str) or not pa.portal_id.strip():
                raise ValueError(f"Link {link.link_id!r} portal_a has invalid portal_id {pa.portal_id!r}")
            if not isinstance(pb.portal_id, str) or not pb.portal_id.strip():
                raise ValueError(f"Link {link.link_id!r} portal_b has invalid portal_id {pb.portal_id!r}")
            if pa.world_id not in validated_worlds:
                raise ValueError(f"Link {link.link_id!r} references unknown world_id {pa.world_id!r}")
            if pb.world_id not in validated_worlds:
                raise ValueError(f"Link {link.link_id!r} references unknown world_id {pb.world_id!r}")
            if pa.world_id == pb.world_id and pa.portal_id == pb.portal_id:
                raise ValueError(
                    f"Link {link.link_id!r} forms a self-loop on ({pa.world_id!r}, {pa.portal_id!r})"
                )

            key_a = (pa.world_id, pa.portal_id)
            if key_a in seen_portals:
                raise ValueError(f"Duplicate portal endpoint {key_a!r} in link {link.link_id!r}")
            seen_portals.add(key_a)

            key_b = (pb.world_id, pb.portal_id)
            if key_b in seen_portals:
                raise ValueError(f"Duplicate portal endpoint {key_b!r} in link {link.link_id!r}")
            seen_portals.add(key_b)

            adj[pa.world_id].append((link, False))
            adj[pb.world_id].append((link, True))
            validated_links.append(link)

        self.worlds: dict[str, WorldNode] = validated_worlds
        self.links: list[PortalLink] = validated_links
        self._adj: dict[str, list[tuple[PortalLink, bool]]] = adj
        self._projector_cache: dict[tuple[int, int, float], PortalProjector] = {}
        self.projection = projection
        self.scene_variant = scene_variant
        self._base_dir: Path | None = _base_dir
        self.bounds: dict[str, RoomBounds] = {
            wid: node.bounds for wid, node in validated_worlds.items() if node.bounds is not None
        }
        for link in validated_links:
            for portal in (link.portal_a, link.portal_b):
                if portal.world_id in self.bounds:
                    self.bounds[portal.world_id].require_doorway(portal)

    def world_config(self, world_id: str) -> dict[str, Any]:
        """Return the adapter manifest that ``world_id`` runs, with the graph's own settings applied."""
        self._require_world(world_id)
        node = self.worlds[world_id]
        if node.config is not None and "command" in node.config:
            cfg = dict(node.config)
        else:
            adapter_id = node.adapter_id or world_id
            base = self._base_dir
            if node.manifest_path is not None:
                raw_path = Path(node.manifest_path)
                if not raw_path.is_absolute() and base is not None:
                    raw_path = base / raw_path
            else:
                raw_path = find_manifest(adapter_id, [*([base] if base is not None else []), _REPO_ROOT])
            cfg = load_adapter_manifest(raw_path, adapter_id)
            for key in _PRESENTATION:
                if node.config is not None and key in node.config:
                    cfg[key] = node.config[key]
        cfg.setdefault("id", world_id)
        return cfg

    def _require_world(self, world_id: str) -> None:
        if world_id not in self.worlds:
            raise ValueError(f"Unknown world_id {world_id!r}")

    def _get_projector(self, width: int, height: int, fov_y_deg: float) -> PortalProjector:
        key = (int(width), int(height), float(fov_y_deg))
        proj = self._projector_cache.get(key)
        if proj is None:
            if len(self._projector_cache) >= 8:
                self._projector_cache.clear()
            proj = PortalProjector(key[0], key[1], fov_y_deg=key[2])
            self._projector_cache[key] = proj
        return proj

    def _hop_distances(self, active_world_id: str) -> dict[str, int]:
        dist: dict[str, int] = {active_world_id: 0}
        queue: deque[str] = deque([active_world_id])
        while queue:
            cur = queue.popleft()
            next_d = dist[cur] + 1
            for link, reverse in self._adj[cur]:
                _, dst = link.endpoints(reverse=reverse)
                if dst.world_id not in dist:
                    dist[dst.world_id] = next_d
                    queue.append(dst.world_id)
        return dist

    def adjacent_links(self, world_id: str) -> list[tuple[PortalLink, bool]]:
        """Return (link, reverse) pairs attached to world_id.

        reverse=False when world_id == link.portal_a.world_id,
        reverse=True when world_id == link.portal_b.world_id.
        """
        self._require_world(world_id)
        return list(self._adj[world_id])

    def plan_frame(
        self,
        active_world_id: str,
        cam: CameraPose,
        width: int,
        height: int,
        fov_y_deg: float = 60.0,
    ) -> dict[str, dict[str, Any]]:
        """Compute non-recursive depth-1 render plan for all worlds in the graph (INV-10).

        - Active world: depth 0, always rendered.
        - Adjacent worlds (1 hop): rendered only when at least one linking doorway has
          aperture_px > 0 (picking the nearest visible link); otherwise skip_render=True.
        - Non-adjacent worlds (>= 2 hops or unreachable): always skip_render=True with
          camera=None so zero portal-inside-portal rendering occurs while simulation ticks.
        """
        self._require_world(active_world_id)
        projector = self._get_projector(width, height, fov_y_deg)
        hop_dist = self._hop_distances(active_world_id)

        visible_portals: list[dict[str, Any]] = []
        best_by_neighbor: dict[str, tuple[float, int, str, PortalLink, bool, int]] = {}

        for link, reverse in self._adj[active_world_id]:
            src, dst = link.endpoints(reverse=reverse)
            aperture_mask, _, z_hit = projector.project(cam, src)
            aperture_px = int(np.count_nonzero(aperture_mask))
            if aperture_px <= 0:
                continue

            min_depth_m = float(np.min(z_hit[aperture_mask]))
            visible_portals.append(
                {
                    "link_id": link.link_id,
                    "portal_id": src.portal_id,
                    "target_world_id": dst.world_id,
                    "target_portal_id": dst.portal_id,
                    "reverse": reverse,
                    "aperture_px": aperture_px,
                    "min_depth_m": min_depth_m,
                }
            )
            if dst.world_id == active_world_id:
                continue
            rank = (min_depth_m, -aperture_px, link.link_id)
            prev = best_by_neighbor.get(dst.world_id)
            if prev is None or rank < prev[:3]:
                best_by_neighbor[dst.world_id] = (
                    min_depth_m,
                    -aperture_px,
                    link.link_id,
                    link,
                    reverse,
                    aperture_px,
                )

        visible_portals.sort(key=lambda item: (item["min_depth_m"], -item["aperture_px"], item["link_id"]))

        plan: dict[str, dict[str, Any]] = {}
        unreachable_depth = max(2, len(self.worlds))
        for world_id in self.worlds:
            if world_id == active_world_id:
                plan[world_id] = {
                    "active": True,
                    "skip_render": False,
                    "camera": cam,
                    "depth": 0,
                    "visible_portals": visible_portals,
                }
                continue

            depth = hop_dist.get(world_id, unreachable_depth)
            if depth == 1 and world_id in best_by_neighbor:
                _, _, link_id, link, reverse, aperture_px = best_by_neighbor[world_id]
                plan[world_id] = {
                    "active": False,
                    "skip_render": False,
                    "camera": link.transform_pose(cam, reverse=reverse),
                    "depth": 1,
                    "via_link_id": link_id,
                    "exit_portal": link.endpoints(reverse=reverse)[1],
                    "aperture_px": aperture_px,
                }
            else:
                plan[world_id] = {
                    "active": False,
                    "skip_render": True,
                    "camera": None,
                    "depth": depth,
                    "via_link_id": None,
                    "aperture_px": 0,
                }
        return plan

    def step_crossing(
        self,
        active_world_id: str,
        prev_pos: np.ndarray | Sequence[float],
        next_pos: np.ndarray | Sequence[float],
        vel: np.ndarray | Sequence[float],
        yaw: float,
        pitch: float,
        player_radius_m: float = 0.14,
        hysteresis_m: float = 0.05,
    ) -> dict[str, Any]:
        """Move a player one step through the doorways of active_world_id (forward or backward, INV-06).

        The same movement as in a two-world session: see ``move_through_doorways``.
        """
        self._require_world(active_world_id)
        res = move_through_doorways(
            active_world_id,
            prev_pos,
            next_pos,
            vel,
            yaw,
            pitch,
            self._adj.__getitem__,
            bounds=self.bounds,
            player_radius_m=player_radius_m,
            hysteresis_m=hysteresis_m,
        )
        link: PortalLink | None = res.pop("link")
        src, dst = link.endpoints(reverse=res["reverse"]) if link is not None else (None, None)
        return {
            **res,
            "link_id": link.link_id if link is not None else None,
            "portal_id": src.portal_id if src is not None else None,
            "target_portal_id": dst.portal_id if dst is not None else None,
        }


def load_portal_graph(path: Path) -> PortalGraph:
    """Load and validate a declarative JSON portal graph manifest (worlds[], links[], projection?).

    The optional ``projection`` object holds ``near_m`` and ``far_m`` for the cameras of all worlds. The
    optional ``scene_variant`` names scene variants ("a+b") that the worlds need with these doorways.
    A world's optional ``bounds`` object holds ``min_x``, ``max_x``, ``min_z`` and ``max_z`` in metres.
    """
    graph_path = Path(path).resolve()
    try:
        data = json.loads(graph_path.read_text(encoding="utf-8-sig"))
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"Invalid JSON in portal graph {graph_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Portal graph manifest {graph_path} root must be a JSON object")
    _only_known(data, {"$schema", "worlds", "links", "projection", "scene_variant"}, str(graph_path))

    raw_worlds = data.get("worlds")
    raw_links = data.get("links")
    if not isinstance(raw_worlds, list) or not raw_worlds:
        raise ValueError(f"Portal graph manifest {graph_path} 'worlds' must be a non-empty list")
    if not isinstance(raw_links, list):
        raise ValueError(f"Portal graph manifest {graph_path} 'links' must be a list")

    worlds: dict[str, WorldNode] = {}
    for idx, entry in enumerate(raw_worlds):
        if not isinstance(entry, dict):
            raise ValueError(f"worlds[{idx}] must be a JSON object")
        if "world_id" not in entry:
            raise ValueError(f"worlds[{idx}] missing required field 'world_id'")
        _only_known(entry, {"world_id", "adapter_id", "manifest_path", "config", "bounds"}, f"worlds[{idx}]")
        world_id = entry["world_id"]
        if not isinstance(world_id, str):
            raise ValueError(f"worlds[{idx}].world_id must be a string, got {world_id!r}")
        if world_id in worlds:
            raise ValueError(f"Duplicate world_id {world_id!r} in {graph_path}")
        if isinstance(entry.get("config"), dict):
            _only_known(entry["config"], set(_PRESENTATION), f"worlds[{idx}].config")
        worlds[world_id] = WorldNode(
            world_id=world_id,
            manifest_path=entry.get("manifest_path"),
            config=entry.get("config"),
            adapter_id=entry.get("adapter_id"),
            bounds=_parse_bounds(entry.get("bounds"), f"worlds[{idx}].bounds"),
        )

    links: list[PortalLink] = []
    for idx, entry in enumerate(raw_links):
        if not isinstance(entry, dict):
            raise ValueError(f"links[{idx}] must be a JSON object")
        for req in ("link_id", "portal_a", "portal_b"):
            if req not in entry:
                raise ValueError(f"links[{idx}] missing required field {req!r}")
        _only_known(entry, {"link_id", "portal_a", "portal_b"}, f"links[{idx}]")
        links.append(
            PortalLink(
                link_id=entry["link_id"],
                portal_a=_parse_portal_frame(entry["portal_a"], f"links[{idx}].portal_a"),
                portal_b=_parse_portal_frame(entry["portal_b"], f"links[{idx}].portal_b"),
            )
        )

    raw_projection = data.get("projection", {})
    if not isinstance(raw_projection, dict):
        raise ValueError(f"Portal graph manifest {graph_path} 'projection' must be a JSON object")
    _only_known(raw_projection, {"near_m", "far_m"}, "projection")
    projection = ProjectionRange.resolve(
        raw_projection.get("near_m"), raw_projection.get("far_m"), needed=False
    )
    scene_variant = data.get("scene_variant", "")
    if not isinstance(scene_variant, str):
        raise ValueError(f"Portal graph manifest {graph_path} 'scene_variant' must be a string")
    graph = PortalGraph(
        worlds,
        links,
        projection=projection,
        scene_variant=scene_variant,
        _base_dir=graph_path.parent,
    )
    for link in graph.links:
        if not link.portal_a.fits_player:
            print(
                f"[relay] Link {link.link_id!r}: nobody can walk through a doorway of "
                f"{link.portal_a.width_m:g} x {link.portal_a.height_m:g} m. It must be wider than "
                f"{2 * PLAYER_RADIUS_M:g} m and at least {EYE_HEIGHT_M + PLAYER_RADIUS_M:g} m high",
                file=sys.stderr,
            )
    return graph


class MultiWorldSession:
    """Lightweight Protocol v1.0 orchestrator for N independent OS world processes (INV-01)."""

    def __init__(
        self,
        graph: PortalGraph,
        *,
        width: int = W,
        height: int = H,
        fov_y_deg: float = 60.0,
        out_dir: Path | None = None,
        transport: str = "cpu",
        request_depth: bool = False,
        exit_clip: bool = False,
        scene_variant: str = "",
        telemetry: bool = False,
        adapters: dict[str, dict[str, Any]] | None = None,
        host_adapter_luid: str | None = None,
        host_device_uuid: str | None = None,
    ) -> None:
        if len(graph.worlds) < 2:
            raise ValueError(f"MultiWorldSession requires at least 2 worlds, got {len(graph.worlds)}")
        if transport not in ("auto", "gpu", "cpu"):
            raise ValueError(f"Unsupported transport {transport!r}; expected 'auto', 'gpu', or 'cpu'")
        if width <= 0 or height <= 0:
            raise ValueError(f"Resolution must be positive, got ({width}, {height})")

        self.graph = graph
        self.width = int(width)
        self.height = int(height)
        self.fov_y_deg = float(fov_y_deg)
        self.out_dir = out_dir.resolve() if out_dir is not None else None
        self.requested_transport = transport
        self.request_depth = bool(request_depth)
        self.exit_clip = bool(exit_clip)
        self.scene_variant = join_variants(graph.scene_variant, scene_variant)
        self.projection = graph.projection
        if self.projection is None:
            self.projection = ProjectionRange.resolve(None, None, self.request_depth or self.exit_clip)
        self.clip_worlds: set[str] = set()
        self.rejected_depth: dict[str, str] = {}
        self._unchecked_depth: set[str] = set()
        self.telemetry = bool(telemetry)
        self._adapters = adapters
        self.host_adapter_luid = host_adapter_luid
        self.host_device_uuid = host_device_uuid

        log_dir = (self.out_dir / "logs") if self.out_dir is not None else None
        self.supervisor = ProcessSupervisor(log_dir=log_dir)
        self.channels: dict[str, FrameChannel] = {}
        self.negotiated: dict[str, dict[str, Any]] = {}
        self.hud_kv: dict[str, dict[str, Any]] = {}
        self.pids: dict[str, int] = {}
        self.reported_pids: dict[str, int] = {}
        self.bytes_rx_by_world: dict[str, int] = {wid: 0 for wid in self.graph.worlds}
        self.total_bytes_rx_by_world: dict[str, int] = {wid: 0 for wid in self.graph.worlds}
        self.last_plan: dict[str, dict[str, Any]] = {}
        self.last_skipped_worlds: set[str] = set()
        self.serial = 0
        self._last_sim_t: float | None = None

    def __enter__(self) -> MultiWorldSession:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _resolve_world_config(self, world_id: str) -> dict[str, Any]:
        if self._adapters is not None and world_id in self._adapters:
            cfg = dict(self._adapters[world_id])
            cfg.setdefault("id", world_id)
            return cfg
        return self.graph.world_config(world_id)

    def _is_bottom_up(self, world_id: str) -> bool:
        ack = self.negotiated.get(world_id)
        if ack is not None:
            origin = ack.get("selected_features", {}).get("origin")
            if origin in ("top_left", "bottom_left"):
                return origin == "bottom_left"
        return False

    def launch(
        self,
        connect_timeout_s: float = 25.0,
        command_vars: dict[str, Any] | None = None,
    ) -> None:
        """Spawn all N independent world processes and complete v1.0 hello/hello_ack."""
        token = secrets.token_hex(12)
        template_vars: dict[str, Any] = {"root": _REPO_ROOT, "python": sys.executable}
        if command_vars:
            template_vars.update(command_vars)

        world_ids = list(self.graph.worlds.keys())
        resolved_cmds: list[tuple[str, list[str]]] = []
        for world_id in world_ids:
            cfg = self._resolve_world_config(world_id)
            cmd = resolve_adapter_command(cfg, template_vars=template_vars)
            resolved_cmds.append((world_id, cmd))

        try:
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                listener.settimeout(0.25)
                port = str(listener.getsockname()[1])

                for world_id, cmd in resolved_cmds:
                    # Auth token travels strictly via environment variable, never argv.
                    extra = [
                        "--port",
                        port,
                        "--width",
                        str(self.width),
                        "--height",
                        str(self.height),
                    ]
                    env = dict(os.environ)
                    env["RELAY_AUTH_TOKEN"] = token
                    env["RELAY_HOST"] = "127.0.0.1"
                    env["RELAY_PORT"] = port
                    env["RELAY_ADAPTER_ID"] = world_id
                    # A world can have several doorways here, so the test objects stay at the origin.
                    set_variant_env(env, self.scene_variant)
                    if self.out_dir is not None:
                        self.out_dir.mkdir(parents=True, exist_ok=True)
                        env["RELAY_META_OUT"] = str(self.out_dir / f"env_{world_id}.json")
                    proc = self.supervisor.spawn(cmd + extra, adapter_id=world_id, env=env)
                    self.pids[world_id] = proc.pid

                deadline = time.monotonic() + connect_timeout_s
                allowed_ids = set(world_ids)
                connected_ids: set[str] = set()
                available_compositors = registered_compositor_transports()

                while len(self.channels) < len(world_ids):
                    dead = self.supervisor.check_alive()
                    if dead is not None:
                        idx, rc = dead
                        raise AdapterFailure(
                            f"World '{world_ids[idx]}' exited early during launch with code {rc}"
                            + self.supervisor.log_excerpt(world_ids[idx])
                        )
                    if time.monotonic() > deadline:
                        raise AdapterStartTimeout(
                            f"Timed out after {connect_timeout_s}s waiting for worlds "
                            f"({len(self.channels)}/{len(world_ids)} connected)"
                        )
                    try:
                        conn, _ = listener.accept()
                    except socket.timeout:
                        continue
                    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    conn.setblocking(False)
                    channel = FrameChannel(SocketBuffer(conn))
                    try:
                        msg, _ = channel.recv_frame(timeout_s=HELLO_TIMEOUT_S)
                    except ProtocolError as exc:
                        channel.send_error(exc)
                        channel.close()
                        continue
                    except TimeoutError:
                        channel.send_error(
                            ProtocolError(ERR_CONNECT_TIMEOUT, f"No complete hello within {HELLO_TIMEOUT_S:g} s")
                        )
                        channel.close()
                        continue
                    except Exception:
                        channel.close()
                        continue

                    ack = negotiate_hello(
                        msg,
                        expected_token=token,
                        connected_ids=connected_ids,
                        allowed_ids=allowed_ids,
                        requested_transport=self.requested_transport,
                        host_adapter_luid=self.host_adapter_luid,
                        host_device_uuid=self.host_device_uuid,
                        available_compositors=available_compositors,
                        projection=self.projection,
                    )
                    try:
                        channel.send_frame(ack, timeout_s=5.0)
                    except Exception:
                        channel.close()
                        continue
                    if not ack["accepted"]:
                        channel.close()
                        continue

                    world_id = str(msg["adapter_id"])
                    connected_ids.add(world_id)
                    self.channels[world_id] = channel
                    self.negotiated[world_id] = ack
                    if isinstance(msg.get("pid"), int) and not isinstance(msg.get("pid"), bool):
                        self.reported_pids[world_id] = msg["pid"]
                    report_missing_variants(world_id, self.scene_variant, msg)
            if self.exit_clip:
                self.clip_worlds = {
                    w for w, a in self.negotiated.items() if a["selected_features"].get("oblique_clip")
                }
                report_feature(
                    "Exit clipping",
                    world_ids,
                    self.clip_worlds,
                    "adapter has no clip mode, so objects behind its doorways can block the view into it",
                )
        except BaseException:
            self.close()
            raise

    def frame(
        self,
        active_world_id: str,
        cam: CameraPose,
        sim_time_s: float,
        *,
        timeout_s: float = 10.0,
    ) -> dict[str, Any]:
        """Plan depth-1 visibility, dispatch frame_req to all N worlds, and collect responses."""
        if len(self.channels) != len(self.graph.worlds):
            raise RuntimeError(
                f"MultiWorldSession is not launched ({len(self.channels)}/{len(self.graph.worlds)} worlds)"
            )

        plan = self.graph.plan_frame(
            active_world_id,
            cam,
            self.width,
            self.height,
            fov_y_deg=self.fov_y_deg,
        )
        self.serial += 1
        sim_t = float(sim_time_s)
        dt_s = 0.0 if self._last_sim_t is None else max(0.0, sim_t - self._last_sim_t)
        self._last_sim_t = sim_t

        projector = self.graph._get_projector(self.width, self.height, self.fov_y_deg)
        skip_worlds: set[str] = set()
        depth_world: str | None = None
        for world_id, channel in self.channels.items():
            entry = plan[world_id]
            skip_render = bool(entry["skip_render"])
            if skip_render:
                skip_worlds.add(world_id)
            req_cam = entry["camera"]
            wire_cam = req_cam or CameraPose(0.0, EYE_HEIGHT_M, 0.0, 0.0, world_id=world_id)
            req: dict[str, Any] = {
                "type": "frame_req",
                "frame_id": self.serial,
                "sim_time_s": sim_t,
                "dt_s": dt_s,
                "active": bool(entry["active"]),
                "skip_render": skip_render,
                "camera": wire_cam.to_wire(self.fov_y_deg),
            }
            # Occlusion only compares the active world's own depth with its doorways.
            if (
                self.request_depth
                and entry["active"]
                and self.negotiated[world_id]["selected_features"].get("depth_plane")
                and world_id not in self.rejected_depth
            ):
                req["request_depth"] = True
                depth_world = world_id
            # Only the world seen through a doorway is clipped, at the doorway the view comes out of.
            if req_cam is not None and not entry["active"] and world_id in self.clip_worlds:
                clip_plane = exit_clip_plane(
                    entry["exit_portal"],
                    req_cam,
                    self.projection,
                    projector.fov_x_rad,
                    projector.fov_y_rad,
                )
                if clip_plane is not None:
                    req["oblique_clip_plane"] = clip_plane
            if self.telemetry:
                req["telemetry"] = True
            channel.send_frame(req, timeout_s=timeout_s)

        expected_color_bytes = self.width * self.height * 3
        expected_depth_bytes = self.width * self.height * 4
        raw_frames: dict[str, bytes | None] = {}
        depth_frames: dict[str, np.ndarray] = {}
        bytes_rx_by_world: dict[str, int] = {}
        actual_skipped_worlds: set[str] = set()
        world_ids = list(self.graph.worlds.keys())

        sel = selectors.DefaultSelector()
        try:
            for world_id, channel in self.channels.items():
                sel.register(channel.sock, selectors.EVENT_READ, data=world_id)

            deadline = time.monotonic() + timeout_s
            while len(raw_frames) < len(self.channels):
                progressed = False
                for world_id in list(self.channels.keys()):
                    if world_id in raw_frames:
                        continue
                    channel = self.channels[world_id]
                    decoded = channel.pop_frame()
                    if decoded is None:
                        continue
                    progressed = True
                    msg, planes = decoded
                    mtype = msg.get("type")
                    if mtype == "heartbeat":
                        channel.send_frame(heartbeat_ack(msg, world_id), timeout_s=1.0)
                        continue
                    if mtype == "error":
                        raise reported_error(msg, world_id)
                    if mtype != "frame_resp":
                        raise ProtocolError(
                            ERR_FORMAT_UNSUPPORTED,
                            f"Unexpected message type {mtype!r} from world {world_id!r}",
                        )
                    if not is_for_frame(msg, self.serial, world_id):
                        continue

                    status = msg.get("status", "ok")
                    bytes_rx = 0
                    color_payload: bytes | None = None
                    depth_payload: bytes | None = None

                    if status == "skipped":
                        if world_id not in skip_worlds:
                            raise PeerError(
                                ERR_FORMAT_UNSUPPORTED,
                                f"World {world_id!r} returned status 'skipped' when skip_render was False",
                            )
                        actual_skipped_worlds.add(world_id)
                    elif status != "ok":
                        raise PeerError(ERR_FORMAT_UNSUPPORTED, f"World {world_id!r} returned status {status!r}")
                    else:
                        inline_meta = msg.get("inline_planes") or []
                        for entry, payload in zip(inline_meta, planes):
                            plane_name = entry.get("plane")
                            bytes_rx += len(payload)
                            if plane_name == "color" and color_payload is None:
                                if entry.get("format") != "RGB8":
                                    raise ProtocolError(
                                        ERR_FORMAT_UNSUPPORTED,
                                        f"Expected RGB8 color plane from world {world_id!r}, "
                                        f"got {entry.get('format')!r}",
                                    )
                                color_payload = payload
                            elif plane_name == "depth" and depth_payload is None:
                                if entry.get("format") != "R32_SFLOAT":
                                    raise ProtocolError(
                                        ERR_FORMAT_UNSUPPORTED,
                                        f"Expected R32_SFLOAT depth plane from world {world_id!r}, "
                                        f"got {entry.get('format')!r}",
                                    )
                                if (
                                    entry.get("byte_len") != expected_depth_bytes
                                    or len(payload) != expected_depth_bytes
                                ):
                                    raise ProtocolError(
                                        ERR_FORMAT_UNSUPPORTED,
                                        f"Depth plane byte mismatch from world {world_id!r}: "
                                        f"got {len(payload)}, expected {expected_depth_bytes}",
                                    )
                                depth_payload = payload

                        if color_payload is None:
                            if world_id in skip_worlds:
                                actual_skipped_worlds.add(world_id)
                            else:
                                raise ProtocolError(
                                    ERR_FORMAT_UNSUPPORTED,
                                    f"Missing RGB8 color plane from world {world_id!r}",
                                )
                        elif len(color_payload) != expected_color_bytes:
                            raise ProtocolError(
                                ERR_FORMAT_UNSUPPORTED,
                                f"Color plane byte mismatch from world {world_id!r}: "
                                f"got {len(color_payload)}, expected {expected_color_bytes}",
                            )

                    if world_id != depth_world:
                        depth_payload = None
                    if depth_payload is not None:
                        reported = msg.get("projection")
                        problem = "" if reported is None else self.projection.mismatch(reported)
                        if reported is None and world_id not in self._unchecked_depth:
                            self._unchecked_depth.add(world_id)
                            print(
                                f"[relay] World {world_id!r}: sent depth without reporting its near and "
                                "far planes; they were not checked",
                                file=sys.stderr,
                            )
                        if problem:
                            print(
                                f"[relay] World {world_id!r}: depth rejected: {problem}", file=sys.stderr
                            )
                            self.rejected_depth[world_id] = problem
                            depth_payload = None
                    if depth_payload is not None:
                        depth_arr = np.frombuffer(depth_payload, dtype=np.float32).reshape(
                            self.height, self.width
                        )
                        if self._is_bottom_up(world_id):
                            depth_arr = depth_arr[::-1].copy()
                        depth_frames[world_id] = depth_arr

                    hud = hud_values(msg)
                    if hud is not None:
                        self.hud_kv[world_id] = hud

                    bytes_rx_by_world[world_id] = bytes_rx
                    self.total_bytes_rx_by_world[world_id] += bytes_rx
                    raw_frames[world_id] = color_payload
                    sel.unregister(channel.sock)

                if len(raw_frames) == len(self.channels):
                    break
                if progressed:
                    continue

                rem = deadline - time.monotonic()
                if rem <= 0:
                    late = [w for w in self.channels if w not in raw_frames]
                    exc = PeerTimeout(
                        ERR_FRAME_TIMEOUT,
                        f"Timed out after {timeout_s:g} s waiting for frame {self.serial} from {', '.join(late)}",
                    )
                    for world_id in late:
                        self.channels[world_id].send_error(exc)
                    raise exc
                events = sel.select(timeout=min(0.25, rem))
                if not events:
                    dead = self.supervisor.check_alive()
                    if dead is not None:
                        idx, rc = dead
                        raise AdapterFailure(
                            f"World '{world_ids[idx]}' crashed mid-session (rc={rc})"
                            + self.supervisor.log_excerpt(world_ids[idx])
                        )
                    continue
                for key, _ in events:
                    world_id = key.data
                    try:
                        n = self.channels[world_id].recv_some(262144)
                    except (BlockingIOError, InterruptedError):
                        continue
                    if n == 0:
                        raise AdapterFailure(f"World {world_id!r} disconnected{self.supervisor.log_excerpt(world_id)}")
        except PeerTimeout:
            raise
        except ProtocolError as exc:
            # Raised while ``world_id``'s message was read. Say why before the session closes the connection.
            self.channels[world_id].send_error(exc)
            raise
        finally:
            sel.close()

        self.bytes_rx_by_world = dict(bytes_rx_by_world)
        self.last_plan = plan
        self.last_skipped_worlds = actual_skipped_worlds

        return {
            "frame_id": self.serial,
            "active_world_id": active_world_id,
            "plan": plan,
            "frames": raw_frames,
            "depth_frames": depth_frames,
            "hud_kv": {wid: dict(val) for wid, val in self.hud_kv.items()},
            "bytes_rx_by_world": bytes_rx_by_world,
            "skipped_worlds": actual_skipped_worlds,
        }

    def close(self) -> None:
        """Send shutdown to all connected worlds and terminate subprocesses cleanly."""
        for channel in self.channels.values():
            try:
                channel.send_frame(
                    {"type": "shutdown", "reason": "session_close"},
                    timeout_s=0.5,
                )
            except Exception:
                pass
            channel.close()
        self.channels.clear()
        self.negotiated.clear()
        self.hud_kv.clear()
        self.pids.clear()
        self.reported_pids.clear()
        self.supervisor.close()
