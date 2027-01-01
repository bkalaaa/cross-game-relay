"""Printing texts that come from adapters."""

from __future__ import annotations

import sys


def allow_any_text() -> None:
    """Make ``print`` escape what the terminal's encoding lacks, such as Japanese on a cp1252 console."""
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(errors="backslashreplace")
