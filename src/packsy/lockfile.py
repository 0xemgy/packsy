"""Lock file (packsy_lock.toml): deterministic, path-sorted, one line per package."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from itertools import zip_longest
from pathlib import Path
from typing import Any

from packsy.errors import ConfigError
from packsy.fsutil import write_atomic
from packsy.model import LockedPackage, PackageSpec, RefKind, Resolved
from packsy.tomlio import load_toml

LOCK_NAME = "packsy_lock.toml"
LOCK_VERSION = 1
_SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_FIELDS = ("url", "ref", "symlink", "type", "resolved_ref", "sha", "timestamp")


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_lock(project: Path) -> dict[str, LockedPackage]:
    path = project / LOCK_NAME
    if not path.exists():
        return {}
    data = load_toml(path)
    if data.get("version") != LOCK_VERSION:
        raise ConfigError(f"{path}: unsupported lock file version; delete it and run 'packsy install'")
    table = data.get("packages", {})
    if not isinstance(table, dict):
        raise ConfigError(f"{path}: 'packages' must be a table")
    return {key: _parse(path, key, value) for key, value in sorted(table.items())}


def _parse(path: Path, key: str, value: Any) -> LockedPackage:
    try:
        if not _SHA.fullmatch(value["sha"]) or not isinstance(value["symlink"], bool):
            raise ValueError
        if any(not isinstance(value[f], str) for f in _FIELDS if f != "symlink"):
            raise ValueError
        spec = PackageSpec(key, value["url"], value["ref"], value["symlink"])
        resolved = Resolved(RefKind(value["type"]), value["resolved_ref"], value["sha"])
        return LockedPackage(spec, resolved, value["timestamp"])
    except (KeyError, TypeError, ValueError) as e:
        raise ConfigError(f"{path}: invalid entry '{key}'; restore the file or delete it and run 'install'") from e


def render_lock(packages: dict[str, LockedPackage]) -> str:
    rows: list[list[str]] = []
    for key, package in sorted(packages.items()):
        spec, resolved = package.spec, package.resolved
        values: list[Any] = [spec.url, spec.ref, spec.symlink, resolved.kind.value, resolved.ref, resolved.sha]
        rows.append([json.dumps(v, ensure_ascii=False) for v in [key, *values, package.timestamp]])
    widths = [max((len(row[i]) for row in rows), default=0) for i in range(len(_FIELDS) + 1)]
    lines = ["# Packsy lock file (auto-generated, do not edit)", f"version = {LOCK_VERSION}", "", "[packages]"]
    for row in rows:
        cells = [f"{name} = {value:<{width}}" for name, value, width in zip(_FIELDS, row[1:], widths[1:], strict=True)]
        lines.append(f"{row[0]:<{widths[0]}} = {{ {', '.join(cells)} }}")
    return "\n".join(lines) + "\n"


def first_difference(project: Path, packages: dict[str, LockedPackage]) -> int | None:
    """First line of the lock file which packsy would write differently, or None. Line endings do not matter."""
    actual = (project / LOCK_NAME).read_text(encoding="utf-8")
    expected = render_lock(packages)
    if actual == expected:
        return None
    pairs = zip_longest(actual.splitlines(keepends=True), expected.splitlines(keepends=True))
    return next(i for i, (a, b) in enumerate(pairs, 1) if a != b)


def write_lock(project: Path, packages: dict[str, LockedPackage]) -> bool:
    """Write the lock file if its content changed. Returns True if it was written."""
    path = project / LOCK_NAME
    if path.exists() and first_difference(project, packages) is None:
        return False
    write_atomic(path, render_lock(packages))
    return True
