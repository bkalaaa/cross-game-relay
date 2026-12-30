"""Authoritative Phase 5 two-phase native control handoff FSM (Section 7.1-7.3).

Pure, deterministic state machine emitting explicit outgoing wire actions so
every transition, timeout, NACK, and disconnect fault can be tested without
sockets or subprocesses. Preserves INV-02 (no engine/world names) and INV-06
(no facing guard; proximity or inward velocity triggers prepare).
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from enum import Enum
from typing import Any

from relay.transport.framing import (
    ERR_HANDOFF_NACK,
    ERR_INPUT_EPOCH_STALE,
    ERR_RESERVATION_EXPIRED,
)


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_positive_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value)) and float(value) > 0.0


class HandoffState(str, Enum):
    """Authoritative states for the two-phase portal handoff coordinator."""

    ACTIVE_SOURCE = "ACTIVE_SOURCE"
    APPROACHING = "APPROACHING"
    FREEZING = "FREEZING"
    COMMITTING = "COMMITTING"
    AWAITING_ACK = "AWAITING_ACK"
    ACTIVE_DEST = "ACTIVE_DEST"
    ROLLBACK = "ROLLBACK"
    SEALED_FALLBACK = "SEALED_FALLBACK"
    EMERGENCY_EXIT = "EMERGENCY_EXIT"


@dataclass(frozen=True)
class HandoffAction:
    """Outgoing protocol message emitted deterministically by HandoffFSM."""

    target_world_id: str
    message: dict[str, Any]


class HandoffFSM:
    """Host-authoritative 2PC handoff coordinator with exact frozen-pose rollback."""

    def __init__(
        self,
        source_world_id: str,
        dest_world_id: str,
        portal_id: str,
        prepare_radius_m: float = 3.0,
        prepare_ttl_ms: int = 5000,
        freeze_timeout_ms: int = 1000,
        ack_timeout_ms: int = 1000,
    ) -> None:
        if not isinstance(source_world_id, str) or not source_world_id:
            raise ValueError("source_world_id must be a non-empty string")
        if not isinstance(dest_world_id, str) or not dest_world_id:
            raise ValueError("dest_world_id must be a non-empty string")
        if source_world_id == dest_world_id:
            raise ValueError("source_world_id and dest_world_id must differ")
        if not isinstance(portal_id, str) or not portal_id:
            raise ValueError("portal_id must be a non-empty string")
        if not _is_positive_number(prepare_radius_m):
            raise ValueError(f"prepare_radius_m must be finite and > 0, got {prepare_radius_m!r}")
        if not _is_strict_int(prepare_ttl_ms) or prepare_ttl_ms <= 0:
            raise ValueError(f"prepare_ttl_ms must be a positive int, got {prepare_ttl_ms!r}")
        if not _is_strict_int(freeze_timeout_ms) or freeze_timeout_ms <= 0:
            raise ValueError(f"freeze_timeout_ms must be a positive int, got {freeze_timeout_ms!r}")
        if not _is_strict_int(ack_timeout_ms) or ack_timeout_ms <= 0:
            raise ValueError(f"ack_timeout_ms must be a positive int, got {ack_timeout_ms!r}")

        self.source_world_id = source_world_id
        self.dest_world_id = dest_world_id
        self.portal_id = portal_id
        self.prepare_radius_m = float(prepare_radius_m)
        self.prepare_ttl_ms = prepare_ttl_ms
        self.freeze_timeout_ms = freeze_timeout_ms
        self.ack_timeout_ms = ack_timeout_ms

        self.state = HandoffState.ACTIVE_SOURCE
        self.active_owner_id: str | None = source_world_id
        self.input_epoch: int = 1
        self.crossing_seq: int = 0
        self.reservation_id: str | None = None
        self.dest_ready: bool = False
        self.portal_sealed: bool = False
        self.session_terminated: bool = False
        self.clamped_at_threshold: bool = False
        self.last_error_code: int | None = None
        self.last_reason: str = ""

        self.frozen_snapshot: dict[str, Any] | None = None
        self.last_safe_exit_poses: dict[str, dict[str, Any]] = {}
        self.ownership_trace: list[dict[str, Any]] = []
        self.suppress_os_input_by_world: dict[str, bool] = {
            source_world_id: False,
            dest_world_id: True,
        }
        self.held_actions_by_world: dict[str, list[str]] = {
            source_world_id: [],
            dest_world_id: [],
        }
        self.disconnected_worlds: set[str] = set()

        self._reservation_counter: int = 0
        self._prepare_started_ms: float | None = None
        self._freeze_started_ms: float | None = None
        self._ack_started_ms: float | None = None
        self._last_now_ms: float | None = None
        self._trace_seq: int = 0

        self._record_ownership(event="init", now_ms=None)

    def _record_ownership(self, *, event: str, now_ms: float | None) -> None:
        owners = [
            wid
            for wid in (self.source_world_id, self.dest_world_id)
            if not self.suppress_os_input_by_world.get(wid, True)
        ]
        timestamp = self._last_now_ms if now_ms is None else float(now_ms)
        self.ownership_trace.append(
            {
                "seq": self._trace_seq,
                "now_ms": timestamp,
                "state": self.state.value,
                "event": event,
                "active_owner_id": self.active_owner_id,
                "input_epoch": self.input_epoch,
                "owners": owners,
                "suppress_os_input_by_world": dict(self.suppress_os_input_by_world),
            }
        )
        self._trace_seq += 1

    def _begin_prepare(
        self,
        *,
        predicted_pose: dict[str, Any],
        predicted_vel: list[float],
        now_ms: float,
    ) -> list[HandoffAction]:
        self._reservation_counter += 1
        self.reservation_id = f"{self.portal_id}:res:{self._reservation_counter}"
        self.dest_ready = False
        self.clamped_at_threshold = False
        self._prepare_started_ms = float(now_ms)
        self.state = HandoffState.APPROACHING
        self._record_ownership(event="handoff_prepare", now_ms=now_ms)
        return [
            HandoffAction(
                target_world_id=self.dest_world_id,
                message={
                    "type": "handoff_prepare",
                    "reservation_id": self.reservation_id,
                    "portal_id": self.portal_id,
                    "predicted_pose": copy.deepcopy(predicted_pose),
                    "predicted_vel": list(predicted_vel),
                    "ttl_ms": self.prepare_ttl_ms,
                },
            )
        ]

    def _cancel_prepare(
        self,
        *,
        reason: str,
        error_code: int | None,
        now_ms: float,
        event: str,
    ) -> list[HandoffAction]:
        res_id = self.reservation_id
        self.reservation_id = None
        self.dest_ready = False
        self.clamped_at_threshold = False
        self._prepare_started_ms = None
        self.last_error_code = error_code
        self.last_reason = reason
        self.state = HandoffState.ACTIVE_SOURCE
        self._record_ownership(event=event, now_ms=now_ms)
        return [
            HandoffAction(
                target_world_id=self.dest_world_id,
                message={
                    "type": "handoff_abort",
                    "reservation_id": res_id,
                    "crossing_seq": self.crossing_seq,
                    "input_epoch": self.input_epoch,
                    "reason": reason,
                },
            )
        ]

    def _rollback(
        self,
        *,
        reason: str,
        error_code: int,
        notify_dest: bool,
        now_ms: float | None = None,
    ) -> list[HandoffAction]:
        old_res_id = self.reservation_id
        old_epoch = self.input_epoch
        snap = self.frozen_snapshot

        self._prepare_started_ms = None
        self._freeze_started_ms = None
        self._ack_started_ms = None
        self.last_error_code = error_code
        self.last_reason = reason
        self.state = HandoffState.ROLLBACK
        self._record_ownership(event="rollback_begin", now_ms=now_ms)

        actions: list[HandoffAction] = []
        if notify_dest:
            actions.append(
                HandoffAction(
                    target_world_id=self.dest_world_id,
                    message={
                        "type": "handoff_abort",
                        "reservation_id": old_res_id,
                        "crossing_seq": self.crossing_seq,
                        "input_epoch": old_epoch,
                        "reason": reason,
                    },
                )
            )

        self.input_epoch += 1
        src_msg: dict[str, Any] = {
            "type": "handoff_abort",
            "reservation_id": old_res_id,
            "crossing_seq": self.crossing_seq,
            "input_epoch": self.input_epoch,
            "reason": reason,
        }
        if snap is not None:
            src_msg["frozen_pose"] = copy.deepcopy(snap["frozen_pose"])
            src_msg["frozen_vel"] = list(snap["frozen_vel"])
            src_msg["ang_vel"] = list(snap["ang_vel"])
            src_msg["held_actions"] = list(snap["held_actions"])
        actions.append(HandoffAction(target_world_id=self.source_world_id, message=src_msg))

        self.portal_sealed = True
        self.reservation_id = None
        self.dest_ready = False
        self.clamped_at_threshold = False
        self.frozen_snapshot = None
        self.active_owner_id = self.source_world_id
        self.suppress_os_input_by_world[self.source_world_id] = False
        self.suppress_os_input_by_world[self.dest_world_id] = True
        self.held_actions_by_world[self.source_world_id] = (
            list(snap["held_actions"]) if snap is not None else []
        )
        self.held_actions_by_world[self.dest_world_id] = []
        self.state = HandoffState.ACTIVE_SOURCE
        self._record_ownership(event="rollback_complete_sealed", now_ms=now_ms)
        return actions

    def _emergency_exit(
        self,
        *,
        dead_world_id: str,
        now_ms: float | None = None,
    ) -> list[HandoffAction]:
        surviving = (
            self.dest_world_id
            if dead_world_id == self.source_world_id
            else self.source_world_id
        )
        self._prepare_started_ms = None
        self._freeze_started_ms = None
        self._ack_started_ms = None
        self.reservation_id = None
        self.dest_ready = False
        self.clamped_at_threshold = False
        self.frozen_snapshot = None
        self.portal_sealed = True
        self.input_epoch += 1
        self.last_reason = f"ACTIVE_WORLD_DISCONNECTED:{dead_world_id}"
        self.suppress_os_input_by_world[dead_world_id] = True
        self.held_actions_by_world[dead_world_id] = []
        self.state = HandoffState.EMERGENCY_EXIT

        if surviving not in self.disconnected_worlds and surviving in self.last_safe_exit_poses:
            safe_pose = copy.deepcopy(self.last_safe_exit_poses[surviving])
            self.active_owner_id = surviving
            self.suppress_os_input_by_world[surviving] = False
            self.session_terminated = False
            self._record_ownership(event="emergency_exit_recovery", now_ms=now_ms)
            return [
                HandoffAction(
                    target_world_id=surviving,
                    message={
                        "type": "handoff_finalize",
                        "crossing_seq": self.crossing_seq,
                        "input_epoch": self.input_epoch,
                        "new_role": "active",
                        "suppress_os_polling": False,
                        "recovery": True,
                        "safe_exit_pose": safe_pose,
                        "reason": self.last_reason,
                    },
                )
            ]

        self.active_owner_id = None
        self.suppress_os_input_by_world[surviving] = True
        self.session_terminated = True
        self._record_ownership(event="emergency_exit_terminated", now_ms=now_ms)
        return []

    def on_player_motion(
        self,
        dist_m: float,
        inward_vel_mps: float,
        predicted_pose: dict[str, Any],
        predicted_vel: list[float],
        now_ms: float,
    ) -> list[HandoffAction]:
        """Update approach/reservation state without any portal-facing guard (INV-06)."""
        if self.session_terminated or self.state == HandoffState.EMERGENCY_EXIT:
            return []
        self._last_now_ms = float(now_ms)
        if not (math.isfinite(dist_m) and math.isfinite(inward_vel_mps)):
            return []

        if self.state == HandoffState.ACTIVE_SOURCE:
            if self.portal_sealed:
                return []
            # INV-06: Trigger on proximity OR inward velocity regardless of camera facing.
            if dist_m <= self.prepare_radius_m or inward_vel_mps > 0.0:
                return self._begin_prepare(
                    predicted_pose=predicted_pose,
                    predicted_vel=predicted_vel,
                    now_ms=now_ms,
                )
            return []

        if self.state == HandoffState.APPROACHING:
            expired = (
                self._prepare_started_ms is not None
                and (float(now_ms) - self._prepare_started_ms) >= self.prepare_ttl_ms
            )
            outside = dist_m > self.prepare_radius_m and inward_vel_mps <= 0.0
            if expired:
                return self._cancel_prepare(
                    reason="TTL_EXPIRED",
                    error_code=ERR_RESERVATION_EXPIRED,
                    now_ms=now_ms,
                    event="prepare_ttl_expired",
                )
            if outside:
                return self._cancel_prepare(
                    reason="LEFT_PREPARE_VOLUME",
                    error_code=None,
                    now_ms=now_ms,
                    event="prepare_left_volume",
                )
        return []

    def on_handoff_ready(
        self,
        reservation_id: str,
        ready: bool,
        reason: str = "",
    ) -> list[HandoffAction]:
        """Handle destination readiness reply for the active reservation."""
        if self.state != HandoffState.APPROACHING:
            return []
        if reservation_id != self.reservation_id:
            return []

        if ready:
            self.dest_ready = True
            self.last_reason = reason
            return []

        self.dest_ready = False
        self.reservation_id = None
        self._prepare_started_ms = None
        self.clamped_at_threshold = False
        self.portal_sealed = True
        self.last_error_code = ERR_HANDOFF_NACK
        self.last_reason = reason or "DEST_NOT_READY"
        self.active_owner_id = self.source_world_id
        self.suppress_os_input_by_world[self.source_world_id] = False
        self.suppress_os_input_by_world[self.dest_world_id] = True
        self.state = HandoffState.SEALED_FALLBACK
        self._record_ownership(event="dest_nack_sealed", now_ms=None)
        return []

    def on_swept_crossing(
        self,
        now_ms: float,
        predicted_pose: dict[str, Any] | None = None,
        predicted_vel: list[float] | None = None,
    ) -> tuple[bool, list[HandoffAction]]:
        """Gate swept portal crossings on dest_ready; return (clamped, actions)."""
        if self.session_terminated or self.state == HandoffState.EMERGENCY_EXIT:
            return (True, [])
        self._last_now_ms = float(now_ms)

        if self.state == HandoffState.SEALED_FALLBACK or self.portal_sealed:
            self.clamped_at_threshold = True
            return (True, [])

        if self.state == HandoffState.ACTIVE_SOURCE:
            # Fast-path sprint/teleport without prior approach frames: clamp and prepare.
            actions = self._begin_prepare(
                predicted_pose=predicted_pose if predicted_pose is not None else {},
                predicted_vel=predicted_vel if predicted_vel is not None else [0.0, 0.0, 0.0],
                now_ms=now_ms,
            )
            self.clamped_at_threshold = True
            return (True, actions)

        if self.state == HandoffState.APPROACHING:
            if (
                self._prepare_started_ms is not None
                and (float(now_ms) - self._prepare_started_ms) >= self.prepare_ttl_ms
            ):
                actions = self._cancel_prepare(
                    reason="TTL_EXPIRED",
                    error_code=ERR_RESERVATION_EXPIRED,
                    now_ms=now_ms,
                    event="prepare_ttl_expired",
                )
                self.clamped_at_threshold = True
                return (True, actions)
            if not self.dest_ready:
                self.clamped_at_threshold = True
                return (True, [])

            self.clamped_at_threshold = False
            self.crossing_seq += 1
            self._prepare_started_ms = None
            self._freeze_started_ms = float(now_ms)
            self.active_owner_id = None
            self.suppress_os_input_by_world[self.source_world_id] = True
            self.suppress_os_input_by_world[self.dest_world_id] = True
            self.state = HandoffState.FREEZING
            self._record_ownership(event="handoff_freeze", now_ms=now_ms)
            return (
                False,
                [
                    HandoffAction(
                        target_world_id=self.source_world_id,
                        message={
                            "type": "handoff_freeze",
                            "crossing_seq": self.crossing_seq,
                            "reservation_id": self.reservation_id,
                            "input_epoch": self.input_epoch,
                        },
                    )
                ],
            )

        return (True, [])

    def on_handoff_freeze_ack(
        self,
        crossing_seq: int,
        frozen_pose: dict[str, Any],
        frozen_vel: list[float],
        ang_vel: list[float],
        held_actions: list[str],
        transformed_pose: dict[str, Any],
        transformed_vel: list[float],
        transformed_ang_vel: list[float],
        now_ms: float,
    ) -> list[HandoffAction]:
        """Snapshot exact rollback pose from source and emit handoff_commit to dest."""
        if self.state != HandoffState.FREEZING:
            return []
        if not _is_strict_int(crossing_seq) or crossing_seq != self.crossing_seq:
            return []

        self._last_now_ms = float(now_ms)
        held_copy = [str(action) for action in held_actions]
        self.frozen_snapshot = {
            "frozen_pose": copy.deepcopy(frozen_pose),
            "frozen_vel": list(frozen_vel),
            "ang_vel": list(ang_vel),
            "held_actions": held_copy,
        }
        self._freeze_started_ms = None
        self.input_epoch += 1
        self.state = HandoffState.COMMITTING
        self._record_ownership(event="handoff_commit", now_ms=now_ms)

        commit_action = HandoffAction(
            target_world_id=self.dest_world_id,
            message={
                "type": "handoff_commit",
                "reservation_id": self.reservation_id,
                "crossing_seq": self.crossing_seq,
                "input_epoch": self.input_epoch,
                "exact_pose": copy.deepcopy(transformed_pose),
                "exact_vel": list(transformed_vel),
                "ang_vel": list(transformed_ang_vel),
                "held_actions": list(held_copy),
            },
        )
        self._ack_started_ms = float(now_ms)
        self.state = HandoffState.AWAITING_ACK
        self._record_ownership(event="awaiting_ack", now_ms=now_ms)
        return [commit_action]

    def on_handoff_ack(
        self,
        reservation_id: str,
        crossing_seq: int,
        input_epoch: int,
        accepted: bool,
        actual_pose: dict[str, Any] | None = None,
        reason: str = "",
    ) -> list[HandoffAction]:
        """Atomically flip ownership on accepted ACK, or roll back on NACK."""
        if self.state != HandoffState.AWAITING_ACK:
            return []
        if not _is_strict_int(input_epoch) or input_epoch != self.input_epoch:
            self.last_error_code = ERR_INPUT_EPOCH_STALE
            self.last_reason = "INPUT_EPOCH_STALE"
            return []
        if reservation_id != self.reservation_id:
            return []
        if not _is_strict_int(crossing_seq) or crossing_seq != self.crossing_seq:
            return []

        if not accepted:
            return self._rollback(
                reason=reason or "HANDOFF_NACK",
                error_code=ERR_HANDOFF_NACK,
                notify_dest=True,
                now_ms=None,
            )

        held_actions = (
            list(self.frozen_snapshot["held_actions"])
            if self.frozen_snapshot is not None
            else []
        )
        if self.frozen_snapshot is not None:
            self.last_safe_exit_poses[self.source_world_id] = copy.deepcopy(
                self.frozen_snapshot["frozen_pose"]
            )
        if actual_pose is not None:
            self.last_safe_exit_poses[self.dest_world_id] = copy.deepcopy(actual_pose)

        self._ack_started_ms = None
        self.reservation_id = None
        self.dest_ready = False
        self.frozen_snapshot = None
        self.last_error_code = None
        self.last_reason = reason
        self.active_owner_id = self.dest_world_id
        self.suppress_os_input_by_world[self.source_world_id] = True
        self.suppress_os_input_by_world[self.dest_world_id] = False
        self.held_actions_by_world[self.source_world_id] = []
        self.held_actions_by_world[self.dest_world_id] = list(held_actions)
        self.state = HandoffState.ACTIVE_DEST
        self._record_ownership(event="handoff_finalize", now_ms=None)

        return [
            HandoffAction(
                target_world_id=self.source_world_id,
                message={
                    "type": "handoff_finalize",
                    "crossing_seq": self.crossing_seq,
                    "input_epoch": self.input_epoch,
                    "new_role": "observer",
                    "suppress_os_polling": True,
                    "release_held_actions": list(held_actions),
                },
            ),
            HandoffAction(
                target_world_id=self.dest_world_id,
                message={
                    "type": "handoff_finalize",
                    "crossing_seq": self.crossing_seq,
                    "input_epoch": self.input_epoch,
                    "new_role": "active",
                    "suppress_os_polling": False,
                    "apply_held_actions": list(held_actions),
                },
            ),
        ]

    def on_timeout(self, now_ms: float) -> list[HandoffAction]:
        """Advance reservation, freeze, and ACK timeout checks deterministically."""
        if self.session_terminated or self.state == HandoffState.EMERGENCY_EXIT:
            return []
        self._last_now_ms = float(now_ms)

        if self.state == HandoffState.APPROACHING:
            if (
                self._prepare_started_ms is not None
                and (float(now_ms) - self._prepare_started_ms) >= self.prepare_ttl_ms
            ):
                return self._cancel_prepare(
                    reason="TTL_EXPIRED",
                    error_code=ERR_RESERVATION_EXPIRED,
                    now_ms=now_ms,
                    event="prepare_ttl_expired",
                )
            return []

        if self.state == HandoffState.FREEZING:
            if (
                self._freeze_started_ms is not None
                and (float(now_ms) - self._freeze_started_ms) >= self.freeze_timeout_ms
            ):
                return self._rollback(
                    reason="FREEZE_TIMEOUT",
                    error_code=ERR_HANDOFF_NACK,
                    notify_dest=True,
                    now_ms=now_ms,
                )
            return []

        if self.state in (HandoffState.COMMITTING, HandoffState.AWAITING_ACK):
            if (
                self._ack_started_ms is not None
                and (float(now_ms) - self._ack_started_ms) >= self.ack_timeout_ms
            ):
                return self._rollback(
                    reason="ACK_TIMEOUT",
                    error_code=ERR_HANDOFF_NACK,
                    notify_dest=True,
                    now_ms=now_ms,
                )
            return []

        return []

    def on_peer_disconnect(self, world_id: str) -> list[HandoffAction]:
        """Contain inactive-peer disconnects or escalate active-world crashes."""
        if self.session_terminated or self.state == HandoffState.EMERGENCY_EXIT:
            return []
        if world_id not in (self.source_world_id, self.dest_world_id):
            return []

        self.disconnected_worlds.add(world_id)

        if world_id == self.dest_world_id:
            if self.state == HandoffState.APPROACHING:
                self.dest_ready = False
                self.reservation_id = None
                self._prepare_started_ms = None
                self.clamped_at_threshold = False
                self.portal_sealed = True
                self.last_error_code = ERR_HANDOFF_NACK
                self.last_reason = "DEST_DISCONNECTED"
                self.active_owner_id = self.source_world_id
                self.suppress_os_input_by_world[self.source_world_id] = False
                self.suppress_os_input_by_world[self.dest_world_id] = True
                self.state = HandoffState.SEALED_FALLBACK
                self._record_ownership(event="dest_disconnect_sealed", now_ms=None)
                return []
            if self.state in (
                HandoffState.FREEZING,
                HandoffState.COMMITTING,
                HandoffState.AWAITING_ACK,
            ):
                if self.source_world_id in self.disconnected_worlds:
                    return self._emergency_exit(dead_world_id=self.source_world_id, now_ms=None)
                return self._rollback(
                    reason="DEST_DISCONNECTED",
                    error_code=ERR_HANDOFF_NACK,
                    notify_dest=False,
                    now_ms=None,
                )
            if self.state == HandoffState.ACTIVE_DEST:
                return self._emergency_exit(dead_world_id=world_id, now_ms=None)
            self.portal_sealed = True
            self.last_reason = "DEST_DISCONNECTED"
            return []

        # world_id == self.source_world_id
        if self.state == HandoffState.ACTIVE_DEST:
            self.portal_sealed = True
            self.last_reason = "INACTIVE_PEER_DISCONNECTED"
            self.suppress_os_input_by_world[self.source_world_id] = True
            self.held_actions_by_world[self.source_world_id] = []
            self._record_ownership(event="inactive_peer_disconnect_sealed", now_ms=None)
            return []

        return self._emergency_exit(dead_world_id=world_id, now_ms=None)

    def on_peer_reconnected(self, world_id: str) -> None:
        """Unseal the doorway after a peer reconnects and passes hello_ack."""
        self.disconnected_worlds.discard(world_id)
        if self.session_terminated or self.state == HandoffState.EMERGENCY_EXIT:
            return
        if self.state == HandoffState.ACTIVE_DEST:
            if world_id == self.source_world_id and self.portal_sealed:
                self.portal_sealed = False
                self.last_error_code = None
                self.last_reason = "PEER_RECONNECTED"
                self._record_ownership(event="peer_reconnected_unsealed", now_ms=None)
            return
        if world_id != self.dest_world_id:
            return
        if self.state == HandoffState.SEALED_FALLBACK or (
            self.state == HandoffState.ACTIVE_SOURCE and self.portal_sealed
        ):
            self.portal_sealed = False
            self.dest_ready = False
            self.last_error_code = None
            self.last_reason = "PEER_RECONNECTED"
            self.state = HandoffState.ACTIVE_SOURCE
            self._record_ownership(event="peer_reconnected_unsealed", now_ms=None)

    def swap_roles_for_return(self) -> None:
        """Swap source and destination roles after ACTIVE_DEST for symmetric return."""
        if self.state != HandoffState.ACTIVE_DEST:
            raise ValueError(
                f"swap_roles_for_return requires ACTIVE_DEST, got {self.state.value}"
            )
        self.source_world_id, self.dest_world_id = self.dest_world_id, self.source_world_id
        self.reservation_id = None
        self.dest_ready = False
        self.clamped_at_threshold = False
        self.frozen_snapshot = None
        self.state = HandoffState.ACTIVE_SOURCE
        self._record_ownership(event="swap_roles_for_return", now_ms=None)

    def validate_input_packet(self, world_id: str, input_epoch: int) -> bool:
        """Accept locomotion input only from the active owner on the current epoch."""
        if self.session_terminated:
            return False
        if not _is_strict_int(input_epoch):
            return False
        if world_id != self.active_owner_id:
            return False
        if input_epoch != self.input_epoch:
            return False
        if self.suppress_os_input_by_world.get(world_id, True):
            return False
        return True
