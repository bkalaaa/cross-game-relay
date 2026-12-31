"""Shared gate helpers for the Phase 2 Step 2A / 2B hardware verification runners."""

from __future__ import annotations

import csv
import heapq
import math
import os
import statistics
import time
from pathlib import Path
from typing import Any, Callable

from tools._process_metrics import (
    CounterUnavailable,
    dedicated_vram_by_pid,
    process_handle_count,
    process_private_bytes,
    process_tree,
    terminate_process_tree,
)

HITCH_MS = 100.0
SLOWEST_FRAMES_KEPT = 5

MIB = 1024.0 * 1024.0
MAX_HANDLE_DELTA = 16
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
                    "dispatch_ms": m.get("dispatch_ms"),
                    "host_wait_first_ms": m.get("host_wait_first_ms"),
                    "host_wait_second_ms": m.get("host_wait_second_ms"),
                    "straggler_id": m.get("straggler_id"),
                    "fence_wait_ms": m.get("fence_wait_ms", {}),
                    "render_ms": {
                        aid: tel.get("render_ms", 0.0)
                        for aid, tel in m.get("adapter_telemetry", {}).items()
                    },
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
        # The first performance-counter query loads libraries into the host for good.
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

    def _read(self, frame: int, vram_attempts: int) -> dict[str, Any]:
        trees = {"host": [os.getpid()]}
        trees.update({aid: process_tree(root) for aid, root in self._adapter_roots.items()})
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

    def sample(self, frame: int) -> None:
        # One unmeasured sample fails the soak anyway, so do not wait again in the later ones.
        lost = any(p["vram_mb"] is None for s in self.samples for p in s["processes"].values())
        sample = self._read(frame, vram_attempts=1 if lost else VRAM_ATTEMPTS)
        self._gpu_pids.update(sample.pop("vram_pids"))
        self.samples.append(sample)

    def evaluate(self) -> dict[str, Any]:
        """Growth per process and the reasons to fail the soak (none if ``failures`` is empty).

        Memory growth is the highest later sample minus the first one, so that memory which the OS
        evicted or trimmed just before the last sample cannot hide a leak.
        """
        failures: list[str] = []
        processes: dict[str, Any] = {}
        if len(self.samples) < 2:
            failures.append("fewer than two resource samples")
        for name in self.samples[0]["processes"] if self.samples else ():
            series = [s["processes"][name] for s in self.samples]
            first, last = series[0], series[-1]
            private = [s["private_mb"] for s in series]
            vram = [s["vram_mb"] for s in series]
            handle_delta = last["handles"] - first["handles"]
            private_growth = _peak_growth(private)
            vram_growth = _peak_growth(vram)

            # A live process never has 0 handles.
            exited = sorted(
                {pid for s in series for pid, n in s["handles_by_pid"].items() if n <= 0}
                | {pid for s in series[1:] for pid in first["handles_by_pid"].keys() - s["handles_by_pid"].keys()}
            )
            if exited:
                failures.append(f"INVALID: {name} process had exited (pid {', '.join(map(str, exited))})")
            if handle_delta > MAX_HANDLE_DELTA:
                failures.append(f"{name} handles grew by {handle_delta} (max {MAX_HANDLE_DELTA})")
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
                "handle_delta": handle_delta,
                "private_mb_before": first["private_mb"],
                "private_mb_after": last["private_mb"],
                "private_mb_growth": private_growth,
                "vram_mb_before": first["vram_mb"],
                "vram_mb_after": last["vram_mb"],
                "vram_mb_growth": vram_growth,
            }
        return {
            "failures": failures,
            "processes": processes,
            "samples": self.samples,
            "thresholds": soak_thresholds(),
        }


def soak_thresholds() -> dict[str, float]:
    return {
        "max_handle_delta": MAX_HANDLE_DELTA,
        "max_private_growth_mb": MAX_PRIVATE_GROWTH_MB,
        "max_vram_growth_mb": MAX_VRAM_GROWTH_MB,
    }


def _peak_growth(series: list[float | None]) -> float | None:
    """Highest later value minus the first one, or None if any value is missing."""
    known = [value for value in series if value is not None]
    if len(known) != len(series):
        return None
    return max(known[1:], default=known[0]) - known[0]


def _mb_range(before: float | None, after: float | None, growth: float | None) -> str:
    if growth is None or before is None or after is None:
        return "not measured"
    return f"{growth:+.1f} MB ({before:.1f}->{after:.1f})"


def soak_summary(resources: dict[str, Any]) -> str:
    parts = [
        f"{name}: handles {p['handle_delta']:+d} ({p['handles_before']}->{p['handles_after']}), "
        f"private {_mb_range(p['private_mb_before'], p['private_mb_after'], p['private_mb_growth'])}, "
        f"VRAM {_mb_range(p['vram_mb_before'], p['vram_mb_after'], p['vram_mb_growth'])}"
        for name, p in resources["processes"].items()
    ]
    if resources["failures"]:
        parts.append("FAILED: " + ", ".join(resources["failures"]))
    return "; ".join(parts)


