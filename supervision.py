"""Compatibility re-export shim for relay.session.supervision."""

from relay.session.supervision import ProcessSupervisor, SocketBuffer

__all__ = ["ProcessSupervisor", "SocketBuffer"]
