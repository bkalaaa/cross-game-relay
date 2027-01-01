"""What every session checks in the messages of an adapter before it uses them.

An adapter is another program: it can send anything. A wrong value must end the session with an error
code, or be left out if only the HUD or a timing column needs it. It must not surface as a TypeError.
"""

from __future__ import annotations

import math
import time
from typing import Any

from relay.transport.framing import ERR_FORMAT_UNSUPPORTED, PeerError

MAX_FENCE_VALUE = 2**64 - 1


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def heartbeat_ack(msg: dict[str, Any], world_id: str) -> dict[str, Any]:
    """The answer to a heartbeat."""
    seq = msg.get("seq", 0)
    if not _is_int(seq):
        raise PeerError(ERR_FORMAT_UNSUPPORTED, f"Invalid heartbeat seq from world {world_id!r}")
    return {"type": "heartbeat_ack", "seq": seq, "monotonic_ms": int(time.monotonic() * 1000)}


def reported_error(msg: dict[str, Any], world_id: str) -> PeerError:
    """The exception for an ``error`` message that an adapter sent."""
    code = msg.get("code")
    detail = str(msg.get("detail", "Adapter reported error"))[:500]
    if not _is_int(code) or not 1000 <= code <= 5999:
        return PeerError(ERR_FORMAT_UNSUPPORTED, f"World {world_id!r} reported an error: {detail}")
    return PeerError(code, detail)


def is_for_frame(msg: dict[str, Any], serial: int, world_id: str) -> bool:
    """Whether ``frame_resp`` answers request ``serial``; False for a late answer to an earlier one."""
    frame_id = msg.get("frame_id")
    if not _is_int(frame_id):
        raise PeerError(ERR_FORMAT_UNSUPPORTED, f"Invalid frame_id from world {world_id!r}: must be an integer")
    if frame_id > serial:
        raise PeerError(
            ERR_FORMAT_UNSUPPORTED, f"World {world_id!r} answered a later frame than {serial}, which was asked for"
        )
    return frame_id == serial


def hud_values(msg: dict[str, Any]) -> dict[str, Any] | None:
    """The world's ``hud_kv``, None if it sent none. A ``score`` that is not a whole number is left out."""
    hud = msg.get("hud_kv")
    if not isinstance(hud, dict):
        return None
    score = hud.get("score", 0)
    whole = _is_int(score) or (isinstance(score, float) and math.isfinite(score) and score == int(score))
    return dict(hud) if whole else {key: value for key, value in hud.items() if key != "score"}


def telemetry_values(msg: dict[str, Any]) -> dict[str, Any]:
    """The numbers in ``telemetry``. Anything else is left out: it is only reported, never acted on."""
    raw = msg.get("telemetry")
    if not isinstance(raw, dict):
        return {}
    return {
        key: value
        for key, value in raw.items()
        if isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) < 2**63
    }
