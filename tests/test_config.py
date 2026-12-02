"""Manifest, lock file, .gitignore, URLs, patterns and dependency files."""

from __future__ import annotations

from pathlib import Path

import pytest

from packsy import gitignore
from packsy.dependencies import satisfies
from packsy.errors import ConfigError
from packsy.lockfile import LOCK_NAME, load_lock, render_lock, write_lock
from packsy.manifest import find_line, load_manifest
from packsy.model import LockedPackage, PackageSpec, RefKind, Resolved
from packsy.patterns import select
from packsy.urls import cache_key, redact

URL = "https://example.com/group/repo.git"


def write_manifest(root: Path, text: str) -> Path:
    (root / "packsy.toml").write_text(text, encoding="utf-8")
    return root


class TestManifest:
    def test_valid(self, tmp_path: Path) -> None:
        write_manifest(
            tmp_path,
            '[packages]\n"src/b/" = {url = "git@github.com:a/b.git", ref = "v1", symlink = true}\n'
            f'"lib/a" = {{url = "{URL}", ref = "feature/x"}}\n',
        )
        manifest = load_manifest(tmp_path)
        assert list(manifest) == ["lib/a", "src/b"]
        assert manifest["src/b"] == PackageSpec("src/b", "git@github.com:a/b.git", "v1", True)
        assert manifest["lib/a"].symlink is False

    @pytest.mark.parametrize(
        "path",
        ["", "/abs", "C:/x", "../x", "a/../b", "./a", "a//b", "a\\\\b", "a/.git", ".packsy/x", "a/nul", "a/b.", "a*"],
    )
    def test_invalid_path(self, tmp_path: Path, path: str) -> None:
        write_manifest(tmp_path, f'[packages]\n"{path}" = {{url = "{URL}", ref = "main"}}\n')
        with pytest.raises(ConfigError):
            load_manifest(tmp_path)

    @pytest.mark.parametrize(
        "settings",
        [
            '{ref = "main"}',
            f'{{url = "{URL}"}}',
            f'{{url = "{URL}", ref = ""}}',
            f'{{url = "{URL}", ref = "--upload-pack=x"}}',
            f'{{url = "{URL}", ref = "a b"}}',
            f'{{url = "{URL}", ref = "a..b"}}',
            f'{{url = "{URL}", ref = 1}}',
            f'{{url = "{URL}", ref = "main", symlink = "false"}}',
            f'{{url = "{URL}", ref = "main", extra = 1}}',
            '{url = "ext::sh -c x", ref = "main"}',
            '{url = "-oProxyCommand=x", ref = "main"}',
            '{url = "https://example.com", ref = "main"}',
            '"text"',
        ],
    )
    def test_invalid_settings(self, tmp_path: Path, settings: str) -> None:
        write_manifest(tmp_path, f'[packages]\n"lib/a" = {settings}\n')
        with pytest.raises(ConfigError):
            load_manifest(tmp_path)

    @pytest.mark.parametrize("other", ["lib/a/nested", "LIB/A", "lib/a/"])
    def test_overlapping_paths(self, tmp_path: Path, other: str) -> None:
        entry = f'{{url = "{URL}", ref = "main"}}'
        write_manifest(tmp_path, f'[packages]\n"lib/a" = {entry}\n"{other}" = {entry}\n')
        with pytest.raises(ConfigError):
            load_manifest(tmp_path)

    @pytest.mark.parametrize("text", ["", "x = 1", "[packages]\nx = ", "packages = 1", "[packages]\n[other]\n"])
    def test_invalid_document(self, tmp_path: Path, text: str) -> None:
        with pytest.raises(ConfigError):
            load_manifest(write_manifest(tmp_path, text))

    def test_missing(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="not found"):
            load_manifest(tmp_path)

    def test_all_errors_are_reported_at_once(self, tmp_path: Path) -> None:
        write_manifest(tmp_path, '[packages]\n"/a" = {}\n"b" = 1\n')
        with pytest.raises(ConfigError) as e:
            load_manifest(tmp_path)
        assert '"/a"' in str(e.value) and '"b"' in str(e.value)

    def test_find_line(self, tmp_path: Path) -> None:
        write_manifest(tmp_path, f'# x\n[packages]\n"a" = {{url = "{URL}"}}\n"lib/b"  = {{}}\n')
        assert find_line(tmp_path, "lib/b") == 4
        assert find_line(tmp_path, "unknown") == 1


def locked(path: str, sha: str = "a" * 40, timestamp: str = "2026-01-01T00:00:00Z") -> LockedPackage:
    return LockedPackage(PackageSpec(path, URL, "v1"), Resolved(RefKind.TAG, "refs/tags/v1", sha), timestamp)


