"""Install, update and development workflows through the command line."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import Remote, Sandbox, git, is_read_only, needs_lfs, wipe
from packsy.fsutil import is_link, link_target
from packsy.lockfile import load_lock


def head(path: Path) -> str:
    return git(path, "rev-parse", "HEAD")


def branch(path: Path) -> str:
    return git(path, "branch", "--show-current")


class TestInstall:
    def test_branch_is_a_genuine_working_copy(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        assert head(pkg) == remote.head()
        assert branch(pkg) == "main"
        assert git(pkg, "remote", "get-url", "origin") == remote.url
        assert git(pkg, "rev-parse", "--abbrev-ref", "main@{upstream}") == "origin/main"
        assert git(pkg, "status", "--porcelain") == ""
        assert is_read_only(pkg / "README.md")
        assert "/lib/pkg" in (box.root / ".gitignore").read_text().splitlines()

    @pytest.mark.parametrize("annotated", [True, False])
    def test_tag_resolves_to_commit(self, box: Sandbox, remote: Remote, annotated: bool) -> None:
        commit = remote.head()
        tag_sha = remote.tag("v1", annotated)
        assert (tag_sha != commit) is annotated
        pkg = box.single(remote, "v1")
        box.run("install")
        assert head(pkg) == commit and branch(pkg) == ""
        resolved = load_lock(box.root)["lib/pkg"].resolved
        assert (resolved.sha, resolved.ref) == (commit, "refs/tags/v1")

    @pytest.mark.parametrize("length", [10, 40])
    def test_commit(self, box: Sandbox, remote: Remote, length: int) -> None:
        commit = remote.head()
        remote.commit({"b": "2"})
        pkg = box.single(remote, commit[:length])
        box.run("install")
        assert head(pkg) == commit and branch(pkg) == ""

    def test_tag_precedes_branch(self, box: Sandbox, remote: Remote) -> None:
        tagged = remote.head()
        remote.tag("same")
        remote.commit({"b": "2"}, push=False)
        git(remote.work, "push", "--quiet", "origin", "HEAD:refs/heads/same")
        pkg = box.single(remote, "same")
        box.run("install")
        assert head(pkg) == tagged and branch(pkg) == ""

    def test_branch_precedes_commit(self, box: Sandbox, remote: Remote) -> None:
        name = remote.head()[:8]
        tip = remote.commit({"b": "2"})
        git(remote.work, "push", "--quiet", "origin", f"HEAD:refs/heads/{name}")
        pkg = box.single(remote, name)
        box.run("install")
        assert head(pkg) == tip and branch(pkg) == name

    def test_unknown_ref(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote, "nothing")
        assert "neither a tag, a branch nor a commit" in box.run("install", expect=1)

    def test_lock_makes_installation_reproducible(self, box: Sandbox, remote: Remote) -> None:
        first = remote.head()
        pkg = box.single(remote)
        box.run("install")
        lock = box.lock_text
        remote.commit({"b": "2"})
        wipe(pkg)
        wipe(box.cache)
        box.run("install", "--locked")
        assert head(pkg) == first and branch(pkg) == "main"
        assert box.lock_text == lock

    def test_second_install_needs_neither_network_nor_cache(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        box.run("install")
        remote.hide()
        wipe(box.cache)
        assert "up to date" in box.run("install")

    def test_new_project_uses_cache_without_network(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        remote.hide()
        wipe(pkg)
        box.run("install")
        assert head(pkg) == remote.head()

    def test_changed_manifest_is_respected(self, box: Sandbox, remote: Remote) -> None:
        first = remote.head()
        remote.tag("v1")
        remote.commit({"b": "2"})
        pkg = box.single(remote)
        box.run("install")
        box.single(remote, "v1")
        assert "does not match the manifest" in box.run("install", "--locked", expect=2)
        box.run("install")
        assert head(pkg) == first and branch(pkg) == ""
        assert load_lock(box.root)["lib/pkg"].spec.ref == "v1"

    def test_force_pushed_commit_is_still_installable(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        lost = remote.commit({"lost": "1"})
        box.run("install")
        git(remote.work, "reset", "--quiet", "--hard", "HEAD~1")
        git(remote.work, "push", "--quiet", "--force", "origin", "main")
        wipe(pkg)
        box.run("install")
        assert head(pkg) == lost

    def test_one_failure_does_not_affect_others(self, box: Sandbox, remote: Remote) -> None:
        bad = box.remote("bad")
        box.manifest_of(
            {
                "lib/bad": {"url": bad.url, "ref": "main"},
                "lib/good": {"url": remote.url, "ref": "main"},
                "lib/ref": {"url": remote.url, "ref": "nope"},
            }
        )
        bad.hide()
        out = box.run("install", expect=1)
        assert "FAIL  lib/bad" in out and "FAIL  lib/ref" in out and "DONE  lib/good" in out
        assert list(load_lock(box.root)) == ["lib/good"]
        bad.unhide()
        box.run("install", "bad")
        assert list(load_lock(box.root)) == ["lib/bad", "lib/good"]

    def test_wildcards_select_packages(self, box: Sandbox, remote: Remote) -> None:
        box.manifest_of({p: {"url": remote.url, "ref": "main"} for p in ("lib/a", "lib/b", "src/c")})
        box.run("install", "lib/*")
        assert list(load_lock(box.root)) == ["lib/a", "lib/b"]
        assert not (box.root / "src").exists()
        assert "no package matches" in box.run("install", "x*", expect=2)

    def test_same_repository_twice(self, box: Sandbox, remote: Remote) -> None:
        old = remote.head()
        remote.tag("v1")
        new = remote.commit({"b": "2"})
        box.manifest_of(
            {"lib/a": {"url": remote.url, "ref": "v1"}, "lib/b": {"url": remote.url, "ref": "main", "symlink": True}}
        )
        box.run("install")
        assert head(box.root / "lib/a") == old
        assert link_target(box.root / "lib/b").name == new

    def test_dry_run_changes_nothing(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        assert "would install" in box.run("install", "--dry-run")
        assert sorted(p.name for p in box.root.iterdir()) == ["packsy.toml"]

    def test_submodules_are_not_initialized(self, box: Sandbox, remote: Remote) -> None:
        other = box.remote("other")
        git(remote.work, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", other.url, "sub")
        remote.commit({})
        pkg = box.single(remote)
        box.run("install")
        assert not any((pkg / "sub").iterdir())
        box.run("check")


class TestUpdate:
    def test_fast_forward(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        new = remote.commit({"README.md": "changed\n"})
        box.run("install")
        assert head(pkg) != new
        assert "updated" in box.run("update")
        assert head(pkg) == new and branch(pkg) == "main"
        assert git(pkg, "rev-parse", "origin/main") == new
        assert is_read_only(pkg / "README.md")
        assert (pkg / "README.md").read_text() == "changed\n"

    def test_timestamp_changes_only_with_state(
        self, box: Sandbox, remote: Remote, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        box.single(remote)
        monkeypatch.setattr("packsy.installer.now", lambda: "2026-01-01T00:00:00Z")
        box.run("install")
        lock = box.lock_text
        monkeypatch.setattr("packsy.installer.now", lambda: "2026-02-02T00:00:00Z")
        box.run("install")
        box.run("update")
        assert box.lock_text == lock
        remote.commit({"b": "2"})
        box.run("update")
        assert "2026-02-02" in box.lock_text and "2026-01-01" not in box.lock_text

    def test_moved_tag(self, box: Sandbox, remote: Remote) -> None:
        remote.tag("v1")
        pkg = box.single(remote, "v1")
        box.run("install")
        new = remote.commit({"b": "2"})
        git(remote.work, "tag", "-f", "-a", "-m", "moved", "v1")
        git(remote.work, "push", "--quiet", "--force", "origin", "refs/tags/v1")
        box.run("update")
        assert head(pkg) == new and git(pkg, "rev-parse", "v1^{commit}") == new

    def test_switch_between_branch_and_tag(self, box: Sandbox, remote: Remote) -> None:
        old = remote.head()
        remote.tag("v1")
        remote.branch("dev")
        tip = remote.commit({"b": "2"})
        pkg = box.single(remote, "dev")
        box.run("install")
        assert (head(pkg), branch(pkg)) == (tip, "dev")
        box.single(remote, "v1")
        box.run("update")
        assert (head(pkg), branch(pkg)) == (old, "")
        box.single(remote, "dev")
        box.run("update")
        assert (head(pkg), branch(pkg)) == (tip, "dev")

    def test_rewritten_remote_branch_is_followed_when_protected(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        remote.commit({"b": "2"})
        box.run("install")
        git(remote.work, "reset", "--quiet", "--hard", "HEAD~1")
        git(remote.work, "commit", "--quiet", "--allow-empty", "-m", "rewritten")
        git(remote.work, "push", "--quiet", "--force", "origin", "main")
        box.run("update")
        assert head(pkg) == remote.head()

    def test_other_repository_at_same_path(self, box: Sandbox, remote: Remote) -> None:
        other = box.remote("other")
        pkg = box.single(remote)
        box.run("install")
        box.single(other)
        box.run("update")
        assert head(pkg) == other.head() and git(pkg, "remote", "get-url", "origin") == other.url

    def test_removed_package(self, box: Sandbox, remote: Remote) -> None:
        entry = {"url": remote.url, "ref": "main"}
        box.manifest_of({"lib/a": entry, "src/x/b": entry})
        box.run("install")
        box.manifest_of({"lib/a": entry})
        assert "packsy gc" in box.run("install")
        assert (box.root / "src/x/b").exists()
        box.run("update")
        assert not (box.root / "src").exists()
        assert list(load_lock(box.root)) == ["lib/a"]
        assert "/src/x/b" not in (box.root / ".gitignore").read_text()


class TestDevelopment:
    def test_complete_workflow(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        with pytest.raises(PermissionError):
            (pkg / "README.md").write_text("accident")
        box.run("unprotect", "pkg")
        (pkg / "README.md").write_text("intended")
        out = box.run("update")
        assert "SKIP" in out and "1 locally modified" in out
        git(pkg, "commit", "--quiet", "-am", "my change")
        assert "1 unpushed commit" in box.run("update")
        git(pkg, "push", "--quiet")
        mine = head(pkg)
        box.run("update")
        assert load_lock(box.root)["lib/pkg"].resolved.sha == mine == head(pkg)
        git(remote.work, "pull", "--quiet")
        theirs = remote.commit({"theirs": "1"})
        box.run("update")
        assert head(pkg) == theirs
        assert not is_read_only(pkg / "theirs")
        box.run("protect", "pkg")
        assert is_read_only(pkg / "theirs") and is_read_only(pkg / "README.md")
        box.run("check")

    def test_protected_modification_is_refused(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        (pkg / "README.md").chmod(0o666)
        (pkg / "README.md").write_text("precious")
        remote.commit({"b": "2"})
        for command in ("install", "update"):
            assert "modified although protected" in box.run(command, expect=1)
        assert (pkg / "README.md").read_text() == "precious"

    def test_force_discards_changes_but_saves_commits(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        box.run("unprotect", "pkg")
        (pkg / "mine").write_text("commit")
        git(pkg, "add", "--all")
        git(pkg, "commit", "--quiet", "-m", "mine")
        mine = head(pkg)
        (pkg / "README.md").write_text("dirty")
        new = remote.commit({"b": "2"})
        out = box.run("update", "--force")
        assert "local commits saved in branch 'packsy-backup/" in out
        assert head(pkg) == new and (pkg / "README.md").read_text() == "pkg\n"
        backup = git(pkg, "for-each-ref", "--format=%(objectname)", "refs/heads/packsy-backup")
        assert backup == mine

    def test_diverged_branch(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        box.run("unprotect", "pkg")
        git(pkg, "commit", "--quiet", "--allow-empty", "-m", "mine")
        mine = head(pkg)
        remote.commit({"b": "2"})
        assert "diverged" in box.run("update", expect=1)
        assert head(pkg) == mine

    def test_untracked_file_survives(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        (pkg / "notes.txt").write_text("precious")
        remote.commit({"b": "2"})
        box.run("update")
        assert (pkg / "notes.txt").read_text() == "precious"
        remote.commit({"notes.txt": "theirs"})
        assert "FAIL" in box.run("update", expect=1)
        assert (pkg / "notes.txt").read_text() == "precious"

    def test_ignored_file_survives(self, box: Sandbox, remote: Remote) -> None:
        remote.commit({".gitignore": "*.local\n"})
        pkg = box.single(remote)
        box.run("install")
        (pkg / "settings.local").write_text("precious")
        (remote.work / "settings.local").write_text("theirs")
        git(remote.work, "add", "-f", "settings.local")
        remote.commit({})
        assert "FAIL" in box.run("update", expect=1)
        assert (pkg / "settings.local").read_text() == "precious"

    def test_unexpected_branch_and_detached_head(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        remote.commit({"b": "2"})
        box.run("install")
        remote.commit({"c": "3"})
        git(pkg, "checkout", "--quiet", "-b", "other")
        assert "unexpected branch 'other'" in box.run("update", expect=1)
        git(pkg, "checkout", "--quiet", "--detach", "HEAD~1")
        assert "detached HEAD" in box.run("update", expect=1)
        box.run("update", "--force")
        assert branch(pkg) == "main" and head(pkg) == remote.head()

    def test_unfinished_merge(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        box.run("unprotect", "pkg")
        git(pkg, "checkout", "--quiet", "-b", "side")
        git(pkg, "commit", "--quiet", "--allow-empty", "-m", "side")
        git(pkg, "checkout", "--quiet", "main")
        git(pkg, "merge", "--quiet", "--no-ff", "--no-commit", "side")
        remote.commit({"b": "2"})
        assert "merge is in progress" in box.run("update", "--force", expect=1)

    def test_branch_with_local_commits_is_not_overwritten(self, box: Sandbox, remote: Remote) -> None:
        remote.branch("dev")
        pkg = box.single(remote)
        box.run("install")
        box.run("unprotect", "pkg")
        git(pkg, "checkout", "--quiet", "-b", "dev")
        git(pkg, "commit", "--quiet", "--allow-empty", "-m", "local work")
        local = head(pkg)
        git(pkg, "checkout", "--quiet", "main")
        remote.commit({"b": "2"})
        box.single(remote, "dev")
        assert "branch 'dev' has unpushed commits" in box.run("update", expect=1)
        assert git(pkg, "rev-parse", "dev") == local

    def test_pushed_work_ahead_of_lock_is_kept(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        box.run("unprotect", "pkg")
        git(pkg, "commit", "--quiet", "--allow-empty", "-m", "mine")
        git(pkg, "push", "--quiet")
        mine = head(pkg)
        assert "ahead of the lock file" in box.run("install")
        assert head(pkg) == mine

    @pytest.mark.parametrize("work", ["commit", "stash", "modified", "untracked"])
    def test_removal_never_destroys_work(self, box: Sandbox, remote: Remote, work: str) -> None:
        pkg = box.single(remote)
        box.run("install")
        box.run("unprotect", "pkg")
        if work == "commit":
            git(pkg, "checkout", "--quiet", "-b", "side")
            git(pkg, "commit", "--quiet", "--allow-empty", "-m", "x")
            git(pkg, "checkout", "--quiet", "main")
        elif work == "untracked":
            (pkg / "new").write_text("x")
        else:
            (pkg / "README.md").write_text("x")
            if work == "stash":
                git(pkg, "stash", "--quiet")
        box.manifest_of({})
        for command in ("update", "gc"):
            box.run(command, expect=1)
        assert pkg.exists()
        forced = work in ("modified", "untracked")
        box.run("gc", "--force", expect=0 if forced else 1)
        assert pkg.exists() is not forced

    def test_protect_refuses_local_work(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        box.run("unprotect", "pkg")
        (pkg / "README.md").write_text("x")
        assert "modified" in box.run("protect", "*", expect=1)
        git(pkg, "commit", "--quiet", "-am", "x")
        assert "unpushed" in box.run("protect", "*", expect=1)

    def test_unprotect_with_wildcard_passes_over_symlinks(self, box: Sandbox, remote: Remote) -> None:
        entry = {"url": remote.url, "ref": "main"}
        box.manifest_of({"lib/a": entry, "lib/b": {**entry, "symlink": True}})
        box.run("install")
        assert "SKIP  lib/b" in box.run("unprotect", "lib/*")
        assert not is_read_only(box.root / "lib/a/README.md")
        assert "symlink into the shared cache" in box.run("unprotect", "lib/b", expect=1)
        assert is_read_only(box.root / "lib/b/README.md")


@needs_lfs
class TestLfs:
    @pytest.fixture
    def lfs_remote(self, remote: Remote) -> Remote:
        git(remote.work, "lfs", "install", "--local")
        git(remote.work, "lfs", "track", "*.bin")
        remote.commit({"data.bin": "large content 1"})
        pointer = git(remote.work, "cat-file", "-p", "HEAD:data.bin")
        assert pointer.startswith("version https://git-lfs")
        return remote

    @pytest.mark.parametrize("symlink", [True, False])
    def test_install_and_update(self, box: Sandbox, lfs_remote: Remote, symlink: bool) -> None:
        pkg = box.single(lfs_remote, symlink=symlink)
        box.run("install")
        assert (pkg / "data.bin").read_text() == "large content 1"
        assert is_read_only(pkg / "data.bin")
        box.run("check")
        lfs_remote.commit({"data.bin": "large content 2"})
        box.run("update")
        assert (pkg / "data.bin").read_text() == "large content 2"
        box.run("check")

    def test_reinstall_from_cache_without_network(self, box: Sandbox, lfs_remote: Remote) -> None:
        pkg = box.single(lfs_remote)
        box.run("install")
        lfs_remote.hide()
        wipe(pkg)
        box.run("install")
        assert (pkg / "data.bin").read_text() == "large content 1"

    def test_developer_can_push_lfs_changes(self, box: Sandbox, lfs_remote: Remote) -> None:
        pkg = box.single(lfs_remote)
        box.run("install")
        box.run("unprotect", "pkg")
        (pkg / "data.bin").write_text("developer content")
        git(pkg, "commit", "--quiet", "-am", "change")
        git(pkg, "push", "--quiet")
        box.run("update")
        git(lfs_remote.work, "pull", "--quiet")
        assert (lfs_remote.work / "data.bin").read_text() == "developer content"


class TestSymlinks:
    def test_link_to_read_only_snapshot(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote, symlink=True)
        box.run("install")
        assert is_link(pkg)
        assert link_target(pkg).name == remote.head()
        assert is_read_only(pkg / "README.md")
        assert not (pkg / ".git").exists()
        with pytest.raises(PermissionError):
            (pkg / "README.md").write_text("x")

    def test_update_relinks(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote, symlink=True)
        box.run("install")
        old = link_target(pkg)
        new = remote.commit({"b": "2"})
        box.run("update")
        assert link_target(pkg).name == new
        assert old.is_dir()

    def test_switch_between_link_and_working_copy(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote, symlink=True)
        box.run("install")
        snapshot = link_target(pkg)
        box.single(remote, symlink=False)
        box.run("install")
        assert not is_link(pkg) and (pkg / ".git").is_dir()
        assert (snapshot / "README.md").is_file()
        box.single(remote, symlink=True)
        box.run("install")
        assert is_link(pkg)

    def test_damaged_snapshot_is_detected_and_rebuilt(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote, symlink=True)
        box.run("install")
        file = link_target(pkg) / "README.md"
        file.chmod(0o666)
        file.write_text("tampered")
        assert "snapshot is damaged" in box.run("check", expect=1)
        box.run("install")
        assert (pkg / "README.md").read_text() == "pkg\n"
        box.run("check")

    def test_bytecode_is_tolerated(self, box: Sandbox, remote: Remote) -> None:
        remote.commit({"__pycache__/x.pyc": "1"})
        pkg = box.single(remote, symlink=True)
        box.run("install")
        (pkg / "__pycache__/x.pyc").chmod(0o666)
        (pkg / "__pycache__/x.pyc").write_text("22")
        (pkg / "generated.txt").write_text("new")
        box.run("check")
        assert "up to date" in box.run("install")

    def test_dangling_cache_link_is_repaired(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote, symlink=True)
        box.run("install")
        wipe(box.cache)
        assert "missing from the cache" in box.run("check", expect=1)
        box.run("install")
        assert (pkg / "README.md").read_text() == "pkg\n"
