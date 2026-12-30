"""v0.2 hello/hello_ack negotiation and per-platform adapter command resolution."""

from __future__ import annotations

import hmac
import sys
from typing import Any

from relay.compositor.registry import registered_compositor_transports
from relay.transport.framing import (
    ERR_ADAPTER_MISMATCH,
    ERR_BAD_TOKEN,
    ERR_DUPLICATE_ID,
    ERR_FORMAT_UNSUPPORTED,
    ERR_VERSION_MISMATCH,
    PROTOCOL_VERSION_V02,
    ProtocolError,
)
from relay.transport.registry import (
    CPU_TRANSPORT,
    normalize_platform_name,
    select_transport,
    validate_capability_traits,
)


def _is_supported_v02_version(version: Any) -> bool:
    if not isinstance(version, str):
        return False
    parts = version.split(".")
    return (
        len(parts) == 3
        and parts[0] == "0"
        and parts[1] == "2"
        and parts[2].isascii()
        and parts[2].isdigit()
    )


def _reject(code: int, detail: str) -> dict[str, Any]:
    return {
        "type": "hello_ack",
        "protocol_version": PROTOCOL_VERSION_V02,
        "accepted": False,
        "selected_transport": None,
        "selected_sync_kind": None,
        "selected_features": {},
        "error_code": int(code),
        "detail": str(detail),
    }


def negotiate_hello(
    msg: dict[str, Any],
    expected_token: str,
    connected_ids: set[str],
    allowed_ids: set[str],
    requested_transport: str = "auto",
    host_adapter_luid: str | None = None,
    host_device_uuid: str | None = None,
    platform_name: str | None = None,
    available_compositors: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """Validate an adapter hello message and produce a hello_ack response."""
    if not isinstance(msg, dict) or msg.get("type") != "hello":
        return _reject(ERR_FORMAT_UNSUPPORTED, "Expected 'hello' message")

    token = msg.get("token")
    token_ok = False
    if isinstance(token, str) and isinstance(expected_token, str) and expected_token:
        try:
            token_ok = hmac.compare_digest(
                token.encode("utf-8"),
                expected_token.encode("utf-8"),
            )
        except UnicodeEncodeError:
            token_ok = False
    if not token_ok:
        return _reject(ERR_BAD_TOKEN, "Invalid authentication token")

    version = msg.get("protocol_version")
    if not _is_supported_v02_version(version):
        return _reject(
            ERR_VERSION_MISMATCH,
            f"Unsupported protocol_version {version!r}; expected '0.2.<patch>'",
        )

    adapter_id = msg.get("adapter_id")
    if not isinstance(adapter_id, str) or adapter_id not in allowed_ids:
        return _reject(ERR_BAD_TOKEN, f"Unknown adapter_id {adapter_id!r}")
    if adapter_id in connected_ids:
        return _reject(ERR_DUPLICATE_ID, f"Duplicate adapter_id {adapter_id!r}")

    caps = msg.get("capabilities")
    try:
        validate_capability_traits(caps)
    except ProtocolError as exc:
        return _reject(exc.code, exc.detail)

    active_compositors = (
        registered_compositor_transports()
        if available_compositors is None
        else frozenset(available_compositors)
    )

    adapter_matches = True
    mismatch_reasons: list[str] = []
    if host_adapter_luid is not None and msg.get("adapter_luid") != host_adapter_luid:
        adapter_matches = False
        mismatch_reasons.append(
            f"adapter_luid mismatch: host={host_adapter_luid!r}, adapter={msg.get('adapter_luid')!r}"
        )
    if host_device_uuid is not None and msg.get("device_uuid") != host_device_uuid:
        adapter_matches = False
        mismatch_reasons.append(
            f"device_uuid mismatch: host={host_device_uuid!r}, adapter={msg.get('device_uuid')!r}"
        )
    mismatch_reason = "; ".join(mismatch_reasons) if mismatch_reasons else None

    # Check raw platform GPU transport availability so auto-mode can report why it fell back.
    raw_gpu_pair: tuple[str, str | None] | None = None
    try:
        raw_gpu_pair = select_transport(
            caps,
            requested="gpu",
            platform_name=platform_name,
            adapter_matches=True,
            available_compositors=None,
        )
    except ProtocolError:
        raw_gpu_pair = None

    try:
        selected_transport, selected_sync_kind = select_transport(
            caps,
            requested=requested_transport,
            platform_name=platform_name,
            adapter_matches=adapter_matches,
            available_compositors=active_compositors,
        )
    except ProtocolError as exc:
        detail = mismatch_reason if exc.code == ERR_ADAPTER_MISMATCH and mismatch_reason else exc.detail
        return _reject(exc.code, detail)

    selected_features: dict[str, Any] = {
        "depth_plane": False,
        "oblique_clip": [],
        "origin": caps.get("origin", "top_left"),
        "colorspace": caps.get("colorspace", "srgb_encoded_unorm"),
        "control_mode": caps.get("control_mode", "host_locomotion"),
    }

    ack: dict[str, Any] = {
        "type": "hello_ack",
        "protocol_version": PROTOCOL_VERSION_V02,
        "accepted": True,
        "selected_transport": selected_transport,
        "selected_sync_kind": selected_sync_kind,
        "selected_features": selected_features,
    }
    if requested_transport == "auto" and selected_transport == CPU_TRANSPORT and raw_gpu_pair is not None:
        if raw_gpu_pair[0] not in active_compositors:
            ack["fallback_reason"] = "compositor_unavailable"
            ack["detail"] = f"No compositor backend registered for transport {raw_gpu_pair[0]!r}"
        elif mismatch_reason is not None:
            ack["fallback_reason"] = "adapter_mismatch"
            ack["detail"] = mismatch_reason
    return ack


def resolve_adapter_command(
    config: dict[str, Any],
    platform_name: str | None = None,
    template_vars: dict[str, Any] | None = None,
) -> list[str]:
    """Resolve v0.1 list commands or v0.2 per-platform command maps."""
    adapter_id = config.get("id", "<unknown>")
    raw_cmd = config.get("command")
    if isinstance(raw_cmd, list):
        cmd_parts = [str(part) for part in raw_cmd]
    elif isinstance(raw_cmd, dict):
        plat = normalize_platform_name(platform_name)
        declared_platforms = config.get("platforms")
        if declared_platforms is not None and plat not in declared_platforms:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Adapter {adapter_id!r} does not declare support for platform {plat!r}",
            )
        platform_cmd = raw_cmd.get(plat)
        if not isinstance(platform_cmd, list) or not platform_cmd:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Adapter {adapter_id!r} has no command list for platform {plat!r}",
            )
        cmd_parts = [str(part) for part in platform_cmd]
    else:
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            f"Adapter {adapter_id!r} command must be a list or per-platform mapping",
        )

    if not cmd_parts:
        raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"Adapter {adapter_id!r} command list is empty")

    fmt_vars: dict[str, Any] = {"python": sys.executable}
    if "adapter_dir" in config:
        fmt_vars["adapter_dir"] = str(config["adapter_dir"])
    if template_vars:
        fmt_vars.update(template_vars)

    return [part.format_map(fmt_vars) for part in cmd_parts]
