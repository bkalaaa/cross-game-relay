"""Session lifecycle, supervision, and v0.2/v1.0 handshake negotiation.

Submodules are imported lazily so lower-layer modules (for example
`relay.transport.framing`) can import `relay.session.supervision` without
triggering a circular import through `handshake` or `session`.
"""

from __future__ import annotations

from typing import Any

_EXPORTS = {
    "ProcessSupervisor": ("relay.session.supervision", "ProcessSupervisor"),
    "SocketBuffer": ("relay.session.supervision", "SocketBuffer"),
    "load_adapter_manifest": ("relay.session.handshake", "load_adapter_manifest"),
    "negotiate_hello": ("relay.session.handshake", "negotiate_hello"),
    "resolve_adapter_command": ("relay.session.handshake", "resolve_adapter_command"),
    "Session": ("relay.session.session", "Session"),
    "HandoffFSM": ("relay.session.handoff", "HandoffFSM"),
    "HandoffState": ("relay.session.handoff", "HandoffState"),
    "HandoffAction": ("relay.session.handoff", "HandoffAction"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = __import__(module_name, fromlist=[attr_name])
    value = getattr(module, attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))
