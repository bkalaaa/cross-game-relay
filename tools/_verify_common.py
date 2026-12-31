"""Shared gate helpers for the Phase 2 Step 2A / 2B hardware verification runners."""

from __future__ import annotations

import contextlib
import csv
import ctypes
import heapq
import math
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

from tools._process_metrics import (
    CounterUnavailable,
    dedicated_vram_by_pid,
    process_handle_count,
    process_handle_types,
    process_private_bytes,
    process_tree,
    terminate_process_tree,
)

HITCH_MS = 100.0
SLOWEST_FRAMES_KEPT = 5

MIB = 1024.0 * 1024.0
MAX_HANDLE_DELTA = 16
# A rise between two samples above this is reported, with a breakdown of the handles by type.
HANDLE_RISE_NOTED = 4
# ROADMAP Phase 2 exit criterion for the 10,000-frame soak.
MAX_VRAM_GROWTH_MB = 16.0
# 64 MB over 10,000 frames is 6.7 KB per frame. The leak this gate was added for was about 120 KB per
# frame (1.2 GB per soak, 18 times the limit), while allocator noise after warmup is a few MB.
# This suits the current adapters. The heap of a garbage-collected engine can grow by more without
# leaking, so revisit the limit when such an engine is added (ADR-018).
MAX_PRIVATE_GROWTH_MB = 64.0
# One-off allocations (shader caches, driver threads, the first frame from each side) happen here,
# so that they do not count as growth.
SOAK_WARMUP_FRAMES = 300
SOAK_SAMPLES = 10
# A single counter query can fail or miss a process, so a sample asks again for about one second.
VRAM_ATTEMPTS = 5
VRAM_RETRY_S = 0.25

# Far above any passing recovery time: only bounds the gate if the killed peer is never sealed.
KILL_SEAL_TIMEOUT_MS = 5000.0

BENCH_WARMUP_FRAMES = 50
# The Phase 1 and Step 2A baselines were measured at this resolution only.
BASELINE_RESOLUTION = "640x360"

PRESENT_PLAY_FRAMES = 120
PRESENT_WARMUP_FRAMES = 10
MAX_KILL_RECOVERY_MS = 500.0
POST_KILL_FRAMES = 60


_ENABLE_QUICK_EDIT_MODE = 0x40
_ENABLE_EXTENDED_FLAGS = 0x80


def _load_console_api() -> Any:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, dword = ctypes.c_void_p, ctypes.c_uint32
    k32.CreateFileW.argtypes = [ctypes.c_wchar_p, dword, dword, handle, dword, dword, handle]
    k32.CreateFileW.restype = handle
    k32.GetConsoleMode.argtypes = [handle, ctypes.POINTER(dword)]
    k32.SetConsoleMode.argtypes = [handle, dword]
    k32.CloseHandle.argtypes = [handle]
    return k32


@contextlib.contextmanager
def quick_edit_off(k32: Any = None) -> Iterator[bool]:
    """Turn off QuickEdit in this process's Windows console, and restore the previous mode afterwards.

    With QuickEdit, a click into the console selects text, and the next ``print`` then blocks until the
    selection ends (Esc). A hardware run once stood still like that. Yields whether it was turned off.
    Does nothing without a console; Windows Terminal has its own selection, which this does not affect.
    """
    if k32 is None:
        if sys.platform != "win32":
            yield False
            return
        k32 = _load_console_api()
    # CONIN$ is this process's console even if stdin is redirected. Read and write access, shared.
    console = k32.CreateFileW("CONIN$", 0xC0000000, 0x3, None, 3, 0, None)
    if console in (None, ctypes.c_void_p(-1).value):
        yield False
        return
    try:
        mode = ctypes.c_uint32(0)
        known = _ENABLE_EXTENDED_FLAGS | _ENABLE_QUICK_EDIT_MODE
        # Without the extended flag the console does not say whether QuickEdit is on, so the previous
        # mode could not be restored.
        changed = (
            bool(k32.GetConsoleMode(console, ctypes.byref(mode)))
            and mode.value & known == known
            and bool(k32.SetConsoleMode(console, mode.value & ~_ENABLE_QUICK_EDIT_MODE))
        )
        if mode.value and not mode.value & _ENABLE_EXTENDED_FLAGS:
            print("[INFO] This console does not report QuickEdit. If output stops after a click, press Esc.")
        try:
            yield changed
        finally:
            if changed:
                k32.SetConsoleMode(console, mode.value)
    finally:
        k32.CloseHandle(console)


def git_state(root: Path) -> dict[str, Any]:
    """Commit of the tree under test and whether tracked files differ from it (None: unknown)."""

    def _git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, timeout=10, check=True
        ).stdout.strip()

    try:
        return {
            "commit": _git("rev-parse", "HEAD"),
            "dirty": bool(_git("status", "--porcelain", "--untracked-files=no")),
        }
    except (OSError, subprocess.SubprocessError):
        return {"commit": "unknown", "dirty": None}


def git_label(state: dict[str, Any]) -> str:
    tree = {True: "uncommitted changes in tracked files", False: "clean tree", None: "tree state unknown"}
    return f"{state['commit']} ({tree[state['dirty']]})"


# Host stages after the last reply, in frame order (see ``Session.frame`` and ``Session.present``).
HOST_STAGES = ("composite_ms", "readback_ms", "surf_ms", "scale_ms", "present_ms", "gpu_wait_ms")


def _rest_ms(e2e_ms: float, m: dict[str, Any]) -> float | None:
    """The part of a frame that no reported stage covers, so that no time goes missing silently."""
    if m.get("composite_ms") is None:
        return None
    waits = ("release_wait_ms", "dispatch_ms", "host_wait_first_ms", "host_wait_second_ms")
    return e2e_ms - sum(m.get(key) or 0.0 for key in (*waits, *HOST_STAGES))


