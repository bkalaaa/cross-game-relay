"""Run the conformance checks for every adapter that this computer's operating system can run.

Usage:
  python tools/check_adapters.py [--platform linux|windows] [--scope all|shared|single] [--var NAME=VALUE] [--list]

Adapters are found, not listed: every ``adapters/<name>/adapter.json``, and the few that live elsewhere in this
repository under ``conformance`` in environments/engines.json. Both workflows call this script, so a new
adapter needs no change to them. An adapter runs only on the platforms in its manifest; its optional
``conformance`` object can choose the checks, leave out a platform whose CI cannot run it, name a file
without which it counts as not built, or name a program that it needs. Everything that runs must be verified: PARTIAL is a failure.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from relay.console import allow_any_text
from relay.session.handshake import SUPPORTED_PLATFORMS
from tools.relay_conformance import _CHECK_NAMES, _load_manifest, _print_table, asked_but_not_run, run_conformance


@dataclass(frozen=True)
class Adapter:
    """One adapter and whether it runs here. ``skip`` says why it does not."""

    id: str
    manifest: str
    platforms: list[str]
    checks: list[str]
    checks_named: bool
    skip: str


def find_adapters(root: Path, platform: str) -> list[Adapter]:
    """Return all adapters of the repository ``root``, each with the reason if ``platform`` cannot run it."""
    engines = json.loads((root / "environments" / "engines.json").read_text(encoding="utf-8-sig"))
    places = [(entry["manifest"], entry) for entry in engines.get("conformance", [])]
    places += [(path.relative_to(root).as_posix(), None) for path in sorted(root.glob("adapters/*/adapter.json"))]
    found = []
    for place, entry in places:
        manifest = _load_manifest(root / place, (entry or {}).get("id", ""))
        # An entry of engines.json describes an adapter whose manifest has no conformance object of its own.
        rules: dict[str, Any] = {**manifest.get("conformance", {}), **(entry or {})}
        platforms = manifest.get("platforms") or sorted(SUPPORTED_PLATFORMS)
        needed = rules.get("requires_file", {}).get(platform, "")
        file = Path(needed.format(root=root, adapter_dir=manifest.get("_adapter_dir", root)))
        program = rules.get("requires_program", "")
        skip = ""
        if platform not in platforms:
            skip = f"runs on {', '.join(platforms)} only"
        elif platform not in rules.get("platforms", platforms):
            skip = f"its checks cannot run on {platform} in CI"
        elif needed and not (root / file).is_file():
            skip = f"not built: {file} is missing"
        elif program and shutil.which(program) is None:
            skip = f"{program} is not on the PATH"
        checks = rules.get("checks", ["all"])
        names = list(_CHECK_NAMES) if checks == ["all"] else list(checks)
        found.append(Adapter(manifest["id"], place, platforms, names, "checks" in rules, skip))
    ids = [adapter.id for adapter in found]
    if len(set(ids)) < len(ids):
        raise ValueError(f"Two adapters have the same id: {sorted(ids)}")
    return found


def main(argv: list[str] | None = None, root: Path = _REPO_ROOT) -> int:
    parser = argparse.ArgumentParser(description="Conformance checks for every adapter of this repository")
    parser.add_argument(
        "--platform", choices=sorted(SUPPORTED_PLATFORMS), default="windows" if sys.platform == "win32" else "linux"
    )
    parser.add_argument(
        "--scope",
        choices=["all", "shared", "single"],
        default="all",
        help="Only adapters for several operating systems (shared) or for one (single)",
    )
    parser.add_argument(
        "--var", action="append", default=[], metavar="NAME=VALUE", help="Value for a {NAME} in a command (repeatable)"
    )
    parser.add_argument("--list", action="store_true", help="Print what would run as JSON and stop")
    args = parser.parse_args(argv)
    if not all("=" in item for item in args.var):
        parser.error("--var takes NAME=VALUE")

    allow_any_text()
    adapters = [
        adapter
        for adapter in find_adapters(root, args.platform)
        if args.scope == "all" or (len(adapter.platforms) == 1) == (args.scope == "single")
    ]
    if args.list:
        print(json.dumps([asdict(adapter) for adapter in adapters], indent=2))
        return 0
    command_vars = {"root": str(root), **dict(item.split("=", 1) for item in args.var)}
    failed, passed = [], []
    for adapter in adapters:
        if adapter.skip:
            print(f"SKIP {adapter.id} ({adapter.manifest}): {adapter.skip}", flush=True)
            continue
        report = run_conformance(
            root / adapter.manifest,
            adapter_id=adapter.id,
            command_vars=command_vars,
            checks=tuple(adapter.checks),
        )
        _print_table(report)
        # Checks that the adapter names must run. By default it may leave out optional features.
        everything = set(adapter.checks) == set(_CHECK_NAMES)
        named = asked_but_not_run(report, everything) if adapter.checks_named else []
        good = report["passed"] and not report["unverified"] and not named
        (passed if good else failed).append(adapter.id)
        if report["passed"] and not good:
            print(f"FAIL {adapter.id}: these checks verified nothing: {', '.join(report['unverified'] + named)}")
        print(flush=True)
    print(f"{args.platform}, scope {args.scope}: passed {passed or 'none'}, failed {failed or 'none'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
