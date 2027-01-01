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
    handle_types: Callable[[int], dict[str, int]] = lambda _pid: {"Event": 100, "File": 20},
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
        mock.patch.object(common, "process_handle_types", side_effect=handle_types),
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


def follows(series: list[int]) -> Callable[[], int]:
    """A counter that reads ``series``, whose first value the soak also reads once to prime itself."""
    values = iter([series[0], *series])
    return lambda: next(values)


class StubPresenter:
    """Window double: counts frames and readbacks, and never opens anything."""

    size = (96, 54)
    swap_interval = 0
    opened: list[StubPresenter] = []

    def __init__(self, vsync: bool = False) -> None:
        self.vsync = vsync
        self.frames = 0
        self.readbacks = 0
        self.shown = False
        self.closed = False

    @classmethod
    def open(cls, mode: str, compositor: str, *, caption: str, vsync: bool) -> StubPresenter:
        assert (mode, compositor) == ("gpu", "gpu"), "a gate must not allow a fallback"
        cls.opened.append(cls(vsync))
        return cls.opened[-1]

    def show(self) -> None:
        self.shown = True

    def describe(self) -> str:
        return "stub window"

    def __enter__(self) -> StubPresenter:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.closed = True


def stub_label(text: str) -> Any:
    import pygame as pg

    surface = pg.Surface((4 + len(text) % 5, 4))
    surface.fill("#14203a")
    return surface


def stub_play(session: Any, frame_limit: int) -> None:
    from relay.portal.geometry import Player

    for _ in range(frame_limit):
        session.frame(Player(), 0.0)
        session.present()


