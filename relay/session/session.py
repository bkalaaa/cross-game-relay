"""Modular host Session supporting legacy v0.1 NDJSON and v0.2/v1.0 framed protocols.

Worlds are addressed by ``world_id``, which is the adapter's id. Variables called ``side`` in this module
hold a world_id: one side of the session's one doorway.
"""

from __future__ import annotations

import json
import math
import os
import secrets
import selectors
import socket
import sys
import time
from collections import Counter, deque
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Mapping

import numpy as np

from relay.compositor.gpu_compositor import GpuShaderCompositor
from relay.compositor.registry import (
    GPU_WIN32_TRANSPORT,
    registered_compositor_transports,
    select_compositor,
)
from relay.portal.depth import ProjectionRange, depth_without_background
from relay.portal.geometry import (
    DEFAULT_LINK,
    H,
    W,
    Player,
    default_link,
    door_view,
)
from relay.portal.oblique import exit_clip_plane
from relay.portal.transforms import EYE_HEIGHT_M, CameraPose, PortalFrame, PortalLink, RoomBounds
from relay.session.handshake import (
    apply_gpu_args,
    negotiate_hello,
    report_feature,
    report_missing_variants,
    resolve_adapter_command,
    set_variant_env,
)
from relay.session.replies import (
    MAX_FENCE_VALUE,
    hud_values,
    heartbeat_ack,
    is_for_frame,
    reported_error,
    telemetry_values,
)
from relay.session.supervision import AdapterFailure, AdapterStartTimeout, ProcessSupervisor, SocketBuffer
from relay.session.worlds import WorldInfo, WorldMap
from relay.transport.barcode import (
    MIN_BARCODE_HEIGHT,
    MIN_BARCODE_WIDTH,
    verify_frame_barcode,
)
from relay.transport.framing import (
    ERR_CONNECT_TIMEOUT,
    ERR_FORMAT_UNSUPPORTED,
    ERR_FRAME_TIMEOUT,
    ERR_HANDLE_IMPORT,
    HELLO_TIMEOUT_S,
    FrameChannel,
    PeerError,
    PeerTimeout,
    ProtocolError,
)
from relay.transport.gpu_win32 import query_dxgi_primary_adapter_luid
from relay.transport.registry import CPU_TRANSPORT
from relay.transport.ring import DEFAULT_FRAME_TIMEOUT_MS

_REPO_ROOT = Path(__file__).resolve().parents[2]

# Time for an adapter to import a ring. An engine may still be building its shaders then, which takes long on a
# machine that has no shader cache yet.
_SURFACE_ACK_TIMEOUT_S = 15.0
# Longest the host polls one fence before re-checking that its producer is still alive.
_FENCE_POLL_SLICE_MS = 50.0
# After the frame budget, how long a reply that is already part-way through the socket may take to finish.
_REPLY_TRANSFER_GRACE_S = 0.1
# Longest single wait for more of such a reply before the grace is checked again.
_TRANSFER_POLL_S = 0.005
_RECV_CHUNK_BYTES = 262144

_FOV_Y_DEG = 60.0
_FOV_Y_RAD = math.radians(_FOV_Y_DEG)


class SurfaceRefused(RuntimeError):
    """An adapter answered ``surface_init`` with an error."""


def _load_default_adapters() -> list[dict[str, Any]]:
    manifest = _REPO_ROOT / "adapters.json"
    if not manifest.exists():
        return []
    return json.loads(manifest.read_text(encoding="utf-8"))