class FrameTimings:
    """Per-frame times of a gate, so a hitch the watchdog tolerates stays visible in the report.

    Reported only: hitches have no pass/fail threshold. Used as a context manager around the
    measured frames, it hands the times to ``run_gate`` if any exception ends them early.
    """

    def __init__(self, label: str = "") -> None:
        self.label = label
        self._e2e_ms: list[float] = []
        self._slowest: list[tuple[float, int, dict[str, Any]]] = []

    def __enter__(self) -> FrameTimings:
        return self

    def __exit__(self, _exc_type: Any, exc: BaseException | None, _tb: Any) -> None:
        if exc is not None and self._e2e_ms:
            exc.frame_timings = self  # type: ignore[attr-defined]

    def add(self, session: Any, e2e_ms: float) -> None:
        self._e2e_ms.append(e2e_ms)
        entry = (e2e_ms, len(self._e2e_ms), getattr(session, "last_metrics", {}))
        if len(self._slowest) < SLOWEST_FRAMES_KEPT:
            heapq.heappush(self._slowest, entry)
        elif e2e_ms > self._slowest[0][0]:
            heapq.heapreplace(self._slowest, entry)

    def metrics(self) -> dict[str, Any]:
        slowest = []
        for e2e_ms, _, m in sorted(self._slowest, key=lambda entry: entry[:2], reverse=True):
            slowest.append(
                {
                    "frame_id": m.get("frame_id"),
                    "e2e_ms": e2e_ms,
                    "release_wait_ms": m.get("release_wait_ms"),
                    "dispatch_ms": m.get("dispatch_ms"),
                    "host_wait_first_ms": m.get("host_wait_first_ms"),
                    "host_wait_second_ms": m.get("host_wait_second_ms"),
                    "straggler_id": m.get("straggler_id"),
                    "fence_wait_ms": m.get("fence_wait_ms", {}),
                    "render_ms": {
                        aid: tel.get("render_ms", 0.0)
                        for aid, tel in m.get("adapter_telemetry", {}).items()
                    },
                    **{key: m.get(key) for key in HOST_STAGES},
                    "rest_ms": _rest_ms(e2e_ms, m),
                }
            )
        return {
            "label": self.label,
            "frames": len(self._e2e_ms),
            "e2e_p50_ms": statistics.median(self._e2e_ms) if self._e2e_ms else 0.0,
            "e2e_max_ms": max(self._e2e_ms, default=0.0),
            "hitch_threshold_ms": HITCH_MS,
            "hitch_frames": sum(1 for ms in self._e2e_ms if ms > HITCH_MS),
            "slowest_frames": slowest,
        }

    def summary(self) -> str:
        m = self.metrics()
        return f"max={m['e2e_max_ms']:.1f} ms, frames>{HITCH_MS:.0f}ms={m['hitch_frames']}"


def require_peers_active(session: Any, gate_name: str) -> None:
    """Fail the gate if any adapter was quarantined off the GPU path during the session (ADR-016)."""
    states = {
        str(cfg["id"]): session.peer_states.get(side, "UNKNOWN")
        for side, cfg in enumerate(session.adapters)
    }
    if any(state != "ACTIVE" for state in states.values()):
        detail = ", ".join(f"{aid}={state}" for aid, state in states.items())
        raise RuntimeError(
            f"[{gate_name}] Not every adapter stayed ACTIVE: {detail} "
            f"(last watchdog error: {session.last_watchdog_error!r})"
        )


def parity_poses(player: Any) -> list[tuple[str, Any]]:
    """Exit-criterion parity poses, including the frames on both sides of one doorway crossing."""
    walker = player(x=0.0, z=0.05, yaw=0.0, side=0, vx=0.0, vz=-4.0)
    before = player(x=walker.x, z=walker.z, yaw=walker.yaw, side=walker.side)
    walker.move(1.0 / 60.0)
    if walker.side != 1:
        raise RuntimeError("The parity walk did not cross the doorway")
    after = player(x=walker.x, z=walker.z, yaw=walker.yaw, side=walker.side)
    return [
        ("sol_portal", player(x=0.0, z=4.3, yaw=0.0, side=0)),
        ("angle_portal", player(x=0.5, z=4.3, yaw=-0.17, side=0)),
        ("lune_view", player(x=0.0, z=4.3, yaw=0.0, side=1)),
        ("crossing_before", before),
        ("crossing_after", after),
    ]


def _pids_of(trees: dict[str, list[int]]) -> set[int]:
    return {pid for pids in trees.values() for pid in pids}


