"""Modular host Session supporting legacy v0.1 NDJSON and v0.2/v1.0 framed protocols."""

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
from pathlib import Path
from typing import Any, Callable

import numpy as np

from relay.compositor.gpu_compositor import GpuShaderCompositor
from relay.compositor.registry import (
    GPU_WIN32_TRANSPORT,
    registered_compositor_transports,
    select_compositor,
)
from relay.portal.geometry import H, W, Player, count_aperture_pixels
from relay.session.handshake import apply_gpu_args, negotiate_hello, resolve_adapter_command
from relay.session.supervision import ProcessSupervisor, SocketBuffer
from relay.transport.barcode import (
    MIN_BARCODE_HEIGHT,
    MIN_BARCODE_WIDTH,
    verify_frame_barcode,
)
from relay.transport.framing import (
    ERR_FORMAT_UNSUPPORTED,
    ERR_HANDLE_IMPORT,
    FrameChannel,
    ProtocolError,
)
from relay.transport.gpu_win32 import query_dxgi_primary_adapter_luid
from relay.transport.registry import CPU_TRANSPORT
from relay.transport.ring import DEFAULT_FRAME_TIMEOUT_MS

_REPO_ROOT = Path(__file__).resolve().parents[2]

# Longest the host polls one fence before re-checking that its producer is still alive.
_FENCE_POLL_SLICE_MS = 50.0
# After the frame budget, how long a reply that is already part-way through the socket may take to finish.
_REPLY_TRANSFER_GRACE_S = 0.1
# Longest single wait for more of such a reply before the grace is checked again.
_TRANSFER_POLL_S = 0.005
_RECV_CHUNK_BYTES = 262144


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
        gpu_ring_factory: Callable[[int, int, int], Any] | None = None,
        host_gl_ring_factory: Callable[[], Any] | None = None,
        gpu_watchdog_timeout_ms: float = DEFAULT_FRAME_TIMEOUT_MS,
        platform_name: str | None = None,
        presenter: Any = None,
    ) -> None:
        """Without a ``presenter``, ``frame`` returns the picture as a surface (the default).

        With one (see ``relay.compositor.present``) the picture stays on the GPU, ``frame`` returns
        None, ``present`` shows it and ``read_surface`` copies it back on demand. The presenter must
        outlive the session.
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
        self.protocol = protocol
        self.requested_transport = transport
        self.requested_compositor = compositor
        self.skip_hidden_render = bool(skip_hidden_render)
        self.host_adapter_luid = host_adapter_luid
        self.host_device_uuid = host_device_uuid
        self.request_depth = bool(request_depth)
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
        self.links: dict[int, SocketBuffer] = {}
        self.channels: dict[int, FrameChannel] = {}
        self.negotiated: dict[int, dict[str, Any]] = {}
        self.hud_kv: dict[int, dict[str, Any]] = {}
        self._gpu_surfaces: dict[int, dict[str, Any]] = {}
        self._last_gpu_ready_slots: dict[int, tuple[int, int]] = {}
        self._quarantined_sides: set[int] = set()
        self._torndown_surface_ids: dict[int, set[str]] = {}
        self.peer_states: dict[int, str] = {}
        self.watchdog_timeouts: int = 0
        self.last_watchdog_error: str = ""
        self._last_fence_wait_ms: dict[int, float] = {}
        self._last_raw_frames: dict[int, bytes] = {}
        self._last_skipped_sides: set[int] = set()
        self.barcode_stats: dict[str, Any] = {
            "checked_frames": 0,
            "tearing_frames": 0,
            "stale_frames": 0,
            "last_results": {},
            # Presented sessions only: checks without a result, and frames that the GPU had not
            # finished when the host moved on.
            "missed_frames": 0,
            "gpu_unfinished": 0,
        }
        self._barcode_probe: Any = None
        self._barcode_results: deque[dict[str, Any]] = deque(maxlen=4096)
        self.serial = 0
        self.scores = [0] * len(self.adapters)
        self.last_metrics: dict[str, Any] = {}
        self._last_sim_t: float | None = None

    def _is_bottom_up(self, side: int) -> bool:
        if self.protocol in ("v0.2", "v1.0") and side in self.negotiated:
            origin = self.negotiated[side]["selected_features"].get("origin")
            if origin in ("top_left", "bottom_left"):
                return origin == "bottom_left"
        return bool(self.adapters[side].get("bottom_up", False))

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
        side: int,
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
        try:
            surf_info["d3d_ring"].close()
        except Exception:
            pass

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
                reason=f"host GPU did not release the last frame of side {side} in time",
            )
            popped = self.channels.pop(side, None)
            if popped is not None:
                popped.close()

    def _count_barcode(self, side: int, res: dict[str, Any]) -> None:
        self.barcode_stats["checked_frames"] += 1
        self.barcode_stats["tearing_frames"] += bool(res["tearing"])
        self.barcode_stats["stale_frames"] += bool(res["stale"])
        self.barcode_stats["last_results"][side] = res

    def _start_barcode_probe(self, textures: dict[int, int]) -> Any:
        """In a presented barcode session, queue the check of this frame's shared source textures."""
        checked = {s: tex for s, tex in textures.items() if s not in self._last_skipped_sides}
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
                names = [a["id"] for a in self.adapters]
                allowed_ids = set(names)
                connected_ids: set[str] = set()

                def _connected_count() -> int:
                    return len(self.links) if self.protocol == "v0.1" else len(self.channels)

                while _connected_count() < len(self.adapters):
                    dead = self.supervisor.check_alive()
                    if dead is not None:
                        idx, rc = dead
                        raise RuntimeError(
                            f"Adapter '{self.adapters[idx]['id']}' exited early during launch with code {rc}"
                        )
                    if time.monotonic() > deadline:
                        raise TimeoutError(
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
                            or names.index(hello[0]) in self.links
                        ):
                            sbuf.close()
                            continue
                        side = names.index(hello[0])
                        self.links[side] = sbuf
                    else:
                        channel = FrameChannel(sbuf)
                        try:
                            msg, _ = channel.recv_frame(timeout_s=5.0)
                        except ProtocolError as exc:
                            try:
                                channel.send_frame(
                                    {
                                        "type": "error",
                                        "code": exc.code,
                                        "fatal": True,
                                        "detail": exc.detail,
                                    },
                                    timeout_s=1.0,
                                )
                            except Exception:
                                pass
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

                        side = names.index(adapter_id)
                        if gpu_surface_pending is not None and child_surface_init is not None:
                            surface_id = gpu_surface_pending["surface_id"]
                            try:
                                channel.send_frame(child_surface_init, timeout_s=5.0)
                                ack_deadline = time.monotonic() + 5.0
                                surface_ack: dict[str, Any] | None = None
                                while surface_ack is None:
                                    dead = self.supervisor.check_alive()
                                    if dead is not None:
                                        dead_idx, dead_rc = dead
                                        raise RuntimeError(
                                            f"Adapter '{self.adapters[dead_idx]['id']}' exited while "
                                            f"awaiting surface_ack (rc={dead_rc})"
                                        )
                                    rem = ack_deadline - time.monotonic()
                                    if rem <= 0:
                                        raise TimeoutError(
                                            f"Timed out waiting for surface_ack on {surface_id!r}"
                                        )
                                    try:
                                        resp_msg, _ = channel.recv_frame(timeout_s=min(0.25, rem))
                                    except TimeoutError:
                                        continue
                                    if resp_msg.get("type") == "heartbeat":
                                        channel.send_frame(
                                            {
                                                "type": "heartbeat_ack",
                                                "seq": resp_msg.get("seq", 0),
                                                "monotonic_ms": int(time.monotonic() * 1000),
                                            },
                                            timeout_s=1.0,
                                        )
                                        continue
                                    surface_ack = resp_msg
                                if (
                                    surface_ack.get("type") != "surface_ack"
                                    or surface_ack.get("surface_id") != surface_id
                                    or surface_ack.get("ok") is not True
                                ):
                                    err_detail = surface_ack.get("error", surface_ack)
                                    raise RuntimeError(
                                        f"surface_ack failed for {surface_id!r}: {err_detail}"
                                    )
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
                                    ack["detail"] = str(exc)
                                else:
                                    channel.close()
                                    raise RuntimeError(
                                        f"GPU surface_ack failed for adapter {adapter_id!r}: {exc}"
                                    ) from exc
                            else:
                                self._gpu_surfaces[side] = gpu_surface_pending

                        connected_ids.add(adapter_id)
                        self.channels[side] = channel
                        self.negotiated[side] = ack
                        self.peer_states[side] = "ACTIVE"
        except BaseException:
            self.close()
            raise

    def _receive_all_frames_v01(
        self,
        timeout_s: float = 10.0,
    ) -> tuple[dict[int, bytes], dict[int, dict[str, int]], float, float, str]:
        expected_bytes = self.width * self.height * 3
        pending: dict[int, dict[str, Any]] = {
            side: {"header_done": False, "size": expected_bytes, "telemetry": {}}
            for side in self.links
        }
        raw_frames: dict[int, bytes] = {}
        adapter_tel: dict[int, dict[str, int]] = {}
        t_start = time.perf_counter_ns()
        t_first: int | None = None
        t_second: int | None = None
        straggler_side = 0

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
                                raise ValueError(f"Invalid header from side {side}: {line!r}")
                            seq, score, size = int(parts[0]), int(parts[1]), int(parts[2])
                            if seq != self.serial or size != expected_bytes:
                                raise ValueError(
                                    f"Header mismatch from side {side}: {line!r} "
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
                        raise RuntimeError(
                            f"Adapter '{self.adapters[idx]['id']}' crashed mid-session (rc={rc})"
                        )
                    continue
                for key, _ in events:
                    side = key.data
                    try:
                        n = self.links[side].recv_some(262144)
                    except (BlockingIOError, InterruptedError):
                        continue
                    if n == 0:
                        raise RuntimeError(f"Adapter {side} ({self.adapters[side]['id']}) disconnected")
        finally:
            sel.close()

        t_first_ns = t_first if t_first is not None else t_start
        t_second_ns = t_second if t_second is not None else t_first_ns
        host_wait_first_ms = (t_first_ns - t_start) / 1e6
        host_wait_second_ms = (t_second_ns - t_first_ns) / 1e6
        straggler_id = self.adapters[straggler_side]["id"]
        return raw_frames, adapter_tel, host_wait_first_ms, host_wait_second_ms, straggler_id

    def _producer_gone(self, side: int) -> bool:
        """Non-blocking check that a GPU producer's process ended or its socket closed."""
        if self.supervisor.has_exited(side):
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

    def _await_producer_fence(self, side: int, fence_value: int, deadline: float) -> str:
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
        expected_skip_sides: set[int] | None = None,
        pending_gpu_slots: dict[int, int] | None = None,
    ) -> tuple[
        dict[int, bytes],
        dict[int, np.ndarray],
        dict[int, dict[str, int]],
        float,
        float,
        str,
        int,
    ]:
        expected_bytes = self.width * self.height * 3
        expected_depth_bytes = self.width * self.height * 4
        skip_sides = expected_skip_sides if expected_skip_sides is not None else set()
        gpu_pending = pending_gpu_slots if pending_gpu_slots is not None else {}
        actual_skipped_sides: set[int] = set()
        gpu_ready_slots: dict[int, tuple[int, int]] = {}
        raw_frames: dict[int, bytes] = {}
        depth_frames: dict[int, np.ndarray] = {}
        bytes_rx_by_side: dict[int, int] = {}
        adapter_tel: dict[int, dict[str, int]] = {}
        t_start = time.perf_counter_ns()
        t_first: int | None = None
        t_second: int | None = None
        straggler_side = 0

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
        transfer_limits: dict[int, float] = {}
        # Reads that a reply already in the socket can need after its grace has run out: enough for
        # the largest reply, plus a few short reads. This keeps the overrun bounded.
        late_reads_left = dict.fromkeys(
            gpu_deadlines, 4 + (expected_bytes + expected_depth_bytes) // _RECV_CHUNK_BYTES
        )
        self._last_fence_wait_ms = {}

        def _sealable(rside: int) -> bool:
            """True for a peer on the GPU path, including one skipped this frame, which has no slot."""
            return rside in gpu_pending or (
                rside in self._gpu_surfaces and rside not in self._quarantined_sides
            )

        def _fallback_gpu_side(
            sel_obj: selectors.BaseSelector,
            fside: int,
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

        def _recv_side(sel_obj: selectors.BaseSelector, rside: int) -> int | None:
            """Read once without blocking. Returns bytes read (0: none waiting), None if ``rside`` was sealed."""
            aid = self.adapters[rside]["id"]
            try:
                n = self.channels[rside].recv_some(_RECV_CHUNK_BYTES)
            except (BlockingIOError, InterruptedError):
                return 0
            except OSError as exc:
                if not _sealable(rside):
                    raise
                reason = f"GPU adapter side {rside} ({aid}) socket error mid-frame: {exc}"
            else:
                if n > 0:
                    return n
                if not _sealable(rside):
                    raise RuntimeError(f"Adapter {rside} ({aid}) disconnected")
                reason = f"GPU adapter side {rside} ({aid}) disconnected mid-frame"
            _fallback_gpu_side(sel_obj, rside, reason=reason)
            return None

        def _read_ready(ready: list[tuple[selectors.SelectorKey, int]]) -> None:
            for key, _ in ready:
                if key.data not in raw_frames and key.data in self.channels:
                    _recv_side(sel, key.data)

        def _extract_inline_depth(
            side: int,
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
                            f"Depth plane byte count mismatch from side {side}: "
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
                        channel.send_frame(
                            {
                                "type": "heartbeat_ack",
                                "seq": msg.get("seq", 0),
                                "monotonic_ms": int(time.monotonic() * 1000),
                            },
                            timeout_s=1.0,
                        )
                        continue
                    if mtype == "error":
                        if side in gpu_pending:
                            _fallback_gpu_side(
                                sel,
                                side,
                                reason=f"Adapter side {side} reported error: {msg.get('detail')}",
                            )
                            continue
                        raise ProtocolError(
                            int(msg.get("code", ERR_FORMAT_UNSUPPORTED)),
                            str(msg.get("detail", "Adapter reported error")),
                        )
                    if mtype == "surface_ack":
                        ack_sid = str(msg.get("surface_id", ""))
                        if ack_sid and ack_sid in self._torndown_surface_ids.get(side, set()):
                            continue
                    if mtype != "frame_resp":
                        raise ProtocolError(
                            ERR_FORMAT_UNSUPPORTED,
                            f"Unexpected message type {mtype!r} from side {side}",
                        )
                    frame_id = msg.get("frame_id")
                    if isinstance(frame_id, bool) or not isinstance(frame_id, int):
                        raise ProtocolError(
                            ERR_FORMAT_UNSUPPORTED,
                            f"Invalid frame_id {frame_id!r} from side {side}",
                        )
                    if frame_id < self.serial:
                        # Drop stale/late replies per Section 4.4.
                        continue
                    if frame_id > self.serial:
                        raise ValueError(
                            f"Future frame_id {frame_id} from side {side} (expected {self.serial})"
                        )
                    status = msg.get("status", "ok")
                    depth_payload: bytes | None = None
                    if status == "skipped":
                        if side not in skip_sides:
                            raise RuntimeError(
                                f"Adapter side {side} returned status 'skipped' when skip_render was False"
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
                                reason=f"Adapter side {side} returned status {status!r}",
                            )
                            continue
                        raise RuntimeError(f"Adapter side {side} returned status {status!r}")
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
                                f"Invalid surface_slot {slot_val!r} from side {side}",
                            )
                        if slot_val != gpu_pending[side]:
                            raise ProtocolError(
                                ERR_FORMAT_UNSUPPORTED,
                                f"surface_slot mismatch from side {side}: "
                                f"got {slot_val}, expected {gpu_pending[side]}",
                            )
                        if (
                            isinstance(fence_val, bool)
                            or not isinstance(fence_val, int)
                            or fence_val < 0
                        ):
                            raise ProtocolError(
                                ERR_FORMAT_UNSUPPORTED,
                                f"Invalid fence_value {fence_val!r} from side {side}",
                            )
                        msg_surface_id = msg.get("surface_id")
                        if msg_surface_id is not None and str(msg_surface_id) != surf_info["surface_id"]:
                            raise ProtocolError(
                                ERR_FORMAT_UNSUPPORTED,
                                f"surface_id mismatch from side {side}: "
                                f"got {msg_surface_id!r}, expected {surf_info['surface_id']!r}",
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
                                    f"GPU fence watchdog ({fence_failure}) on side {side} "
                                    f"({self.adapters[side]['id']}) frame {frame_id}: {exc}"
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
                                    f"Color plane byte count mismatch from side {side}: got None, expected {expected_bytes}",
                                )
                        elif len(color_payload) != expected_bytes:
                            raise ProtocolError(
                                ERR_FORMAT_UNSUPPORTED,
                                f"Color plane byte count mismatch from side {side}: got {len(color_payload)}, expected {expected_bytes}",
                            )
                        else:
                            bytes_rx_by_side[side] = len(color_payload)
                            self._last_raw_frames[side] = color_payload

                    if depth_payload is not None:
                        bytes_rx_by_side[side] += len(depth_payload)
                        depth_arr = np.frombuffer(depth_payload, dtype=np.float32).reshape(
                            self.height, self.width
                        )
                        if self._is_bottom_up(side):
                            depth_arr = depth_arr[::-1].copy()
                        depth_frames[side] = depth_arr

                    hud = msg.get("hud_kv")
                    if isinstance(hud, dict):
                        self.hud_kv[side] = dict(hud)
                    tel = msg.get("telemetry")
                    adapter_tel[side] = dict(tel) if isinstance(tel, dict) else {}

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
                                f"GPU frame_resp watchdog timeout on side {gside} "
                                f"({self.adapters[gside]['id']}) frame {self.serial}: "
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
                    raise TimeoutError(f"Timed out waiting for frame {self.serial} from adapters")
                events = sel.select(timeout=min(0.05 if active_gpu_rems else 0.25, rem))
                if not events:
                    # A quarantined peer exits normally once its channel is closed. A GPU peer that
                    # already delivered this frame is sealed on the next one if it has died since.
                    delivered = {s for s in self._gpu_surfaces if s in raw_frames}
                    dead = self.supervisor.check_alive(ignore=self._quarantined_sides | delivered)
                    if dead is not None:
                        idx, rc = dead
                        if _sealable(idx):
                            gpu_deadlines.pop(idx, None)
                            _fallback_gpu_side(
                                sel,
                                idx,
                                reason=(
                                    f"GPU adapter '{self.adapters[idx]['id']}' crashed mid-frame "
                                    f"(rc={rc})"
                                ),
                            )
                            continue
                        raise RuntimeError(
                            f"Adapter '{self.adapters[idx]['id']}' crashed mid-session (rc={rc})"
                        )
                    continue
                _read_ready(events)
        finally:
            sel.close()

        self._last_skipped_sides = actual_skipped_sides
        self._last_gpu_ready_slots = gpu_ready_slots
        t_first_ns = t_first if t_first is not None else t_start
        t_second_ns = t_second if t_second is not None else t_first_ns
        host_wait_first_ms = (t_first_ns - t_start) / 1e6
        host_wait_second_ms = (t_second_ns - t_first_ns) / 1e6
        straggler_id = self.adapters[straggler_side]["id"]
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
        oblique_clip_planes: dict[int, list[float]] | None = None,
    ) -> Any:
        validated_clip_planes: dict[int, list[float]] = {}
        if oblique_clip_planes is not None:
            for side_key, raw_plane in oblique_clip_planes.items():
                if raw_plane is None:
                    continue
                if isinstance(raw_plane, (str, bytes, bytearray)):
                    raise ValueError(
                        f"Expected 4-float oblique clip plane for side {side_key}, got {raw_plane!r}"
                    )
                try:
                    items = list(raw_plane)
                except TypeError as exc:
                    raise ValueError(
                        f"Expected 4-float oblique clip plane for side {side_key}, got {raw_plane!r}"
                    ) from exc
                if len(items) != 4:
                    raise ValueError(
                        f"Expected 4-float oblique clip plane for side {side_key}, got {len(items)} values"
                    )
                coeffs: list[float] = []
                for val in items:
                    if isinstance(val, bool):
                        raise ValueError(
                            f"Invalid oblique clip plane coefficient for side {side_key}: {val!r}"
                        )
                    fval = float(val)
                    if not math.isfinite(fval):
                        raise ValueError(
                            f"Non-finite oblique clip plane coefficient for side {side_key}: {val!r}"
                        )
                    coeffs.append(fval)
                nx, ny, nz, _ = coeffs
                if nx * nx + ny * ny + nz * nz <= 1e-12:
                    raise ValueError(
                        f"Degenerate zero-normal oblique clip plane for side {side_key}: {coeffs!r}"
                    )
                validated_clip_planes[side_key] = coeffs

        t_frame_start = time.perf_counter_ns()
        self.serial += 1
        dt_s = 0.0 if self._last_sim_t is None else max(0.0, t - self._last_sim_t)
        self._last_sim_t = t

        skip_hidden = False
        if self.skip_hidden_render:
            aperture_est = count_aperture_pixels(
                p,
                self.width,
                self.height,
                f=self.compositor.f,
                v=self.compositor.v,
            )
            skip_hidden = aperture_est == 0

        t_before_release_wait = time.perf_counter_ns()
        self._await_release_fences()
        release_wait_ms = (time.perf_counter_ns() - t_before_release_wait) / 1e6
        self._collect_barcode_checks()
        depth_frames: dict[int, np.ndarray] = {}
        pending_gpu_slots: dict[int, int] = {}
        if self.protocol == "v0.1":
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
            expected_skip_sides: set[int] = set()
            pitch = float(getattr(p, "pitch", 0.0))
            for side in list(self.channels.keys()):
                if side in self._quarantined_sides:
                    continue
                channel = self.channels[side]
                view = p.view(side)
                skip_this_side = bool(skip_hidden and not view["active"])
                if skip_this_side:
                    expected_skip_sides.add(side)
                req = {
                    "type": "frame_req",
                    "frame_id": self.serial,
                    "sim_time_s": t,
                    "dt_s": dt_s,
                    "active": bool(view["active"]),
                    "skip_render": skip_this_side,
                    "camera": {
                        "x": view["x"],
                        "y": 1.6,
                        "z": view["z"],
                        "yaw": view["yaw"],
                        "pitch": pitch,
                    },
                }
                surf_info = self._gpu_surfaces.get(side)
                slot_idx: int | None = None
                if surf_info is not None and not surf_info.get("quarantined") and not skip_this_side:
                    slot_idx = surf_info["channel"].begin_frame(self.serial)
                    req["surface_id"] = surf_info["surface_id"]
                    req["surface_slot"] = slot_idx
                    pending_gpu_slots[side] = slot_idx
                if self.request_depth:
                    req["request_depth"] = True
                if side in validated_clip_planes:
                    req["oblique_clip_plane"] = list(validated_clip_planes[side])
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
                            reason=f"GPU frame_req send failed on side {side}: {exc}",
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
            )
        t_after_recv = time.perf_counter_ns()

        gpu_ready_slots = dict(self._last_gpu_ready_slots) if self.protocol != "v0.1" else {}
        images: dict[int, Any] = {}
        bottom_up_by_side: dict[int, bool] = {}
        barcode_this_frame: dict[int, dict[str, Any]] = {}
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
                        {"frame_id": self.serial, "side": side, "source": "inline", "ids": ids,
                         "missed": False, "tearing": res["tearing"], "stale": res["stale"]}
                    )
            if side not in gpu_ready_slots:
                images[side] = self.compositor.normalize_buffer(raw, bottom_up=bottom_up)
        t_after_flip = time.perf_counter_ns()

        z_local_m = depth_frames.get(p.side)
        if gpu_ready_slots and isinstance(self.compositor, GpuShaderCompositor):
            ext_tex_ids: dict[int, int] = {}
            release_plan: list[tuple[int, int, int]] = []
            with self.compositor._ctx:
                for side, (slot_idx, write_fence) in gpu_ready_slots.items():
                    surf_info = self._gpu_surfaces[side]
                    gl_ring = surf_info["gl_ring"]
                    gl_ring.wait_slot(slot_idx, write_fence)
                    ext_tex_ids[side] = int(gl_ring.textures[slot_idx])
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
                            reason=f"slot_release send failed on side {side}: {exc}",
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
        for side in sorted(active_sides):
            aid = self.adapters[side]["id"]
            tel = adapter_tel.get(side, {})
            entry = {
                "render_ms": tel.get("render_us", 0) / 1000.0,
                "readback_ms": tel.get("readback_us", 0) / 1000.0,
                "convert_ms": tel.get("convert_us", 0) / 1000.0,
                "ipc_send_ms": tel.get("ipc_send_us", 0) / 1000.0,
            }
            adapter_telemetry[aid] = entry
            total = sum(entry.values())
            if total > max_adapter_ms:
                max_adapter_ms = total
            if "frames_drawn" in tel:  # optional: frames the engine has drawn so far (ADR-022)
                entry["frames_drawn"] = tel["frames_drawn"]
        total_wait_ms = wait_first_ms + wait_second_ms

        self.last_metrics = {
            "frame_id": self.serial,
            "side": p.side,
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
            "has_depth": bool(depth_frames),
            "watchdog_timeouts": self.watchdog_timeouts,
            "fence_wait_ms": {
                self.adapters[side]["id"]: ms for side, ms in self._last_fence_wait_ms.items()
            },
        }
        if self.protocol != "v0.1":
            self.last_metrics["transports"] = {
                self.adapters[s]["id"]: self.negotiated[s]["selected_transport"]
                for s in sorted(self.negotiated)
            }
            self.last_metrics["peer_states"] = {
                self.adapters[s]["id"]: self.peer_states.get(s, "ACTIVE")
                for s in range(len(self.adapters))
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