class Session:
    """Manages adapter subprocesses, wire protocol framing, and per-frame compositing."""

    def __init__(
        self,
        width: int = W,
        height: int = H,
        out_dir: Path | None = None,
        telemetry: bool = False,
        adapters: list[dict[str, Any]] | None = None,
        protocol: str = "v0.1",
        transport: str = "cpu",
        compositor: str = "cpu",
        skip_hidden_render: bool = False,
        debug_barcode: bool = False,
        host_adapter_luid: str | None = None,
        host_device_uuid: str | None = None,
        request_depth: bool = False,
        shared_depth: bool = True,
        gpu_ring_factory: Callable[[int, int, int], Any] | None = None,
        host_gl_ring_factory: Callable[[], Any] | None = None,
        gpu_watchdog_timeout_ms: float = DEFAULT_FRAME_TIMEOUT_MS,
        platform_name: str | None = None,
        near_m: float | None = None,
        far_m: float | None = None,
        scene_variant: str = "",
        exit_clip: bool = False,
        link: PortalLink | None = None,
        bounds: Mapping[str, RoomBounds] | None = None,
        presenter: Any = None,
    ) -> None:
        """Create a session.

        ``request_depth`` turns on foreground occlusion: the active world's depth decides which of its
        objects are drawn in front of the doorway. ``exit_clip`` hides what stands between the camera and
        the doorway in the world seen through it. ``near_m`` and ``far_m`` are the camera planes that
        every world must use; without them, depth or clipping each world keeps its own.
        On the GPU transport an adapter that can does not send its depth but writes it to a shared
        surface; ``shared_depth=False`` asks for the inline plane instead (to compare the two).
        ``scene_variant`` names one or more test variants of the scenes, joined with "+"; the host only
        passes the names on. All of these need protocol v0.2 or later.

        ``link`` is the doorway between the two worlds; its world_ids are the adapters' ids. The default
        is a doorway at the origin of both. ``bounds`` gives the room of each world, by world_id; a world
        without an entry gets the default room. Create players with ``new_player``, or without a link if
        the doorway is the default one.

        Without a ``presenter``, ``frame`` returns the picture as a surface (the default). With one (see
        ``relay.compositor.present``) the picture stays on the GPU, ``frame`` returns None, ``present``
        shows it and ``read_surface`` copies it back on demand. The presenter must outlive the session.
        """
        if protocol not in ("v0.1", "v0.2", "v1.0"):
            raise ValueError(
                f"Unsupported protocol {protocol!r}; expected 'v0.1', 'v0.2', or 'v1.0'"
            )
        if transport not in ("auto", "gpu", "cpu"):
            raise ValueError(f"Unsupported transport {transport!r}; expected 'auto', 'gpu', or 'cpu'")
        if compositor not in ("auto", "gpu", "cpu"):
            raise ValueError(f"Unsupported compositor {compositor!r}; expected 'auto', 'gpu', or 'cpu'")
        if (
            isinstance(gpu_watchdog_timeout_ms, bool)
            or not math.isfinite(gpu_watchdog_timeout_ms)
            or not (0.0 < float(gpu_watchdog_timeout_ms) <= 2000.0)
        ):
            raise ValueError(
                f"gpu_watchdog_timeout_ms must be finite and in (0, 2000.0], got {gpu_watchdog_timeout_ms!r}"
            )

        self.projection = ProjectionRange.resolve(near_m, far_m, bool(request_depth or exit_clip))
        self.scene_variant = str(scene_variant)
        if protocol == "v0.1" and (self.scene_variant or self.projection is not None):
            raise ValueError(
                "request_depth, exit_clip, scene_variant, near_m and far_m need protocol 'v0.2' or "
                "'v1.0'; protocol 'v0.1' cannot carry them"
            )

        self.width = int(width)
        self.height = int(height)
        self.debug_barcode = bool(debug_barcode)
        if self.debug_barcode and (
            self.width < MIN_BARCODE_WIDTH or self.height < MIN_BARCODE_HEIGHT
        ):
            raise ValueError(
                f"debug_barcode requires resolution >= {MIN_BARCODE_WIDTH}x{MIN_BARCODE_HEIGHT}, "
                f"got {self.width}x{self.height}"
            )
        self.out_dir = out_dir.resolve() if out_dir is not None else None
        self.telemetry = bool(telemetry)
        self.adapters = adapters if adapters is not None else _load_default_adapters()
        self.world_ids: list[str] = [str(config["id"]) for config in self.adapters]
        if len(set(self.world_ids)) != len(self.world_ids):
            raise ValueError(f"Worlds need different ids, got {self.world_ids}")
        self.worlds = self._world_map(
            {str(config["id"]): WorldInfo.from_config(config) for config in self.adapters}
        )
        self.link = self._resolve_link(link, protocol)
        self.bounds = self._resolve_bounds(bounds)
        self.protocol = protocol
        self.requested_transport = transport
        self.requested_compositor = compositor
        self.skip_hidden_render = bool(skip_hidden_render)
        self.host_adapter_luid = host_adapter_luid
        self.host_device_uuid = host_device_uuid
        self.request_depth = bool(request_depth)
        self.shared_depth = bool(shared_depth)
        self.exit_clip = bool(exit_clip)
        self._gpu_ring_factory = gpu_ring_factory
        self._host_gl_ring_factory = host_gl_ring_factory
        self.gpu_watchdog_timeout_ms = float(gpu_watchdog_timeout_ms)
        self._platform_name = platform_name

        self.compositor = select_compositor(
            CPU_TRANSPORT,
            width=self.width,
            height=self.height,
            compositor_mode=compositor,
            **({} if presenter is None else {"window_context": presenter.context}),
        )
        self.compositor.themes = {w: info.theme for w, info in self.worlds.items()}
        self.presenter = presenter
        self.u = self.compositor.u
        self.v = self.compositor.v
        self._win32_gpu_enabled = (
            isinstance(self.compositor, GpuShaderCompositor)
            and self.requested_transport in ("gpu", "auto")
            and (self._gpu_ring_factory is not None or sys.platform == "win32")
        )
        if (
            self.host_adapter_luid is None
            and self._win32_gpu_enabled
            and sys.platform == "win32"
        ):
            self.host_adapter_luid = query_dxgi_primary_adapter_luid()

        log_dir = (self.out_dir / "logs") if self.out_dir is not None else None
        self.supervisor = ProcessSupervisor(log_dir=log_dir)
        self.links: WorldMap[SocketBuffer] = self._world_map()
        self.channels: WorldMap[FrameChannel] = self._world_map()
        self.negotiated: WorldMap[dict[str, Any]] = self._world_map()
        self.hud_kv: WorldMap[dict[str, Any]] = self._world_map()
        # Worlds that can still deliver depth, and how many depth planes each has delivered.
        self.depth_worlds: set[str] = set()
        self.depth_frames_rx: WorldMap[int] = self._world_map()
        # How each world answered the requests for depth: (world_id, "shared" | "inline" | "none") -> frames.
        self.depth_answers: Counter[tuple[str, str]] = Counter()
        # Worlds with a shared depth plane. Without one (or after removing a world from this set) the same
        # depth comes inline. The worlds whose depth of the last frame is in their slot of that plane.
        self.shared_depth_worlds: set[str] = set()
        self._last_shared_depth: set[str] = set()
        # For verification: copy the active world's depth to ``captured_depth`` (row 0 on top), however
        # it came. With a shared plane this is a readback, which normal play never makes.
        self.capture_depth = False
        self.captured_depth: np.ndarray | None = None
        self._depth_warned: set[tuple[str, str]] = set()
        # Worlds that can clip, and how many clipped frames each has been asked for.
        self.clip_worlds: set[str] = set()
        self.clip_frames_tx: WorldMap[int] = self._world_map()
        self._fov_x_rad = 2.0 * math.atan(self.width / self.height * math.tan(_FOV_Y_RAD / 2))
        self._gpu_surfaces: WorldMap[dict[str, Any]] = self._world_map()
        self._last_gpu_ready_slots: WorldMap[tuple[int, int]] = self._world_map()
        self._quarantined_sides: set[str] = set()
        self._torndown_surface_ids: WorldMap[set[str]] = self._world_map()
        self.peer_states: WorldMap[str] = self._world_map()
        self.watchdog_timeouts: int = 0
        self.last_watchdog_error: str = ""
        self._last_fence_wait_ms: dict[str, float] = {}
        self._last_raw_frames: WorldMap[bytes] = self._world_map()
        self._last_skipped_sides: set[str] = set()
        self.barcode_stats: dict[str, Any] = {
            "checked_frames": 0,
            "tearing_frames": 0,
            "stale_frames": 0,
            "last_results": self._world_map(),
            # Presented sessions only: checks without a result, and frames that the GPU had not
            # finished when the host moved on.
            "missed_frames": 0,
            "gpu_unfinished": 0,
        }
        self._barcode_probe: Any = None
        self._barcode_results: deque[dict[str, Any]] = deque(maxlen=4096)
        self.serial = 0
        self.scores: WorldMap[int] = self._world_map(dict.fromkeys(self.world_ids, 0))
        self.last_metrics: dict[str, Any] = {}
        self._last_sim_t: float | None = None

    def _world_map(self, items: Mapping[Any, Any] | None = None) -> WorldMap[Any]:
        """State per world: an empty map, or one filled from ``items`` (by world_id or position)."""
        out: WorldMap[Any] = WorldMap(self.world_ids)
        for key, value in (items or {}).items():
            out[key] = value
        return out

    def _world_set(self, keys: Any) -> set[str]:
        """Return the world_ids of ``keys``, which can also be positions in the session."""
        return set(self._world_map(dict.fromkeys(keys)))

    def _index(self, world_id: str) -> int:
        """The world's position in the session, which is also its process's in the supervisor."""
        return self.world_ids.index(world_id)

    def _resolve_link(self, link: PortalLink | None, protocol: str) -> PortalLink | None:
        if link is None:
            return default_link(*self.world_ids) if len(self.world_ids) == 2 else None
        if len(self.world_ids) != 2 or set(link.world_ids) != set(self.world_ids):
            raise ValueError(
                f"Link {link.link_id!r} joins worlds {link.world_ids}, but the session has {self.world_ids}"
            )
        if protocol == "v0.1" and (link.portal_a.y != 0.0 or link.portal_b.y != 0.0):
            raise ValueError("A raised doorway needs protocol v0.2: v0.1 cannot send a camera height")
        if link.portal_a.world_id != self.world_ids[0]:
            # The same doorway, described from the first world, so that Player.side counts like the session.
            link = PortalLink(link.link_id, link.portal_b, link.portal_a)
        return link

    def _resolve_bounds(self, bounds: Mapping[str, RoomBounds] | None) -> dict[str, RoomBounds]:
        unknown = sorted(set(bounds or {}) - set(self.world_ids))
        if unknown:
            raise ValueError(f"bounds given for unknown world(s) {unknown}; the session has {self.world_ids}")
        rooms = {w: (bounds or {}).get(w, RoomBounds()) for w in self.world_ids}
        if self.link is not None:
            for portal in (self.link.portal_a, self.link.portal_b):
                try:
                    rooms[portal.world_id].require_doorway(portal)
                except ValueError as exc:
                    if portal.world_id in (bounds or {}):
                        raise
                    raise ValueError(
                        f"{exc}. That is the default room: set `bounds` for world {portal.world_id!r}"
                    ) from exc
        return rooms

    def new_player(self, world_id: str | None = None, **pose: float) -> Player:
        """Place a player in front of the doorway in ``world_id`` (default: the first world), looking at it.

        ``x``, ``z`` and ``yaw`` are measured from the doorway: see ``Player.in_front_of``.
        """
        if self.link is None:
            raise ValueError(f"A player needs a session with two worlds, this one has {self.world_ids}")
        return Player.in_front_of(self.link, world_id or self.world_ids[0], self.bounds, **pose)

    def _adopt(self, p: Player) -> Player:
        """Return ``p`` in terms of this session's link and world_ids.

        Players made without a link number the worlds in the session's order. A player with another
        doorway is refused: it would walk through one doorway and be shown another.
        """
        if p.link is self.link:
            return p
        if self.link is None:
            raise ValueError(f"frame() needs a session with two worlds, this one has {self.world_ids}")
        if p.link is DEFAULT_LINK:
            world_id = self.world_ids[p.side]
        else:
            world_id = p.world_id
        if world_id in self.world_ids:
            reverse = self.link.leaves_from(world_id)
            theirs = p.link.endpoints(p.link.leaves_from(p.world_id))
            if all(
                replace(a, world_id="", portal_id="") == replace(b, world_id="", portal_id="")
                for a, b in zip(theirs, self.link.endpoints(reverse))
            ):
                return replace(p, link=self.link, world_id=world_id)
        raise ValueError(
            f"The player is in world {p.world_id!r} of link {p.link.link_id!r}, which is not this session's "
            f"doorway {self.link.link_id!r} {self.link.world_ids}; create players with Session.new_player()"
        )

    def _doorway_in(self, world_id: str) -> PortalFrame | None:
        """The doorway's pose in ``world_id``, None without a doorway."""
        if self.link is None:
            return None
        return self.link.endpoints(self.link.leaves_from(world_id))[0]

    def _is_bottom_up(self, side: str) -> bool:
        if self.protocol in ("v0.2", "v1.0") and side in self.negotiated:
            origin = self.negotiated[side]["selected_features"].get("origin")
            if origin in ("top_left", "bottom_left"):
                return origin == "bottom_left"
        return bool(self.adapters[self._index(side)].get("bottom_up", False))

    def _default_gpu_ring_factory(self, width: int, height: int, slot_count: int) -> Any:
        from relay.transport.d3d12_ring import D3D12SharedRing

        return D3D12SharedRing(
            width,
            height,
            slot_count=slot_count,
            frame_timeout_ms=self.gpu_watchdog_timeout_ms,
        )

    def _default_host_gl_ring_factory(self) -> Any:
        from relay.transport.win32_gl_interop import Win32GLSharedRing

        return Win32GLSharedRing()

    def _close_gl_ring(self, gl_ring: Any) -> None:
        if gl_ring is None:
            return
        if self.presenter is not None:
            # Without a readback the GPU may still be sampling the textures deleted below.
            try:
                drained = self.presenter.drain()
            except Exception:
                drained = False
            if not drained:
                print("[relay] GPU still busy while closing a shared surface", file=sys.stderr)
        ctx = getattr(self.compositor, "_ctx", None)
        if ctx is not None and not getattr(self.compositor, "_closed", False):
            try:
                with ctx:
                    gl_ring.close()
                return
            except Exception:
                pass
        try:
            gl_ring.close()
        except Exception:
            pass

    def _teardown_gpu_surface(
        self,
        side: str,
        *,
        quarantine_slot: int | None = None,
        reason: str = "",
        mark_sealed: bool = True,
    ) -> None:
        surf_info = self._gpu_surfaces.get(side)
        if surf_info is None:
            if mark_sealed:
                self._quarantined_sides.add(side)
                self.peer_states[side] = "SEALED_FALLBACK"
            return
        if quarantine_slot is not None:
            try:
                surf_info["channel"].quarantine(quarantine_slot)
            except Exception:
                pass
        surf_info["quarantined"] = True
        if mark_sealed:
            self._quarantined_sides.add(side)
            self.peer_states[side] = "SEALED_FALLBACK"
        if reason:
            self.last_watchdog_error = reason
            print(f"[relay] {reason}", file=sys.stderr)
        if surf_info.get("torn_down"):
            return
        surf_info["torn_down"] = True
        self._close_gl_ring(surf_info.get("gl_ring"))
        try:
            surf_info["channel"].teardown()
        except Exception:
            pass
        self._drop_depth_surface(side, surf_info)
        try:
            surf_info["d3d_ring"].close()
        except Exception:
            pass

    def _with_gl(self, call: Callable[[], Any]) -> Any:
        """Run ``call`` with the compositor's GL context current, if it has one."""
        ctx = getattr(self.compositor, "_ctx", None)
        if ctx is None:
            return call()
        with ctx:
            return call()

    def _create_depth_surface(self, world_id: str, surf_info: dict[str, Any]) -> None:
        """Add the depth plane to a world's colour ring and import it into the compositor."""
        surface_id = f"{world_id}_depth"
        channel = surf_info["d3d_ring"].create_depth_channel(
            surface_id=surface_id, color_surface_id=surf_info["surface_id"], origin=surf_info["origin"]
        )
        surf_info["depth"] = {"channel": channel, "surface_id": surface_id}
        host_desc = channel.surface_init_message()
        self._with_gl(lambda: surf_info["gl_ring"].import_depth(host_desc, close_handles_after_import=False))

    def _drop_depth_surface(self, world_id: str, surf_info: dict[str, Any]) -> None:
        """Free a world's depth plane. Its colour ring is closed already, or stays in use without depth."""
        self.shared_depth_worlds.discard(world_id)
        depth = surf_info.pop("depth", None)
        if depth is None:
            return
        for step in (
            lambda: surf_info["torn_down"] or self._with_gl(surf_info["gl_ring"].close_depth),
            depth["channel"].teardown,
            surf_info["d3d_ring"].close_depth,
        ):
            try:
                step()
            except Exception:
                pass

    def _report_inline_depth(self, world_id: str, why: str) -> None:
        print(
            f"[relay] World {world_id!r}: no shared depth plane, its depth is read back and sent inline "
            f"(the same picture, but slower): {why}",
            file=sys.stderr,
        )

    def _offer_surface(self, channel: FrameChannel, side: str, surface_init: dict[str, Any]) -> None:
        """Send a ``surface_init`` and wait for its ``surface_ack``. Raises if the adapter refuses."""
        surface_id = surface_init["surface_id"]
        channel.send_frame(surface_init, timeout_s=5.0)
        ack_deadline = time.monotonic() + _SURFACE_ACK_TIMEOUT_S
        while True:
            dead = self.supervisor.check_alive()
            if dead is not None:
                dead_idx, dead_rc = dead
                raise AdapterFailure(
                    f"Adapter '{self.adapters[dead_idx]['id']}' exited while "
                    f"awaiting surface_ack (rc={dead_rc})"
                )
            rem = ack_deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError(f"Timed out waiting for surface_ack on {surface_id!r}")
            try:
                msg, _ = channel.recv_frame(timeout_s=min(0.25, rem))
            except TimeoutError:
                continue
            if msg.get("type") == "heartbeat":
                channel.send_frame(heartbeat_ack(msg, side), timeout_s=1.0)
                continue
            if (
                msg.get("type") != "surface_ack"
                or msg.get("surface_id") != surface_id
                or msg.get("ok") is not True
            ):
                raise SurfaceRefused(f"surface_ack failed for {surface_id!r}: {msg.get('error', msg)}")
            return

    def _offer_depth_surface(
        self, channel: FrameChannel, side: str, surf_info: dict[str, Any], child_pid: int
    ) -> None:
        """Hand the depth plane to the adapter. If it cannot use it, its depth comes inline instead.

        Unlike a colour surface that fails, this never ends the session or the GPU transport: the
        picture is the same either way. Only an adapter that is gone is an error here.
        """
        surface_id = surf_info["depth"]["surface_id"]
        depth_channel = surf_info["depth"]["channel"]
        try:
            try:
                surface_init = depth_channel.export_to_child(child_pid)
                depth_channel.close_host_handles()
            except Exception as exc:
                raise SurfaceRefused(f"cannot hand over {surface_id!r}: {exc}") from exc
            self._offer_surface(channel, side, surface_init)
        except (TimeoutError, SurfaceRefused) as exc:
            self._torndown_surface_ids.setdefault(side, set()).add(surface_id)
            channel.send_frame({"type": "surface_teardown", "surface_id": surface_id}, timeout_s=1.0)
            self._drop_depth_surface(side, surf_info)
            self._report_inline_depth(side, str(exc))
        else:
            self.shared_depth_worlds.add(side)

    def _await_release_fences(self) -> None:
        """Check (bounded) that the GPU executed every release signal before asking for new frames.

        Host and producer signal one shared timeline. If a release signal were still queued when the
        producer signals its next, higher value, the fence would go back down afterwards and the host
        could wait for that value until the watchdog seals a healthy peer (ADR-021).
        """
        deadline = time.monotonic() + self.gpu_watchdog_timeout_ms / 1000.0
        for side, surf_info in list(self._gpu_surfaces.items()):
            value = int(surf_info["last_fence_value"])
            if surf_info["quarantined"] or not value:
                continue
            remaining_ms = max(0.0, (deadline - time.monotonic()) * 1000.0)
            if surf_info["d3d_ring"].wait_fence_bounded(value, timeout_ms=remaining_ms):
                continue
            self.watchdog_timeouts += 1
            self._teardown_gpu_surface(
                side,
                reason=f"host GPU did not release the last frame of world {side!r} in time",
            )
            popped = self.channels.pop(side, None)
            if popped is not None:
                popped.close()

    def _count_barcode(self, side: str | int, res: dict[str, Any]) -> None:
        self.barcode_stats["checked_frames"] += 1
        self.barcode_stats["tearing_frames"] += bool(res["tearing"])
        self.barcode_stats["stale_frames"] += bool(res["stale"])
        self.barcode_stats["last_results"][side] = res

    def _start_barcode_probe(self, textures: dict[str, int]) -> Any:
        """In a presented barcode session, queue the check of this frame's shared source textures."""
        checked = {
            self._index(s): tex for s, tex in textures.items() if s not in self._last_skipped_sides
        }
        if not self.debug_barcode or self.presenter is None or not checked:
            return None
        if self._barcode_probe is None:
            from relay.compositor.barcode_probe import BarcodeProbe

            self._barcode_probe = BarcodeProbe(
                self.presenter.context, self.width, self.height, len(self.adapters)
            )
        self._barcode_probe.before_sampling(self.serial, checked)
        return self._barcode_probe

    def _collect_barcode_checks(self, finish_timeout_ms: float | None = None) -> None:
        """Take the finished checks of earlier frames. Only waits if given a timeout."""
        if self._barcode_probe is None:
            return
        with self.presenter.context:
            if finish_timeout_ms is None:
                results = self._barcode_probe.collect()
            else:
                results = self._barcode_probe.finish(finish_timeout_ms)
        for res in results:
            if res["missed"]:
                self.barcode_stats["missed_frames"] += 1
            else:
                self._count_barcode(res["side"], res)
            self._barcode_results.append(res)

    def take_barcode_results(self, *, finish: bool = False) -> list[dict[str, Any]]:
        """Barcode checks of a presented session since the last call, each with its ``frame_id``.

        Checks of shared textures are collected at the start of a later frame, so that they never make
        the CPU wait for the GPU (see ``relay.compositor.barcode_probe``). ``finish`` waits, bounded,
        for the rest: use it after the last measured frame.
        """
        if finish:
            self._collect_barcode_checks(self.gpu_watchdog_timeout_ms)
        results = list(self._barcode_results)
        self._barcode_results.clear()
        return results

    @property
    def readbacks(self) -> int:
        """GPU to CPU copies the host has made in this session (0 with the CPU compositor)."""
        own = getattr(self.compositor, "readbacks", 0)
        return own + (self.presenter.readbacks if self.presenter is not None else 0)

    def present(
        self,
        labels: Any = (),
        *,
        wait_complete: bool = False,
        capture: bool = False,
    ) -> np.ndarray | None:
        """Show the last composited frame in the presenter's window, with ``((x, y), text)`` labels.

        Adds the stage times to ``last_metrics``. Returns the window's picture if ``capture`` is set.
        """
        if self.presenter is None:
            raise RuntimeError("present() needs a session with a presenter")
        times, picture = self.presenter.present(
            self.compositor.output_texture, labels, wait_complete=wait_complete, capture=capture
        )
        self.last_metrics.update(times)
        if self.compositor.poll_aperture():
            stats = self.compositor.last_stats
            for key in ("aperture_px", "aperture_frac", "aperture_exact"):
                if key in stats:
                    self.last_metrics[key] = stats[key]
        return picture

    def read_surface(self) -> Any:
        """The last composited frame of a presented session as a surface, read back on demand."""
        return self.compositor.to_surface(self.compositor.read_output())

    def launch(
        self,
        engine_binary: str = "",
        connect_timeout_s: float = 25.0,
        command_vars: dict[str, Any] | None = None,
    ) -> None:
        token = secrets.token_hex(12)
        template_vars: dict[str, Any] = {"root": _REPO_ROOT, "python": sys.executable}
        if engine_binary:
            template_vars["engine_binary"] = engine_binary
        if command_vars:
            template_vars.update(command_vars)

        try:
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                listener.settimeout(0.25)
                port = str(listener.getsockname()[1])

                for config in self.adapters:
                    cmd = resolve_adapter_command(config, template_vars=template_vars)
                    if self.protocol == "v0.1":
                        extra = [
                            port,
                            token,
                            "--width",
                            str(self.width),
                            "--height",
                            str(self.height),
                        ]
                        if self.out_dir is not None:
                            self.out_dir.mkdir(parents=True, exist_ok=True)
                            extra += ["--meta-out", str(self.out_dir / f"env_{config['id']}.json")]
                        self.supervisor.spawn(cmd + extra, adapter_id=config["id"])
                    else:
                        # v0.2+: auth token travels strictly via environment variable, never argv.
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
                        env["RELAY_ADAPTER_ID"] = str(config["id"])
                        set_variant_env(env, self.scene_variant, self._doorway_in(str(config["id"])))
                        if self.out_dir is not None:
                            self.out_dir.mkdir(parents=True, exist_ok=True)
                            env["RELAY_META_OUT"] = str(self.out_dir / f"env_{config['id']}.json")
                        cmd = apply_gpu_args(
                            cmd,
                            config,
                            requested_transport=self.requested_transport,
                            platform_name=self._platform_name,
                            root_dir=_REPO_ROOT,
                            template_vars=template_vars,
                        )
                        self.supervisor.spawn(cmd + extra, adapter_id=config["id"], env=env)

                deadline = time.monotonic() + connect_timeout_s
                names = self.world_ids
                allowed_ids = set(names)
                connected_ids: set[str] = set()

                def _connected_count() -> int:
                    return len(self.links) if self.protocol == "v0.1" else len(self.channels)

                while _connected_count() < len(self.adapters):
                    dead = self.supervisor.check_alive()
                    if dead is not None:
                        idx, rc = dead
                        raise AdapterFailure(
                            f"Adapter '{self.adapters[idx]['id']}' exited early during launch with code {rc}"
                            + self.supervisor.log_excerpt(self.adapters[idx]["id"])
                        )
                    if time.monotonic() > deadline:
                        raise AdapterStartTimeout(
                            f"Timed out after {connect_timeout_s}s waiting for adapters "
                            f"({_connected_count()}/{len(self.adapters)} connected)"
                        )
                    try:
                        conn, _ = listener.accept()
                    except socket.timeout:
                        continue
                    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    conn.setblocking(False)
                    sbuf = SocketBuffer(conn)

                    if self.protocol == "v0.1":
                        try:
                            hello_raw = sbuf.read_line_blocking(timeout_s=5.0, max_len=160)
                            hello = hello_raw.decode("utf-8").split()
                        except Exception:
                            sbuf.close()
                            continue
                        if (
                            len(hello) != 2
                            or hello[0] not in names
                            or hello[1] != token
                            or hello[0] in self.links
                        ):
                            sbuf.close()
                            continue
                        side = hello[0]
                        self.links[side] = sbuf
                    else:
                        channel = FrameChannel(sbuf)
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

                        avail_compositors = registered_compositor_transports(
                            compositor_mode=self.requested_compositor,
                            win32_gpu_enabled=self._win32_gpu_enabled,
                        )
                        ack = negotiate_hello(
                            msg,
                            expected_token=token,
                            connected_ids=connected_ids,
                            allowed_ids=allowed_ids,
                            requested_transport=self.requested_transport,
                            host_adapter_luid=self.host_adapter_luid,
                            host_device_uuid=self.host_device_uuid,
                            platform_name=self._platform_name,
                            available_compositors=avail_compositors,
                            projection=self.projection,
                            shared_depth=self.request_depth and self.shared_depth,
                        )

                        adapter_id = msg.get("adapter_id", "")
                        gpu_surface_pending: dict[str, Any] | None = None
                        child_surface_init: dict[str, Any] | None = None
                        if ack["accepted"] and ack["selected_transport"] == GPU_WIN32_TRANSPORT:
                            surface_id = f"{adapter_id}_color"
                            origin = ack["selected_features"].get("origin", "top_left")
                            d3d_ring = None
                            win32_channel = None
                            gl_ring = None
                            try:
                                ring_factory = self._gpu_ring_factory or self._default_gpu_ring_factory
                                gl_ring_factory = (
                                    self._host_gl_ring_factory or self._default_host_gl_ring_factory
                                )
                                d3d_ring = ring_factory(self.width, self.height, 3)
                                win32_channel = d3d_ring.to_win32_channel(
                                    surface_id=surface_id,
                                    origin=origin,
                                )
                                # Capture host handles BEFORE export_to_child replaces self.ring with child handles.
                                host_desc = win32_channel.surface_init_message()
                                gl_ring = gl_ring_factory()
                                ctx = getattr(self.compositor, "_ctx", None)
                                if ctx is not None:
                                    with ctx:
                                        gl_ring.import_from_surface_init(
                                            host_desc,
                                            close_handles_after_import=False,
                                        )
                                else:
                                    gl_ring.import_from_surface_init(
                                        host_desc,
                                        close_handles_after_import=False,
                                    )
                                child_pid = int(msg.get("pid", 0))
                                child_surface_init = win32_channel.export_to_child(child_pid)
                                win32_channel.close_host_handles()
                                gpu_surface_pending = {
                                    "d3d_ring": d3d_ring,
                                    "channel": win32_channel,
                                    "gl_ring": gl_ring,
                                    "surface_id": surface_id,
                                    "origin": origin,
                                    "last_fence_value": 0,
                                    "quarantined": False,
                                    "torn_down": False,
                                }
                                if ack["selected_features"].get("depth_shared"):
                                    try:
                                        self._create_depth_surface(adapter_id, gpu_surface_pending)
                                    except Exception as exc:
                                        self._drop_depth_surface(adapter_id, gpu_surface_pending)
                                        del ack["selected_features"]["depth_shared"]
                                        self._report_inline_depth(adapter_id, str(exc))
                                elif self.request_depth and self.shared_depth:
                                    caps = msg["capabilities"]
                                    why = caps.get("depth_shared_reason") or "the adapter does not offer one"
                                    if ack["selected_features"]["depth_plane"]:
                                        self._report_inline_depth(adapter_id, " ".join(why[:300].split()))
                            except Exception as exc:
                                self._close_gl_ring(gl_ring)
                                if win32_channel is not None:
                                    try:
                                        win32_channel.teardown()
                                    except Exception:
                                        pass
                                if d3d_ring is not None:
                                    try:
                                        d3d_ring.close()
                                    except Exception:
                                        pass
                                if self.requested_transport == "auto":
                                    print(
                                        f"[relay] GPU surface setup failed for adapter {adapter_id!r}; "
                                        f"falling back to {CPU_TRANSPORT}: {exc}",
                                        file=sys.stderr,
                                    )
                                    ack = dict(ack)
                                    ack["selected_transport"] = CPU_TRANSPORT
                                    ack["selected_sync_kind"] = None
                                    ack["fallback_reason"] = "surface_init_failed"
                                    ack["selected_features"].pop("depth_shared", None)
                                    ack["detail"] = str(exc)
                                else:
                                    reject_ack = {
                                        "type": "hello_ack",
                                        "protocol_version": ack["protocol_version"],
                                        "accepted": False,
                                        "selected_transport": None,
                                        "selected_sync_kind": None,
                                        "selected_features": {},
                                        "error_code": ERR_HANDLE_IMPORT,
                                        "detail": str(exc),
                                    }
                                    try:
                                        channel.send_frame(reject_ack, timeout_s=1.0)
                                    except Exception:
                                        pass
                                    channel.close()
                                    raise RuntimeError(
                                        f"GPU surface init failed for adapter {adapter_id!r}: {exc}"
                                    ) from exc

                        try:
                            channel.send_frame(ack, timeout_s=5.0)
                        except Exception:
                            if gpu_surface_pending is not None:
                                self._close_gl_ring(gpu_surface_pending.get("gl_ring"))
                                try:
                                    gpu_surface_pending["channel"].teardown()
                                except Exception:
                                    pass
                                try:
                                    gpu_surface_pending["d3d_ring"].close()
                                except Exception:
                                    pass
                            channel.close()
                            continue
                        if not ack["accepted"]:
                            channel.close()
                            if self.requested_transport == "gpu":
                                raise RuntimeError(
                                    f"Adapter {adapter_id!r} rejected in gpu transport mode: "
                                    f"{ack.get('detail', ack.get('error_code'))}"
                                )
                            continue

                        side = adapter_id
                        offered_at = time.monotonic()
                        if gpu_surface_pending is not None and child_surface_init is not None:
                            surface_id = gpu_surface_pending["surface_id"]
                            try:
                                self._offer_surface(channel, side, child_surface_init)
                            except Exception as exc:
                                self._torndown_surface_ids.setdefault(side, set()).add(surface_id)
                                self._close_gl_ring(gpu_surface_pending.get("gl_ring"))
                                try:
                                    gpu_surface_pending["channel"].teardown()
                                except Exception:
                                    pass
                                try:
                                    gpu_surface_pending["d3d_ring"].close()
                                except Exception:
                                    pass
                                try:
                                    channel.send_frame(
                                        {
                                            "type": "surface_teardown",
                                            "surface_id": surface_id,
                                        },
                                        timeout_s=1.0,
                                    )
                                except Exception:
                                    pass
                                if self.requested_transport == "auto":
                                    print(
                                        f"[relay] GPU surface_ack failed for adapter {adapter_id!r}; "
                                        f"falling back to {CPU_TRANSPORT}: {exc}",
                                        file=sys.stderr,
                                    )
                                    ack = dict(ack)
                                    ack["selected_transport"] = CPU_TRANSPORT
                                    ack["selected_sync_kind"] = None
                                    ack["fallback_reason"] = "surface_init_failed"
                                    ack["selected_features"].pop("depth_shared", None)
                                    ack["detail"] = str(exc)
                                else:
                                    channel.close()
                                    raise RuntimeError(
                                        f"GPU surface_ack failed for adapter {adapter_id!r}: {exc}"
                                    ) from exc
                            else:
                                self._gpu_surfaces[side] = gpu_surface_pending
                                if "depth" in gpu_surface_pending:
                                    try:
                                        self._offer_depth_surface(
                                            channel, side, gpu_surface_pending, int(msg.get("pid", 0))
                                        )
                                    except BaseException:
                                        channel.close()
                                        raise

                        # The adapters that are still to come must not pay for this one's imports.
                        deadline += time.monotonic() - offered_at
                        connected_ids.add(adapter_id)
                        self.channels[side] = channel
                        self.negotiated[side] = ack
                        self.peer_states[side] = "ACTIVE"
                        report_missing_variants(adapter_id, self.scene_variant, msg)
            if self.request_depth:
                self.depth_worlds = self._worlds_with(
                    "depth_plane",
                    "Foreground occlusion",
                    "adapter has no depth plane, so the doorway is drawn over its foreground objects",
                )
            if self.exit_clip:
                self.clip_worlds = self._worlds_with(
                    "oblique_clip",
                    "Exit clipping",
                    "adapter has no clip mode, so objects behind its doorway can block the view into it",
                )
        except BaseException:
            self.close()
            raise

    def _worlds_with(self, feature: str, title: str, without: str) -> set[str]:
        """Return the worlds that negotiated ``feature`` and report them once."""
        worlds = {w for w, ack in self.negotiated.items() if ack["selected_features"].get(feature)}
        report_feature(title, [w for w in self.world_ids if w in self.negotiated], worlds, without)
        return worlds

    def _exit_clip_plane(self, p: Player, cam: CameraPose) -> list[float] | None:
        """Return the clip plane for the world that draws ``cam``, None for the player's own world."""
        if cam.world_id == p.world_id or cam.world_id not in self.clip_worlds:
            return None
        exit_portal = self.link.endpoints(self.link.leaves_from(p.world_id))[1]
        return exit_clip_plane(exit_portal, cam, self.projection, self._fov_x_rad, _FOV_Y_RAD)

    def _warn_depth(self, side: str, reason: str) -> None:
        if (side, reason) not in self._depth_warned:
            self._depth_warned.add((side, reason))
            print(f"[relay] World {side!r}: {reason}", file=sys.stderr)

    def _accept_depth(self, side: str, msg: dict[str, Any]) -> bool:
        """Check the near and far planes reported with a depth plane; a mismatch rejects the depth.

        The world itself stays usable. Only its foreground occlusion is switched off, because its
        depth may be scaled or clipped differently from what the host expects.
        """
        if not self.request_depth or side not in self.depth_worlds:
            return False
        reported = msg.get("projection")
        if reported is None:
            self._warn_depth(
                side, "sent depth without reporting its near and far planes; they were not checked"
            )
            return True
        problem = self.projection.mismatch(reported)
        if problem:
            self.depth_worlds.discard(side)
            self._warn_depth(side, f"depth rejected, foreground occlusion is off there: {problem}")
            return False
        return True

    def _receive_all_frames_v01(
        self,
        timeout_s: float = 10.0,
    ) -> tuple[dict[str, bytes], dict[str, dict[str, int]], float, float, str]:
        expected_bytes = self.width * self.height * 3
        pending: dict[str, dict[str, Any]] = {
            side: {"header_done": False, "size": expected_bytes, "telemetry": {}}
            for side in self.links
        }
        raw_frames: dict[str, bytes] = self._world_map()
        adapter_tel: dict[str, dict[str, int]] = {}
        t_start = time.perf_counter_ns()
        t_first: int | None = None
        t_second: int | None = None
        straggler_side = self.world_ids[0]

        sel = selectors.DefaultSelector()
        try:
            for side, sbuf in self.links.items():
                sel.register(sbuf.sock, selectors.EVENT_READ, data=side)

            deadline = time.monotonic() + timeout_s
            while len(raw_frames) < len(self.links):
                # Drain buffered bytearray bytes before blocking in select().
                progressed = False
                for side in list(pending.keys()):
                    if side in raw_frames:
                        continue
                    sbuf = self.links[side]
                    st = pending[side]
                    if not st["header_done"]:
                        line = sbuf.try_read_line(max_len=256)
                        if line is not None:
                            parts = line.decode("utf-8").split()
                            if len(parts) not in (3, 7):
                                raise ValueError(f"Invalid header from world {side!r}: {line!r}")
                            seq, score, size = int(parts[0]), int(parts[1]), int(parts[2])
                            if seq != self.serial or size != expected_bytes:
                                raise ValueError(
                                    f"Header mismatch from world {side!r}: {line!r} "
                                    f"(expected seq={self.serial}, size={expected_bytes})"
                                )
                            self.scores[side] = score
                            if len(parts) == 7:
                                st["telemetry"] = {
                                    "render_us": int(parts[3]),
                                    "readback_us": int(parts[4]),
                                    "convert_us": int(parts[5]),
                                    "ipc_send_us": int(parts[6]),
                                }
                            st["header_done"] = True
                            progressed = True
                    if st["header_done"]:
                        payload = sbuf.try_read_exact(expected_bytes)
                        if payload is not None:
                            now_ns = time.perf_counter_ns()
                            if t_first is None:
                                t_first = now_ns
                                straggler_side = side
                            else:
                                t_second = now_ns
                                straggler_side = side
                            raw_frames[side] = payload
                            adapter_tel[side] = st["telemetry"]
                            sel.unregister(sbuf.sock)
                            progressed = True

                if len(raw_frames) == len(self.links):
                    break
                if progressed:
                    continue

                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError(f"Timed out waiting for frame {self.serial} from adapters")
                events = sel.select(timeout=min(0.25, rem))
                if not events:
                    dead = self.supervisor.check_alive()
                    if dead is not None:
                        idx, rc = dead
                        raise AdapterFailure(
                            f"Adapter '{self.adapters[idx]['id']}' crashed mid-session (rc={rc})"
                            + self.supervisor.log_excerpt(self.adapters[idx]["id"])
                        )
                    continue
                for key, _ in events:
                    side = key.data
                    try:
                        n = self.links[side].recv_some(262144)
                    except (BlockingIOError, InterruptedError):
                        continue
                    if n == 0:
                        raise AdapterFailure(f"Adapter {side!r} disconnected{self.supervisor.log_excerpt(side)}")
        finally:
            sel.close()

        t_first_ns = t_first if t_first is not None else t_start
        t_second_ns = t_second if t_second is not None else t_first_ns
        host_wait_first_ms = (t_first_ns - t_start) / 1e6
        host_wait_second_ms = (t_second_ns - t_first_ns) / 1e6
        straggler_id = straggler_side
        return raw_frames, adapter_tel, host_wait_first_ms, host_wait_second_ms, straggler_id

    def _producer_gone(self, side: str) -> bool:
        """Non-blocking check that a GPU producer's process ended or its socket closed."""
        if self.supervisor.has_exited(self._index(side)):
            return True
        channel = self.channels.get(side)
        if channel is None:
            return True
        try:
            return channel.sock.recv(1, socket.MSG_PEEK) == b""
        except (BlockingIOError, InterruptedError):
            return False
        except OSError:
            return True

    def _await_producer_fence(self, side: str, fence_value: int, deadline: float) -> str:
        """Poll a producer fence until ``deadline``; return "" if complete, else why not.

        The fence always gets one fresh sample after the deadline or after the producer is seen
        to be gone, so a late host accepts work that is already complete. A dead producer's fence
        may never signal, so liveness is checked every slice instead of waiting out the budget.
        """
        ring = self._gpu_surfaces[side]["d3d_ring"]
        gone = False
        while True:
            # The ring times its slice with perf_counter, so measure it with the same clock:
            # time.monotonic() can show a full slice as shorter (15.6 ms steps on some Windows).
            t0 = time.perf_counter()
            remaining_ms = 0.0 if gone else max(0.0, (deadline - time.monotonic()) * 1000.0)
            slice_ms = min(_FENCE_POLL_SLICE_MS, remaining_ms)
            if ring.wait_fence_bounded(fence_value, timeout_ms=slice_ms):
                return ""
            if gone:
                return "producer exited"
            if slice_ms == 0.0:
                return "timeout"
            if (time.perf_counter() - t0) * 1000.0 < slice_ms - 1.0:
                # The ring only gives up before its timeout when the device was removed.
                return "fence poll aborted, GPU device removed?"
            gone = self._producer_gone(side)

    def _receive_all_frames_v02(
        self,
        timeout_s: float = 10.0,
        expected_skip_sides: set[str] | None = None,
        pending_gpu_slots: dict[str, int] | None = None,
        shared_depth_ids: dict[str, str] | None = None,
    ) -> tuple[
        dict[str, bytes],
        dict[str, np.ndarray],
        dict[str, dict[str, int]],
        float,
        float,
        str,
        int,
    ]:
        expected_bytes = self.width * self.height * 3
        expected_depth_bytes = self.width * self.height * 4
        skip_sides = self._world_set(expected_skip_sides or ())
        gpu_pending = self._world_map(pending_gpu_slots)
        actual_skipped_sides: set[str] = set()
        gpu_ready_slots: dict[str, tuple[int, int]] = self._world_map()
        raw_frames: dict[str, bytes] = self._world_map()
        depth_frames: dict[str, np.ndarray] = {}
        shared_depth: set[str] = set()
        bytes_rx_by_side: dict[str, int] = {}
        adapter_tel: dict[str, dict[str, int]] = {}
        t_start = time.perf_counter_ns()
        t_first: int | None = None
        t_second: int | None = None
        straggler_side = self.world_ids[0]

        expected_sides = set(self.channels.keys()) | set(self._quarantined_sides)
        for qside in self._quarantined_sides:
            fallback = self._last_raw_frames.get(qside)
            raw_frames[qside] = fallback if fallback is not None else bytes(expected_bytes)
            bytes_rx_by_side[qside] = 0
            adapter_tel[qside] = {}

        # One budget per frame, shared by a side's reply and its fence. Passing the deadline never
        # seals a side by itself: its socket and fence are sampled once more first (Section 4.4).
        dispatched_at = time.monotonic()
        gpu_deadlines = {
            side: dispatched_at + (self.gpu_watchdog_timeout_ms / 1000.0)
            for side in gpu_pending
            if side in self.channels
        }
        transfer_limits: dict[str, float] = {}
        # Reads that a reply already in the socket can need after its grace has run out: enough for
        # the largest reply, plus a few short reads. This keeps the overrun bounded.
        late_reads_left = dict.fromkeys(
            gpu_deadlines, 4 + (expected_bytes + expected_depth_bytes) // _RECV_CHUNK_BYTES
        )
        self._last_fence_wait_ms = {}

        def _sealable(rside: str) -> bool:
            """True for a peer on the GPU path, including one skipped this frame, which has no slot."""
            return rside in gpu_pending or (
                rside in self._gpu_surfaces and rside not in self._quarantined_sides
            )

        def _fallback_gpu_side(
            sel_obj: selectors.BaseSelector,
            fside: str,
            *,
            reason: str,
            is_timeout: bool = False,
        ) -> None:
            nonlocal t_first, t_second, straggler_side
            if is_timeout:
                self.watchdog_timeouts += 1
            ch = self.channels.get(fside)
            if ch is not None:
                try:
                    sel_obj.unregister(ch.sock)
                except Exception:
                    pass
            slot_to_quarantine = gpu_pending.pop(fside, None)
            gpu_deadlines.pop(fside, None)
            self._teardown_gpu_surface(
                fside,
                quarantine_slot=slot_to_quarantine,
                reason=reason,
            )
            popped = self.channels.pop(fside, None)
            if popped is not None:
                popped.close()
            fallback = self._last_raw_frames.get(fside)
            raw_frames[fside] = fallback if fallback is not None else bytes(expected_bytes)
            bytes_rx_by_side[fside] = 0
            adapter_tel[fside] = {}
            now_ns = time.perf_counter_ns()
            if t_first is None:
                t_first = now_ns
                straggler_side = fside
            else:
                t_second = now_ns
                straggler_side = fside

        def _recv_side(sel_obj: selectors.BaseSelector, rside: str) -> int | None:
            """Read once without blocking. Returns bytes read (0: none waiting), None if ``rside`` was sealed."""
            try:
                n = self.channels[rside].recv_some(_RECV_CHUNK_BYTES)
            except (BlockingIOError, InterruptedError):
                return 0
            except OSError as exc:
                if not _sealable(rside):
                    raise
                reason = f"GPU world {rside!r} socket error mid-frame: {exc}"
            else:
                if n > 0:
                    return n
                if not _sealable(rside):
                    raise AdapterFailure(f"Adapter {rside!r} disconnected{self.supervisor.log_excerpt(rside)}")
                reason = f"GPU world {rside!r} disconnected mid-frame"
            _fallback_gpu_side(sel_obj, rside, reason=reason)
            return None

        def _read_ready(ready: list[tuple[selectors.SelectorKey, int]]) -> None:
            for key, _ in ready:
                if key.data not in raw_frames and key.data in self.channels:
                    _recv_side(sel, key.data)

        def _extract_inline_depth(
            side: str,
            inline_meta: list[dict[str, Any]],
            planes: list[bytes],
        ) -> bytes | None:
            depth_payload: bytes | None = None
            for entry, payload in zip(inline_meta, planes):
                if entry.get("plane") == "depth" and depth_payload is None:
                    if entry.get("format") != "R32_SFLOAT":
                        raise ProtocolError(
                            ERR_FORMAT_UNSUPPORTED,
                            f"Expected R32_SFLOAT inline depth plane, got {entry.get('format')!r}",
                        )
                    if (
                        entry.get("byte_len") != expected_depth_bytes
                        or len(payload) != expected_depth_bytes
                    ):
                        raise ProtocolError(
                            ERR_FORMAT_UNSUPPORTED,
                            f"Depth plane byte count mismatch from world {side!r}: "
                            f"got {len(payload)}, expected {expected_depth_bytes}",
                        )
                    depth_payload = payload
            return depth_payload

        sel = selectors.DefaultSelector()
        try:
            for side, channel in self.channels.items():
                sel.register(channel.sock, selectors.EVENT_READ, data=side)

            deadline = time.monotonic() + timeout_s
            while len(raw_frames) < len(expected_sides):
                progressed = False
                for side in list(self.channels.keys()):
                    if side in raw_frames:
                        continue
                    channel = self.channels[side]
                    decoded = channel.pop_frame()
                    if decoded is None:
                        continue
                    progressed = True
                    msg, planes = decoded
                    mtype = msg.get("type")
                    if mtype == "heartbeat":
                        channel.send_frame(heartbeat_ack(msg, side), timeout_s=1.0)
                        continue
                    if mtype == "error":
                        if side in gpu_pending:
                            _fallback_gpu_side(
                                sel,
                                side,
                                reason=f"World {side!r} reported error: {msg.get('detail')}",
                            )
                            continue
                        raise reported_error(msg, side)
                    if mtype == "surface_ack":
                        ack_sid = str(msg.get("surface_id", ""))
                        if ack_sid and ack_sid in self._torndown_surface_ids.get(side, set()):
                            continue
                    if mtype != "frame_resp":
                        raise ProtocolError(
                            ERR_FORMAT_UNSUPPORTED,
                            f"Unexpected message type {mtype!r} from world {side!r}",
                        )
                    if not is_for_frame(msg, self.serial, side):
                        # Drop stale/late replies per Section 4.4.
                        continue
                    frame_id = self.serial
                    status = msg.get("status", "ok")
                    depth_payload: bytes | None = None
                    if status == "skipped":
                        if side not in skip_sides:
                            raise PeerError(
                                ERR_FORMAT_UNSUPPORTED,
                                f"World {side!r} returned status 'skipped' when skip_render was False",
                            )
                        actual_skipped_sides.add(side)
                        bytes_rx_by_side[side] = 0
                        color_payload = self._last_raw_frames.get(side)
                        if color_payload is None:
                            color_payload = bytes(expected_bytes)
                    elif status != "ok":
                        if side in gpu_pending:
                            _fallback_gpu_side(
                                sel,
                                side,
                                reason=f"World {side!r} returned status {status!r}",
                            )
                            continue
                        raise PeerError(ERR_FORMAT_UNSUPPORTED, f"World {side!r} returned status {status!r}")
                    elif (
                        side in gpu_pending
                        and "surface_slot" in msg
                        and "fence_value" in msg
                    ):
                        surf_info = self._gpu_surfaces[side]
                        slot_val = msg["surface_slot"]
                        fence_val = msg["fence_value"]
                        if isinstance(slot_val, bool) or not isinstance(slot_val, int):
                            raise ProtocolError(
                                ERR_FORMAT_UNSUPPORTED,
                                f"Invalid surface_slot {slot_val!r} from world {side!r}",
                            )
                        if slot_val != gpu_pending[side]:
                            raise ProtocolError(
                                ERR_FORMAT_UNSUPPORTED,
                                f"surface_slot mismatch from world {side!r}: "
                                f"got {slot_val}, expected {gpu_pending[side]}",
                            )
                        if (
                            isinstance(fence_val, bool)
                            or not isinstance(fence_val, int)
                            or not 0 <= fence_val <= MAX_FENCE_VALUE
                        ):
                            raise ProtocolError(
                                ERR_FORMAT_UNSUPPORTED,
                                f"Invalid fence_value {fence_val!r} from world {side!r}",
                            )
                        msg_surface_id = msg.get("surface_id")
                        if msg_surface_id is not None and str(msg_surface_id) != surf_info["surface_id"]:
                            raise ProtocolError(
                                ERR_FORMAT_UNSUPPORTED,
                                f"surface_id mismatch from world {side!r}: "
                                f"got {msg_surface_id!r}, expected {surf_info['surface_id']!r}",
                            )
                        # Only this answer says that the slot holds this frame's depth: without it the
                        # texture still shows an earlier frame.
                        depth_id = msg.get("depth_surface_id")
                        if depth_id is not None and depth_id != (shared_depth_ids or {}).get(side):
                            raise ProtocolError(
                                ERR_FORMAT_UNSUPPORTED,
                                f"depth_surface_id mismatch from world {side!r}: got {depth_id!r}, "
                                f"expected {(shared_depth_ids or {}).get(side)!r}",
                            )
                        inline_meta = msg.get("inline_planes") or []
                        depth_payload = _extract_inline_depth(side, inline_meta, planes)

                        # Not time.monotonic(): it ticks in 15.6 ms steps on Windows before Python 3.13.
                        t_fence = time.perf_counter_ns()
                        fence_failure = self._await_producer_fence(
                            side, fence_val, gpu_deadlines[side]
                        )
                        self._last_fence_wait_ms[side] = (time.perf_counter_ns() - t_fence) / 1e6
                        try:
                            accepted = surf_info["channel"].commit_and_begin_read(
                                slot_val,
                                frame_id,
                                fence_val,
                                fence_completed=not fence_failure,
                            )
                        except TimeoutError as exc:
                            _fallback_gpu_side(
                                sel,
                                side,
                                reason=(
                                    f"GPU fence watchdog ({fence_failure}) on world {side!r} "
                                    f"frame {frame_id}: {exc}"
                                ),
                                is_timeout=True,
                            )
                            continue
                        if not accepted:
                            continue
                        gpu_pending.pop(side, None)
                        gpu_deadlines.pop(side, None)
                        gpu_ready_slots[side] = (slot_val, fence_val)
                        bytes_rx_by_side[side] = 0
                        if depth_id is not None and self._accept_depth(side, msg):
                            self.depth_frames_rx[side] = self.depth_frames_rx.get(side, 0) + 1
                            shared_depth.add(side)
                        elif depth_id is None and side in (shared_depth_ids or {}) and depth_payload is not None:
                            self.shared_depth_worlds.discard(side)
                            self._warn_depth(side, "sent its depth inline, so its shared depth plane is no longer used")
                        color_payload = self._last_raw_frames.get(side)
                        if color_payload is None:
                            color_payload = bytes(expected_bytes)
                    else:
                        inline_meta = msg.get("inline_planes") or []
                        color_payload = None
                        for entry, payload in zip(inline_meta, planes):
                            plane_name = entry.get("plane")
                            if plane_name == "color" and color_payload is None:
                                if entry.get("format") != "RGB8":
                                    raise ProtocolError(
                                        ERR_FORMAT_UNSUPPORTED,
                                        f"Expected RGB8 inline color plane, got {entry.get('format')!r}",
                                    )
                                color_payload = payload
                        depth_payload = _extract_inline_depth(side, inline_meta, planes)
                        if color_payload is None:
                            if side in skip_sides:
                                actual_skipped_sides.add(side)
                                bytes_rx_by_side[side] = 0
                                color_payload = self._last_raw_frames.get(side)
                                if color_payload is None:
                                    color_payload = bytes(expected_bytes)
                            else:
                                raise ProtocolError(
                                    ERR_FORMAT_UNSUPPORTED,
                                    f"Color plane byte count mismatch from world {side!r}: got None, expected {expected_bytes}",
                                )
                        elif len(color_payload) != expected_bytes:
                            raise ProtocolError(
                                ERR_FORMAT_UNSUPPORTED,
                                f"Color plane byte count mismatch from world {side!r}: got {len(color_payload)}, expected {expected_bytes}",
                            )
                        else:
                            bytes_rx_by_side[side] = len(color_payload)
                            self._last_raw_frames[side] = color_payload

                    if depth_payload is not None:
                        bytes_rx_by_side[side] += len(depth_payload)
                    if depth_payload is not None and side not in shared_depth and self._accept_depth(side, msg):
                        self.depth_frames_rx[side] = self.depth_frames_rx.get(side, 0) + 1
                        depth_arr = np.frombuffer(depth_payload, dtype=np.float32).reshape(
                            self.height, self.width
                        )
                        if self._is_bottom_up(side):
                            depth_arr = depth_arr[::-1]  # A view: the compositor reads it once anyway.
                        depth_frames[side] = depth_arr

                    hud = hud_values(msg)
                    if hud is not None:
                        self.hud_kv[side] = hud
                    adapter_tel[side] = telemetry_values(msg)

                    now_ns = time.perf_counter_ns()
                    if t_first is None:
                        t_first = now_ns
                        straggler_side = side
                    else:
                        t_second = now_ns
                        straggler_side = side
                    raw_frames[side] = color_payload
                    gpu_deadlines.pop(side, None)
                    sel.unregister(channel.sock)

                if len(raw_frames) == len(expected_sides):
                    break
                if progressed:
                    continue

                now_mono = time.monotonic()
                expired_gpu = [
                    side
                    for side, dl in list(gpu_deadlines.items())
                    if side not in raw_frames and now_mono >= dl
                ]
                if expired_gpu:
                    received = False
                    awaiting_rest = False
                    for gside in expired_gpu:
                        # The host may be the late one, so read what the peer already sent and let
                        # the loop above process it. Only a peer with nothing left to read is sealed.
                        in_grace = now_mono < transfer_limits.setdefault(
                            gside, now_mono + _REPLY_TRANSFER_GRACE_S
                        )
                        got = _recv_side(sel, gside)
                        if got is None:
                            continue
                        partial = self.channels[gside].decoder.mid_frame
                        if got > 0 and (in_grace or late_reads_left[gside] > 0):
                            # Even past the grace these bytes may complete the reply: decode first.
                            late_reads_left[gside] -= not in_grace
                            received = True
                            continue
                        if partial and in_grace:
                            awaiting_rest = True
                            continue
                        elapsed_ms = (time.monotonic() - dispatched_at) * 1000.0
                        _fallback_gpu_side(
                            sel,
                            gside,
                            reason=(
                                f"GPU frame_resp watchdog timeout on world {gside!r} "
                                f"frame {self.serial}: "
                                f"{'reply incomplete' if partial else 'no reply'} "
                                f"{elapsed_ms:.1f} ms after dispatch "
                                f"(budget {self.gpu_watchdog_timeout_ms:.0f} ms)"
                            ),
                            is_timeout=True,
                        )
                    if awaiting_rest and not received:
                        # Wake as soon as the sender refills the socket.
                        _read_ready(sel.select(timeout=_TRANSFER_POLL_S))
                    continue

                rem = deadline - now_mono
                active_gpu_rems = [
                    dl - now_mono
                    for s, dl in gpu_deadlines.items()
                    if s not in raw_frames
                ]
                if active_gpu_rems:
                    rem = min(rem, max(0.0, min(active_gpu_rems)))
                if rem <= 0:
                    late = [s for s in self.channels if s not in raw_frames]
                    exc = PeerTimeout(
                        ERR_FRAME_TIMEOUT,
                        f"Timed out after {timeout_s:g} s waiting for frame {self.serial} from {', '.join(late)}",
                    )
                    for side in late:
                        self.channels[side].send_error(exc)
                    raise exc
                events = sel.select(timeout=min(0.05 if active_gpu_rems else 0.25, rem))
                if not events:
                    # A quarantined peer exits normally once its channel is closed. A GPU peer that
                    # already delivered this frame is sealed on the next one if it has died since.
                    delivered = {s for s in self._gpu_surfaces if s in raw_frames}
                    dead = self.supervisor.check_alive(
                        ignore={self._index(s) for s in self._quarantined_sides | delivered}
                    )
                    if dead is not None:
                        idx, rc = dead
                        dead_side = self.world_ids[idx]
                        if _sealable(dead_side):
                            gpu_deadlines.pop(dead_side, None)
                            _fallback_gpu_side(
                                sel,
                                dead_side,
                                reason=f"GPU adapter '{dead_side}' crashed mid-frame (rc={rc})",
                            )
                            continue
                        raise AdapterFailure(
                            f"Adapter '{dead_side}' crashed mid-session (rc={rc})"
                            + self.supervisor.log_excerpt(dead_side)
                        )
                    continue
                _read_ready(events)
        except PeerTimeout:
            raise
        except ProtocolError as exc:
            # Raised while ``side``'s message was read. Say why before the session closes the connection.
            if side in self.channels:
                self.channels[side].send_error(exc)
            raise
        finally:
            sel.close()

        self._last_skipped_sides = actual_skipped_sides
        self._last_gpu_ready_slots = gpu_ready_slots
        self._last_shared_depth = shared_depth
        t_first_ns = t_first if t_first is not None else t_start
        t_second_ns = t_second if t_second is not None else t_first_ns
        host_wait_first_ms = (t_first_ns - t_start) / 1e6
        host_wait_second_ms = (t_second_ns - t_first_ns) / 1e6
        straggler_id = straggler_side
        bytes_rx_total = sum(bytes_rx_by_side.values())
        return (
            raw_frames,
            depth_frames,
            adapter_tel,
            host_wait_first_ms,
            host_wait_second_ms,
            straggler_id,
            bytes_rx_total,
        )

    def frame(
        self,
        p: Player,
        t: float,
        oblique_clip_planes: dict[str, list[float]] | None = None,
    ) -> Any:
        """Draw one frame for ``p``. ``oblique_clip_planes`` overrides the clip plane of single worlds."""
        p = self._adopt(p)
        validated_clip_planes: dict[str, list[float]] = self._world_map()
        if oblique_clip_planes is not None:
            for side_key, raw_plane in oblique_clip_planes.items():
                if raw_plane is None:
                    continue
                if isinstance(raw_plane, (str, bytes, bytearray)):
                    raise ValueError(
                        f"Expected 4-float oblique clip plane for world {side_key!r}, got {raw_plane!r}"
                    )
                try:
                    items = list(raw_plane)
                except TypeError as exc:
                    raise ValueError(
                        f"Expected 4-float oblique clip plane for world {side_key!r}, got {raw_plane!r}"
                    ) from exc
                if len(items) != 4:
                    raise ValueError(
                        f"Expected 4-float oblique clip plane for world {side_key!r}, got {len(items)} values"
                    )
                coeffs: list[float] = []
                for val in items:
                    if isinstance(val, bool):
                        raise ValueError(
                            f"Invalid oblique clip plane coefficient for world {side_key!r}: {val!r}"
                        )
                    fval = float(val)
                    if not math.isfinite(fval):
                        raise ValueError(
                            f"Non-finite oblique clip plane coefficient for world {side_key!r}: {val!r}"
                        )
                    coeffs.append(fval)
                nx, ny, nz, _ = coeffs
                if nx * nx + ny * ny + nz * nz <= 1e-12:
                    raise ValueError(
                        f"Degenerate zero-normal oblique clip plane for world {side_key!r}: {coeffs!r}"
                    )
                validated_clip_planes[side_key] = coeffs

        t_frame_start = time.perf_counter_ns()
        self.serial += 1
        dt_s = 0.0 if self._last_sim_t is None else max(0.0, t - self._last_sim_t)
        self._last_sim_t = t

        skip_hidden = False
        if self.skip_hidden_render:
            aperture_est = self.compositor.projector.count_aperture(door_view(p))
            skip_hidden = aperture_est == 0

        t_before_release_wait = time.perf_counter_ns()
        self._await_release_fences()
        release_wait_ms = (time.perf_counter_ns() - t_before_release_wait) / 1e6
        self._collect_barcode_checks()
        depth_frames: dict[str, np.ndarray] = {}
        pending_gpu_slots: dict[str, int] = {}
        shared_depth_ids: dict[str, str] = {}
        self._last_shared_depth = set()
        if self.protocol == "v0.1":
            if p.pitch != 0.0 or p.y != EYE_HEIGHT_M:
                # v0.1 cannot send pitch or height, so the doorway must be drawn without them too.
                p = Player(p.x, p.z, p.yaw, link=self.link, world_id=p.world_id)
            self._last_skipped_sides = set()
            self._last_gpu_ready_slots = {}
            for side, sbuf in self.links.items():
                req = dict(id=self.serial, t=t, **p.view(side))
                if self.telemetry:
                    req["telemetry"] = True
                sbuf.send_all((json.dumps(req) + "\n").encode("utf-8"))
            t_after_dispatch = time.perf_counter_ns()
            raw_frames, adapter_tel, wait_first_ms, wait_second_ms, straggler_id = (
                self._receive_all_frames_v01()
            )
            bytes_rx_total = sum(len(b) for b in raw_frames.values())
        else:
            expected_skip_sides: set[str] = set()
            for side in list(self.channels.keys()):
                if side in self._quarantined_sides:
                    continue
                channel = self.channels[side]
                cam = p.camera_in(side)
                active = side == p.world_id
                skip_this_side = bool(skip_hidden and not active)
                if skip_this_side:
                    expected_skip_sides.add(side)
                req = {
                    "type": "frame_req",
                    "frame_id": self.serial,
                    "sim_time_s": t,
                    "dt_s": dt_s,
                    "active": active,
                    "skip_render": skip_this_side,
                    "camera": cam.to_wire(_FOV_Y_DEG),
                }
                surf_info = self._gpu_surfaces.get(side)
                slot_idx: int | None = None
                if surf_info is not None and not surf_info.get("quarantined") and not skip_this_side:
                    slot_idx = surf_info["channel"].begin_frame(self.serial)
                    req["surface_id"] = surf_info["surface_id"]
                    req["surface_slot"] = slot_idx
                    pending_gpu_slots[side] = slot_idx
                # Occlusion only compares the active world's own depth with the doorway plane, so
                # the world behind the doorway does not have to send any.
                if active and side in self.depth_worlds:
                    req["request_depth"] = True
                    if slot_idx is not None and side in self.shared_depth_worlds:
                        # Into this slot of the depth plane instead of inline.
                        shared_depth_ids[side] = surf_info["depth"]["surface_id"]
                        req["depth_surface_id"] = shared_depth_ids[side]
                # A plane belongs to this one request: without the field the adapter must not clip, so a
                # crossing cannot leave a plane behind.
                clip_plane = validated_clip_planes.get(side)
                if clip_plane is None and not skip_this_side:
                    clip_plane = self._exit_clip_plane(p, cam)
                if clip_plane is not None:
                    req["oblique_clip_plane"] = clip_plane
                    self.clip_frames_tx[side] = self.clip_frames_tx.get(side, 0) + 1
                if self.telemetry:
                    req["telemetry"] = True
                if self.debug_barcode:
                    req["debug_barcode"] = True
                try:
                    channel.send_frame(req)
                except OSError as exc:
                    if surf_info is not None:
                        pending_gpu_slots.pop(side, None)
                        self._teardown_gpu_surface(
                            side,
                            quarantine_slot=slot_idx,
                            reason=f"GPU frame_req send failed on world {side!r}: {exc}",
                        )
                        popped = self.channels.pop(side, None)
                        if popped is not None:
                            popped.close()
                        continue
                    raise
            t_after_dispatch = time.perf_counter_ns()
            (
                raw_frames,
                depth_frames,
                adapter_tel,
                wait_first_ms,
                wait_second_ms,
                straggler_id,
                bytes_rx_total,
            ) = self._receive_all_frames_v02(
                expected_skip_sides=expected_skip_sides,
                pending_gpu_slots=pending_gpu_slots,
                shared_depth_ids=shared_depth_ids,
            )
        t_after_recv = time.perf_counter_ns()

        gpu_ready_slots = dict(self._last_gpu_ready_slots) if self.protocol != "v0.1" else {}
        images: dict[str, Any] = {}
        bottom_up_by_side: dict[str, bool] = {}
        barcode_this_frame: dict[str, dict[str, Any]] = self._world_map()
        for side, raw in raw_frames.items():
            bottom_up = self._is_bottom_up(side)
            bottom_up_by_side[side] = bottom_up
            if (
                self.debug_barcode
                and self.protocol in ("v0.2", "v1.0")
                and side not in self._last_skipped_sides
                and side not in gpu_ready_slots
                and side not in self._quarantined_sides
            ):
                arr = np.frombuffer(raw, np.uint8).reshape(self.height, self.width, 3)
                if bottom_up:
                    arr = arr[::-1]
                res = verify_frame_barcode(arr, self.serial)
                self._count_barcode(side, res)
                barcode_this_frame[side] = res
                if self.presenter is not None:
                    ids = [res["top_id"], res["bottom_id"]]
                    self._barcode_results.append(
                        {"frame_id": self.serial, "side": self._index(side), "source": "inline", "ids": ids,
                         "missed": False, "tearing": res["tearing"], "stale": res["stale"]}
                    )
            if side not in gpu_ready_slots:
                images[side] = self.compositor.normalize_buffer(raw, bottom_up=bottom_up)
        t_after_flip = time.perf_counter_ns()

        z_local_m = depth_frames.get(p.world_id)
        z_far_m = self.projection.far_m if self.projection is not None else None
        depth_is_shared = p.world_id in self._last_shared_depth
        if self.capture_depth:
            self.captured_depth = None if z_local_m is None else z_local_m.copy()
        if z_local_m is not None:
            # The shader treats the background like this function does, without a pass over the array here.
            if not isinstance(self.compositor, GpuShaderCompositor):
                z_local_m = depth_without_background(z_local_m, z_far_m)
        asked = p.world_id in self.depth_worlds and p.world_id not in self._quarantined_sides
        if asked:
            how = "shared" if depth_is_shared else "none" if z_local_m is None else "inline"
            self.depth_answers[p.world_id, how] += 1
        if asked and how == "none":
            self._warn_depth(p.world_id, "advertises depth but sent none when asked")
        if gpu_ready_slots and isinstance(self.compositor, GpuShaderCompositor):
            ext_tex_ids: dict[str, int] = {}
            z_local_tex: int | None = None
            release_plan: list[tuple[str, int, int]] = []
            with self.compositor._ctx:
                for side, (slot_idx, write_fence) in gpu_ready_slots.items():
                    surf_info = self._gpu_surfaces[side]
                    gl_ring = surf_info["gl_ring"]
                    gl_ring.wait_slot(slot_idx, write_fence)
                    ext_tex_ids[side] = int(gl_ring.textures[slot_idx])
                    if side == p.world_id and depth_is_shared:
                        z_local_tex = int(gl_ring.depth.textures[slot_idx])
                        if self.capture_depth:
                            # Before the release: from then on the slot belongs to the adapter.
                            depth = self.compositor.read_fbo_depth(gl_ring.depth.fbos[slot_idx])
                            self.captured_depth = depth[::-1] if bottom_up_by_side[side] else depth
                    if (
                        self.debug_barcode
                        and self.presenter is None
                        and side not in self._last_skipped_sides
                    ):
                        arr = self.compositor.read_fbo_rgb(gl_ring.fbos[slot_idx])
                        if bottom_up_by_side.get(side, False):
                            arr = arr[::-1]
                        res = verify_frame_barcode(arr, self.serial)
                        self._count_barcode(side, res)
                        barcode_this_frame[side] = res
                probe = self._start_barcode_probe(ext_tex_ids)
                out = self.compositor.composite_external_gl_textures(
                    ext_tex_ids,
                    p,
                    bottom_up_by_side=bottom_up_by_side,
                    cpu_images=images if images else None,
                    z_local_m=z_local_m,
                    z_local_tex=z_local_tex,
                    z_far_m=z_far_m,
                )
                comp_stats = dict(self.compositor.last_stats)
                if probe is not None:
                    probe.after_sampling()
                # Immediately signal F_read and send slot_release without CPU-waiting on compositor completion.
                for side, (slot_idx, write_fence) in gpu_ready_slots.items():
                    surf_info = self._gpu_surfaces[side]
                    release_fence = max(int(surf_info["last_fence_value"]), int(write_fence)) + 1
                    surf_info["last_fence_value"] = release_fence
                    surf_info["gl_ring"].signal_slot_and_flush(slot_idx, release_fence)
                    release_plan.append((side, slot_idx, release_fence))
                if probe is not None:
                    self.barcode_stats["gpu_unfinished"] += probe.newest_unfinished()
            for side, slot_idx, release_fence in release_plan:
                surf_info = self._gpu_surfaces[side]
                rel_msg = surf_info["channel"].release_slot(slot_idx, release_fence)
                ch = self.channels.get(side)
                if ch is not None:
                    try:
                        ch.send_frame(rel_msg, timeout_s=1.0)
                    except Exception as exc:
                        self._teardown_gpu_surface(
                            side,
                            reason=f"slot_release send failed on world {side!r}: {exc}",
                        )
                        popped = self.channels.pop(side, None)
                        if popped is not None:
                            popped.close()
        elif isinstance(self.compositor, GpuShaderCompositor):
            out, comp_stats = self.compositor.composite_with_stats(
                images,
                p,
                bottom_up_by_side=bottom_up_by_side,
                z_local_m=z_local_m,
                z_far_m=z_far_m,
            )
        else:
            out, comp_stats = self.compositor.composite(
                images,
                p,
                z_local_m=z_local_m,
            )
        t_after_composite = time.perf_counter_ns()

        surf = self.compositor.to_surface(out) if out is not None else None
        t_after_surf = time.perf_counter_ns()

        active_sides = (
            set(self.links)
            if self.protocol == "v0.1"
            else (set(self.channels) | set(self._quarantined_sides))
        )
        adapter_telemetry: dict[str, dict[str, float]] = {}
        max_adapter_ms = 0.0
        for side in (w for w in self.world_ids if w in active_sides):
            tel = adapter_tel.get(side, {})
            entry = {
                "render_ms": tel.get("render_us", 0) / 1000.0,
                "readback_ms": tel.get("readback_us", 0) / 1000.0,
                "convert_ms": tel.get("convert_us", 0) / 1000.0,
                "ipc_send_ms": tel.get("ipc_send_us", 0) / 1000.0,
            }
            adapter_telemetry[side] = entry
            total = sum(entry.values())
            if total > max_adapter_ms:
                max_adapter_ms = total
            if "frames_drawn" in tel:  # optional: frames the engine has drawn so far (ADR-022)
                entry["frames_drawn"] = tel["frames_drawn"]
        total_wait_ms = wait_first_ms + wait_second_ms

        self.last_metrics = {
            "frame_id": self.serial,
            "world_id": p.world_id,
            "portal_id": p.portal.portal_id,
            "link_id": self.link.link_id,
            # The world's position in the session, for tools and reports that number the worlds.
            "side": self._index(p.world_id),
            "aperture_px": comp_stats["aperture_px"],
            "aperture_frac": comp_stats["aperture_frac"],
            "release_wait_ms": release_wait_ms,
            "dispatch_ms": (t_after_dispatch - t_frame_start) / 1e6 - release_wait_ms,
            "adapter_telemetry": adapter_telemetry,
            "max_adapter_ms": max_adapter_ms,
            "host_wait_first_ms": wait_first_ms,
            "host_wait_second_ms": wait_second_ms,
            "ipc_overhead_ms": max(0.0, total_wait_ms - max_adapter_ms),
            "straggler_id": straggler_id,
            "bytes_rx_total": bytes_rx_total,
            "flip_ms": (t_after_flip - t_after_recv) / 1e6,
            "mask_ms": comp_stats["mask_ms"],
            "copy_blend_ms": comp_stats["copy_blend_ms"],
            "facade_trim_ms": comp_stats["facade_trim_ms"],
            "composite_ms": comp_stats.get("composite_ms", (t_after_composite - t_after_flip) / 1e6),
            "readback_ms": comp_stats.get("readback_ms", 0.0),
            "surf_ms": (t_after_surf - t_after_composite) / 1e6,
            "t_frame_start_ns": t_frame_start,
            "has_depth": bool(depth_frames) or depth_is_shared,
            # How the active world's depth came: "shared" (GPU only), "inline" or "" (none).
            "depth_transport": "shared" if depth_is_shared else "inline" if depth_frames else "",
            # False in a presented frame until present() finds that the GPU has counted: aperture_px is
            # then the doorway's without the objects in front of it.
            "aperture_exact": comp_stats.get("aperture_exact", True),
            "watchdog_timeouts": self.watchdog_timeouts,
            "fence_wait_ms": dict(self._last_fence_wait_ms),
        }
        if self.protocol != "v0.1":
            self.last_metrics["transports"] = {
                w: self.negotiated[w]["selected_transport"]
                for w in self.world_ids
                if w in self.negotiated
            }
            self.last_metrics["peer_states"] = {
                w: self.peer_states.get(w, "ACTIVE") for w in self.world_ids
            }
        if self.debug_barcode:
            self.last_metrics["barcode"] = barcode_this_frame
        return surf

    def close(self) -> None:
        for sbuf in self.links.values():
            sbuf.close()
        self.links.clear()
        for side, surf_info in list(self._gpu_surfaces.items()):
            ch = self.channels.get(side)
            if ch is not None and not surf_info.get("quarantined"):
                try:
                    ch.send_frame(
                        {"type": "surface_teardown", "surface_id": surf_info["surface_id"]},
                        timeout_s=0.5,
                    )
                except Exception:
                    pass
            self._teardown_gpu_surface(side, mark_sealed=False)
        self._gpu_surfaces.clear()
        self._last_gpu_ready_slots.clear()
        self._quarantined_sides.clear()
        self._torndown_surface_ids.clear()
        self.peer_states.clear()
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
        self.depth_worlds.clear()
        self.shared_depth_worlds.clear()
        self._last_shared_depth.clear()
        self.clip_worlds.clear()
        self._last_raw_frames.clear()
        self._last_skipped_sides.clear()
        if self._barcode_probe is not None:
            with self.presenter.context:
                self._barcode_probe.close()
            self._barcode_probe = None
        close_comp = getattr(self.compositor, "close", None)
        if callable(close_comp):
            close_comp()
        self.supervisor.close()