def run_soak(session: Any, player: Any, *, spec_id: str, name: str, frames: int) -> dict[str, Any]:
    """Drive a launched session for ``frames`` measured frames and return the gate result."""
    timings = FrameTimings()

    def _step(i: int) -> None:
        t = i / 60.0
        session.frame(player(x=0.0, z=4.3, yaw=0.6 * math.sin(t * 2.0), side=i % 2), t)

    resources = SoakResources(session)
    for i in range(SOAK_WARMUP_FRAMES):
        _step(i)
    require_peers_active(session, f"{spec_id}:warmup")

    sample_after = {math.ceil(frames * k / SOAK_SAMPLES) for k in range(1, SOAK_SAMPLES + 1)}
    resources.sample(0)
    try:
        with timings:
            for i in range(1, frames + 1):
                t0 = time.perf_counter_ns()
                _step(SOAK_WARMUP_FRAMES + i - 1)
                timings.add(session, (time.perf_counter_ns() - t0) / 1e6)
                if i in sample_after:
                    resources.sample(i)
            require_peers_active(session, spec_id)
    except Exception as exc:
        exc.soak_resources = resources.evaluate()  # type: ignore[attr-defined]
        raise

    usage = resources.evaluate()
    return {
        "id": spec_id,
        "name": name,
        "passed": not usage["failures"],
        "metrics": {"frames": frames, "resources": usage, "frame_timing": timings.metrics()},
        "summary": f"{soak_summary(usage)}; {timings.summary()}",
    }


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
            "Memory growth is the highest later sample minus the first. Adapters are measured as whole "
            "process trees.",
            "",
            "| Process | PIDs | Handles | Private memory | Dedicated VRAM |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
        for name, p in usage["processes"].items():
            lines.append(
                f"| {name} | {', '.join(map(str, p['pids']))} "
                f"| {p['handle_delta']:+d} ({p['handles_before']}->{p['handles_after']}) "
                f"| {_mb_range(p['private_mb_before'], p['private_mb_after'], p['private_mb_growth'])} "
                f"| {_mb_range(p['vram_mb_before'], p['vram_mb_after'], p['vram_mb_growth'])} |"
            )
        names = list(usage["processes"])
        lines += [
            "",
            "Private memory / dedicated VRAM in MB after each block of measured frames:",
            "",
            f"| Frame | {' | '.join(names)} |",
            f"| ---: |{' ---: |' * len(names)}",
        ]
        for sample in usage["samples"]:
            cells = []
            for name in names:
                p = sample["processes"][name]
                cells.append(
                    " / ".join("-" if mb is None else f"{mb:.1f}" for mb in (p["private_mb"], p["vram_mb"]))
                )
            lines.append(f"| {sample['frame']} | {' | '.join(cells)} |")
        lines.append("")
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
    timings = FrameTimings(label=label)
    with timings:
        for idx in range(-BENCH_WARMUP_FRAMES, frames):
            is_warmup = idx < 0
            segment = "partial" if is_warmup else segments[min(2, idx * 3 // frames)]
            pose = player(x=0.0, z=4.3, yaw=0.0, side=0) if is_warmup else poses[segment]
            session.frame(pose, (idx + BENCH_WARMUP_FRAMES) / 60.0)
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
                "upload_scale_ms": f"{m['surf_ms']:.4f}",
                "present_ms": "0.0000",
                "e2e_frame_ms": f"{e2e_ms:.4f}",
                "notes": notes,
            }
            for key in (
                "dispatch_ms", "host_wait_first_ms", "host_wait_second_ms", "ipc_overhead_ms",
                "flip_ms", "mask_ms", "copy_blend_ms", "facade_trim_ms",
            ):
                row[key] = f"{m[key]:.4f}"
            for aid in ids:
                for key in ("render_ms", "readback_ms", "convert_ms", "ipc_send_ms"):
                    row[f"{aid}_{key}"] = f"{tel.get(aid, {}).get(key, 0.0):.4f}"
            rows.append(row)
        require_peers_active(session, gate_name)

    return {
        "frames": len(e2e),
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
                    "| Resolution | Transport | Frames | p50 | p95 | p99 | Max | p50 speedup vs CPU |",
                    "| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            for transport in ("gpu", "cpu"):
                stats = m.get(transport)
                if stats is None:
                    lines.append(f"| {res} | {transport} | no result | - | - | - | - | - |")
                    continue
                speedup = m.get("speedup_vs_cpu") if transport == "gpu" else None
                lines.append(
                    f"| {res} | {transport} | {stats['frames']} | {stats['e2e_p50_ms']:.3f} "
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

    timed: list[tuple[str, dict[str, Any]]] = []
    for gate in gates:
        metrics = gate.get("metrics", {})
        if "frame_timing" in metrics:
            label = metrics["frame_timing"]["label"]
            timed.append((f"{gate['name']}{f' [{label}]' if label else ''}", metrics["frame_timing"]))
        for res, res_metrics in metrics.get("resolutions", {}).items():
            timed += [
                (f"{gate['id']} {res} {transport}", timing)
                for transport, timing in res_metrics["frame_timings"].items()
            ]

    lines: list[str] = []
    for title, timing in timed:
        lines += [
            f"### Slowest frames: {title}",
            "",
            f"{timing['frames']} frames, p50 {timing['e2e_p50_ms']:.1f} ms, "
            f"{timing['hitch_frames']} over {timing['hitch_threshold_ms']:.0f} ms. All times in ms.",
            "",
            "| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |",
            "| ---: | ---: | :--- | ---: | :--- | :--- |",
        ]
        lines += [
            f"| {f['frame_id']} | {_num(f['e2e_ms'])} | {f['straggler_id']} "
            f"| {_num(f['host_wait_first_ms'])} / {_num(f['host_wait_second_ms'])} "
            f"| {_per_adapter(f['fence_wait_ms'])} | {_per_adapter(f['render_ms'])} |"
            for f in timing["slowest_frames"]
        ]
        lines.append("")
    return lines
