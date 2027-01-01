"""v0.2/v1.0 hello/hello_ack negotiation and adapter manifest resolution."""

from __future__ import annotations

import hmac
import json
import re
import sys
from pathlib import Path
from typing import Any, Sequence

from relay.compositor.registry import GPU_WIN32_TRANSPORT, registered_compositor_transports
from relay.portal.depth import ProjectionRange
from relay.portal.transforms import PortalFrame
from relay.transport.framing import (
    ERR_ADAPTER_MISMATCH,
    ERR_BAD_TOKEN,
    ERR_DUPLICATE_ID,
    ERR_FORMAT_UNSUPPORTED,
    ERR_VERSION_MISMATCH,
    PROTOCOL_VERSION_V02,
    PROTOCOL_VERSION_V10,
    ProtocolError,
)
from relay.transport.ring import DEPTH_FORMAT
from relay.transport.registry import (
    CPU_TRANSPORT,
    SUPPORTED_PLATFORMS,
    normalize_platform_name,
    select_transport,
    validate_capability_traits,
)

_REQUIRED_MANIFEST_FIELDS = ("id", "title", "platforms", "command", "capabilities")
VALID_OBLIQUE_CLIP_MODES = frozenset({"matrix", "clip_plane", "shader_discard"})
# Ids of adapters and worlds also name log files.
ID_PATTERN = re.compile(r"[A-Za-z0-9_.-]+")


def _validate_oblique_clip(caps: dict[str, Any]) -> list[str]:
    """Return the clip modes that this host knows. Others can come from a later version and are left out."""
    raw_oblique_clip = caps.get("oblique_clip", [])
    if not isinstance(raw_oblique_clip, list) or not all(isinstance(item, str) for item in raw_oblique_clip):
        raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "capabilities.oblique_clip must be a list of strings")
    return [item for item in raw_oblique_clip if item in VALID_OBLIQUE_CLIP_MODES]


def _validate_picture_format(caps: dict[str, Any]) -> None:
    """The host would show a picture of any other kind upside down or in wrong colours.

    Unlike the items of a list, these say what every picture is, so an unknown one cannot be left out.
    """
    for name, known in (("origin", ("top_left", "bottom_left")), ("colorspace", ("srgb_encoded_unorm",))):
        if caps.get(name, known[0]) not in known:
            raise ProtocolError(ERR_FORMAT_UNSUPPORTED, f"capabilities.{name} must be {' or '.join(known)}")


def _negotiate_protocol_version(version: Any) -> str | None:
    if not isinstance(version, str):
        return None
    parts = version.split(".")
    if len(parts) != 3 or not (parts[2].isascii() and parts[2].isdigit()):
        return None
    if parts[0] == "0" and parts[1] == "2":
        return PROTOCOL_VERSION_V02
    if parts[0] == "1" and parts[1] == "0":
        return PROTOCOL_VERSION_V10
    return None


