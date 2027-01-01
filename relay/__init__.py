"""Relay modular runtime package.

Portal geometry symbols are exported directly. Legacy CLI and Phase 1 facade
symbols stored in root relay.py are resolved lazily via PEP 562 __getattr__ so
importing `relay` preserves 100% compatibility with existing scripts and tests
without importing engine-specific identifiers into this package.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

from relay.portal.geometry import (
    F,
    H,
    HALF,
    U,
    V,
    W,
    Player,
    facade,
    make_grid,
    mask,
)

_FACADE_EXPORTS = frozenset(
    {
        "BENCH_COLUMNS",
        "bench_columns",
        "Session",
        "detect_renderer_kind",
        "load_pair",
        "write_host_metadata",
        "play",
        "check",
        "run_barcode_sweep",
        "run_benchmark",
        "main",
    }
)

_FACADE_MODULE_NAME = "_relay_cli_facade"

__all__ = [
    "W",
    "H",
    "F",
    "HALF",
    "U",
    "V",
    "make_grid",
    "Player",
    "mask",
    "facade",
    "Session",
    "BENCH_COLUMNS",
    "bench_columns",
    "detect_renderer_kind",
    "load_pair",
    "write_host_metadata",
    "play",
    "check",
    "run_barcode_sweep",
    "run_benchmark",
    "main",
]


def _load_facade() -> ModuleType:
    existing = sys.modules.get(_FACADE_MODULE_NAME)
    if existing is not None:
        return existing
    facade_path = Path(__file__).resolve().parent.parent / "relay.py"
    spec = importlib.util.spec_from_file_location(_FACADE_MODULE_NAME, facade_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load root facade from {facade_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_FACADE_MODULE_NAME] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(_FACADE_MODULE_NAME, None)
        raise
    return module


def __getattr__(name: str) -> Any:
    if name in _FACADE_EXPORTS:
        return getattr(_load_facade(), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | _FACADE_EXPORTS)
