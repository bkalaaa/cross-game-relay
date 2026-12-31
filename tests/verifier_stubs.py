"""Shared doubles for testing the Phase 2 hardware verification runners without a GPU."""

from __future__ import annotations

import importlib.util
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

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
            self._seal(0 if cls.terminated_pids[0] == 3100 else 1, "disconnected mid-frame")
            cls.frames_after_kill += 1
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
