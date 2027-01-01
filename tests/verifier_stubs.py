"""Shared doubles for testing the Phase 2 hardware verification runners without a GPU."""

from __future__ import annotations

import contextlib
import importlib.util
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def load_root_cli() -> Any:
    spec = importlib.util.spec_from_file_location("relay_root_cli_step2b_test", ROOT / "relay.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Like adapters.json: moon can always share textures, sun only when launched with its gpu_args.
STUB_ADAPTERS: list[dict[str, Any]] = [
    {
        "id": "sun",
        "gpu_args": {"windows": ["--rendering-driver", "d3d12"]},
        "gpu_requires_file": {"windows": "sun/bin/relay_godot_interop.dll"},
    },
    {"id": "moon"},
]


@contextlib.contextmanager
def fake_process_metrics(
    verify_mod: Any,
    *,
    handle_count: Callable[[int], int] = lambda _pid: 120,
    private_mb: Callable[[int], float] = lambda _pid: 200.0,
    vram_mb: Callable[[int], float | None] = lambda _pid: 50.0,
    trees: dict[int, list[int]] | None = None,
    terminated_pids: list[int] | None = None,
) -> Iterator[None]:
    """Replace the OS counters the gates read. ``vram_mb`` returning None means no GPU instance.

    ``terminated_pids`` collects the pids of killed process trees instead of killing them.
    The soak warmup is shortened to the benchmark's 50 frames so that one frame number is past both.
    """
    from tools import _verify_common as common

    pids = (os.getpid(), 1111, 2222, 3100, 3200, *(p for t in (trees or {}).values() for p in t))

    def _vram() -> dict[int, int]:
        values = {pid: vram_mb(pid) for pid in dict.fromkeys(pids)}
        return {pid: int(mb * common.MIB) for pid, mb in values.items() if mb is not None}

    def _terminate(root: int) -> tuple[list[int], int]:
        pids = (trees or {}).get(root, [root])
        if terminated_pids is not None:
            terminated_pids.extend(pids)
        return pids, time.perf_counter_ns()

    with (
        mock.patch.object(common, "SOAK_WARMUP_FRAMES", 50),
        mock.patch.object(common, "VRAM_RETRY_S", 0.0),
        mock.patch.object(common, "terminate_process_tree", side_effect=_terminate),
        mock.patch.object(common, "process_tree", side_effect=lambda pid: (trees or {}).get(pid, [pid])),
        mock.patch.object(common, "process_handle_count", side_effect=handle_count),
        mock.patch.object(
            common, "process_private_bytes", side_effect=lambda pid: int(private_mb(pid) * common.MIB)
        ),
        mock.patch.object(common, "dedicated_vram_by_pid", side_effect=_vram),
        mock.patch.object(verify_mod, "process_handle_count", side_effect=handle_count),
    ):
        yield


def grows_by(mb_per_read: float, start: float = 200.0) -> Callable[[], float]:
    """A counter that rises by ``mb_per_read`` on every read, like a per-frame leak."""
    value = start - mb_per_read

    def _read() -> float:
        nonlocal value
        value += mb_per_read
        return value

    return _read


class StubVerifySession:
    """Session double on a machine where every interop library is built.

    The host keeps returning frames after a peer is sealed.
    """

    # Test knobs (reset by the test harness): frame number at which `seal_side` is quarantined.
    seal_at_frame: int | None = None
    seal_side = 0
    raise_at_frame: int | None = None  # frame() raises instead, as after an adapter crash
    checks_per_frame = 2
    terminated_pids: list[int] = []
    frames_after_kill = 0
    frames_before_death = 0  # frames the killed adapter still delivers

    def __init__(
        self,
        width: int = 640,
        height: int = 360,
        transport: str = "auto",
        adapters: list[dict[str, Any]] | None = None,
        **_kwargs: Any,
    ) -> None:
        self.width = width
        self.height = height
        self.protocol = "v0.2"
        self.requested_compositor = "gpu"
        self.adapters = adapters or STUB_ADAPTERS
        self.world_ids = [cfg["id"] for cfg in self.adapters]
        self.negotiated = {
            side: {
                "selected_transport": (
                    "gpu_win32_nt"
                    if transport != "cpu" and (cfg["id"] == "moon" or "gpu_args" in cfg)
                    else "cpu_rgb8_tcp"
                )
            }
            for side, cfg in enumerate(self.adapters)
        }
        self.supervisor = SimpleNamespace(
            children=[SimpleNamespace(pid=3100), SimpleNamespace(pid=3200)]
        )
        self.peer_states = {0: "ACTIVE", 1: "ACTIVE"}
        self.last_watchdog_error = ""
        self.barcode_stats = {"checked_frames": 0, "tearing_frames": 0, "stale_frames": 0}
        self.serial = 0
        self.last_metrics: dict[str, Any] = {}

    def launch(self, godot: str = "") -> None:
        del godot

    def new_player(self, **pose: float) -> Any:
        from relay.portal.geometry import Player

        return Player(**pose)

    def _seal(self, side: int, reason: str) -> None:
        self.peer_states[side] = "SEALED_FALLBACK"
        self.last_watchdog_error = reason

    def frame(self, p: Any, _t: float) -> Any:
        import numpy as np
        import pygame as pg

        self.serial += 1
        cls = type(self)
        if cls.raise_at_frame is not None and self.serial == cls.raise_at_frame:
            raise RuntimeError("Adapter 'sun' crashed mid-session (rc=1)")
        if cls.seal_at_frame is not None and self.serial == cls.seal_at_frame:
            self._seal(cls.seal_side, "copy_texture_and_signal format mismatch: src=27 dst=28")
        if cls.terminated_pids:
            cls.frames_after_kill += 1
            if cls.frames_after_kill > cls.frames_before_death:
                self._seal(0 if cls.terminated_pids[0] == 3100 else 1, "disconnected mid-frame")
        self.barcode_stats["checked_frames"] += cls.checks_per_frame
        self.last_metrics = {
            "bytes_rx_total": 0,
            "t_frame_start_ns": time.perf_counter_ns(),
            "adapter_telemetry": {},
            "frame_id": self.serial,
            "side": p.side,
            "straggler_id": "sun",
            **dict.fromkeys(
                (
                    "aperture_px", "aperture_frac", "dispatch_ms", "host_wait_first_ms",
                    "host_wait_second_ms", "ipc_overhead_ms", "flip_ms", "mask_ms",
                    "copy_blend_ms", "facade_trim_ms", "surf_ms",
                ),
                0.0,
            ),
        }
        pixels = np.random.default_rng(0).integers(0, 255, (36, 64, 3), dtype=np.uint8)
        return pg.image.frombuffer(pixels.tobytes(), (64, 36), "RGB")

    def close(self) -> None:
        pass
