"""Record what the protocol's schemas accept, so that they cannot change unnoticed.

``schemas/protocol-v1.0/lock.json`` holds one digest per schema and protocol version. A test compares them.
Descriptions do not count, so wording can be improved at any time. To change a rule:

1. raise ``PROTOCOL_VERSION_V10`` in ``relay/transport/framing.py`` as docs/protocol-v1.0.md, section 2, says,
2. describe the change in that document,
3. run ``python tools/lock_schemas.py``.

The script never changes the entry of a version that is already recorded.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from relay.transport.framing import PROTOCOL_VERSION_V10
from tools._json_schema import SCHEMA_DIR

LOCK_PATH = SCHEMA_DIR / "lock.json"


def _rules(node: Any, *, names: bool = False) -> Any:
    """The schema without texts for people. ``names`` is set where keys are field names, not keywords."""
    if isinstance(node, dict):
        return {
            key: _rules(value, names=not names and key in ("properties", "$defs"))
            for key, value in node.items()
            if names or key not in ("title", "description")
        }
    return [_rules(item) for item in node] if isinstance(node, list) else node


def digests(folder: Path = SCHEMA_DIR) -> dict[str, str]:
    return {
        path.name: hashlib.sha256(
            json.dumps(_rules(json.loads(path.read_text(encoding="utf-8"))), sort_keys=True).encode()
        ).hexdigest()
        for path in sorted(folder.glob("*.schema.json"))
    }


def main() -> int:
    locked = json.loads(LOCK_PATH.read_text(encoding="utf-8")) if LOCK_PATH.is_file() else {}
    now = digests()
    if locked.get(PROTOCOL_VERSION_V10, now) != now:
        changed = sorted(k for k in now | locked[PROTOCOL_VERSION_V10] if now.get(k) != locked[PROTOCOL_VERSION_V10].get(k))
        print(f"{', '.join(changed)} changed since {PROTOCOL_VERSION_V10} was recorded: raise the version first")
        return 1
    locked[PROTOCOL_VERSION_V10] = now
    LOCK_PATH.write_text(json.dumps(locked, indent=2) + "\n", encoding="utf-8")
    print(f"{len(now)} schemas recorded for {PROTOCOL_VERSION_V10}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
