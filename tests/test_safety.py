"""Symlink safety, locking, concurrency, interruption and recovery."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import Remote, Sandbox, git, is_read_only, wipe
from packsy import fsutil
from packsy.cache import Cache
from packsy.errors import Cancelled, PackageError
from packsy.git import Git
from packsy.lockfile import load_lock

SRC = Path(__file__).parent.parent / "src"


def link_or_skip(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    fsutil.create_dir_link(link, target)


def spawn(project: Path, *args: str) -> subprocess.Popen[str]:
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    return subprocess.Popen(
        [sys.executable, "-m", "packsy", *args],
        cwd=project,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
    )


def finish(process: subprocess.Popen[str], expect: int = 0) -> str:
    out, _ = process.communicate(timeout=120)
    assert process.returncode == expect, out
    return out


class TestLinks:
    @pytest.mark.parametrize("symlink", [True, False])
    @pytest.mark.parametrize("dangling", [True, False])
    def test_foreign_link_is_never_touched(self, box: Sandbox, remote: Remote, symlink: bool, dangling: bool) -> None:
        precious = box.base / "precious"
        if not dangling:
            precious.mkdir()
            (precious / "file").write_text("x")
        pkg = box.single(remote, symlink=symlink)
        link_or_skip(pkg, precious)
        for args in (["install"], ["update", "--force"]):
            assert "unexpected link" in box.run(*args, expect=1)
        assert "unexpected link" in box.run("check", expect=1)
        assert fsutil.same_path(fsutil.link_target(pkg), precious)
        if not dangling:
            assert [p.name for p in precious.iterdir()] == ["file"]

    def test_linked_parent_is_not_followed(self, box: Sandbox, remote: Remote) -> None:
        outside = box.base / "outside"
        outside.mkdir()
        box.single(remote, path="lib/pkg")
        link_or_skip(box.root / "lib", outside)
        for args in (["install"], ["update", "--force"], ["check"]):
            assert "is a link" in box.run(*args, expect=1)
        assert not any(outside.iterdir())

    def test_foreign_link_survives_gc(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        wipe(pkg)
        outside = box.base / "outside"
        outside.mkdir()
        (outside / "file").write_text("x")
        link_or_skip(pkg, outside)
        box.manifest_of({})
        box.run("gc", "--force", expect=1)
        assert (outside / "file").exists() and fsutil.is_link(pkg)

    def test_protection_does_not_follow_links(self, box: Sandbox, remote: Remote) -> None:
        remote.commit({"dir/file": "1"})
        pkg = box.single(remote)
        box.run("install")
        box.run("unprotect", "pkg")
        outside = box.base / "outside"
        outside.mkdir()
        (outside / "file").write_text("x")
        wipe(pkg / "dir")
        link_or_skip(pkg / "dir", outside)
        from packsy.workcopy import WorkCopy

        WorkCopy(Git(), pkg, box.cache).set_protection(True)
        assert not is_read_only(outside / "file")

    def test_removal_does_not_follow_links(self, tmp_path: Path) -> None:
        outside, tree = tmp_path / "outside", tmp_path / "tree"
        outside.mkdir()
        (outside / "file").write_text("x")
        link_or_skip(tree / "link", outside)
        (tree / "read-only").write_text("x")
        (tree / "read-only").chmod(0o444)
        fsutil.remove_tree(tree)
        assert not tree.exists() and (outside / "file").exists()

    def test_linked_gitignore_and_state_directory(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        outside = box.base / "outside"
        outside.mkdir()
        link_or_skip(box.root / ".packsy", outside)
        assert "is a link" in box.run("install", expect=1)
        assert not any(outside.iterdir())

    @pytest.mark.skipif(sys.platform != "win32", reason="junctions exist only on Windows")
    def test_junction_fallback(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        def denied(*_: object, **__: object) -> None:
            raise OSError(22, "privilege not held", "x", 1314)

        monkeypatch.setattr(os, "symlink", denied)
        target, link = tmp_path / "target", tmp_path / "link"
        target.mkdir()
        fsutil.create_dir_link(link, target)
        assert fsutil.is_link(link) and fsutil.same_path(fsutil.link_target(link), target)
        fsutil.remove_tree(link)
        assert target.is_dir()


class TestForeignContent:
    def test_files_and_directories(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        pkg.mkdir(parents=True)
        (pkg / "file").write_text("precious")
        assert "is a directory without a Git repository" in box.run("install", "--force", expect=1)
        wipe(pkg)
        pkg.write_text("precious")
        assert "is a file instead of a directory" in box.run("install", "--force", expect=1)
        assert pkg.read_text() == "precious"

    def test_enclosing_repository_is_not_mistaken_for_the_package(self, box: Sandbox, remote: Remote) -> None:
        git(box.root, "init", "--quiet")
        git(box.root, "commit", "--quiet", "--allow-empty", "-m", "project")
        project_head = git(box.root, "rev-parse", "HEAD")
        pkg = box.single(remote)
        pkg.mkdir(parents=True)
        (pkg / "file").write_text("x")
        box.run("update", "--force", expect=1)
        wipe(pkg)
        box.run("install")
        assert git(box.root, "rev-parse", "HEAD") == project_head
        assert "lib" not in git(box.root, "status", "--porcelain")

    def test_manual_clone_of_the_same_repository_is_adopted(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        git(box.root, "clone", "--quiet", remote.url, str(pkg))
        assert "not installed by packsy" in box.run("check", expect=1)
        box.run("install")
        box.run("check")

    def test_manual_clone_of_another_repository(self, box: Sandbox, remote: Remote) -> None:
        other = box.remote("other")
        pkg = box.single(remote)
        git(box.root, "clone", "--quiet", other.url, str(pkg))
        assert "not installed by packsy" in box.run("install", "--force", expect=1)

    def test_damaged_checkout(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        (pkg / ".git" / "HEAD").unlink()
        box.run("install", expect=1)
        box.run("check", expect=1)
        assert (pkg / "README.md").exists()

    def test_packsy_started_from_a_git_hook(
        self, box: Sandbox, remote: Remote, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        git(box.root, "init", "--quiet")
        monkeypatch.setenv("GIT_DIR", str(box.root / ".git"))
        monkeypatch.setenv("GIT_INDEX_FILE", str(box.root / ".git" / "index"))
        pkg = box.single(remote)
        box.run("install")
        monkeypatch.delenv("GIT_DIR")
        monkeypatch.delenv("GIT_INDEX_FILE")
        assert git(pkg, "rev-parse", "HEAD") == remote.head()


class TestFileLock:
    def test_excludes_threads_and_reports_waiting(self, tmp_path: Path) -> None:
        path = tmp_path / "lock"
        first, waited = fsutil.FileLock(path), threading.Event()
        first.acquire()
        assert not fsutil.FileLock(path).try_acquire()
        second = fsutil.FileLock(path, on_wait=waited.set)
        thread = threading.Thread(target=second.acquire)
        thread.start()
        assert waited.wait(5)
        first.release()
        thread.join(5)
        assert not thread.is_alive()
        second.release()

    def test_can_be_cancelled(self, tmp_path: Path) -> None:
        cancel = threading.Event()
        with fsutil.FileLock(tmp_path / "lock"):
            cancel.set()
            with pytest.raises(Cancelled):
                fsutil.FileLock(tmp_path / "lock", cancel).acquire()

    def test_released_when_the_owner_is_killed(self, tmp_path: Path) -> None:
        code = (
            "import sys, time, pathlib; from packsy.fsutil import FileLock; "
            "FileLock(pathlib.Path(sys.argv[1])).acquire(); print('ok', flush=True); time.sleep(60)"
        )
        process = subprocess.Popen(
            [sys.executable, "-c", code, str(tmp_path / "lock")],
            env={**os.environ, "PYTHONPATH": str(SRC)},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert process.stdout is not None
        assert process.stdout.readline().strip() == b"ok"
        assert not fsutil.FileLock(tmp_path / "lock").try_acquire()
        process.kill()
        process.wait()
        process.stdout.close()
        lock = fsutil.FileLock(tmp_path / "lock")
        lock.acquire()
        lock.release()


class TestConcurrency:
    def test_processes_share_one_cache(self, box: Sandbox, remote: Remote) -> None:
        """Several projects install the same revision into an empty cache at the same time."""
        remote.commit({f"dir/{i}.txt": str(i) * 100 for i in range(100)})
        projects = []
        manifest = (
            f'[packages]\n"lib/copy" = {{url = "{remote.url}", ref = "main"}}\n'
            f'"lib/link" = {{url = "{remote.url}", ref = "main", symlink = true}}\n'
        )
        for i in range(4):
            project = box.base / f"project{i}"
            project.mkdir()
            (project / "packsy.toml").write_text(manifest)
            projects.append(project)
        for process in [spawn(p, "install") for p in projects]:
            finish(process)
        for project in projects:
            assert git(project / "lib/copy", "rev-parse", "HEAD") == remote.head()
            assert (project / "lib/link/dir/99.txt").read_text() == "99" * 100
        for process in [spawn(p, "check") for p in projects]:
            finish(process)
        entry = Cache(box.cache, Git()).entry(remote.url)
        assert entry.snapshots() == [remote.head()]
        assert not list(entry.dir.glob(".t*"))

    def test_processes_in_one_project(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        for process in [spawn(box.root, "install") for _ in range(3)]:
            finish(process)
        assert git(pkg, "rev-parse", "HEAD") == remote.head()
        box.run("check")

    @pytest.mark.parametrize("symlink", [True, False])
    def test_waiting_for_the_cache_is_shown(self, box: Sandbox, remote: Remote, symlink: bool) -> None:
        box.single(remote, symlink=symlink)
        self.assert_waits(
            box, Cache(box.cache, Git()).entry(remote.url)._lock_path, "RUN   lib/pkg: waiting for another"
        )

    def test_waiting_to_resolve_a_short_commit_is_shown(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote, remote.head()[:8])
        self.assert_waits(
            box, Cache(box.cache, Git()).entry(remote.url)._lock_path, "RUN   lib/pkg: waiting for another"
        )

    def test_waiting_for_the_project_is_shown(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        self.assert_waits(box, box.root / ".packsy" / "lock", "waiting for another packsy process")

    @staticmethod
    def assert_waits(box: Sandbox, lock_path: Path, message: str) -> None:
        lock = fsutil.FileLock(lock_path)
        lock.acquire()
        process = spawn(box.root, "install")
        time.sleep(4)
        assert process.poll() is None
        lock.release()
        assert message in finish(process)

    def test_gc_during_install(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote, symlink=True)
        for _ in range(2):
            wipe(box.cache) if box.cache.exists() else None
            install = spawn(box.root, "install")
            collectors = [spawn(box.root, "gc", "--cache") for _ in range(3)]
            finish(install)
            for collector in collectors:
                finish(collector)
            assert (pkg / "README.md").read_text() == "pkg\n"

    def test_remote_is_contacted_once_per_repository(
        self, box: Sandbox, remote: Remote, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        commands: list[str] = []
        original = Git._execute

        def spy(self: Git, cmd: list[str], name: str, *args: object) -> str:
            commands.append(name)
            return original(self, cmd, name, *args)  # type: ignore[arg-type]

        monkeypatch.setattr(Git, "_execute", spy)
        box.manifest_of({f"lib/{i}": {"url": remote.url, "ref": "main"} for i in range(6)})
        box.run("install", "-j", "6")
        assert commands.count("ls-remote") == 1
        assert commands.count("fetch") == 1


class TestRecovery:
    def test_leftovers_are_removed(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        entry = Cache(box.cache, Git()).entry(remote.url)
        (entry.dir / ".tmp-dead").mkdir()
        (entry.dir / ".tmp-dead" / "partial").write_text("x")
        (box.root / ".packsy" / "tmp" / "clone-dead").mkdir(parents=True)
        wipe(pkg)
        box.run("install")
        assert not (entry.dir / ".tmp-dead").exists()
        assert not (box.root / ".packsy" / "tmp" / "clone-dead").exists()

    def test_incomplete_cached_repository(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        entry = Cache(box.cache, Git()).entry(remote.url)
        (entry.repo / "HEAD").unlink()
        wipe(pkg)
        box.run("install")
        assert git(pkg, "rev-parse", "HEAD") == remote.head()

    @pytest.mark.parametrize("symlink", [True, False])
    def test_corrupted_objects_in_cache(self, box: Sandbox, remote: Remote, symlink: bool) -> None:
        pkg = box.single(remote, symlink=symlink)
        box.run("install")
        entry = Cache(box.cache, Git()).entry(remote.url)
        if symlink:
            wipe(entry.snapshot_path(remote.head()))
        else:
            wipe(pkg)
        packs = list((entry.repo / "objects" / "pack").glob("*.pack"))
        assert packs
        for pack in packs:
            pack.chmod(0o666)
            data = bytearray(pack.read_bytes())
            data[12:-20] = bytes(len(data) - 32)
            pack.write_bytes(data)
        box.run("install")
        assert (pkg / "README.md").read_text() == "pkg\n"

    def test_snapshot_without_index(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote, symlink=True)
        box.run("install")
        entry = Cache(box.cache, Git()).entry(remote.url)
        (entry.dir / f"{remote.head()}.index").unlink()
        box.run("check", expect=1)
        box.run("install")
        box.run("check")

    def test_killed_process(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        for delay in (0.3, 0.7, 1.1):
            process = spawn(box.root, "install")
            time.sleep(delay)
            process.kill()
            process.communicate()
        time.sleep(1)  # Git processes of the killed run may still be finishing
        box.run("install")
        box.run("check")
        assert git(pkg, "rev-parse", "HEAD") == remote.head()

    def test_interruption_keeps_finished_packages(
        self, box: Sandbox, remote: Remote, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        other = box.remote("slow")
        box.manifest_of({"lib/a": {"url": remote.url, "ref": "main"}, "lib/z": {"url": other.url, "ref": "main"}})
        from packsy import project

        original = project.wait
        calls = []

        def interrupted(futures: list[object], timeout: float | None = None) -> object:
            calls.append(timeout)
            if len(calls) == 1:
                original(futures[:1])  # type: ignore[arg-type]
                raise KeyboardInterrupt
            return original(futures, timeout)  # type: ignore[arg-type]

        monkeypatch.setattr(project, "wait", interrupted)
        box.run("install", "-j", "1", expect=130)
        assert list(load_lock(box.root)) == ["lib/a"]
        monkeypatch.setattr(project, "wait", original)
        box.run("install")
        assert list(load_lock(box.root)) == ["lib/a", "lib/z"]

    def test_atomic_write_keeps_old_content_on_failure(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        path = tmp_path / "file"
        fsutil.write_atomic(path, "old")

        def fail(*_: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(os, "replace", fail)
        with pytest.raises(OSError):
            fsutil.write_atomic(path, "new")
        assert path.read_text() == "old" and [p for p in tmp_path.iterdir() if "file" in p.name] == [path]

    @pytest.mark.skipif(sys.platform != "win32", reason="open files block renaming only on Windows")
    def test_tree_in_use_is_not_half_deleted(self, tmp_path: Path) -> None:
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a").write_text("x")
        with open(tree / "b", "w"), pytest.raises(PackageError, match="in use"):
            fsutil.discard_tree(tree, tmp_path)
        assert sorted(p.name for p in tree.iterdir()) == ["a", "b"]

    def test_network_retry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from packsy.errors import GitError

        runner = Git()
        monkeypatch.setattr(runner.cancel, "wait", lambda _: False)
        attempts = []

        def flaky() -> str:
            attempts.append(1)
            if len(attempts) < 3:
                raise GitError("fetch", 128, "fatal: connection reset")
            return "ok"

        assert runner.retry_network(flaky) == "ok"

        def denied() -> str:
            attempts.append(1)
            raise GitError("fetch", 128, "fatal: Authentication failed")

        attempts.clear()
        with pytest.raises(GitError):
            runner.retry_network(denied)
        assert len(attempts) == 1