class SoakResources:
    """Handles, private memory and dedicated VRAM of the host and of every adapter over a soak.

    Each adapter is measured as the whole process tree below the pid Relay spawned, because that
    pid can be a mere launcher (see ``tools/_process_metrics.py``).
    """

    def __init__(self, session: Any) -> None:
        self._adapter_roots = {
            str(cfg["id"]): int(session.supervisor.children[side].pid)
            for side, cfg in enumerate(session.adapters)
        }
        self.samples: list[dict[str, Any]] = []
        self.vram_error = ""
        self._gpu_pids: set[int] = set()  # every pid that had a VRAM reading in some sample
        self._block_ends: list[int] = []  # index of the last sample of each finished block
        # The first queries load libraries into the host for good.
        self._handle_types([os.getpid()])
        self._read(0, vram_attempts=1)
        self.vram_error = ""

    def _vram_measured(self, pids: list[int], vram: dict[int, int]) -> bool:
        """Whether some process has a reading, and none that had one before lacks it now."""
        return any(pid in vram for pid in pids) and self._gpu_pids.intersection(pids) <= vram.keys()

    def _read_vram(self, trees: dict[str, list[int]], attempts: int) -> dict[int, int]:
        vram: dict[int, int] = {}
        for attempt in range(attempts):
            if attempt:
                time.sleep(VRAM_RETRY_S)
            error = ""
            try:
                vram = dedicated_vram_by_pid()
            except CounterUnavailable as exc:
                vram, error = {}, str(exc)
            if all(self._vram_measured(pids, vram) for pids in trees.values()):
                return vram
        self.vram_error = error or self.vram_error
        return vram

    def _trees(self) -> dict[str, list[int]]:
        trees = {"host": [os.getpid()]}
        trees.update({aid: process_tree(root) for aid, root in self._adapter_roots.items()})
        return trees

    @staticmethod
    def _handle_types(pids: list[int]) -> dict[str, int] | str:
        """Open handles by object type, or why they are unknown. Diagnostic: never fails the soak."""
        total: dict[str, int] = {}
        try:
            for pid in pids:
                for kind, n in process_handle_types(pid).items():
                    total[kind] = total.get(kind, 0) + n
        except Exception as exc:  # an unexpected layout of the NT structures must not end the soak
            return f"{type(exc).__name__}: {exc}"
        return total

    def _read(self, frame: int, vram_attempts: int) -> dict[str, Any]:
        trees = self._trees()
        vram = self._read_vram(trees, vram_attempts)

        def _or_zero(read: Callable[[int], int], pid: int) -> int:
            try:
                return read(pid)
            except OSError:
                return 0  # the process has exited

        processes: dict[str, Any] = {}
        for name, pids in trees.items():
            handles = {pid: _or_zero(process_handle_count, pid) for pid in pids}
            private = [_or_zero(process_private_bytes, pid) for pid in pids]
            on_gpu = [vram[pid] for pid in pids if pid in vram]
            measured = self._vram_measured(pids, vram)
            processes[name] = {
                "handles_by_pid": handles,
                "handles": sum(handles.values()),
                # A running process always has private memory, so 0 means that it was not measured.
                "private_mb": sum(private) / MIB if all(private) else None,
                "vram_mb": sum(on_gpu) / MIB if measured else None,
            }
        return {"frame": frame, "processes": processes, "vram_pids": sorted(vram.keys() & _pids_of(trees))}

    def sample(self, frame: int, *, block_end: bool = False) -> None:
        # One unmeasured sample fails the soak anyway, so do not wait again in the later ones.
        lost = any(p["vram_mb"] is None for s in self.samples for p in s["processes"].values())
        sample = self._read(frame, vram_attempts=1 if lost else VRAM_ATTEMPTS)
        self._gpu_pids.update(sample.pop("vram_pids"))
        for name, p in sample["processes"].items():
            risen = self.samples and (
                p["handles"] - self.samples[-1]["processes"][name]["handles"] > HANDLE_RISE_NOTED
            )
            if block_end or risen or not self.samples:
                p["handle_types"] = self._handle_types(list(p["handles_by_pid"]))
        self.samples.append(sample)
        if block_end:
            self._block_ends.append(len(self.samples) - 1)

    def evaluate(self) -> dict[str, Any]:
        """Growth per process and the reasons to fail the soak (none if ``failures`` is empty).

        Growth is the highest later sample minus the first one, so that memory which the OS evicted or
        trimmed just before the last sample cannot hide a leak, nor a handle count that fell again.

        ``needs_confirmation``: nothing but the handle limit is exceeded, in the first block of frames.
        A second block then decides whether that was one settled step or a leak (ADR-018).
        """
        failures: list[str] = []
        over_limit: list[str] = []
        steps: list[str] = []
        processes: dict[str, Any] = {}
        if len(self.samples) < 2:
            failures.append("fewer than two resource samples")
        first_end = self._block_ends[0] if self._block_ends else len(self.samples) - 1
        confirmed = len(self._block_ends) > 1
        for name in self.samples[0]["processes"] if self.samples else ():
            series = [s["processes"][name] for s in self.samples]
            first, last = series[0], series[-1]
            private = [s["private_mb"] for s in series]
            vram = [s["vram_mb"] for s in series]
            handles = [s["handles"] for s in series]
            private_growth = _peak_growth(private)
            vram_growth = _peak_growth(vram)
            handle_growth = max(0, _peak_growth(handles[: first_end + 1]) or 0)
            second = handles[first_end:]
            second_growth = max(0, _peak_growth(second) or 0) if len(second) > 1 else None

            # A live process never has 0 handles.
            exited = sorted(
                {pid for s in series for pid, n in s["handles_by_pid"].items() if n <= 0}
                | {pid for s in series[1:] for pid in first["handles_by_pid"].keys() - s["handles_by_pid"].keys()}
            )
            if exited:
                failures.append(f"INVALID: {name} process had exited (pid {', '.join(map(str, exited))})")
            if handle_growth > MAX_HANDLE_DELTA:
                steps.append(self._describe_rise(name, handles, first_end, second_growth if confirmed else None))
                over_limit.append(f"{name} handles grew by {handle_growth} (max {MAX_HANDLE_DELTA})")
            if (second_growth or 0) > MAX_HANDLE_DELTA:
                failures.append(
                    f"{name} handles grew by {second_growth} (max {MAX_HANDLE_DELTA}) in the confirmation "
                    f"block (frames {self.samples[first_end]['frame']} to {self.samples[-1]['frame']})"
                )
            if private_growth is None:
                failures.append(f"{name} private memory not measured")
            elif private_growth > MAX_PRIVATE_GROWTH_MB:
                failures.append(
                    f"{name} private memory grew by {private_growth:.1f} MB (max {MAX_PRIVATE_GROWTH_MB:.0f})"
                )
            if vram_growth is None:
                reason = f": {self.vram_error}" if self.vram_error else ""
                failures.append(f"{name} VRAM not measured{reason}")
            elif vram_growth >= MAX_VRAM_GROWTH_MB:
                failures.append(
                    f"{name} VRAM grew by {vram_growth:.1f} MB (must be < {MAX_VRAM_GROWTH_MB:.0f})"
                )
            processes[name] = {
                "pids": list(first["handles_by_pid"]),
                "handles_before": first["handles"],
                "handles_after": last["handles"],
                "handle_delta": last["handles"] - first["handles"],
                "handle_growth": handle_growth,
                "handle_growth_confirmation": second_growth,
                "private_mb_before": first["private_mb"],
                "private_mb_after": last["private_mb"],
                "private_mb_growth": private_growth,
                "vram_mb_before": first["vram_mb"],
                "vram_mb_after": last["vram_mb"],
                "vram_mb_growth": vram_growth,
            }
        return {
            # Exceeding the limit in the first block is only forgiven by a complete second one.
            "failures": failures + ([] if confirmed else over_limit),
            "needs_confirmation": bool(over_limit) and not failures and len(self._block_ends) == 1,
            "handle_steps": steps,
            "processes": processes,
            "samples": self.samples,
            "thresholds": soak_thresholds(),
        }

    def _describe_rise(self, name: str, handles: list[int], end: int, later: int | None) -> str:
        """Where the handles rose in the first block, and what they did in the confirmation block."""
        frames = [s["frame"] for s in self.samples]
        rises = [(handles[i + 1] - handles[i], i) for i in range(end) if handles[i + 1] > handles[i]]
        large = [(n, i) for n, i in rises if n > HANDLE_RISE_NOTED]
        if len(large) == 1:
            n, i = large[0]
            text = f"{name}: one step of +{n} handles between frames {frames[i]} and {frames[i + 1]}"
        else:
            text = (
                f"{name}: +{sum(n for n, _ in rises)} handles in {len(rises)} rises between frames "
                f"{frames[rises[0][1]]} and {frames[rises[-1][1] + 1]}"
            )
        fall = max(handles[: end + 1]) - handles[end]
        if fall > HANDLE_RISE_NOTED:
            text += f", {fall} of them gone again by frame {frames[end]}"
        if later is not None:
            settled = "flat" if later <= HANDLE_RISE_NOTED else "within the limit"
            text += (
                f", {settled if later <= MAX_HANDLE_DELTA else 'rising again'} over the next "
                f"{frames[-1] - frames[end]} frames (at most +{later})"
            )
        return text


