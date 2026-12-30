"""Phase 5 fault-injection tests for the authoritative 2PC handoff FSM."""

from __future__ import annotations

import unittest
from typing import Any

from relay.session import HandoffAction, HandoffFSM, HandoffState
from relay.transport import (
    ERR_HANDOFF_NACK,
    ERR_INPUT_EPOCH_STALE,
    ERR_RESERVATION_EXPIRED,
)


def _pose(x: float = 0.0, y: float = 1.6, z: float = 0.5, yaw: float = 0.0) -> dict[str, Any]:
    return {"pos": [x, y, z], "yaw": yaw, "pitch": 0.0}


class HandoffFaultTests(unittest.TestCase):
    def _make_fsm(self, **kwargs: Any) -> HandoffFSM:
        return HandoffFSM("world_a", "world_b", "portal_ab", **kwargs)

    def _advance_to_freezing(
        self,
        fsm: HandoffFSM,
        *,
        now_ms: float = 100.0,
        dist_m: float = 1.5,
        inward_vel_mps: float = 2.0,
        pose: dict[str, Any] | None = None,
        vel: list[float] | None = None,
    ) -> tuple[str, list[HandoffAction]]:
        p = pose if pose is not None else _pose(z=dist_m)
        v = vel if vel is not None else [0.0, 0.0, -inward_vel_mps]
        prep = fsm.on_player_motion(dist_m, inward_vel_mps, p, v, now_ms)
        self.assertEqual(len(prep), 1)
        res_id = prep[0].message["reservation_id"]
        self.assertEqual(fsm.state, HandoffState.APPROACHING)
        fsm.on_handoff_ready(res_id, True)
        clamped, freeze_actions = fsm.on_swept_crossing(now_ms + 10.0)
        self.assertFalse(clamped)
        self.assertEqual(fsm.state, HandoffState.FREEZING)
        return res_id, freeze_actions

    def _advance_to_awaiting_ack(
        self,
        fsm: HandoffFSM,
        *,
        now_ms: float = 100.0,
        held_actions: list[str] | None = None,
        frozen_pose: dict[str, Any] | None = None,
        frozen_vel: list[float] | None = None,
        ang_vel: list[float] | None = None,
    ) -> tuple[str, int, int, list[HandoffAction]]:
        res_id, freeze_actions = self._advance_to_freezing(fsm, now_ms=now_ms)
        seq = freeze_actions[0].message["crossing_seq"]
        fp = frozen_pose if frozen_pose is not None else _pose(x=0.25, y=1.6, z=0.05, yaw=0.1)
        fv = frozen_vel if frozen_vel is not None else [0.0, 0.0, -3.5]
        av = ang_vel if ang_vel is not None else [0.0, 0.2, 0.0]
        held = held_actions if held_actions is not None else ["W", "Shift"]
        commit_actions = fsm.on_handoff_freeze_ack(
            crossing_seq=seq,
            frozen_pose=fp,
            frozen_vel=fv,
            ang_vel=av,
            held_actions=held,
            transformed_pose=_pose(x=-0.25, y=1.6, z=0.05, yaw=3.24159),
            transformed_vel=[0.0, 0.0, 3.5],
            transformed_ang_vel=[0.0, 0.2, 0.0],
            now_ms=now_ms + 20.0,
        )
        self.assertEqual(fsm.state, HandoffState.AWAITING_ACK)
        self.assertEqual(len(commit_actions), 1)
        return res_id, seq, commit_actions[0].message["input_epoch"], commit_actions

    def test_error_codes_and_constructor_validation(self) -> None:
        self.assertEqual(ERR_HANDOFF_NACK, 5001)
        self.assertEqual(ERR_RESERVATION_EXPIRED, 5002)
        self.assertEqual(ERR_INPUT_EPOCH_STALE, 5003)

        with self.assertRaises(ValueError):
            HandoffFSM("", "world_b", "p")
        with self.assertRaises(ValueError):
            HandoffFSM("world_a", "world_a", "p")
        with self.assertRaises(ValueError):
            HandoffFSM("world_a", "world_b", "")
        with self.assertRaises(ValueError):
            HandoffFSM("world_a", "world_b", "p", prepare_radius_m=0.0)
        with self.assertRaises(ValueError):
            HandoffFSM("world_a", "world_b", "p", prepare_ttl_ms=False)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            HandoffFSM("world_a", "world_b", "p", freeze_timeout_ms=float("nan"))  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            HandoffFSM("world_a", "world_b", "p", prepare_ttl_ms=0.5)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            HandoffFSM("world_a", "world_b", "p", ack_timeout_ms=-5)

    def test_backward_crossing_without_facing_guard(self) -> None:
        fsm = self._make_fsm(prepare_radius_m=3.0)
        # Player starts beyond prepare_radius_m, facing away, moving backward toward portal.
        backward_pose = _pose(x=0.0, y=1.6, z=4.5, yaw=0.0)
        backward_vel = [0.0, 0.0, 3.8]
        # Non-finite values fail closed.
        self.assertEqual(fsm.on_player_motion(float("nan"), 3.8, backward_pose, backward_vel, 5.0), [])
        self.assertEqual(fsm.state, HandoffState.ACTIVE_SOURCE)

        prep = fsm.on_player_motion(4.5, 3.8, backward_pose, backward_vel, 10.0)
        self.assertEqual(len(prep), 1)
        self.assertEqual(prep[0].target_world_id, "world_b")
        self.assertEqual(prep[0].message["type"], "handoff_prepare")
        self.assertEqual(prep[0].message["portal_id"], "portal_ab")
        self.assertEqual(prep[0].message["ttl_ms"], 5000)
        self.assertEqual(fsm.state, HandoffState.APPROACHING)
        res_id = prep[0].message["reservation_id"]

        self.assertEqual(fsm.on_handoff_ready(res_id, True), [])
        clamped, freeze = fsm.on_swept_crossing(50.0)
        self.assertFalse(clamped)
        self.assertEqual(fsm.state, HandoffState.FREEZING)
        self.assertIsNone(fsm.active_owner_id)
        self.assertTrue(fsm.suppress_os_input_by_world["world_a"])
        self.assertTrue(fsm.suppress_os_input_by_world["world_b"])
        self.assertEqual(freeze[0].target_world_id, "world_a")
        self.assertEqual(freeze[0].message["type"], "handoff_freeze")
        seq = freeze[0].message["crossing_seq"]

        # Duplicate / stale crossing_seq ignored.
        self.assertEqual(
            fsm.on_handoff_freeze_ack(
                seq + 99, backward_pose, backward_vel, [0.0, 0.0, 0.0], ["S"],
                backward_pose, [0.0, 0.0, -3.8], [0.0, 0.0, 0.0], 55.0,
            ),
            [],
        )
        self.assertEqual(fsm.state, HandoffState.FREEZING)

        epoch_before = fsm.input_epoch
        commit = fsm.on_handoff_freeze_ack(
            crossing_seq=seq,
            frozen_pose=_pose(x=0.0, y=1.6, z=0.04, yaw=0.0),
            frozen_vel=[0.0, 0.0, 3.8],
            ang_vel=[0.0, 0.0, 0.0],
            held_actions=["S"],
            transformed_pose=_pose(x=0.0, y=1.6, z=0.04, yaw=3.14159265),
            transformed_vel=[0.0, 0.0, -3.8],
            transformed_ang_vel=[0.0, 0.0, 0.0],
            now_ms=60.0,
        )
        self.assertEqual(fsm.state, HandoffState.AWAITING_ACK)
        self.assertEqual(fsm.input_epoch, epoch_before + 1)
        self.assertEqual(commit[0].target_world_id, "world_b")
        self.assertEqual(commit[0].message["type"], "handoff_commit")
        self.assertEqual(commit[0].message["held_actions"], ["S"])
        commit_epoch = commit[0].message["input_epoch"]

        # Proximity trigger also works with zero inward velocity.
        prox_fsm = self._make_fsm(prepare_radius_m=3.0)
        prox_prep = prox_fsm.on_player_motion(2.5, 0.0, _pose(z=2.5), [0.0, 0.0, 0.0], 10.0)
        self.assertEqual(len(prox_prep), 1)
        self.assertEqual(prox_fsm.state, HandoffState.APPROACHING)

        finalize = fsm.on_handoff_ack(
            res_id, seq, commit_epoch, True, actual_pose=_pose(z=0.05, yaw=3.14159265)
        )
        self.assertEqual(fsm.state, HandoffState.ACTIVE_DEST)
        self.assertEqual(fsm.active_owner_id, "world_b")
        self.assertTrue(fsm.suppress_os_input_by_world["world_a"])
        self.assertFalse(fsm.suppress_os_input_by_world["world_b"])
        self.assertEqual(len(finalize), 2)
        src_fin, dst_fin = finalize
        self.assertEqual(src_fin.target_world_id, "world_a")
        self.assertEqual(src_fin.message["new_role"], "observer")
        self.assertTrue(src_fin.message["suppress_os_polling"])
        self.assertEqual(src_fin.message["release_held_actions"], ["S"])
        self.assertEqual(dst_fin.target_world_id, "world_b")
        self.assertEqual(dst_fin.message["new_role"], "active")
        self.assertFalse(dst_fin.message["suppress_os_polling"])
        self.assertEqual(dst_fin.message["apply_held_actions"], ["S"])

        states_seen = [e["state"] for e in fsm.ownership_trace]
        for expected in (
            HandoffState.ACTIVE_SOURCE.value,
            HandoffState.APPROACHING.value,
            HandoffState.FREEZING.value,
            HandoffState.COMMITTING.value,
            HandoffState.AWAITING_ACK.value,
            HandoffState.ACTIVE_DEST.value,
        ):
            self.assertIn(expected, states_seen)

    def test_ready_false_clamping_and_fast_path_sprint(self) -> None:
        fsm = self._make_fsm(prepare_radius_m=3.0)
        # Fast-path sprint crossing without prior approach frames clamps & starts prepare.
        clamped_fast, fast_actions = fsm.on_swept_crossing(10.0)
        self.assertTrue(clamped_fast)
        self.assertEqual(len(fast_actions), 1)
        self.assertEqual(fast_actions[0].message["type"], "handoff_prepare")
        self.assertEqual(fsm.state, HandoffState.APPROACHING)
        self.assertFalse(fsm.dest_ready)
        res_id = fast_actions[0].message["reservation_id"]

        # Mismatched reservation_id cannot mark dest ready.
        fsm.on_handoff_ready("wrong_res", True)
        self.assertFalse(fsm.dest_ready)

        # Crossing while dest_ready == False strictly clamps and never enters FREEZING.
        clamped, actions = fsm.on_swept_crossing(25.0)
        self.assertTrue(clamped)
        self.assertEqual(actions, [])
        self.assertEqual(fsm.state, HandoffState.APPROACHING)
        self.assertEqual(fsm.crossing_seq, 0)
        self.assertEqual(fsm.active_owner_id, "world_a")

        # Once matching reservation reports ready, crossing proceeds.
        fsm.on_handoff_ready(res_id, True)
        clamped_ok, freeze = fsm.on_swept_crossing(30.0)
        self.assertFalse(clamped_ok)
        self.assertEqual(fsm.state, HandoffState.FREEZING)
        self.assertEqual(freeze[0].message["type"], "handoff_freeze")

    def test_approaching_faults_leave_ttl_nack_disconnect_and_reconnect(self) -> None:
        # 1. Leaving prepare volume cancels reservation and stays unsealed.
        fsm_leave = self._make_fsm(prepare_radius_m=3.0)
        prep = fsm_leave.on_player_motion(2.0, 1.0, _pose(z=2.0), [0.0, 0.0, -1.0], 0.0)
        res_id = prep[0].message["reservation_id"]
        abort = fsm_leave.on_player_motion(4.0, 0.0, _pose(z=4.0), [0.0, 0.0, 0.0], 100.0)
        self.assertEqual(fsm_leave.state, HandoffState.ACTIVE_SOURCE)
        self.assertFalse(fsm_leave.portal_sealed)
        self.assertEqual(len(abort), 1)
        self.assertEqual(abort[0].target_world_id, "world_b")
        self.assertEqual(abort[0].message["type"], "handoff_abort")
        self.assertEqual(abort[0].message["reservation_id"], res_id)

        # 2. TTL expiry via on_timeout and via on_swept_crossing.
        fsm_ttl = self._make_fsm(prepare_ttl_ms=500)
        fsm_ttl.on_player_motion(2.0, 0.0, _pose(z=2.0), [0.0, 0.0, 0.0], 100.0)
        self.assertEqual(fsm_ttl.on_timeout(599.0), [])
        expired = fsm_ttl.on_timeout(600.0)
        self.assertEqual(fsm_ttl.state, HandoffState.ACTIVE_SOURCE)
        self.assertEqual(fsm_ttl.last_error_code, ERR_RESERVATION_EXPIRED)
        self.assertEqual(expired[0].message["type"], "handoff_abort")
        self.assertEqual(expired[0].message["reason"], "TTL_EXPIRED")

        fsm_ttl2 = self._make_fsm(prepare_ttl_ms=500)
        prep2 = fsm_ttl2.on_player_motion(2.0, 0.0, _pose(z=2.0), [0.0, 0.0, 0.0], 100.0)
        fsm_ttl2.on_handoff_ready(prep2[0].message["reservation_id"], True)
        clamped_exp, exp_actions = fsm_ttl2.on_swept_crossing(650.0)
        self.assertTrue(clamped_exp)
        self.assertEqual(fsm_ttl2.state, HandoffState.ACTIVE_SOURCE)
        self.assertEqual(fsm_ttl2.last_error_code, ERR_RESERVATION_EXPIRED)
        self.assertEqual(exp_actions[0].message["type"], "handoff_abort")

        # 3. Dest NACK (ready=False) -> SEALED_FALLBACK, source stays active.
        fsm_nack = self._make_fsm()
        prep_n = fsm_nack.on_player_motion(2.0, 1.0, _pose(z=2.0), [0.0, 0.0, -1.0], 0.0)
        self.assertEqual(
            fsm_nack.on_handoff_ready(prep_n[0].message["reservation_id"], False, "LOADING"),
            [],
        )
        self.assertEqual(fsm_nack.state, HandoffState.SEALED_FALLBACK)
        self.assertTrue(fsm_nack.portal_sealed)
        self.assertEqual(fsm_nack.last_error_code, ERR_HANDOFF_NACK)
        self.assertEqual(fsm_nack.active_owner_id, "world_a")
        self.assertTrue(fsm_nack.validate_input_packet("world_a", fsm_nack.input_epoch))
        self.assertEqual(fsm_nack.on_swept_crossing(50.0), (True, []))

        # 4. Dest disconnect -> SEALED_FALLBACK; reconnect unseals doorway.
        fsm_disc = self._make_fsm()
        fsm_disc.on_player_motion(2.0, 1.0, _pose(z=2.0), [0.0, 0.0, -1.0], 0.0)
        self.assertEqual(fsm_disc.on_peer_disconnect("world_b"), [])
        self.assertEqual(fsm_disc.state, HandoffState.SEALED_FALLBACK)
        self.assertTrue(fsm_disc.portal_sealed)
        self.assertEqual(fsm_disc.active_owner_id, "world_a")
        fsm_disc.on_peer_reconnected("world_b")
        self.assertEqual(fsm_disc.state, HandoffState.ACTIVE_SOURCE)
        self.assertFalse(fsm_disc.portal_sealed)
        prep_after = fsm_disc.on_player_motion(2.0, 1.0, _pose(z=2.0), [0.0, 0.0, -1.0], 200.0)
        self.assertEqual(len(prep_after), 1)
        self.assertEqual(fsm_disc.state, HandoffState.APPROACHING)

    def test_freezing_faults_timeout_dest_disconnect_and_source_crash(self) -> None:
        # Freeze timeout -> ROLLBACK + sealed doorway + epoch increment.
        fsm_to = self._make_fsm(freeze_timeout_ms=250)
        self._advance_to_freezing(fsm_to, now_ms=100.0)
        epoch_before = fsm_to.input_epoch
        self.assertEqual(fsm_to.on_timeout(359.0), [])
        actions = fsm_to.on_timeout(360.0)
        self.assertEqual(fsm_to.state, HandoffState.ACTIVE_SOURCE)
        self.assertTrue(fsm_to.portal_sealed)
        self.assertEqual(fsm_to.input_epoch, epoch_before + 1)
        self.assertEqual(fsm_to.active_owner_id, "world_a")
        self.assertEqual([a.target_world_id for a in actions], ["world_b", "world_a"])
        self.assertEqual(actions[0].message["type"], "handoff_abort")
        self.assertEqual(actions[1].message["type"], "handoff_abort")
        self.assertEqual(actions[1].message["input_epoch"], fsm_to.input_epoch)

        # Dest disconnect during FREEZING -> rollback without notifying dead dest.
        fsm_dd = self._make_fsm()
        self._advance_to_freezing(fsm_dd, now_ms=100.0)
        dd_actions = fsm_dd.on_peer_disconnect("world_b")
        self.assertEqual(fsm_dd.state, HandoffState.ACTIVE_SOURCE)
        self.assertTrue(fsm_dd.portal_sealed)
        self.assertEqual([a.target_world_id for a in dd_actions], ["world_a"])
        self.assertEqual(dd_actions[0].message["reason"], "DEST_DISCONNECTED")

        # Source crash during FREEZING -> EMERGENCY_EXIT (clean termination without safe pose).
        fsm_sc = self._make_fsm()
        self._advance_to_freezing(fsm_sc, now_ms=100.0)
        sc_actions = fsm_sc.on_peer_disconnect("world_a")
        self.assertEqual(fsm_sc.state, HandoffState.EMERGENCY_EXIT)
        self.assertTrue(fsm_sc.session_terminated)
        self.assertIsNone(fsm_sc.active_owner_id)
        self.assertTrue(fsm_sc.suppress_os_input_by_world["world_a"])
        self.assertTrue(fsm_sc.suppress_os_input_by_world["world_b"])
        self.assertEqual(sc_actions, [])

        # Source crash during FREEZING with healthy surviving safe exit pose -> recovery.
        fsm_sc2 = self._make_fsm()
        safe_b = _pose(x=1.0, y=1.6, z=2.0, yaw=3.14)
        fsm_sc2.last_safe_exit_poses["world_b"] = safe_b
        self._advance_to_freezing(fsm_sc2, now_ms=100.0)
        sc2_actions = fsm_sc2.on_peer_disconnect("world_a")
        self.assertEqual(fsm_sc2.state, HandoffState.EMERGENCY_EXIT)
        self.assertFalse(fsm_sc2.session_terminated)
        self.assertEqual(fsm_sc2.active_owner_id, "world_b")
        self.assertEqual(len(sc2_actions), 1)
        self.assertEqual(sc2_actions[0].target_world_id, "world_b")
        self.assertEqual(sc2_actions[0].message["safe_exit_pose"], safe_b)

    def test_committing_and_awaiting_ack_faults_restore_exact_frozen_pose(self) -> None:
        exact_pose = _pose(x=0.33, y=1.6, z=0.07, yaw=0.25)
        exact_vel = [1.2, 0.0, -3.4]
        exact_ang = [0.0, -0.5, 0.0]
        held = ["W", "D", "Shift"]

        # 1. COMMITTING fault injection (timeout & dest disconnect).
        fsm_com = self._make_fsm(ack_timeout_ms=300)
        self._advance_to_awaiting_ack(
            fsm_com,
            now_ms=100.0,
            held_actions=held,
            frozen_pose=exact_pose,
            frozen_vel=exact_vel,
            ang_vel=exact_ang,
        )
        fsm_com.state = HandoffState.COMMITTING
        com_to = fsm_com.on_timeout(420.0)
        self.assertEqual(fsm_com.state, HandoffState.ACTIVE_SOURCE)
        self.assertTrue(fsm_com.portal_sealed)
        self.assertEqual(com_to[1].message["frozen_pose"], exact_pose)
        self.assertEqual(com_to[1].message["frozen_vel"], exact_vel)
        self.assertEqual(com_to[1].message["ang_vel"], exact_ang)
        self.assertEqual(com_to[1].message["held_actions"], held)

        fsm_com_d = self._make_fsm()
        self._advance_to_awaiting_ack(
            fsm_com_d, now_ms=100.0, held_actions=held, frozen_pose=exact_pose, frozen_vel=exact_vel
        )
        fsm_com_d.state = HandoffState.COMMITTING
        com_disc = fsm_com_d.on_peer_disconnect("world_b")
        self.assertEqual(fsm_com_d.state, HandoffState.ACTIVE_SOURCE)
        self.assertEqual([a.target_world_id for a in com_disc], ["world_a"])
        self.assertEqual(com_disc[0].message["frozen_pose"], exact_pose)

        # 2. AWAITING_ACK NACK (SPAWN_BLOCKED) -> exact rollback + snapshot immutability.
        fsm_nack = self._make_fsm()
        mutable_pose = _pose(x=0.33, y=1.6, z=0.07, yaw=0.25)
        mutable_vel = list(exact_vel)
        mutable_held = list(held)
        res_id, seq, epoch, _ = self._advance_to_awaiting_ack(
            fsm_nack,
            now_ms=100.0,
            held_actions=mutable_held,
            frozen_pose=mutable_pose,
            frozen_vel=mutable_vel,
            ang_vel=exact_ang,
        )
        # Mutate caller objects to confirm deep copy.
        mutable_pose["pos"][0] = 999.0
        mutable_vel[0] = -999.0
        mutable_held.append("CORRUPTED")

        # Stale input_epoch rejected with ERR_INPUT_EPOCH_STALE and ignored.
        self.assertEqual(fsm_nack.on_handoff_ack(res_id, seq, epoch - 1, True), [])
        self.assertEqual(fsm_nack.last_error_code, ERR_INPUT_EPOCH_STALE)
        self.assertEqual(fsm_nack.state, HandoffState.AWAITING_ACK)
        self.assertEqual(fsm_nack.on_handoff_ack(res_id, seq, True, True), [])  # type: ignore[arg-type]
        self.assertEqual(fsm_nack.state, HandoffState.AWAITING_ACK)

        rb = fsm_nack.on_handoff_ack(res_id, seq, epoch, False, reason="SPAWN_BLOCKED")
        self.assertEqual(fsm_nack.state, HandoffState.ACTIVE_SOURCE)
        self.assertTrue(fsm_nack.portal_sealed)
        self.assertEqual(fsm_nack.last_error_code, ERR_HANDOFF_NACK)
        self.assertEqual(fsm_nack.input_epoch, epoch + 1)
        self.assertEqual(fsm_nack.active_owner_id, "world_a")
        self.assertFalse(fsm_nack.suppress_os_input_by_world["world_a"])
        self.assertTrue(fsm_nack.suppress_os_input_by_world["world_b"])
        self.assertEqual([a.target_world_id for a in rb], ["world_b", "world_a"])
        self.assertEqual(rb[0].message["reason"], "SPAWN_BLOCKED")
        self.assertEqual(rb[0].message["input_epoch"], epoch)
        self.assertEqual(rb[1].message["input_epoch"], epoch + 1)
        self.assertEqual(rb[1].message["frozen_pose"], exact_pose)
        self.assertEqual(rb[1].message["frozen_vel"], exact_vel)
        self.assertEqual(rb[1].message["ang_vel"], exact_ang)
        self.assertEqual(rb[1].message["held_actions"], held)

        # 3. AWAITING_ACK timeout -> exact rollback.
        fsm_to = self._make_fsm(ack_timeout_ms=400)
        self._advance_to_awaiting_ack(
            fsm_to, now_ms=100.0, held_actions=held, frozen_pose=exact_pose, frozen_vel=exact_vel
        )
        self.assertEqual(fsm_to.on_timeout(519.0), [])
        to_actions = fsm_to.on_timeout(520.0)
        self.assertEqual(fsm_to.state, HandoffState.ACTIVE_SOURCE)
        self.assertTrue(fsm_to.portal_sealed)
        self.assertEqual(to_actions[1].message["reason"], "ACK_TIMEOUT")
        self.assertEqual(to_actions[1].message["frozen_pose"], exact_pose)
        self.assertEqual(to_actions[1].message["frozen_vel"], exact_vel)

        # 4. AWAITING_ACK dest disconnect -> exact rollback (no message to dead dest).
        fsm_dc = self._make_fsm()
        self._advance_to_awaiting_ack(
            fsm_dc, now_ms=100.0, held_actions=held, frozen_pose=exact_pose, frozen_vel=exact_vel
        )
        dc_actions = fsm_dc.on_peer_disconnect("world_b")
        self.assertEqual(fsm_dc.state, HandoffState.ACTIVE_SOURCE)
        self.assertTrue(fsm_dc.portal_sealed)
        self.assertEqual([a.target_world_id for a in dc_actions], ["world_a"])
        self.assertEqual(dc_actions[0].message["frozen_pose"], exact_pose)
        # Reconnecting dest unseals the rolled-back portal.
        fsm_dc.on_peer_reconnected("world_b")
        self.assertFalse(fsm_dc.portal_sealed)

    def test_post_ack_inactive_and_active_world_crashes(self) -> None:
        # 1. Post-ACK pre-finalize: inactive peer (old source) crashes -> ACTIVE_DEST uninterrupted.
        fsm_inact = self._make_fsm()
        res_id, seq, epoch, _ = self._advance_to_awaiting_ack(fsm_inact, now_ms=100.0)
        fin = fsm_inact.on_handoff_ack(res_id, seq, epoch, True, actual_pose=_pose(z=0.1))
        self.assertEqual(len(fin), 2)
        self.assertEqual(fsm_inact.state, HandoffState.ACTIVE_DEST)
        self.assertEqual(fsm_inact.on_peer_disconnect("world_a"), [])
        self.assertEqual(fsm_inact.state, HandoffState.ACTIVE_DEST)
        self.assertTrue(fsm_inact.portal_sealed)
        self.assertEqual(fsm_inact.active_owner_id, "world_b")
        self.assertTrue(fsm_inact.suppress_os_input_by_world["world_a"])
        self.assertFalse(fsm_inact.suppress_os_input_by_world["world_b"])
        self.assertTrue(fsm_inact.validate_input_packet("world_b", fsm_inact.input_epoch))
        self.assertFalse(fsm_inact.validate_input_packet("world_a", fsm_inact.input_epoch))
        fsm_inact.on_peer_reconnected("world_a")
        self.assertFalse(fsm_inact.portal_sealed)
        self.assertEqual(fsm_inact.state, HandoffState.ACTIVE_DEST)
        self.assertEqual(fsm_inact.active_owner_id, "world_b")
        self.assertEqual(fsm_inact.last_reason, "PEER_RECONNECTED")
        self.assertTrue(fsm_inact.suppress_os_input_by_world["world_a"])
        self.assertFalse(fsm_inact.suppress_os_input_by_world["world_b"])

        # 2. Post-ACK pre-finalize: active world (dest) crashes -> EMERGENCY_EXIT to surviving safe pose.
        fsm_act = self._make_fsm()
        safe_a = _pose(x=0.1, y=1.6, z=1.2, yaw=0.0)
        res_id2, seq2, epoch2, _ = self._advance_to_awaiting_ack(
            fsm_act, now_ms=100.0, frozen_pose=safe_a
        )
        fsm_act.on_handoff_ack(res_id2, seq2, epoch2, True, actual_pose=_pose(z=0.1))
        fsm_act.last_safe_exit_poses["world_a"] = safe_a
        rec = fsm_act.on_peer_disconnect("world_b")
        self.assertEqual(fsm_act.state, HandoffState.EMERGENCY_EXIT)
        self.assertFalse(fsm_act.session_terminated)
        self.assertTrue(fsm_act.portal_sealed)
        self.assertEqual(fsm_act.active_owner_id, "world_a")
        self.assertGreater(fsm_act.input_epoch, epoch2)
        self.assertFalse(fsm_act.suppress_os_input_by_world["world_a"])
        self.assertTrue(fsm_act.suppress_os_input_by_world["world_b"])
        self.assertEqual(len(rec), 1)
        self.assertEqual(rec[0].target_world_id, "world_a")
        self.assertTrue(rec[0].message["recovery"])
        self.assertEqual(rec[0].message["safe_exit_pose"], safe_a)
        self.assertTrue(fsm_act.validate_input_packet("world_a", fsm_act.input_epoch))
        self.assertFalse(fsm_act.validate_input_packet("world_b", fsm_act.input_epoch))

        # 3. Active-world crash with no surviving peer safe exit pose -> clean termination.
        fsm_term = self._make_fsm()
        term_actions = fsm_term.on_peer_disconnect("world_a")
        self.assertEqual(fsm_term.state, HandoffState.EMERGENCY_EXIT)
        self.assertTrue(fsm_term.session_terminated)
        self.assertIsNone(fsm_term.active_owner_id)
        self.assertEqual(term_actions, [])
        self.assertFalse(fsm_term.validate_input_packet("world_a", fsm_term.input_epoch))
        self.assertFalse(fsm_term.validate_input_packet("world_b", fsm_term.input_epoch))

        # 4. swap_roles_for_return rejects invalid state.
        with self.assertRaises(ValueError):
            self._make_fsm().swap_roles_for_return()

    def test_stale_input_epoch_and_observer_rejected(self) -> None:
        fsm = self._make_fsm()
        init_epoch = fsm.input_epoch
        self.assertTrue(fsm.validate_input_packet("world_a", init_epoch))
        self.assertFalse(fsm.validate_input_packet("world_b", init_epoch))
        self.assertFalse(fsm.validate_input_packet("world_a", init_epoch - 1))
        self.assertFalse(fsm.validate_input_packet("world_a", init_epoch + 1))
        self.assertFalse(fsm.validate_input_packet("world_a", True))  # type: ignore[arg-type]
        self.assertFalse(fsm.validate_input_packet("unknown_world", init_epoch))

        res_id, seq, commit_epoch, _ = self._advance_to_awaiting_ack(fsm, now_ms=100.0)
        # During atomic commit window neither world may consume locomotion input.
        self.assertFalse(fsm.validate_input_packet("world_a", init_epoch))
        self.assertFalse(fsm.validate_input_packet("world_a", commit_epoch))
        self.assertFalse(fsm.validate_input_packet("world_b", commit_epoch))

        fsm.on_handoff_ack(res_id, seq, commit_epoch, True)
        self.assertFalse(fsm.validate_input_packet("world_a", init_epoch))
        self.assertFalse(fsm.validate_input_packet("world_a", commit_epoch))
        self.assertFalse(fsm.validate_input_packet("world_b", init_epoch))
        self.assertTrue(fsm.validate_input_packet("world_b", commit_epoch))

    def test_20_crossing_continuous_round_trip_trace(self) -> None:
        fsm = self._make_fsm(prepare_radius_m=3.0)
        now_ms = 0.0
        prev_epoch = fsm.input_epoch
        expected_source = "world_a"
        expected_dest = "world_b"

        for idx in range(20):
            backward = (idx % 2) == 1
            held = ["S"] if backward else ["W", "Shift"]
            dist_m = 4.2 if backward else 2.0
            inward_vel = 3.8
            vel = [0.0, 0.0, 3.8] if backward else [0.0, 0.0, -3.8]
            t_vel = [0.0, 0.0, -3.8] if backward else [0.0, 0.0, 3.8]

            self.assertEqual(fsm.source_world_id, expected_source)
            self.assertEqual(fsm.dest_world_id, expected_dest)
            self.assertEqual(fsm.active_owner_id, expected_source)
            self.assertFalse(fsm.suppress_os_input_by_world[expected_source])
            self.assertTrue(fsm.suppress_os_input_by_world[expected_dest])

            prep = fsm.on_player_motion(dist_m, inward_vel, _pose(z=dist_m), vel, now_ms)
            self.assertEqual(len(prep), 1)
            res_id = prep[0].message["reservation_id"]
            now_ms += 10.0

            self.assertEqual(fsm.on_handoff_ready(res_id, True), [])
            clamped, freeze = fsm.on_swept_crossing(now_ms)
            self.assertFalse(clamped)
            self.assertIsNone(fsm.active_owner_id)
            self.assertTrue(fsm.suppress_os_input_by_world[expected_source])
            self.assertTrue(fsm.suppress_os_input_by_world[expected_dest])
            seq = freeze[0].message["crossing_seq"]
            now_ms += 10.0

            commit = fsm.on_handoff_freeze_ack(
                crossing_seq=seq,
                frozen_pose=_pose(z=0.05),
                frozen_vel=vel,
                ang_vel=[0.0, 0.0, 0.0],
                held_actions=held,
                transformed_pose=_pose(z=0.05, yaw=3.14159265),
                transformed_vel=t_vel,
                transformed_ang_vel=[0.0, 0.0, 0.0],
                now_ms=now_ms,
            )
            commit_epoch = commit[0].message["input_epoch"]
            self.assertGreater(commit_epoch, prev_epoch)
            prev_epoch = commit_epoch
            now_ms += 10.0

            finalize = fsm.on_handoff_ack(res_id, seq, commit_epoch, True, actual_pose=_pose(z=0.06))
            self.assertEqual(len(finalize), 2)
            src_fin, dst_fin = finalize
            self.assertEqual(src_fin.target_world_id, expected_source)
            self.assertEqual(src_fin.message["release_held_actions"], held)
            self.assertTrue(src_fin.message["suppress_os_polling"])
            self.assertEqual(dst_fin.target_world_id, expected_dest)
            self.assertEqual(dst_fin.message["apply_held_actions"], held)
            self.assertFalse(dst_fin.message["suppress_os_polling"])

            # Zero stuck keys: observer holds nothing, active holds exact carried actions.
            self.assertEqual(fsm.held_actions_by_world[expected_source], [])
            self.assertEqual(fsm.held_actions_by_world[expected_dest], held)
            self.assertTrue(fsm.suppress_os_input_by_world[expected_source])
            self.assertFalse(fsm.suppress_os_input_by_world[expected_dest])

            # Stale epochs strictly rejected.
            self.assertTrue(fsm.validate_input_packet(expected_dest, commit_epoch))
            self.assertFalse(fsm.validate_input_packet(expected_source, commit_epoch))
            self.assertFalse(fsm.validate_input_packet(expected_dest, commit_epoch - 1))

            fsm.swap_roles_for_return()
            expected_source, expected_dest = expected_dest, expected_source
            now_ms += 20.0

        self.assertEqual(fsm.crossing_seq, 20)
        self.assertEqual(fsm.active_owner_id, "world_a")
        self.assertEqual(fsm.input_epoch, 21)

        # Audit entire ownership_trace: 0 dual-owner timestamps, strict suppression, monotonic epochs.
        last_epoch = 0
        for entry in fsm.ownership_trace:
            self.assertLessEqual(len(entry["owners"]), 1, f"Dual owner detected: {entry}")
            self.assertGreaterEqual(entry["input_epoch"], last_epoch)
            last_epoch = entry["input_epoch"]
            active = entry["active_owner_id"]
            if active is None:
                self.assertEqual(entry["owners"], [])
                self.assertTrue(all(entry["suppress_os_input_by_world"].values()))
            else:
                self.assertEqual(entry["owners"], [active])
                other = "world_b" if active == "world_a" else "world_a"
                self.assertFalse(entry["suppress_os_input_by_world"][active])
                self.assertTrue(entry["suppress_os_input_by_world"][other])

        for stale_epoch in range(1, fsm.input_epoch):
            self.assertFalse(fsm.validate_input_packet("world_a", stale_epoch))
            self.assertFalse(fsm.validate_input_packet("world_b", stale_epoch))


if __name__ == "__main__":
    unittest.main()