def _reject(
    code: int,
    detail: str,
    *,
    protocol_version: str = PROTOCOL_VERSION_V02,
) -> dict[str, Any]:
    return {
        "type": "hello_ack",
        "protocol_version": protocol_version,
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
    projection: ProjectionRange | None = None,
    shared_depth: bool = False,
) -> dict[str, Any]:
    """Validate an adapter hello message and produce a hello_ack response.

    ``projection`` holds the camera near and far planes that the adapter must use. None leaves the
    adapter's own planes in place. ``shared_depth`` says that the host can take depth in a shared GPU
    surface; it is confirmed to an adapter that offers it on the GPU transport.
    """
    if not isinstance(msg, dict) or msg.get("type") != "hello":
        return _reject(ERR_FORMAT_UNSUPPORTED, "Expected 'hello' message")

    version = msg.get("protocol_version")
    negotiated_version = _negotiate_protocol_version(version)
    ack_version = negotiated_version if negotiated_version is not None else PROTOCOL_VERSION_V02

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
        return _reject(ERR_BAD_TOKEN, "Invalid authentication token", protocol_version=ack_version)

    if negotiated_version is None:
        return _reject(
            ERR_VERSION_MISMATCH,
            f"Unsupported protocol_version {version!r}; expected '0.2.<patch>' or '1.0.<patch>'",
        )

    adapter_id = msg.get("adapter_id")
    if not isinstance(adapter_id, str) or adapter_id not in allowed_ids:
        return _reject(
            ERR_BAD_TOKEN,
            f"Unknown adapter_id {adapter_id!r}",
            protocol_version=negotiated_version,
        )
    if adapter_id in connected_ids:
        return _reject(
            ERR_DUPLICATE_ID,
            f"Duplicate adapter_id {adapter_id!r}",
            protocol_version=negotiated_version,
        )

    caps = msg.get("capabilities")
    try:
        validate_capability_traits(caps)
        oblique_clip = _validate_oblique_clip(caps)
        _validate_picture_format(caps)
    except ProtocolError as exc:
        return _reject(exc.code, exc.detail, protocol_version=negotiated_version)

    raw_depth_plane = caps.get("depth_plane", False)
    if not isinstance(raw_depth_plane, bool):
        return _reject(
            ERR_FORMAT_UNSUPPORTED,
            "capabilities.depth_plane must be a boolean",
            protocol_version=negotiated_version,
        )

    for name, kind, what in (("depth_shared", bool, "a boolean"), ("depth_shared_reason", str, "a string")):
        if not isinstance(caps.get(name, kind()), kind):
            return _reject(
                ERR_FORMAT_UNSUPPORTED, f"capabilities.{name} must be {what}", protocol_version=negotiated_version
            )

    depth_formats = caps.get("depth_formats")
    depth_usable = raw_depth_plane and (
        depth_formats is None or (isinstance(depth_formats, list) and DEPTH_FORMAT in depth_formats)
    )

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
        return _reject(exc.code, detail, protocol_version=negotiated_version)

    selected_features: dict[str, Any] = {
        "depth_plane": bool(depth_usable),
        "oblique_clip": oblique_clip,
        "origin": caps.get("origin", "top_left"),
        "colorspace": caps.get("colorspace", "srgb_encoded_unorm"),
        "control_mode": caps.get("control_mode") or "host_locomotion",
    }
    # Only ever mentioned when it is on, so that every other hello_ack stays as it was.
    if shared_depth and depth_usable and caps.get("depth_shared") and selected_transport == GPU_WIN32_TRANSPORT:
        selected_features["depth_shared"] = True

    ack: dict[str, Any] = {
        "type": "hello_ack",
        "protocol_version": negotiated_version,
        "accepted": True,
        "selected_transport": selected_transport,
        "selected_sync_kind": selected_sync_kind,
        "selected_features": selected_features,
        **({"projection": projection.to_wire()} if projection is not None else {}),
    }
    if requested_transport == "auto" and selected_transport == CPU_TRANSPORT and raw_gpu_pair is not None:
        if raw_gpu_pair[0] not in active_compositors:
            ack["fallback_reason"] = "compositor_unavailable"
            ack["detail"] = f"No compositor backend registered for transport {raw_gpu_pair[0]!r}"
        elif mismatch_reason is not None:
            ack["fallback_reason"] = "adapter_mismatch"
            ack["detail"] = mismatch_reason
    return ack


def report_feature(title: str, ids: Sequence[str], having: set[str], without: str) -> None:
    """Print once per session in which worlds an optional feature is on, and what its lack means."""
    have = [i for i in ids if i in having]
    lack = [i for i in ids if i not in having]
    text = f"[relay] {title}: on in {', '.join(have) or 'no world'}"
    if lack:
        text += f"; off in {', '.join(lack)} ({without})"
    print(text, file=sys.stderr)


def join_variants(*names: str) -> str:
    """Join scene variants, each "a" or "a+b", without naming one twice."""
    return "+".join(dict.fromkeys(name for part in names for name in part.split("+") if name))


