"""Find drop-in adapters: folders with an ``adapter.json`` inside a folder called ``adapters``."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Iterable

ADAPTERS_DIR = "adapters"
MANIFEST_NAME = "adapter.json"


def discover_adapters(bases: Iterable[Path]) -> dict[str, Path]:
    """Return {adapter id: manifest path} for every ``<base>/adapters/<any name>/adapter.json``.

    Of two bases with the same id the first wins. Twice the same id in one base is an error. A manifest
    that cannot be read is reported and left out, so that it cannot stop sessions of other adapters.
    """
    found: dict[str, Path] = {}
    for base in dict.fromkeys(Path(b).resolve() for b in bases):
        here: dict[str, Path] = {}
        for path in sorted((base / ADAPTERS_DIR).glob(f"*/{MANIFEST_NAME}")):
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                adapter_id = data["id"]
                if not isinstance(adapter_id, str):
                    raise ValueError("id must be a string")
            except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
                print(f"[relay] Ignoring {path}: {type(exc).__name__}: {exc}", file=sys.stderr)
                continue
            if adapter_id in here:
                raise ValueError(f"Two adapters have the id {adapter_id!r}: {here[adapter_id]} and {path}")
            here[adapter_id] = path
        found = {**here, **found}
    return found


def find_manifest(adapter_id: str, bases: Iterable[Path]) -> Path:
    """Return the manifest that runs ``adapter_id``: a drop-in adapter, else a base's ``adapters.json``."""
    bases = [Path(b) for b in bases]
    found = discover_adapters(bases)
    if adapter_id in found:
        return found[adapter_id]
    listed: set[str] = set()
    for path in (base / "adapters.json" for base in bases):
        if path.is_file():
            try:
                entries = json.loads(path.read_text(encoding="utf-8-sig"))
                if not isinstance(entries, list):
                    raise ValueError("must be a list of adapters")
            except (OSError, ValueError, RecursionError) as exc:
                raise ValueError(f"Cannot read {path}: {exc}") from exc
            ids = {e["id"] for e in entries if isinstance(e, dict) and isinstance(e.get("id"), str)}
            if adapter_id in ids:
                return path
            listed |= ids
    raise ValueError(
        f"No adapter has the id {adapter_id!r}. Found: {', '.join(sorted(listed | set(found))) or 'none'}. Put "
        f"its folder into {' or '.join(str(b / ADAPTERS_DIR) for b in dict.fromkeys(bases))}, or name its "
        "manifest_path"
    )
