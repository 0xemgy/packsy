"""Fixtures based on temporary local Git repositories. No test needs a network connection."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from packsy import cli
from packsy.fsutil import remove_tree


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8"
    )
    assert result.returncode == 0, f"git {args}: {result.stderr}{result.stdout}"
    return result.stdout.strip()


@pytest.fixture
def tmp_path() -> Iterator[Path]:
    """Shorter than pytest's directories: cache paths contain the repository path, which nests twice here."""
    path = Path(tempfile.mkdtemp(prefix="pk")).resolve()
    yield path
    os.chdir(path.parent)
    remove_tree(path)


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pristine Git configuration, as on a fresh CI machine (in particular without `git lfs install`)."""
    config = tmp_path / "gitconfig"
    config.write_text(
        "[user]\n\tname = Test\n\temail = test@example.com\n[init]\n\tdefaultBranch = main\n"
        "[core]\n\tautocrlf = false\n[commit]\n\tgpgsign = false\n"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("PACKSY_CACHE", str(tmp_path / "cache"))
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


class Remote:
    """A bare 'server' repository with a helper clone to create content."""

    def __init__(self, base: Path, name: str) -> None:
        self.name = name
        self.bare = base / "server" / f"{name}.git"
        self.work = base / "author" / name
        self.bare.mkdir(parents=True)
        git(self.bare, "init", "--bare", "--quiet")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        git(base, "clone", "--quiet", str(self.bare), str(self.work))
        self.commit({"README.md": f"{name}\n"}, "initial")

    @property
    def url(self) -> str:
        return self.bare.as_uri()

    def commit(self, files: dict[str, str], message: str = "change", push: bool = True) -> str:
        for name, content in files.items():
            path = self.work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode())
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "--allow-empty", "-m", message)
        if push:
            git(self.work, "push", "--quiet", "origin", "HEAD")
        return self.head()

    def head(self) -> str:
        return git(self.work, "rev-parse", "HEAD")

    def tag(self, name: str, annotated: bool = True) -> str:
        git(self.work, "tag", *(["-a", "-m", name] if annotated else []), name)
        git(self.work, "push", "--quiet", "origin", f"refs/tags/{name}")
        return git(self.work, "rev-parse", f"refs/tags/{name}")

    def branch(self, name: str) -> None:
        git(self.work, "checkout", "--quiet", "-B", name)
        git(self.work, "push", "--quiet", "origin", f"refs/heads/{name}")

    def hide(self) -> None:
        """Make the remote unreachable, to prove that an operation does not need it."""
        self.bare.rename(self.bare.with_suffix(".hidden"))

    def unhide(self) -> None:
        self.bare.with_suffix(".hidden").rename(self.bare)


class Sandbox:
    """A project directory and the packsy command line."""

    def __init__(self, base: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
        self.base = base
        self.capsys = capsys
        self.monkeypatch = monkeypatch
        self.root = base / "project"
        self.root.mkdir()
        self.cache = base / "cache"
        self.out = ""
        self.err = ""
        monkeypatch.chdir(self.root)

    def remote(self, name: str) -> Remote:
        return Remote(self.base, name)

    def manifest(self, **packages: dict[str, object]) -> None:
        self.manifest_of(packages)

    def manifest_of(self, packages: dict[str, dict[str, object]]) -> None:
        lines = ["[packages]"]
        for path, settings in packages.items():
            values = ", ".join(
                f"{k} = {str(v).lower() if isinstance(v, bool) else chr(34) + str(v) + chr(34)}"
                for k, v in settings.items()
            )
            lines.append(f'"{path}" = {{ {values} }}')
        (self.root / "packsy.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def single(self, remote: Remote, ref: str = "main", symlink: bool = False, path: str = "lib/pkg") -> Path:
        self.manifest_of({path: {"url": remote.url, "ref": ref, "symlink": symlink}})
        return self.root / path

    def run(self, *args: str, expect: int = 0) -> str:
        code = cli.main(list(args))
        self.out, self.err = self.capsys.readouterr()
        assert code == expect, f"exit code {code}, expected {expect}\n{self.out}\n{self.err}"
        return self.out + self.err

    @property
    def lock_text(self) -> str:
        return (self.root / "packsy_lock.toml").read_text(encoding="utf-8")

    def snapshots(self, remote: Remote) -> list[str]:
        from packsy.cache import Cache
        from packsy.git import Git

        return Cache(self.cache, Git()).entry(remote.url).snapshots()


@pytest.fixture
def box(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> Sandbox:
    return Sandbox(tmp_path, capsys, monkeypatch)


@pytest.fixture
def remote(box: Sandbox) -> Remote:
    return box.remote("pkg")


def is_read_only(path: Path) -> bool:
    return not path.stat().st_mode & stat.S_IWUSR


def make_writable(path: Path) -> None:
    os.chmod(path, path.stat().st_mode | stat.S_IWUSR)


def wipe(path: Path) -> None:
    remove_tree(path)


has_lfs = subprocess.run(["git", "lfs", "version"], stdin=subprocess.DEVNULL, capture_output=True).returncode == 0
needs_lfs = pytest.mark.skipif(not has_lfs, reason="git-lfs is not installed")
