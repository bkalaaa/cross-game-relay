"""Shared gate helpers for the Phase 2 Step 2A / 2B hardware verification runners."""

from __future__ import annotations

import heapq
import statistics
from typing import Any, Callable

HITCH_MS = 100.0
SLOWEST_FRAMES_KEPT = 5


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


def exited_process_note(handle_counts: dict[str, int]) -> str:
    """Describe zero handle counts, or "" if none. A live process never has 0 handles."""
    dead = [name for name, count in handle_counts.items() if count <= 0]
    return f"INVALID: zero handle count (process had exited): {', '.join(dead)}" if dead else ""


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
            timed.append((f"{gate['id']} {res}", res_metrics["frame_timing"]))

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