class TestLock:
    def test_round_trip_is_sorted_and_deterministic(self, tmp_path: Path) -> None:
        packages = {p: locked(p) for p in ("z", "a/b", 'q"uote')}
        assert write_lock(tmp_path, packages)
        assert load_lock(tmp_path) == packages
        assert list(load_lock(tmp_path)) == sorted(packages)
        assert render_lock(packages) == render_lock(dict(reversed(packages.items())))
        assert b"\r" not in (tmp_path / LOCK_NAME).read_bytes()

    def test_unchanged_file_is_not_written(self, tmp_path: Path) -> None:
        assert write_lock(tmp_path, {"a": locked("a")})
        assert not write_lock(tmp_path, {"a": locked("a")})

    def test_empty(self, tmp_path: Path) -> None:
        write_lock(tmp_path, {})
        assert load_lock(tmp_path) == {}

    @pytest.mark.parametrize(
        ("old", "new"),
        [
            ("version = 1", "version = 9"),
            ("version = 1", ""),
            ("a" * 40, "abc"),
            ('"tag"', '"x"'),
            ("false", '"false"'),
        ],
    )
    def test_invalid(self, tmp_path: Path, old: str, new: str) -> None:
        write_lock(tmp_path, {"p": locked("p")})
        path = tmp_path / LOCK_NAME
        path.write_text(path.read_text().replace(old, new))
        with pytest.raises(ConfigError):
            load_lock(tmp_path)


class TestGitignore:
    @pytest.mark.parametrize("newline", ["\n", "\r\n"])
    def test_preserves_other_content(self, newline: str) -> None:
        before = f"build/{newline}"
        text = gitignore.render_gitignore(before, ["b", "a"])
        assert text.startswith(before)
        assert text.index("/a") < text.index("/b")
        assert text.replace("\r\n", "\n").count("\n") == text.count(newline)
        changed = gitignore.render_gitignore(text + f"after{newline}", ["c"])
        assert "/a" not in changed and changed.endswith(f"after{newline}") and changed.startswith(before)

    def test_idempotent(self, tmp_path: Path) -> None:
        assert gitignore.update_gitignore(tmp_path, ["a"])
        assert not gitignore.update_gitignore(tmp_path, ["a"])
        assert gitignore.is_current(tmp_path, ["a"])

    def test_damaged_block(self) -> None:
        with pytest.raises(ConfigError):
            gitignore.render_gitignore(gitignore.START + "\n/a\n", [])


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("git@github.com:0xemgy/util.git", "github.com/0xemgy/util"),
        ("https://github.com/0xemgy/util.git", "github.com/0xemgy/util"),
        ("https://user:token@GitHub.com/0xemgy/util", "github.com/0xemgy/util"),
        ("ssh://git@host:2222/a/b/c.git", "host_2222/a/b/c"),
        ("file:///C:/repos/x.git", "localhost/C_/repos/x"),
    ],
)
def test_cache_key(url: str, key: str) -> None:
    assert cache_key(url) == key


@pytest.mark.parametrize("url", ["", "-x", "https://h/../x", "C:\\x", "http://[", "https://h:x/a"])
def test_invalid_url(url: str) -> None:
    with pytest.raises(ConfigError):
        cache_key(url)


def test_redact() -> None:
    assert redact("fetch https://user:secret@h/x") == "fetch https://***@h/x"


@pytest.mark.parametrize(
    ("patterns", "expected"),
    [
        ([], ["src/util", "tools/cmake", "tools/cmake_format"]),
        (["*"], ["src/util", "tools/cmake", "tools/cmake_format"]),
        (["tools"], ["tools/cmake", "tools/cmake_format"]),
        (["tools/"], ["tools/cmake", "tools/cmake_format"]),
        (["tools/*"], ["tools/cmake", "tools/cmake_format"]),
        (["tools\\cm*"], ["tools/cmake", "tools/cmake_format"]),
        (["cmake"], ["tools/cmake"]),
        (["cm*", "util"], ["src/util", "tools/cmake", "tools/cmake_format"]),
        (["*/cmake"], ["tools/cmake"]),
        (["./src/util"], ["src/util"]),
    ],
)
def test_patterns(patterns: list[str], expected: list[str]) -> None:
    assert select(["tools/cmake", "tools/cmake_format", "src/util"], patterns) == expected


def test_pattern_without_match() -> None:
    with pytest.raises(ConfigError, match="no package matches: nothing"):
        select(["a"], ["a", "nothing"])


@pytest.mark.parametrize(
    ("version", "requirement", "expected"),
    [
        ("0.1.0", "0.1.0", True),
        ("0.1.0", ">0.1.0", False),
        ("1.4.0", ">=1.2.0, <2.0.0", True),
        ("2.0.0", ">=1.2.0,<2.0.0", False),
        ("1.0.0-rc.1", "<1.0.0", True),
        ("1.0.0", "!=1.0.0", False),
    ],
)
def test_version_requirement(version: str, requirement: str, expected: bool) -> None:
    assert satisfies(version, requirement) is expected
