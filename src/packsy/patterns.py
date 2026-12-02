"""Package selection by wildcard patterns."""

from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatchcase

from packsy.errors import ConfigError


def matches(path: str, pattern: str) -> bool:
    """Match a full path, a directory prefix ('tools'), or just the package name ('cm*')."""
    pattern = pattern.replace("\\", "/").removeprefix("./").rstrip("/")
    if fnmatchcase(path, pattern) or fnmatchcase(path, f"{pattern}/*"):
        return True
    return "/" not in pattern and fnmatchcase(path.rsplit("/", 1)[-1], pattern)


def select(paths: Iterable[str], patterns: list[str]) -> list[str]:
    """Sorted paths matching any pattern; all paths if there is no pattern."""
    candidates = sorted(paths)
    if not patterns:
        return candidates
    unmatched = [p for p in patterns if not any(matches(c, p) for c in candidates)]
    if unmatched:
        raise ConfigError(f"no package matches: {', '.join(unmatched)}")
    return [c for c in candidates if any(matches(c, p) for p in patterns)]
