"""Project manifest (packsy.toml) parsing and validation."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from packsy.errors import ConfigError
from packsy.model import PackageSpec
from packsy.tomlio import load_toml
from packsy.urls import cache_key

MANIFEST_NAME = "packsy.toml"
_KEYS = {"url", "ref", "symlink"}
_REQUIRED = {"url", "ref"}
_INVALID_PATH_CHARS = re.compile(r'[\\:*?"<>|\[\]\x00-\x1f]')
_WINDOWS_DEVICE = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.IGNORECASE)
# The rules of git-check-ref-format that matter for a user supplied name.
_INVALID_REF = re.compile(r"^[-/.]|\.\.|@\{|//|[/.]$|\.lock$|[\x00-\x20~^:?*\[\\\x7f]")


def load_manifest(project: Path) -> dict[str, PackageSpec]:
    path = project / MANIFEST_NAME
    data = load_toml(path)
    errors: list[str] = []
    packages: dict[str, PackageSpec] = {}

    unknown = sorted(data.keys() - {"packages"})
    if unknown:
        errors.append(f"unknown top-level keys: {', '.join(unknown)}")
    table = data.get("packages")
    if not isinstance(table, dict):
        errors.append("a [packages] table is required")
        table = {}

    for key, value in table.items():
        problems = _validate_path(key) + _validate_settings(value)
        if problems:
            errors.extend(f'"{key}": {problem}' for problem in problems)
            continue
        normalized = key.rstrip("/")
        packages[normalized] = PackageSpec(normalized, value["url"], value["ref"], value.get("symlink", False))
    errors.extend(_validate_layout([key.rstrip("/") for key in table]))

    if errors:
        raise ConfigError("\n".join(f"{path}: error: {e}" for e in errors))
    return dict(sorted(packages.items()))


def find_line(project: Path, package: str) -> int:
    """Line of a package in the manifest, for diagnostics. 1 if it cannot be located."""
    try:
        lines = (project / MANIFEST_NAME).read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return 1
    pattern = re.compile(rf"""^\s*(\[packages\.)?["']?{re.escape(package)}/?["']?\s*[=\]]""")
    return next((i for i, line in enumerate(lines, 1) if pattern.match(line)), 1)


def _validate_path(path: str) -> list[str]:
    path = path.rstrip("/")
    if not path or path.startswith("/") or os.path.isabs(path):
        return ["path must be relative and not empty"]
    if _INVALID_PATH_CHARS.search(path):
        return ["path must be a POSIX style path without special characters"]
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return ["path must not contain empty, '.' or '..' segments"]
    if any(part.lower() in (".git", ".packsy") for part in parts):
        return ["path must not contain '.git' or '.packsy'"]
    if any(part.endswith((".", " ")) or _WINDOWS_DEVICE.fullmatch(part) for part in parts):
        return ["path is not valid on Windows"]
    return []


def _validate_settings(value: Any) -> list[str]:
    if not isinstance(value, dict):
        return ["must be a table with url and ref"]
    problems = [f"missing key '{key}'" for key in sorted(_REQUIRED - value.keys())]
    problems += [f"unknown key '{key}'" for key in sorted(value.keys() - _KEYS)]
    for key in ("url", "ref"):
        if key in value and not isinstance(value[key], str):
            problems.append(f"'{key}' must be a string")
    if not isinstance(value.get("symlink", False), bool):
        problems.append("'symlink' must be true or false")
    if isinstance(value.get("url"), str):
        try:
            cache_key(value["url"])
        except ConfigError as e:
            problems.append(str(e))
    if isinstance(value.get("ref"), str) and (not value["ref"] or _INVALID_REF.search(value["ref"])):
        problems.append(f"invalid ref '{value['ref']}'")
    return problems


def _validate_layout(paths: list[str]) -> list[str]:
    """Reject duplicates and nesting, case-insensitively so that projects stay portable."""
    errors = []
    seen: dict[str, str] = {}
    for key, path in sorted((p.casefold(), p) for p in paths):
        if key in seen:
            errors.append(f'"{path}": duplicates "{seen[key]}"')
        parts = key.split("/")
        for i in range(1, len(parts)):
            outer = seen.get("/".join(parts[:i]))
            if outer is not None:
                errors.append(f'"{path}": must not be located inside package "{outer}"')
        seen[key] = path
    return errors
