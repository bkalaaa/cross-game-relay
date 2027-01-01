"""A small JSON Schema (2020-12) validator for the schemas in ``schemas/``.

It needs nothing but the standard library, so that everyone who has the conformance tool can use it. It knows
the keywords these schemas use and refuses a schema with any other, so a new keyword cannot be ignored
silently. One rule is stricter than JSON Schema: ``1.0`` is no integer, because many JSON parsers, and the
host, treat it as a floating-point number.
"""

from __future__ import annotations

import functools
import json
import re
from pathlib import Path
from typing import Any

SCHEMA_DIR = Path(__file__).resolve().parents[1] / "schemas" / "protocol-v1.0"

_ANNOTATIONS = {"$schema", "$id", "$defs", "title", "description"}
_TYPES: dict[str, Any] = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
}


def _same(a: Any, b: Any) -> bool:
    """Equality as JSON defines it: true is not 1."""
    return type(a) is type(b) and a == b


def _short(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 80 else text[:77] + "..."


class _Checker:
    def __init__(self, root: dict[str, Any], *, documented_only: bool) -> None:
        self.root = root
        self.documented_only = documented_only
        self.problems: list[str] = []

    def _fits(self, value: Any, schema: dict[str, Any]) -> bool:
        probe = _Checker(self.root, documented_only=False)
        probe.check(value, schema, "$")
        return not probe.problems

    def check(self, value: Any, schema: dict[str, Any], at: str) -> None:
        for keyword, want in schema.items():
            if keyword in _ANNOTATIONS:
                continue
            rule = getattr(self, "_k_" + keyword.lstrip("$"), None)
            if rule is None:
                raise NotImplementedError(f"schema keyword {keyword!r} at {at}")
            rule(value, want, schema, at)

    def _bad(self, at: str, text: str) -> None:
        self.problems.append(f"{at}: {text}")

    def _k_ref(self, value: Any, want: str, _schema: Any, at: str) -> None:
        if not want.startswith("#/"):
            raise NotImplementedError(f"$ref {want!r}")
        target: Any = self.root
        for part in want[2:].split("/"):
            target = target[part]
        self.check(value, target, at)

    def _k_type(self, value: Any, want: Any, _schema: Any, at: str) -> None:
        names = want if isinstance(want, list) else [want]
        if not any(_TYPES[name](value) for name in names):
            self._bad(at, f"{_short(value)} is not of type {' or '.join(names)}")

    def _k_const(self, value: Any, want: Any, _schema: Any, at: str) -> None:
        if not _same(value, want):
            self._bad(at, f"{_short(value)} is not {want!r}")

    def _k_enum(self, value: Any, want: list[Any], _schema: Any, at: str) -> None:
        if not any(_same(value, item) for item in want):
            self._bad(at, f"{_short(value)} is not one of {want}")

    def _k_required(self, value: Any, want: list[str], _schema: Any, at: str) -> None:
        if isinstance(value, dict):
            for name in want:
                if name not in value:
                    self._bad(at, f"{name!r} is missing")

    def _k_properties(self, value: Any, want: dict[str, Any], schema: Any, at: str) -> None:
        if not isinstance(value, dict):
            return
        for name, sub in want.items():
            if name in value:
                self.check(value[name], sub, f"{at}.{name}")
        # Only objects that describe their fields and allow more: hud_kv and the like are free.
        if self.documented_only and schema.get("additionalProperties") is True and len(want) > 1:
            for name in value:
                if name not in want:
                    self._bad(at, f"{name!r} is not described in the schema")

    def _k_additionalProperties(self, value: Any, want: bool, schema: Any, at: str) -> None:
        if not isinstance(want, bool):
            raise NotImplementedError("additionalProperties with a schema")
        if isinstance(value, dict) and not want:
            for name in value:
                if name not in schema.get("properties", {}):
                    self._bad(at, f"{name!r} is not allowed")

    def _k_items(self, value: Any, want: dict[str, Any], _schema: Any, at: str) -> None:
        if isinstance(value, list):
            for i, item in enumerate(value):
                self.check(item, want, f"{at}[{i}]")

    def _k_contains(self, value: Any, want: dict[str, Any], _schema: Any, at: str) -> None:
        if isinstance(value, list) and not any(self._fits(item, want) for item in value):
            self._bad(at, f"no item fits {want}")

    def _k_uniqueItems(self, value: Any, want: bool, _schema: Any, at: str) -> None:
        if want and isinstance(value, list):
            if any(_same(a, b) for i, a in enumerate(value) for b in value[:i]):
                self._bad(at, "has the same item twice")

    def _size(self, value: Any, kind: type, ok: bool, at: str, text: str) -> None:
        if isinstance(value, kind) and not ok:
            self._bad(at, text)

    def _k_minItems(self, value: Any, want: int, _schema: Any, at: str) -> None:
        self._size(value, list, isinstance(value, list) and len(value) >= want, at, f"needs {want} item(s)")

    def _k_maxItems(self, value: Any, want: int, _schema: Any, at: str) -> None:
        self._size(value, list, isinstance(value, list) and len(value) <= want, at, f"has more than {want} items")

    def _k_minLength(self, value: Any, want: int, _schema: Any, at: str) -> None:
        self._size(value, str, isinstance(value, str) and len(value) >= want, at, f"is shorter than {want}")

    def _k_minProperties(self, value: Any, want: int, _schema: Any, at: str) -> None:
        self._size(value, dict, isinstance(value, dict) and len(value) >= want, at, f"needs {want} field(s)")

    def _k_pattern(self, value: Any, want: str, _schema: Any, at: str) -> None:
        if isinstance(value, str) and re.search(want.replace("$", r"\Z"), value) is None:
            self._bad(at, f"{_short(value)} does not match {want}")

    def _k_minimum(self, value: Any, want: float, _schema: Any, at: str) -> None:
        if _TYPES["number"](value) and not value >= want:
            self._bad(at, f"{_short(value)} is less than {want}")

    def _k_maximum(self, value: Any, want: float, _schema: Any, at: str) -> None:
        if _TYPES["number"](value) and not value <= want:
            self._bad(at, f"{_short(value)} is more than {want}")

    def _k_exclusiveMinimum(self, value: Any, want: float, _schema: Any, at: str) -> None:
        if _TYPES["number"](value) and not value > want:
            self._bad(at, f"{_short(value)} is not more than {want}")

    def _k_exclusiveMaximum(self, value: Any, want: float, _schema: Any, at: str) -> None:
        if _TYPES["number"](value) and not value < want:
            self._bad(at, f"{_short(value)} is not less than {want}")

    def _k_allOf(self, value: Any, want: list[dict[str, Any]], _schema: Any, at: str) -> None:
        for sub in want:
            self.check(value, sub, at)

    def _k_if(self, value: Any, want: dict[str, Any], schema: dict[str, Any], at: str) -> None:
        self.check(value, schema.get("then" if self._fits(value, want) else "else", {}), at)

    def _k_then(self, *_args: Any) -> None:
        """Handled by ``if``."""

    _k_else = _k_then


@functools.lru_cache(maxsize=None)
def load_schema(name: str) -> dict[str, Any]:
    """Load ``schemas/protocol-v1.0/<name>.schema.json``."""
    return json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))


def problems(value: Any, schema: str | dict[str, Any], *, documented_only: bool = False) -> list[str]:
    """Return what is wrong with ``value``, empty if it fits.

    ``documented_only`` also reports fields that the schema allows but does not describe.
    """
    root = load_schema(schema) if isinstance(schema, str) else schema
    checker = _Checker(root, documented_only=documented_only)
    checker.check(value, root, "$")
    return checker.problems


def message_problems(msg: dict[str, Any], *, documented_only: bool = False) -> list[str]:
    """Check a protocol message against the schema of its ``type``."""
    kind = msg.get("type")
    if not isinstance(kind, str) or kind in ("adapter", "graph") or not re.fullmatch("[a-z_]+", kind):
        return [f"$.type: {_short(kind)} is not a message type"]
    if not (SCHEMA_DIR / f"{kind}.schema.json").is_file():
        return [f"$.type: {kind!r} is not a message type of protocol 1.0"]
    return [f"{kind} {p}" for p in problems(msg, kind, documented_only=documented_only)]