class StubVerifySession:
    """Session double on a machine where every interop library is built.

    The host keeps returning frames after a peer is sealed.
    """

    # Test knobs (reset by the test harness): frame number at which `seal_side` is quarantined.
    seal_at_frame: int | None = None
    seal_side = 0
    raise_at_frame: int | None = None  # frame() raises instead, as after an adapter crash
    checks_per_frame = 2
    rejected_depth: set[str] = set()  # Worlds whose depth the host does not accept.
    silent_depth: set[str] = set()  # Worlds that agreed to share depth and then sent none.
    no_shared_depth: set[str] = set()  # Worlds whose adapter falls back to inline depth.
    terminated_pids: list[int] = []
    frames_after_kill = 0
    frames_before_death = 0  # frames the killed adapter still delivers
    readbacks_per_present = 0  # like a present path that still copies pixels to the CPU
    window_error = 0  # added to every pixel of the window, like a wrong scaling shader
    drop_present_at: int | None = None  # this frame never reaches the window
    # What happens to the check of `barcode_fault_frame`: tearing, stale, missed, absent, twice or
    # wrong_source.
    barcode_fault: str | None = None
    barcode_fault_frame = 12

    def __init__(
        self,
        width: int = 640,
        height: int = 360,
        transport: str = "auto",
        adapters: list[dict[str, Any]] | None = None,
        presenter: Any = None,
        request_depth: bool = False,
        shared_depth: bool = True,
        **_kwargs: Any,
    ) -> None:
        type(self).terminated_pids.clear()  # Every kill gate starts with living adapters.
        type(self).frames_after_kill = 0
        self.presenter = presenter
        self._readbacks = 0
        self.width = width
        self.height = height
        self.protocol = "v0.2"
        self.requested_compositor = "gpu"
        self.adapters = adapters or STUB_ADAPTERS
        self.world_ids = [cfg["id"] for cfg in self.adapters]
        self.depth_worlds: set[str] = (set(self.world_ids) if request_depth else set()) - type(self).rejected_depth
        offered = self.world_ids if request_depth and shared_depth and transport != "cpu" else []
        self.shared_depth_worlds: set[str] = set(offered) - type(self).no_shared_depth
        self.depth_answers: dict[tuple[str, str], int] = {(w, "shared"): 1 for w in self.shared_depth_worlds}
        self.depth_answers.update({(w, "none"): 1 for w in type(self).silent_depth})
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
        self.barcode_stats = {
            "checked_frames": 0, "tearing_frames": 0, "stale_frames": 0, "gpu_unfinished": 0,
        }
        self._barcode_results: list[dict[str, Any]] = []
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

    @property
    def readbacks(self) -> int:
        return self._readbacks + self.presenter.readbacks

    def read_surface(self) -> Any:
        self._readbacks += 1
        return self._surface()

    def present(self, labels: Any = (), *, wait_complete: bool = False, capture: bool = False) -> Any:
        import numpy as np
        import pygame as pg

        cls = type(self)
        if self.serial != cls.drop_present_at:
            self.presenter.frames += 1
        self.presenter.readbacks += cls.readbacks_per_present
        self.last_metrics.update(scale_ms=0.0, present_ms=0.0, gpu_wait_ms=0.5 if wait_complete else 0.0)
        if not capture:
            return None
        self.presenter.readbacks += 1
        window = pg.transform.scale(self._surface(), self.presenter.size)
        for pos, text in labels:
            window.blit(stub_label(text), pos)
        width, height = self.presenter.size
        shown = np.frombuffer(pg.image.tobytes(window, "RGB"), np.uint8).reshape(height, width, 3)
        return shown + np.uint8(cls.window_error)

    def frame(self, p: Any, _t: float) -> Any:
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
        self._queue_barcode_results()
        self.last_metrics = {
            "bytes_rx_total": 0,
            "t_frame_start_ns": time.perf_counter_ns(),
            "adapter_telemetry": {"sun": {"frames_drawn": 1 + self.serial}},
            "frame_id": self.serial,
            "side": p.side,
            "straggler_id": "sun",
            **dict.fromkeys(
                (
                    "aperture_px", "aperture_frac", "release_wait_ms", "dispatch_ms",
                    "host_wait_first_ms", "host_wait_second_ms", "ipc_overhead_ms", "flip_ms", "mask_ms",
                    "copy_blend_ms", "facade_trim_ms", "surf_ms", "composite_ms", "readback_ms",
                ),
                0.0,
            ),
        }
        return None if self.presenter is not None else self._surface()

    def _queue_barcode_results(self) -> None:
        cls = type(self)
        for side, info in self.negotiated.items():
            source = "inline" if info["selected_transport"] == "cpu_rgb8_tcp" else "gpu"
            fault = cls.barcode_fault if (self.serial, side) == (cls.barcode_fault_frame, 1) else None
            res = {
                "frame_id": self.serial, "side": side, "ids": [self.serial] * 4,
                "source": "other" if fault == "wrong_source" else source,
                **{key: fault == key for key in ("tearing", "stale", "missed")},
            }
            self._barcode_results += [res] * {"absent": 0, "twice": 2}.get(fault or "", 1)

    def take_barcode_results(self, *, finish: bool = False) -> list[dict[str, Any]]:
        # The newest frame's results come later, as from a GPU.
        ready = [r for r in self._barcode_results if finish or r["frame_id"] < self.serial]
        self._barcode_results = [r for r in self._barcode_results if r not in ready]
        return ready

    @staticmethod
    def _surface() -> Any:
        import numpy as np
        import pygame as pg

        pixels = np.random.default_rng(0).integers(0, 255, (36, 64, 3), dtype=np.uint8)
        return pg.image.frombuffer(pixels.tobytes(), (64, 36), "RGB")

    def close(self) -> None:
        pass


def assert_runner_guards_the_console(case: Any, verify_mod: Any, argv: list[str]) -> None:
    """The hardware gates run inside ``quick_edit_off``, which ends even on Ctrl+C."""
    events: list[str] = []

    @contextlib.contextmanager
    def _guard() -> Iterator[bool]:
        events.append("off")
        try:
            yield True
        finally:
            events.append("restored")

    def _gates(*_args: Any) -> int:
        events.append("gates")
        raise KeyboardInterrupt

    with (
        mock.patch.object(verify_mod.sys, "platform", "win32"),
        mock.patch.object(verify_mod, "quick_edit_off", _guard),
        mock.patch.object(verify_mod, "_run_hardware_gates", _gates),
        case.assertRaises(KeyboardInterrupt),
    ):
        verify_mod.main(argv)
    case.assertEqual(events, ["off", "gates", "restored"])