def set_variant_env(
    env: dict[str, str], scene_variant: str, doorway: PortalFrame | None = None
) -> None:
    """Ask an adapter for test variants of its scene, and tell it where the doorway stands.

    The objects of the variants are described from the doorway: see SYSTEM_DESIGN_AGENTS.md Section 5.3.3.
    Without ``RELAY_SCENE_DOORWAY`` it is at the world's origin and faces +Z.
    """
    env.pop("RELAY_SCENE_VARIANT", None)
    env.pop("RELAY_SCENE_DOORWAY", None)
    if scene_variant:
        env["RELAY_SCENE_VARIANT"] = scene_variant
        if doorway is not None:
            env["RELAY_SCENE_DOORWAY"] = json.dumps([doorway.x, doorway.y, doorway.z, doorway.yaw])


def report_missing_variants(world_id: str, requested: str, hello: dict[str, Any]) -> None:
    """Print which of the requested test variants ("a+b") a world did not echo."""
    has = str(hello.get("scene_variant", "")).split("+")
    missing = [name for name in requested.split("+") if name and name not in has]
    if missing:
        print(
            f"[relay] World {world_id!r} does not have the scene variant {'+'.join(missing)!r}; "
            "it shows its scene without it",
            file=sys.stderr,
        )


def load_adapter_manifest(path: Path, adapter_id: str = "") -> dict[str, Any]:
    """Load and validate a drop-in adapter.json manifest, recording _adapter_dir.

    A file can also be a list of adapters, as in the repository's ``adapters.json``. ``adapter_id``
    names the entry to use then; such entries are v0.1 manifests and are not validated further.
    """
    manifest_path = Path(path).resolve()
    try:
        raw_text = manifest_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            f"Unable to read adapter manifest {manifest_path}: {exc}",
        ) from exc
    try:
        data = json.loads(raw_text)
    except (ValueError, RecursionError) as exc:
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            f"Invalid JSON in adapter manifest {manifest_path}: {exc}",
        ) from exc
    if isinstance(data, list) and adapter_id:
        entries = [e for e in data if isinstance(e, dict) and e.get("id") == adapter_id]
        if len(entries) != 1:
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"Adapter manifest {manifest_path} lists {len(entries)} adapters named {adapter_id!r}",
            )
        return {**entries[0], "_adapter_dir": str(manifest_path.parent)}
    if not isinstance(data, dict):
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            f"Adapter manifest {manifest_path} root must be a JSON object",
        )
    try:
        _check_manifest(data)
    except ProtocolError as exc:
        raise ProtocolError(exc.code, f"{manifest_path}: {exc.detail}") from exc
    return {**data, "_adapter_dir": str(manifest_path.parent)}


def _check_manifest(data: dict[str, Any]) -> None:
    missing = [field for field in _REQUIRED_MANIFEST_FIELDS if field not in data]
    if missing:
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            f"missing required field(s): {', '.join(missing)}",
        )

    adapter_id = data["id"]
    if not isinstance(adapter_id, str) or not ID_PATTERN.fullmatch(adapter_id):
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            "adapter.json field 'id' must be a string of letters, digits, '_', '.' and '-'",
        )
    title = data["title"]
    if not isinstance(title, str) or not title.strip():
        raise ProtocolError(ERR_FORMAT_UNSUPPORTED, "adapter.json field 'title' must be a non-empty string")

    platforms = data["platforms"]
    if (
        not isinstance(platforms, list)
        or not platforms
        or not all(isinstance(p, str) for p in platforms)
        or not SUPPORTED_PLATFORMS & set(platforms)
    ):
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            f"adapter.json field 'platforms' must name at least one of {sorted(SUPPORTED_PLATFORMS)}",
        )

    command = data["command"]
    if not isinstance(command, dict):
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            "adapter.json field 'command' must be a per-platform mapping",
        )
    for plat in SUPPORTED_PLATFORMS & set(platforms):
        plat_cmd = command.get(plat)
        if (
            not isinstance(plat_cmd, list)
            or not plat_cmd
            or not all(isinstance(arg, str) and arg for arg in plat_cmd)
        ):
            raise ProtocolError(
                ERR_FORMAT_UNSUPPORTED,
                f"adapter.json command.{plat} must be a non-empty list of non-empty strings",
            )

    caps = data["capabilities"]
    validate_capability_traits(caps)
    _validate_oblique_clip(caps)
    _validate_picture_format(caps)
    caps_platforms = caps.get("platforms")
    if caps_platforms is None or set(caps_platforms) != set(platforms):
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            "adapter.json capabilities.platforms must match top-level platforms",
        )
    transports = caps.get("transports")
    if not isinstance(transports, list) or not transports or not all(isinstance(t, str) and t for t in transports):
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            "adapter.json capabilities.transports must be a non-empty list of strings",
        )