def soak_thresholds() -> dict[str, float]:
    return {
        "max_handle_delta": MAX_HANDLE_DELTA,
        "max_private_growth_mb": MAX_PRIVATE_GROWTH_MB,
        "max_vram_growth_mb": MAX_VRAM_GROWTH_MB,
    }


def _peak_growth(series: Sequence[Any]) -> Any:
    """Highest later value minus the first one, or None if any value is missing."""
    known = [value for value in series if value is not None]
    if len(known) != len(series):
        return None
    return max(known[1:], default=known[0]) - known[0]


def _mb_range(before: float | None, after: float | None, growth: float | None) -> str:
    if growth is None or before is None or after is None:
        return "not measured"
    return f"{growth:+.1f} MB ({before:.1f}->{after:.1f})"


def _handle_range(p: dict[str, Any]) -> str:
    text = f"{p['handle_delta']:+d} ({p['handles_before']}->{p['handles_after']})"
    if p["handle_growth"] > max(0, p["handle_delta"]):
        text += f", peak +{p['handle_growth']}"
    return text


def soak_summary(resources: dict[str, Any]) -> str:
    parts = [
        f"{name}: handles {_handle_range(p)}, "
        f"private {_mb_range(p['private_mb_before'], p['private_mb_after'], p['private_mb_growth'])}, "
        f"VRAM {_mb_range(p['vram_mb_before'], p['vram_mb_after'], p['vram_mb_growth'])}"
        for name, p in resources["processes"].items()
    ]
    parts += resources["handle_steps"]
    if resources["failures"]:
        parts.append("FAILED: " + ", ".join(resources["failures"]))
    return "; ".join(parts)


def open_window(relay_mod: Any, *, vsync: bool = False) -> Any:
    """The game window presenting from the GPU, for a gate. Raises instead of falling back."""
    return relay_mod.open_presenter("gpu", "gpu", caption="RELAY VERIFY", vsync=vsync)


def hud_labels(frame: int) -> list[tuple[tuple[int, int], str]]:
    """HUD text for presented gates. The second label changes, so its upload is exercised too."""
    return [((22, 22), " RELAY VERIFY "), ((940, 22), f" FRAME BLOCK {frame // 30} ")]


def present_step(session: Any, pose: Any, t: float, index: int, **kwargs: Any) -> Any:
    """One frame that ends in the window. The events are handled so that it does not hang."""
    import pygame as pg

    if pg.display.get_init():
        pg.event.pump()
    if session.frame(pose, t) is not None:
        raise RuntimeError("the session returned a surface instead of keeping the frame on the GPU")
    return session.present(hud_labels(index), **kwargs)


class PresentCount:
    """Counts the frames presented and the GPU to CPU copies made by the host since its creation."""

    def __init__(self, session: Any) -> None:
        self._session = session
        self._start = (session.presenter.frames, session.readbacks)

    def metrics(self) -> dict[str, int]:
        return {
            "presented_frames": self._session.presenter.frames - self._start[0],
            "readbacks": self._session.readbacks - self._start[1],
        }

    def failures(self, expected_frames: int) -> list[str]:
        m = self.metrics()
        failures = []
        if m["presented_frames"] != expected_frames:
            failures.append(f"presented {m['presented_frames']} of {expected_frames} frames")
        if m["readbacks"]:
            failures.append(f"{m['readbacks']} CPU readbacks in presented frames")
        return failures


def _frames_drawn(session: Any) -> dict[str, int]:
    """Frames drawn so far by every adapter that reports its engine's own counter (ADR-022)."""
    telemetry = getattr(session, "last_metrics", {}).get("adapter_telemetry", {})
    return {aid: tel["frames_drawn"] for aid, tel in telemetry.items() if "frames_drawn" in tel}


def run_soak(session: Any, player: Any, *, spec_id: str, name: str, frames: int) -> dict[str, Any]:
    """Drive a launched, presented session for ``frames`` measured frames and return the gate result.

    If the handle limit, and nothing else, is exceeded, the same session runs a second block of as many
    frames. The gate then passes only if no process gains more than the limit within that block.
    """
    timings = FrameTimings()

    def _step(i: int) -> None:
        t = i / 60.0
        present_step(session, player(x=0.0, z=4.3, yaw=0.6 * math.sin(t * 2.0), side=i % 2), t, i)

    resources = SoakResources(session)
    for i in range(SOAK_WARMUP_FRAMES):
        _step(i)
    require_peers_active(session, f"{spec_id}:warmup")

    sample_after = {math.ceil(frames * k / SOAK_SAMPLES) for k in range(1, SOAK_SAMPLES + 1)}
    resources.sample(0)
    count = PresentCount(session)
    drawn_before = _frames_drawn(session)

    def _block(start: int) -> int:
        for i in range(1, frames + 1):
            t0 = time.perf_counter_ns()
            _step(SOAK_WARMUP_FRAMES + start + i - 1)
            timings.add(session, (time.perf_counter_ns() - t0) / 1e6)
            if i in sample_after:
                resources.sample(start + i, block_end=i == frames)
        require_peers_active(session, spec_id)
        return start + frames

    try:
        with timings:
            measured = _block(0)
            usage = resources.evaluate()
            if usage["needs_confirmation"] and not count.failures(measured):
                print(
                    f"[{spec_id}] {'; '.join(usage['handle_steps'])}. Running {frames} more frames to "
                    "tell a settled step from a leak.",
                    flush=True,
                )
                measured = _block(measured)
    except Exception as exc:
        exc.soak_resources = resources.evaluate()  # type: ignore[attr-defined]
        raise

    usage = resources.evaluate()
    usage["failures"] += count.failures(measured)
    drawn = {aid: n - drawn_before[aid] for aid, n in _frames_drawn(session).items() if aid in drawn_before}
    return {
        "id": spec_id,
        "name": name,
        "passed": not usage["failures"],
        "metrics": {
            "frames": measured,
            **count.metrics(),
            "engine_frames_drawn": drawn,
            "resources": usage,
            "frame_timing": timings.metrics(),
        },
        "summary": (
            f"{soak_summary(usage)}; presented={count.metrics()['presented_frames']}, "
            f"readbacks={count.metrics()['readbacks']}"
            + "".join(f", {aid} drew {n} frames for {measured} requests" for aid, n in drawn.items())
            + f"; {timings.summary()}"
        ),
    }


