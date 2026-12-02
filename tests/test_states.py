"""Everything that can be found at a package path: how it is reported, and what install does with it."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from conftest import Remote, Sandbox, git, wipe
from packsy import fsutil
from packsy.cache import Cache
from packsy.git import Git
from packsy.progress import InteractiveRenderer


@dataclass
class Scene:
    """Two repositories, both installed as working copy and as link, and the package path under test."""

    box: Sandbox
    remote: Remote
    other: Remote
    pkg: Path

    def copy_link(self, source: Path) -> None:
        fsutil.create_dir_link(self.pkg, fsutil.link_target(source))

    def copy_tree(self, source: Path) -> None:
        import shutil

        shutil.copytree(source, self.pkg, symlinks=True)

    @property
    def cache_dir(self) -> Path:
        return Cache(self.box.cache, Git()).entry(self.remote.url).dir


@pytest.fixture
def scene(box: Sandbox, remote: Remote) -> Scene:
    return Scene(box, remote, box.remote("other"), box.root / "lib/pkg")


def prepare(scene: Scene, symlink: bool) -> None:
    other = {"url": scene.other.url, "ref": "main"}
    same = {"url": scene.remote.url, "ref": "main"}
    scene.box.manifest_of(
        {
            "lib/pkg": {**same, "symlink": symlink},
            "lib/other_link": {**other, "symlink": True},
            "lib/other_copy": other,
            "lib/same_link": {**same, "symlink": True},
            "lib/same_copy": same,
        }
    )
    scene.box.run("install")
    if fsutil.is_link(scene.pkg):
        os.unlink(scene.pkg)
    else:
        wipe(scene.pkg)


def make_missing(scene: Scene) -> None:
    pass


def make_empty(scene: Scene) -> None:
    scene.pkg.mkdir()


def make_file(scene: Scene) -> None:
    scene.pkg.write_text("precious")


def make_empty_file(scene: Scene) -> None:
    scene.pkg.write_text("")


def make_directory(scene: Scene) -> None:
    scene.pkg.mkdir()
    (scene.pkg / "precious").write_text("x")


def make_directory_with_empty_git(scene: Scene) -> None:
    (scene.pkg / ".git").mkdir(parents=True)


def make_bare_repository(scene: Scene) -> None:
    git(scene.box.root, "init", "--quiet", "--bare", str(scene.pkg))


def make_worktree(scene: Scene) -> None:
    git(scene.remote.work, "worktree", "add", "--quiet", "--detach", str(scene.pkg))


def make_unborn_repository(scene: Scene) -> None:
    git(scene.box.root, "init", "--quiet", str(scene.pkg))


def make_repository_without_commits(scene: Scene) -> None:
    git(scene.box.root, "init", "--quiet", str(scene.pkg))
    git(scene.pkg, "remote", "add", "origin", scene.remote.url)


def make_foreign_link(scene: Scene) -> None:
    outside = scene.box.base / "outside"
    outside.mkdir()
    fsutil.create_dir_link(scene.pkg, outside)


def make_dangling_link(scene: Scene) -> None:
    fsutil.create_dir_link(scene.pkg, scene.box.base / "nowhere")


def make_link_to_sibling(scene: Scene) -> None:
    fsutil.create_dir_link(scene.pkg, scene.box.root / "lib/same_copy")


def make_link_of_other_package(scene: Scene) -> None:
    scene.copy_link(scene.box.root / "lib/other_link")


def make_link_of_same_package(scene: Scene) -> None:
    scene.copy_link(scene.box.root / "lib/same_link")


def make_link_to_cached_repository(scene: Scene) -> None:
    fsutil.create_dir_link(scene.pkg, scene.cache_dir / "repo.git")


def make_link_to_missing_snapshot(scene: Scene) -> None:
    fsutil.create_dir_link(scene.pkg, scene.cache_dir / ("1" * 40))


def make_copy_of_other_package(scene: Scene) -> None:
    scene.copy_tree(scene.box.root / "lib/other_copy")


def make_copy_of_same_package(scene: Scene) -> None:
    scene.copy_tree(scene.box.root / "lib/same_copy")


def make_clone_of_other_repository(scene: Scene) -> None:
    git(scene.box.root, "clone", "--quiet", scene.other.url, str(scene.pkg))


def make_clone_of_same_repository(scene: Scene) -> None:
    git(scene.box.root, "clone", "--quiet", scene.remote.url, str(scene.pkg))


def make_copied_snapshot(scene: Scene) -> None:
    scene.copy_tree(fsutil.link_target(scene.box.root / "lib/same_link"))


Make = Callable[[Scene], None]
# (what is there, label and message for a working copy, the same for a link, whether install repairs it)
CASES: list[tuple[Make, tuple[str, str], tuple[str, str], tuple[bool, bool]]] = [
    (make_missing, ("missing", "is missing"), ("missing", "is missing"), (True, True)),
    (make_empty, ("empty directory", "is an empty directory"), ("empty directory", "is an empty"), (True, True)),
    *[
        (make, (label, message), (label, message), (False, False))
        for make, label, message in [
            (make_file, "file instead of directory", "is a file instead of a directory"),
            (make_empty_file, "file instead of directory", "is a file instead of a directory"),
            (make_directory, "directory without repository", "is a directory without a Git repository"),
            (make_copied_snapshot, "directory without repository", "is a directory without a Git repository"),
            (make_bare_repository, "directory without repository", "is a directory without a Git repository"),
            (make_directory_with_empty_git, "unreadable repository", "is an unreadable Git repository"),
            (make_worktree, "worktree or submodule", "is a Git worktree or submodule"),
            (make_unborn_repository, "wrong repository", "is a Git repository without remote 'origin'"),
            (make_foreign_link, "unexpected link", "is an unexpected link to"),
            (make_dangling_link, "unexpected link", "nowhere' which does not exist"),
            (make_link_to_sibling, "unexpected link", "is an unexpected link to"),
            (make_clone_of_other_repository, "wrong repository", "other.git' instead of"),
        ]
    ],
    (
        make_link_of_other_package,
        ("wrong repository", "server/other' instead of"),
        ("wrong repository", "server/other' instead of"),
        (True, True),
    ),
    (
        make_copy_of_other_package,
        ("wrong repository", "is a checkout of"),
        ("wrong repository", "is a checkout of"),
        (True, True),
    ),
    (
        make_link_to_cached_repository,
        ("wrong repository", "in the cache, which is not a package"),
        ("wrong repository", "in the cache, which is not a package"),
        (True, True),
    ),
    (
        make_link_of_same_package,
        ("wrong installation type", "is a symlink, but symlink = false"),
        ("symlink", ""),
        (True, True),
    ),
    (
        make_link_to_missing_snapshot,
        ("wrong installation type", "is a symlink, but symlink = false"),
        ("wrong revision", "links to 11111111, but"),
        (True, True),
    ),
    (
        make_copy_of_same_package,
        ("protected", ""),
        ("wrong installation type", "is a working copy, but symlink = true"),
        (True, True),
    ),
    (
        make_clone_of_same_repository,
        ("not installed by packsy", "was not installed by packsy"),
        ("wrong installation type", "is a working copy, but symlink = true"),
        (True, False),
    ),
    (
        make_repository_without_commits,
        ("not installed by packsy, no commits", "has no commits"),
        ("wrong installation type", "is a working copy, but symlink = true"),
        (False, False),
    ),
]


def identity(path: Path) -> object:
    """Enough to notice any change of a path packsy must not touch."""
    if fsutil.is_link(path):
        return fsutil.link_target(path)
    if path.is_file():
        return path.read_bytes()
    return sorted(p.relative_to(path).as_posix() for p in path.rglob("*") if ".git/" not in p.as_posix())


@pytest.mark.parametrize("symlink", [False, True], ids=["copy", "link"])
@pytest.mark.parametrize("case", CASES, ids=[c[0].__name__.removeprefix("make_") for c in CASES])
def test_state(
    scene: Scene, case: tuple[Make, tuple[str, str], tuple[str, str], tuple[bool, bool]], symlink: bool
) -> None:
    make, *expectations, repaired = case
    label, message = expectations[symlink]
    prepare(scene, symlink)
    make(scene)
    before = identity(scene.pkg) if os.path.lexists(scene.pkg) else None
    box = scene.box

    out = box.run("check", "lib/pkg", expect=1 if message else 0)
    status = next(line for line in out.splitlines() if "lib/pkg: " in line and (" DONE " in line or " FAIL " in line))
    assert f"lib/pkg: {label}" in status, out
    assert message in out, out

    if repaired[symlink]:
        box.run("install")
        assert (scene.pkg / "README.md").read_text() == "pkg\n"
        box.run("check")
    else:
        for args in (["install"], ["update", "--force"], ["unprotect", "lib/pkg"]):
            box.run(*args, expect=1)
        assert identity(scene.pkg) == before
    # The neighbours and the cache were never damaged.
    box.run("check", "lib/other_link", "lib/other_copy", "lib/same_link", "lib/same_copy")


@pytest.mark.parametrize("make", [make_empty, make_file, make_directory, make_worktree, make_foreign_link])
def test_removal_of_a_dropped_package(scene: Scene, make: Make) -> None:
    prepare(scene, False)
    make(scene)
    same = {"url": scene.remote.url, "ref": "main"}
    scene.box.manifest_of({"lib/same_copy": same})
    before = identity(scene.pkg)
    scene.box.run("gc", "lib/pkg", "--force", expect=0 if make is make_empty else 1)
    if make is make_empty:
        assert not scene.pkg.exists()
    else:
        assert identity(scene.pkg) == before


def test_parent_is_a_file(box: Sandbox, remote: Remote) -> None:
    box.single(remote)
    (box.root / "lib").write_text("precious")
    assert "lib/pkg: invalid parent directory" in box.run("check", expect=1)
    box.run("install", "--force", expect=1)
    assert (box.root / "lib").read_text() == "precious"


def test_combined_states_of_a_working_copy(box: Sandbox, remote: Remote) -> None:
    remote.commit({"b": "2"})
    pkg = box.single(remote)
    box.run("install")
    git(pkg, "checkout", "--quiet", "--detach", "HEAD~1")
    assert "lib/pkg: protected, wrong revision, wrong branch" in box.run("check", expect=1)
    git(pkg, "checkout", "--quiet", "main")
    box.run("unprotect", "pkg")
    (pkg / "README.md").write_text("x")
    git(pkg, "commit", "--quiet", "-am", "x")
    (pkg / "README.md").write_text("y")
    assert "lib/pkg: unprotected, modified, unpushed, wrong revision" in box.run("check")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such permissions")
def test_unreadable_directory(box: Sandbox, remote: Remote) -> None:
    if os.geteuid() == 0:
        pytest.skip("root can read everything")
    pkg = box.single(remote)
    pkg.mkdir(parents=True)
    pkg.chmod(0)
    try:
        box.run("check", expect=1)
        box.run("install", "--force", expect=1)
    finally:
        pkg.chmod(0o755)


@pytest.mark.parametrize("encoding", ["utf-8", "ascii"])
def test_bar_never_lags_behind_the_percentage(encoding: str) -> None:
    import io

    from packsy.progress import _JOB_BAR

    renderer = InteractiveRenderer(io.TextIOWrapper(io.BytesIO(), encoding=encoding))
    bars = [renderer._bar(p, _JOB_BAR) for p in range(101)]
    assert {len(bar) for bar in bars} == {_JOB_BAR + 2}
    assert len(set(bars)) == (101 if encoding == "utf-8" else _JOB_BAR + 1)
    assert bars[0][1:-1].strip(" -") == "" and bars[100][1:-1] in ("█" * _JOB_BAR, "#" * _JOB_BAR)