def resolve_adapter_command(
    config: dict[str, Any],
    platform_name: str | None = None,
    template_vars: dict[str, Any] | None = None,
) -> list[str]:
    """Resolve v0.1 list commands or v0.2/v1.0 per-platform command maps."""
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
    if "_adapter_dir" in config:
        fmt_vars["adapter_dir"] = str(config["_adapter_dir"])
    elif "adapter_dir" in config:
        fmt_vars["adapter_dir"] = str(config["adapter_dir"])
    if template_vars:
        fmt_vars.update(template_vars)

    return _fill_in(cmd_parts, fmt_vars, adapter_id, "command")


def _fill_in(parts: Sequence[str], values: dict[str, Any], adapter_id: Any, field: str) -> list[str]:
    try:
        return [part.format_map(values) for part in parts]
    except (KeyError, ValueError, IndexError, AttributeError, TypeError) as exc:
        raise ProtocolError(
            ERR_FORMAT_UNSUPPORTED,
            f"Adapter {adapter_id!r}: cannot fill in its {field} ({type(exc).__name__}: {exc}). Known "
            f"placeholders: {', '.join(sorted(values))}; write {{{{ and }}}} for literal braces. Values of other "
            "names come from --var NAME=VALUE",
        ) from exc


def apply_gpu_args(
    cmd: list[str],
    config: dict[str, Any],
    *,
    requested_transport: str,
    platform_name: str | None = None,
    root_dir: Path | None = None,
    template_vars: dict[str, Any] | None = None,
) -> list[str]:
    """Insert adapter-declared gpu_args when GPU transport is requested and prerequisites exist.

    Reads optional ``gpu_args`` and ``gpu_requires_file`` mappings from the adapter
    manifest so adapters can declare backend launch flags without host-side engine
    branches (INV-02). Arguments are inserted before ``--`` when present, else appended. Both fields can
    use the placeholders of the command.
    """
    if requested_transport not in ("gpu", "auto"):
        return list(cmd)
    raw_plat = normalize_platform_name(platform_name)
    plat = "windows" if raw_plat in ("windows", "win32") else raw_plat
    if plat != "windows":
        return list(cmd)

    gpu_args_map = config.get("gpu_args")
    if not isinstance(gpu_args_map, dict):
        return list(cmd)
    extra_args = gpu_args_map.get(plat)
    if not isinstance(extra_args, list) or not extra_args:
        return list(cmd)
    if not all(isinstance(a, str) and a for a in extra_args):
        return list(cmd)

    adapter_id = config.get("id", "<unknown>")
    fmt_vars: dict[str, Any] = {"python": sys.executable}
    if root_dir is not None:
        fmt_vars["root"] = str(root_dir)
    if "_adapter_dir" in config:
        fmt_vars["adapter_dir"] = str(config["_adapter_dir"])
    elif "adapter_dir" in config:
        fmt_vars["adapter_dir"] = str(config["adapter_dir"])
    if template_vars:
        fmt_vars.update(template_vars)

    req_file_map = config.get("gpu_requires_file")
    if isinstance(req_file_map, dict):
        raw_req = req_file_map.get(plat)
        if raw_req is not None:
            if not isinstance(raw_req, str) or not raw_req.strip():
                return list(cmd)
            req_path = Path(_fill_in([raw_req], fmt_vars, adapter_id, "gpu_requires_file")[0])
            if not req_path.is_absolute() and root_dir is not None:
                req_path = Path(root_dir) / req_path
            if not req_path.is_file():
                return list(cmd)

    extra_args = _fill_in(extra_args, fmt_vars, adapter_id, "gpu_args")
    out = list(cmd)
    if "--" in out:
        sep_idx = out.index("--")
        return out[:sep_idx] + extra_args + out[sep_idx:]
    return out + extra_args