def _handle_types_markdown(usage: dict[str, Any]) -> list[str]:
    """Handles by object type wherever they were broken down, with the growth between the ends."""
    lines = ["Handles by object type (diagnostic, never a reason to fail):", ""]
    for name in usage["processes"]:
        taken = [
            (s["frame"], s["processes"][name]["handle_types"])
            for s in usage["samples"]
            if "handle_types" in s["processes"][name]
        ]
        unknown = [types for _, types in taken if isinstance(types, str)]
        known = [(frame, types) for frame, types in taken if isinstance(types, dict)]
        if unknown:
            lines.append(f"- {name}: not available ({unknown[0]})")
        if not known:
            continue
        (first_frame, first), (last_frame, last) = known[0], known[-1]
        kinds = sorted(set(first) | set(last))
        growth = [f"{k} {last.get(k, 0) - first.get(k, 0):+d}" for k in kinds if last.get(k, 0) != first.get(k, 0)]
        lines.append(f"- {name}, change from frame {first_frame} to {last_frame}: {', '.join(growth) or 'none'}")
        lines += [
            f"  - frame {frame}: {', '.join(f'{k} {n}' for k, n in sorted(types.items()))}"
            for frame, types in known
        ]
    return lines


def soak_markdown(gates: list[dict[str, Any]]) -> list[str]:
    """Report lines with the resource use of every gate that sampled it."""
    lines: list[str] = []
    for gate in gates:
        usage = gate.get("metrics", {}).get("resources")
        if not usage or not usage["samples"]:
            continue
        limits = usage["thresholds"]
        lines += [
            f"### Resource growth: {gate['name']}",
            "",
            f"Limits: handles +{limits['max_handle_delta']}, private memory "
            f"+{limits['max_private_growth_mb']:.0f} MB, dedicated VRAM < +{limits['max_vram_growth_mb']:.0f} MB. "
            "Growth is judged by the highest later sample minus the first. Adapters are measured as whole "
            "process trees. If only the handle limit is exceeded, a second block of as many frames runs, "
            "and no process may gain more than the limit within it.",
            *(f"\n- {step}" for step in usage["handle_steps"]),
            "",
            "| Process | PIDs | Handles | Private memory | Dedicated VRAM |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
        for name, p in usage["processes"].items():
            lines.append(
                f"| {name} | {', '.join(map(str, p['pids']))} "
                f"| {_handle_range(p)} "
                f"| {_mb_range(p['private_mb_before'], p['private_mb_after'], p['private_mb_growth'])} "
                f"| {_mb_range(p['vram_mb_before'], p['vram_mb_after'], p['vram_mb_growth'])} |"
            )
        names = list(usage["processes"])
        lines += [
            "",
            "Handles / private memory in MB / dedicated VRAM in MB after each block of measured frames:",
            "",
            f"| Frame | {' | '.join(names)} |",
            f"| ---: |{' ---: |' * len(names)}",
        ]
        for sample in usage["samples"]:
            cells = []
            for name in names:
                p = sample["processes"][name]
                cells.append(
                    f"{p['handles']} / "
                    + " / ".join("-" if mb is None else f"{mb:.1f}" for mb in (p["private_mb"], p["vram_mb"]))
                )
            lines.append(f"| {sample['frame']} | {' | '.join(cells)} |")
        lines += ["", *_handle_types_markdown(usage), ""]
    return lines


def kill_adapter(session: Any, side: int, step: Callable[[], Any]) -> dict[str, Any]:
    """Kill an adapter's whole process tree and call ``step`` (one frame) until its peer is sealed.

    ``recovery_ms`` runs from the kill to the end of the frame that sealed the peer. Frames that still
    complete before the host notices count towards it. The caller checks the final peer state.
    """
    pids, t_kill_ns = terminate_process_tree(int(session.supervisor.children[side].pid))
    frames = 0
    while True:
        step()
        frames += 1
        recovery_ms = (time.perf_counter_ns() - t_kill_ns) / 1e6
        if session.peer_states.get(side) != "ACTIVE" or recovery_ms > KILL_SEAL_TIMEOUT_MS:
            return {"killed_pids": pids, "recovery_ms": recovery_ms, "frames_until_sealed": frames}


def _picture_diff(session: Any, labels: list[Any], render_label: Callable[[str], Any]) -> tuple[int, int]:
    """Largest channel difference between the window and the reference path, and the picture's range.

    The reference is the session's surface, scaled and labelled by pygame like the CPU display path.
    """
    import numpy as np
    import pygame as pg

    expected = pg.transform.scale(session.read_surface(), session.presenter.size)
    for pos, text in labels:
        expected.blit(render_label(text), pos)
    shown = session.present(labels, capture=True)
    height, width, _ = shown.shape
    want = np.frombuffer(pg.image.tobytes(expected, "RGB"), np.uint8).reshape(height, width, 3)
    return int(np.abs(shown.astype(int) - want.astype(int)).max()), int(np.ptp(shown))


def run_present_gate(
    session: Any,
    player: Any,
    *,
    spec_id: str,
    name: str,
    frames: int,
    render_label: Callable[[str], Any],
) -> dict[str, Any]:
    """The window shows exactly the surface output, and does so without any CPU readback.

    Only the picture comparison reads back. The ``frames`` counted afterwards must not.
    """
    # The first frames after the window appears are not compared: the window system may still be
    # setting up its buffers.
    for i in range(PRESENT_WARMUP_FRAMES):
        present_step(session, player(x=0.0, z=4.3, yaw=0.0, side=0), i / 60.0, i)
    diffs: dict[str, int] = {}
    blank = []
    for idx, (label, pose) in enumerate(parity_poses(player)):
        for hud, labels in (("", []), ("+hud", hud_labels(idx))):
            session.frame(pose, 1.0 + idx * 0.1)
            diffs[label + hud], spread = _picture_diff(session, labels, render_label)
            if not spread:
                blank.append(label + hud)
    count = PresentCount(session)
    for i in range(frames):
        present_step(session, player(x=0.0, z=4.3, yaw=0.3 * math.sin(i / 10.0), side=0), 2.0 + i / 60.0, i)
    require_peers_active(session, spec_id)
    failures = count.failures(frames)
    worst = max(diffs.values())
    if worst:
        failures.append(f"window differs from the surface output by up to {worst}/255")
    if blank:
        failures.append(f"blank picture: {', '.join(blank)}")
    m = count.metrics()
    return {
        "id": spec_id,
        "name": name,
        "passed": not failures,
        "metrics": {
            "max_channel_diff": diffs,
            **m,
            "window": session.presenter.describe(),
            "swap_interval": session.presenter.swap_interval,
            "failures": failures,
        },
        "summary": (
            f"window vs surface output: max diff={worst}/255 in {len(diffs)} pictures, "
            f"presented={m['presented_frames']}/{frames}, readbacks={m['readbacks']}; "
            f"{session.presenter.describe()}"
            + (f"; FAILED: {', '.join(failures)}" if failures else "")
        ),
    }


def run_present_barcode_gate(
    session: Any, player: Any, *, spec_id: str, name: str, frames: int
) -> dict[str, Any]:
    """No torn or stale source frame while the CPU never waits for the frame being checked.

    The other barcode gate reads each source back in its own frame, and that wait can hide a missing
    or misplaced fence. Here the checks of shared textures arrive some frames later. Exactly one
    result per peer and frame is required, so a missing one fails the gate.
    """
    sides = range(len(session.adapters))
    source = {
        side: "inline" if session.negotiated[side]["selected_transport"] == "cpu_rgb8_tcp" else "gpu"
        for side in sides
    }

    def _step(i: int) -> None:
        t = i / 60.0
        yaw = 1.2 * math.sin(2.0 * math.pi * 3.0 * t)
        present_step(session, player(x=0.0, z=4.3, yaw=yaw, side=0), t, i)

    for i in range(PRESENT_WARMUP_FRAMES):
        _step(i)
    session.take_barcode_results(finish=True)
    count = PresentCount(session)
    unfinished_before = session.barcode_stats["gpu_unfinished"]
    expected: set[tuple[int, int]] = set()
    seen: dict[tuple[int, int], int] = {}
    counts = {"tearing": 0, "stale": 0, "missed": 0, "wrong_source": 0}
    examples: list[str] = []
    max_delay = 0

    def _take(finish: bool = False) -> None:
        nonlocal max_delay
        for res in session.take_barcode_results(finish=finish):
            key = (res["frame_id"], res["side"])
            seen[key] = seen.get(key, 0) + 1
            faults = [fault for fault in ("tearing", "stale", "missed") if res[fault]]
            if res["source"] != source[res["side"]]:
                faults.append("wrong_source")
            for fault in faults:
                counts[fault] += 1
            if faults and len(examples) < 5:
                aid = session.adapters[res["side"]]["id"]
                examples.append(f"{aid} frame {res['frame_id']}: {'+'.join(faults)}, ids={res['ids']}")
            if res["source"] == "gpu" and not finish:
                max_delay = max(max_delay, session.serial - res["frame_id"])

    timings = FrameTimings()
    with timings:
        for i in range(frames):
            t0 = time.perf_counter_ns()
            _step(PRESENT_WARMUP_FRAMES + i)
            timings.add(session, (time.perf_counter_ns() - t0) / 1e6)
            expected.update((session.serial, side) for side in sides)
            _take()
        require_peers_active(session, spec_id)
        failures = count.failures(frames)
        unfinished = session.barcode_stats["gpu_unfinished"] - unfinished_before
        _take(finish=True)

    failures += [f"{n} {fault.replace('_', ' ')}" for fault, n in counts.items() if n]
    absent = len(expected - seen.keys())
    surplus = sum(seen.values()) - len(expected & seen.keys())
    if absent or not expected:
        failures.append(f"{absent} of {len(expected)} checks without any result")
    if surplus:
        failures.append(f"{surplus} results for no expected frame or twice")
    checked = sum(seen.values()) - counts["missed"]
    m = count.metrics()
    return {
        "id": spec_id,
        "name": name,
        "passed": not failures,
        "metrics": {
            "frames": frames,
            "expected_checks": len(expected),
            "checked": checked,
            **counts,
            "absent": absent,
            **m,
            "max_result_delay_frames": max_delay,
            "gpu_unfinished_frames": unfinished,
            "sources": {str(session.adapters[side]["id"]): kind for side, kind in source.items()},
            "examples": examples,
            "failures": failures,
            "frame_timing": timings.metrics(),
        },
        "summary": (
            f"checked={checked}/{len(expected)}, tearing={counts['tearing']}, stale={counts['stale']}, "
            f"missed={counts['missed'] + absent}, presented={m['presented_frames']}/{frames}, "
            f"readbacks={m['readbacks']}, GPU still busy when the host moved on in {unfinished} frames, "
            f"results up to {max_delay} frames late; {timings.summary()}"
            + (f"; FAILED: {', '.join(failures)} ({'; '.join(examples)})" if failures else "")
        ),
    }


def run_present_kill_gate(
    session: Any,
    player: Any,
    side: int,
    *,
    spec_id: str,
    name: str,
    render_label: Callable[[str], Any],
) -> dict[str, Any]:
    """Kill an adapter while presented frames may still be queued on the GPU.

    The other kill gate reads every slot back for its barcode checks, which waits for the GPU in each
    frame. Here nothing does, so the peer's textures are torn down while they may still be in use.
    """
    pose = player(x=0.0, z=4.3, yaw=0.0, side=0)
    ticks = iter(range(1_000_000))

    def _step() -> None:
        i = next(ticks)
        present_step(session, pose, i / 60.0, i)

    for _ in range(5):
        _step()
    require_peers_active(session, f"{spec_id}:before_kill")
    kill = kill_adapter(session, side, _step)
    count = PresentCount(session)
    for _ in range(POST_KILL_FRAMES):
        _step()
    failures = count.failures(POST_KILL_FRAMES)
    m = count.metrics()
    session.frame(pose, 10.0)
    diff, _ = _picture_diff(session, hud_labels(0), render_label)
    states = {str(c["id"]): session.peer_states.get(s, "") for s, c in enumerate(session.adapters)}
    killed = str(session.adapters[side]["id"])
    if kill["recovery_ms"] >= MAX_KILL_RECOVERY_MS:
        failures.append(f"recovery took {kill['recovery_ms']:.0f} ms")
    if states[killed] != "SEALED_FALLBACK":
        failures.append(f"{killed} is {states[killed]}")
    failures += [f"{aid} is {st}" for aid, st in states.items() if aid != killed and st != "ACTIVE"]
    if diff:
        failures.append(f"window differs from the surface output by up to {diff}/255")
    return {
        "id": spec_id,
        "name": name,
        "passed": not failures,
        "metrics": {**kill, "killed": killed, "peer_states": states, **m, "failures": failures},
        "summary": (
            f"killed={killed}, recovery={kill['recovery_ms']:.2f} ms (< {MAX_KILL_RECOVERY_MS:.0f} ms), "
            + ", ".join(f"{aid}={state}" for aid, state in states.items())
            + f" after {POST_KILL_FRAMES} more frames, presented={m['presented_frames']}, "
            f"readbacks={m['readbacks']}"
            + (f"; FAILED: {', '.join(failures)}" if failures else "")
        ),
    }


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (pct / 100.0)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return float(ordered[lo])
    frac = idx - lo
    return float(ordered[lo] * (1.0 - frac) + ordered[hi] * frac)


def run_bench_frames(
    session: Any,
    player: Any,
    *,
    frames: int,
    label: str,
    gate_name: str,
    renderer_kind: str,
    notes: str,
    rows: list[dict[str, Any]],
    run_id: int = 1,
) -> dict[str, Any]:
    """Time ``frames`` frames, a third in each regime, and append one CSV row per frame to ``rows``.

    Without a presenter a frame ends when it is composited and read back, as in the reports up to
    commit 4b013cd. With one it ends when the buffer swap has returned and the GPU has finished all
    work of the frame. When the picture reaches the screen is measured in neither case.
    Runs of different length use the same mix of poses, so their percentiles are comparable.
    """
    poses = {
        "hidden": player(x=0.0, z=4.3, yaw=math.pi, side=0),
        "partial": player(x=-0.6, z=3.2, yaw=-0.1, side=0),
        "fullscreen": player(x=0.0, z=0.4, yaw=0.0, side=0),
    }
    segments = tuple(poses)
    ids = [str(cfg["id"]) for cfg in session.adapters]
    e2e: list[float] = []
    telemetry: dict[str, dict[str, list[float]]] = {
        aid: {"render_ms": [], "readback_ms": []} for aid in ids
    }
    composite: list[float] = []
    max_bytes_rx = 0
    presented = session.presenter is not None
    count: PresentCount | None = None
    stages: dict[str, list[float]] = {key: [] for key in HOST_STAGES}
    timings = FrameTimings(label=label)
    with timings:
        for idx in range(-BENCH_WARMUP_FRAMES, frames):
            is_warmup = idx < 0
            segment = "partial" if is_warmup else segments[min(2, idx * 3 // frames)]
            pose = player(x=0.0, z=4.3, yaw=0.0, side=0) if is_warmup else poses[segment]
            sim_t = (idx + BENCH_WARMUP_FRAMES) / 60.0
            if idx == 0 and presented:
                count = PresentCount(session)
            if presented:
                present_step(session, pose, sim_t, idx, wait_complete=True)
            else:
                session.frame(pose, sim_t)
            t_end = time.perf_counter_ns()
            m = session.last_metrics
            e2e_ms = (t_end - m["t_frame_start_ns"]) / 1e6
            tel = m.get("adapter_telemetry", {})
            bytes_rx = int(m.get("bytes_rx_total", 0))
            if not is_warmup:
                e2e.append(e2e_ms)
                timings.add(session, e2e_ms)
                composite.append(m["facade_trim_ms"])
                max_bytes_rx = max(max_bytes_rx, bytes_rx)
                for key, values in stages.items():
                    values.append(float(m.get(key, 0.0)))
                for aid in ids:
                    for key, values in telemetry[aid].items():
                        values.append(float(tel.get(aid, {}).get(key, 0.0)))
            row = {
                "run_id": run_id,
                "segment": segment,
                "resolution": f"{session.width}x{session.height}",
                "renderer_kind": renderer_kind,
                "frame_id": m["frame_id"],
                "is_warmup": int(is_warmup),
                "side": m["side"],
                "aperture_px": m["aperture_px"],
                "aperture_frac": f"{m['aperture_frac']:.6f}",
                "straggler_id": m["straggler_id"],
                "bytes_rx_total": bytes_rx,
                "upload_scale_ms": f"{m['surf_ms'] + m.get('scale_ms', 0.0):.4f}",
                "present_ms": f"{m.get('present_ms', 0.0) + m.get('gpu_wait_ms', 0.0):.4f}",
                "e2e_frame_ms": f"{e2e_ms:.4f}",
                "notes": notes,
            }
            for key in (
                "release_wait_ms", "dispatch_ms", "host_wait_first_ms", "host_wait_second_ms",
                "ipc_overhead_ms",
                "flip_ms", "mask_ms", "copy_blend_ms", "facade_trim_ms",
            ):
                row[key] = f"{m[key]:.4f}"
            for aid in ids:
                for key in ("render_ms", "readback_ms", "convert_ms", "ipc_send_ms"):
                    row[f"{aid}_{key}"] = f"{tel.get(aid, {}).get(key, 0.0):.4f}"
            rows.append(row)
        require_peers_active(session, gate_name)
        failures = count.failures(frames) if count is not None else []
        if failures:
            raise RuntimeError(f"[{gate_name}] {', '.join(failures)}")

    return {
        "frames": len(e2e),
        "ends_at": "presented" if presented else "composited",
        "swap_interval": session.presenter.swap_interval if presented else None,
        "stages_p50_ms": {key: statistics.median(values) for key, values in stages.items()},
        "e2e_p50_ms": statistics.median(e2e),
        "e2e_p95_ms": percentile(e2e, 95.0),
        "e2e_p99_ms": percentile(e2e, 99.0),
        "e2e_max_ms": max(e2e),
        "render_p50_ms": {aid: statistics.median(v["render_ms"]) for aid, v in telemetry.items()},
        "readback_p50_ms": {aid: statistics.median(v["readback_ms"]) for aid, v in telemetry.items()},
        "composite_p50_ms": statistics.median(composite),
        "max_bytes_rx_total": max_bytes_rx,
        "frame_timing": timings.metrics(),
        "timing_summary": timings.summary(),
    }


def write_bench_csv(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def bench_key(transport: str, presented: bool) -> str:
    """Key of a benchmark run in a resolution's results."""
    return transport if presented else f"{transport}_composited"


def vsync_failure(stats: dict[str, Any]) -> str:
    """Why the times of a presented benchmark run may be capped by vsync, or an empty string."""
    if stats["ends_at"] != "presented" or stats["swap_interval"] == 0:
        return ""
    if stats["swap_interval"] is None:
        return "the driver does not report the swap interval, so the times may be capped by vsync"
    return f"CAPPED by vsync (the driver reports swap interval {stats['swap_interval']})"


def benchmark_markdown(gates: list[dict[str, Any]]) -> list[str]:
    """Report lines comparing the GPU transport with the CPU transport at every resolution."""
    lines: list[str] = []
    for gate in gates:
        for res, m in gate.get("metrics", {}).get("resolutions", {}).items():
            if not lines:
                lines = [
                    "### Benchmark: GPU transport vs CPU transport",
                    "",
                    "Same engine rendering backends, host compositor and pose mix; only the frame "
                    "transport differs. End-to-end frame times in ms.",
                    "",
                    "`presented` ends when the buffer swap has returned and the GPU has finished the "
                    "frame; the time until the screen shows it is not measured. Swap interval is what "
                    "the driver reports: 0 means no vsync, anything else that the times are capped. A "
                    "driver control panel can force vsync without it showing here. "
                    "`composited` ends when the picture has been read back, without any display, like "
                    "the reports up to commit `4b013cd`.",
                    "",
                    "| Resolution | Transport | Ends at | Swap interval | Frames | p50 | p95 | p99 | Max | p50 speedup vs CPU |",
                    "| ---: | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            for presented in (True, False):
                ends_at = "presented" if presented else "composited"
                for transport in ("gpu", "cpu"):
                    stats = m.get(bench_key(transport, presented))
                    if stats is None:
                        lines.append(f"| {res} | {transport} | {ends_at} | no result | - | - | - | - | - | - |")
                        continue
                    interval = "-"
                    if presented:
                        interval = "unknown" if stats["swap_interval"] is None else str(stats["swap_interval"])
                        if vsync_failure(stats):
                            interval += " (capped)" if stats["swap_interval"] else " (may be capped)"
                    speedup = m.get(bench_key("speedup_vs_cpu", presented)) if transport == "gpu" else None
                    lines.append(
                        f"| {res} | {transport} | {ends_at} | {interval} | {stats['frames']} | {stats['e2e_p50_ms']:.3f} "
                        f"| {stats['e2e_p95_ms']:.3f} | {stats['e2e_p99_ms']:.3f} | {stats['e2e_max_ms']:.1f} "
                        f"| {'-' if speedup is None else f'{speedup:.2f}x'} |"
                    )
    return [*lines, ""] if lines else []


def run_gate(spec: dict[str, Any], fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run one gate; an exception becomes a failure reported under the gate's planned id and name."""
    try:
        return fn()
    except Exception as exc:
        result = {
            "id": spec["id"],
            "name": spec["name"],
            "passed": False,
            "summary": f"{type(exc).__name__}: {exc}",
        }
        timings = getattr(exc, "frame_timings", None)
        if timings is not None:
            result["metrics"] = {"frame_timing": timings.metrics()}
            result["summary"] += f", {timings.summary()}"
        resources = getattr(exc, "soak_resources", None)
        if resources is not None:
            result.setdefault("metrics", {})["resources"] = resources
            result["summary"] += f"; {soak_summary(resources)}"
        return result


def slowest_frames_markdown(gates: list[dict[str, Any]]) -> list[str]:
    """Report lines naming the slowest measured frames of every gate that timed its frames."""

    def _num(value: Any) -> str:
        return "-" if value is None else f"{value:.1f}"

    def _per_adapter(values: dict[str, float]) -> str:
        return ", ".join(f"{aid}={ms:.1f}" for aid, ms in values.items()) or "-"

    def _readback(f: dict[str, Any]) -> float | None:
        return None if f["readback_ms"] is None else f["readback_ms"] + (f["surf_ms"] or 0.0)

    timed: list[tuple[str, dict[str, Any]]] = []
    for gate in gates:
        metrics = gate.get("metrics", {})
        if "frame_timing" in metrics:
            label = metrics["frame_timing"]["label"]
            timed.append((f"{gate['name']}{f' [{label}]' if label else ''}", metrics["frame_timing"]))
        for res, res_metrics in metrics.get("resolutions", {}).items():
            timed += [
                (f"{gate['id']} {res} {run.replace('_', ' ')}", timing)
                for run, timing in res_metrics["frame_timings"].items()
            ]

    lines: list[str] = []
    for title, timing in timed:
        lines += [
            f"### Slowest frames: {title}",
            "",
            f"{timing['frames']} frames, p50 {timing['e2e_p50_ms']:.1f} ms, "
            f"{timing['hitch_frames']} over {timing['hitch_threshold_ms']:.0f} ms. All times in ms. "
            "Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in "
            "readback (which includes the copy into a surface), in the GPU wait or, before the next "
            "request, in the release wait. Rest is the time in no other column.",
            "",
            "| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch "
            "| Composite | Readback | Scale | Swap / GPU wait | Rest |",
            "| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        lines += [
            f"| {f['frame_id']} | {_num(f['e2e_ms'])} | {f['straggler_id']} "
            f"| {_num(f['host_wait_first_ms'])} / {_num(f['host_wait_second_ms'])} "
            f"| {_per_adapter(f['fence_wait_ms'])} | {_per_adapter(f['render_ms'])} "
            f"| {_num(f['release_wait_ms'])} | {_num(f['dispatch_ms'])} | {_num(f['composite_ms'])} | {_num(_readback(f))} "
            f"| {_num(f['scale_ms'])} | {_num(f['present_ms'])} / {_num(f['gpu_wait_ms'])} "
            f"| {_num(f['rest_ms'])} |"
            for f in timing["slowest_frames"]
        ]
        lines.append("")
    return lines
