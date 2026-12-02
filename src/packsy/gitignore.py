"""Maintains the packsy block in the project's .gitignore."""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from packsy.errors import ConfigError
from packsy.fsutil import write_atomic

START = "# packsy start (auto-generated, do not edit)"
END = "# packsy end (auto-generated, do not edit)"


def render_gitignore(content: str, paths: Iterable[str]) -> str:
    """Return `content` with an up-to-date packsy block; everything else is preserved."""
    newline = "\r\n" if "\r\n" in content else "\n"
    entries = ["/.packsy/", *("/" + re.sub(r"([\\*?\[\]!# ])", r"\\\1", p) for p in sorted(paths))]
    block = newline.join([START, *entries, END])
    if content.count(START) != content.count(END) or content.count(START) > 1:
        raise ConfigError(".gitignore: the packsy block is damaged; remove its start and end lines")
    if START in content:
        before, _, rest = content.partition(START)
        _, _, after = rest.partition(END)
        return before + block + (after or newline)
    separator = "" if not content else newline if content.endswith("\n") else newline * 2
    return content + separator + block + newline


def _read(project: Path) -> str:
    path = project / ".gitignore"
    if not path.exists():
        return ""
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def is_current(project: Path, paths: Iterable[str]) -> bool:
    content = _read(project)
    return render_gitignore(content, paths) == content


def update_gitignore(project: Path, paths: Iterable[str]) -> bool:
    content = _read(project)
    new = render_gitignore(content, paths)
    if new == content:
        return False
    write_atomic(project / ".gitignore", new)
    return True
