"""check, gc, output modes, logging and exit codes."""

from __future__ import annotations

import io
import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from conftest import Remote, Sandbox, git, wipe
from packsy import cli
from packsy.cache import Cache
from packsy.fsutil import link_target
from packsy.git import Git, Progress
from packsy.progress import Board, InteractiveRenderer, Status, create_renderer, format_duration


class TestCheck:
    def test_consistent_project_needs_no_network(self, box: Sandbox, remote: Remote) -> None:
        entry = {"url": remote.url, "ref": "main"}
        box.manifest_of({"lib/a": entry, "lib/b": {**entry, "symlink": True}})
        box.run("install")
        remote.hide()
        assert "everything is consistent" in box.run("check")

    def test_missing_and_unrecorded_entries(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        out = box.run("check", expect=1)
        assert "not in the lock file" in out and "is missing" in out
        box.run("install")
        wipe(pkg)
        assert "packsy.toml:2: error: [lib/pkg] is missing" in box.run("check", expect=1)

    def test_settings_differ(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        box.run("install")
        box.single(remote, "other")
        assert "settings differ" in box.run("check", expect=1)

    def test_orphan(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        box.run("install")
        box.manifest_of({})
        assert "packsy_lock.toml:1: error: [lib/pkg] is locked but not in" in box.run("check", expect=1)

    def test_wrong_installation_type(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        box.run("install")
        box.single(remote, symlink=True)
        assert "is a working copy, but symlink = true" in box.run("check", expect=1)

    def test_wrong_commit(self, box: Sandbox, remote: Remote) -> None:
        remote.commit({"b": "2"})
        pkg = box.single(remote)
        box.run("install")
        git(pkg, "reset", "--quiet", "--hard", "HEAD~1")
        assert "is locked" in box.run("check", expect=1)

    def test_detached_head(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        git(pkg, "checkout", "--quiet", "--detach")
        assert "is on a detached HEAD instead of branch 'main'" in box.run("check", expect=1)

    def test_local_work_is_an_error_only_if_protected(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote)
        box.run("install")
        (pkg / "README.md").chmod(0o666)
        assert "writable although protected" in box.run("check")
        (pkg / "README.md").write_text("x")
        assert "error: [lib/pkg] 1 modified file(s) although protected" in box.run("check", expect=1)
        box.run("unprotect", "pkg")
        out = box.run("check")
        assert "warning: [lib/pkg] 1 modified file(s)" in out and "unprotected, modified" in out

    def test_outdated_only_with_remote(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        box.run("install")
        remote.commit({"b": "2"})
        box.run("check")
        assert "is outdated" in box.run("check", "--remote", expect=1)

    def test_patterns(self, box: Sandbox, remote: Remote) -> None:
        entry = {"url": remote.url, "ref": "main"}
        box.manifest_of({"lib/a": entry, "src/b": entry})
        box.run("install", "lib")
        box.run("check", "lib/*")
        box.run("check", "src/*", expect=1)

    def test_gitignore(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        box.run("install")
        (box.root / ".gitignore").write_text("")
        assert ".gitignore:1: warning: packsy block is outdated" in box.run("check")

    @pytest.mark.parametrize(
        ("change", "line"),
        [
            (lambda lines: [*lines[:4], lines[5], lines[4], *lines[6:]], 5),
            (lambda lines: [*lines[:5], "# comment", *lines[5:]], 6),
            (lambda lines: [line.replace(", sha", ",  sha") for line in lines], 5),
            (lambda lines: [*lines, ""], 7),
            (lambda lines: lines[1:], 1),
            (lambda lines: [*lines[:-1], lines[-1] + "  "], 6),
        ],
        ids=["order", "comment", "format", "trailing line", "header", "trailing space"],
    )
    def test_modified_lock_file(
        self, box: Sandbox, remote: Remote, change: Callable[[list[str]], list[str]], line: int
    ) -> None:
        entry = {"url": remote.url, "ref": "main"}
        box.manifest_of({"lib/a": entry, "lib/b": entry})
        box.run("install")
        original = box.lock_text
        path = box.root / "packsy_lock.toml"
        path.write_text("\n".join(change(original.splitlines())) + "\n", encoding="utf-8", newline="\n")
        assert f"packsy_lock.toml:{line}: warning: was modified manually" in box.run("check")
        box.run("install", "--locked")
        assert box.lock_text != original
        box.run("install")
        assert box.lock_text == original
        assert "everything is consistent" in box.run("check")

    def test_missing_final_newline_of_the_lock_file(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        box.run("install")
        path = box.root / "packsy_lock.toml"
        path.write_bytes(path.read_bytes().rstrip())
        assert "packsy_lock.toml:5: warning: was modified manually" in box.run("check")

    def test_line_endings_of_the_lock_file_do_not_matter(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        box.run("install")
        path = box.root / "packsy_lock.toml"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))  # as checked out with core.autocrlf
        assert "everything is consistent" in box.run("check")

    def test_github_annotations(self, box: Sandbox, remote: Remote, monkeypatch: pytest.MonkeyPatch) -> None:
        box.single(remote)
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
        out = box.run("check", expect=1)
        assert "::error file=packsy.toml,line=2::[lib/pkg] is missing" in out


class TestDependencies:
    def install(self, box: Sandbox, **manifests: str) -> None:
        packages = {}
        for name, text in manifests.items():
            remote = box.remote(name)
            remote.commit({f"{name}.toml": text})
            packages[f"lib/{name}"] = {"url": remote.url, "ref": "main"}
        box.manifest_of(packages)
        box.run("install")

    def test_satisfied_cycle(self, box: Sandbox) -> None:
        self.install(
            box,
            a='version = "1.0.0"\n[dependencies]\nb = ">=2.0.0, <3.0.0"\n',
            b='version = "2.1.0"\n[dependencies]\na = "1.0.0"\n',
        )
        box.run("check")

    def test_missing_is_reported_but_not_downloaded(self, box: Sandbox) -> None:
        self.install(box, a='version = "1.0.0"\n[dependencies]\nmissing = "1.0.0"\n')
        assert "dependency 'missing' (1.0.0) is missing" in box.out
        out = box.run("check", expect=1)
        assert "lib/a/a.toml:1: error: [lib/a] dependency 'missing' (1.0.0) is missing" in out
        assert [p.name for p in (box.root / "lib").iterdir()] == ["a"]

    def test_incompatible(self, box: Sandbox) -> None:
        self.install(box, a='[dependencies]\nutil = ">0.1.0"\n', util='version = "0.1.0"\n')
        assert "incompatible: version 0.1.0 is installed in 'lib/util'" in box.run("check", expect=1)

    @pytest.mark.parametrize(
        ("a", "b", "message"),
        [
            ('[dependencies]\nb = "1.0.0"\n', "", "unknown version"),
            ('[dependencies]\nb = "nonsense"\n', 'version = "1.0.0"\n', "cannot be compared"),
            ('[dependencies]\nb = "1.0.0"\n', 'version = "1.0"\n', "cannot be compared"),
            ("[dependencies]\nb = 1\n", 'version = "1.0.0"\n', "must map"),
            ("version = 1\n", "", "must be a string"),
            ("invalid", "", "invalid TOML"),
        ],
    )
    def test_invalid(self, box: Sandbox, a: str, b: str, message: str) -> None:
        self.install(box, a=a, b=b)
        assert message in box.run("check", expect=1)

    def test_ambiguous_name(self, box: Sandbox, remote: Remote) -> None:
        a = box.remote("a")
        a.commit({"a.toml": '[dependencies]\npkg = "1.0.0"\n'})
        entry = {"url": remote.url, "ref": "main"}
        box.manifest_of({"lib/a": {"url": a.url, "ref": "main"}, "x/pkg": entry, "y/pkg": entry})
        box.run("install")
        assert "is ambiguous: x/pkg, y/pkg" in box.run("check", expect=1)


class TestGc:
    def test_project(self, box: Sandbox, remote: Remote) -> None:
        entry = {"url": remote.url, "ref": "main"}
        box.manifest_of({"lib/a": entry, "lib/b": {**entry, "symlink": True}, "src/c": entry})
        box.run("install")
        box.manifest_of({"src/c": entry})
        assert box.run("gc", "--dry-run").count("would remove") == 2
        assert (box.root / "lib/a").exists()
        box.run("gc", "lib/a")
        assert [p.name for p in (box.root / "lib").iterdir()] == ["b"]
        box.run("gc")
        assert not (box.root / "lib").exists() and (box.root / "src/c").exists()
        box.run("check")

    def test_cache_keeps_used_and_removes_unused_revisions(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote, symlink=True)
        box.run("install")
        old = link_target(pkg)
        remote.commit({"b": "2"})
        box.run("update")
        assert "would remove" in box.run("gc", "--cache", "--dry-run")
        assert old.exists()
        box.run("gc", "--cache")
        assert not old.exists() and (pkg / "b").exists()
        box.run("check")

    def test_cache_preserves_revisions_of_other_projects(
        self, box: Sandbox, remote: Remote, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        box.single(remote, symlink=True)
        box.run("install")
        old = remote.head()
        other = box.base / "other"
        other.mkdir()
        (other / "packsy.toml").write_text((box.root / "packsy.toml").read_text())
        remote.commit({"b": "2"})
        monkeypatch.chdir(other)
        box.run("update")
        box.run("gc", "--cache")
        assert box.snapshots(remote) == sorted([old, remote.head()])
        monkeypatch.chdir(box.root)
        wipe(other)
        box.run("gc", "--cache")
        assert box.snapshots(remote) == [old]

    def test_cache_preserves_revisions_of_the_lock_file(self, box: Sandbox, remote: Remote) -> None:
        pkg = box.single(remote, symlink=True)
        box.run("install")
        old_lock = box.lock_text
        remote.commit({"b": "2"})
        box.run("update")
        (box.root / "packsy_lock.toml").write_text(old_lock)  # e.g. another branch was checked out
        box.run("gc", "--cache")
        assert len(box.snapshots(remote)) == 2 and (pkg / "b").exists()

    def test_unused_repository(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        box.run("install")
        box.manifest_of({})
        box.run("update")
        assert "removed repository" in box.run("gc", "--cache")
        assert not Cache(box.cache, Git()).entries()

    def test_busy_entry_is_skipped(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote, symlink=True)
        box.run("install")
        entry = Cache(box.cache, Git()).entry(remote.url)
        with entry.lock():
            assert "in use by another process" in box.run("gc", "--cache")

    def test_patterns(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        box.run("install")
        box.manifest_of({})
        box.run("update")
        box.run("gc", "--cache", "github.com/*", expect=2)
        box.run("gc", "--cache", "localhost/*")
        assert not Cache(box.cache, Git()).entries()

    def test_empty(self, box: Sandbox) -> None:
        box.manifest_of({})
        box.run("gc")
        box.run("gc", "--cache")


class TestOutput:
    def test_static_output_is_plain_and_complete(self, box: Sandbox, remote: Remote) -> None:
        entry = {"url": remote.url, "ref": "main"}
        box.manifest_of({"lib/a": entry, "lib/b": {"url": remote.url, "ref": "none"}})
        out = box.run("install", expect=1)
        assert "\x1b" not in out and "\r" not in out
        assert "START lib/a" in out and "DONE  lib/a: installed" in out
        assert "START lib/b" in out and "FAIL  lib/b:" in out
        assert "2 package(s): 1 done, 0 skipped, 1 failed" in out
        box.run("unprotect", "a")
        (box.root / "lib/a/README.md").write_text("x")
        assert "SKIP  lib/a" in box.run("update", "a")

    def test_lock_file_does_not_depend_on_parallelism(
        self, box: Sandbox, remote: Remote, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("packsy.installer.now", lambda: "2026-01-01T00:00:00Z")
        box.manifest_of({f"lib/{i}": {"url": remote.url, "ref": "main"} for i in range(5)})
        texts = set()
        for jobs in ("1", "5"):
            box.run("install", "-j", jobs)
            texts.add(box.lock_text)
            (box.root / "packsy_lock.toml").unlink()
        assert len(texts) == 1

    def test_interactive_rendering(self) -> None:
        stream = io.StringIO()
        renderer = InteractiveRenderer(stream)
        with Board(["a", "b", "c", "d"], renderer) as board:
            board.start("a")
            board.progress("a", Progress("downloading", 50, "1 MiB/s"))
            board.start("b")
            board.finish("b", Status.DONE, "installed")
            board.start("c")
            board.finish("c", Status.FAILED, "broken\nline")
            renderer.print("a message")
            rows = renderer._render(board, 100, None)
            plain = [re.sub(r"\x1b\[\d+m", "", row) for row in rows]
            assert "2/4" in plain[0] and "1 running" in plain[0] and "1 queued" in plain[0] and "1 failed" in plain[0]
            assert "running" in plain[1] and "50%" in plain[1] and "downloading 1 MiB/s" in plain[1]
            assert "done" in plain[2] and "failed" in plain[3] and "broken line" in plain[3] and "queued" in plain[4]
            assert len(renderer._render(board, 100, 4)) == 4
            assert all(
                len(row) <= 40 for row in (re.sub(r"\x1b\[\d+m", "", r) for r in renderer._render(board, 40, None))
            )
        text = stream.getvalue()
        assert text.startswith("\x1b[?25l") and text.endswith("\x1b[?25h") and "a message" in text

    @pytest.mark.parametrize(
        ("seconds", "text"),
        [
            (0.04, "0.0s"),
            (59.94, "59.9s"),
            (60, "1m 00s"),
            (363.3, "6m 03s"),
            (3599.7, "1h 00m 00s"),
            (7325, "2h 02m 05s"),
        ],
    )
    def test_duration(self, seconds: float, text: str) -> None:
        assert format_duration(seconds) == text

    def test_total_duration_is_shown(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        for args in (
            ["install"],
            ["update"],
            ["check"],
            ["gc"],
            ["unprotect", "*"],
            ["protect", "*"],
            ["gc", "--cache"],
        ):
            assert re.search(r" in \d+\.\ds$", box.run(*args).rstrip()), args

    def test_interactive_falls_back_to_ascii(self) -> None:
        stream = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
        with Board(["a"], InteractiveRenderer(stream)) as board:
            board.start("a")
            board.progress("a", Progress("downloading", 50))
            board.finish("a", Status.DONE, "ok")

    def test_mode_selection(self, monkeypatch: pytest.MonkeyPatch) -> None:
        class Terminal(io.StringIO):
            def isatty(self) -> bool:
                return True

        monkeypatch.setattr("packsy.progress._enable_ansi_on_windows", lambda: True)
        monkeypatch.setenv("TERM", "xterm")
        assert isinstance(create_renderer(Terminal(), static=False), InteractiveRenderer)
        assert not isinstance(create_renderer(Terminal(), static=True), InteractiveRenderer)
        assert not isinstance(create_renderer(io.StringIO(), static=False), InteractiveRenderer)
        monkeypatch.setenv("CI", "true")
        assert not isinstance(create_renderer(Terminal(), static=False), InteractiveRenderer)

    def test_structured_log_and_verbosity(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote)
        assert "debug: git:" not in box.run("install")
        assert "debug: git:" in box.run("check", "-vv")
        records = [
            json.loads(line)
            for log in (box.cache / "logs").glob("*.jsonl")
            for line in log.read_text(encoding="utf-8").splitlines()
        ]
        assert any("ls-remote" in r.get("command", "") for r in records)
        assert all({"time", "level", "message"} <= r.keys() for r in records)

    def test_old_logs_are_removed(self, box: Sandbox) -> None:
        logs = box.cache / "logs"
        logs.mkdir(parents=True)
        for i in range(30):
            (logs / f"packsy-20200101-0000{i:02}-1.jsonl").write_text("")
        box.manifest_of({})
        box.run("check", expect=0)
        assert len(list(logs.iterdir())) == 20

    def test_progress_parsing(self) -> None:
        from packsy.git import _handle_line

        seen: list[Progress] = []
        lines: list[str] = []
        for line in (
            "Receiving objects:  45% (9/20), 1.20 MiB | 2.00 MiB/s",
            "remote: Counting objects: 100% (3/3), done.",
            "Downloading LFS objects:  50% (1/2), 1.2 MB | 3 MB/s",
            "fatal: broken",
        ):
            _handle_line(line, lines, seen.append)
        assert seen[0] == Progress("downloading", 45, "1.20 MiB | 2.00 MiB/s")
        assert seen[1].stage == "downloading LFS" and len(seen) == 2
        assert lines == ["fatal: broken"]


class TestExitCodes:
    @pytest.mark.parametrize("args", [[], ["nonsense"], ["install", "-j", "0"], ["unprotect"], ["check", "--force"]])
    def test_usage(self, args: list[str]) -> None:
        with pytest.raises(SystemExit) as e:
            cli.main(args)
        assert e.value.code == 2

    def test_missing_manifest(self, box: Sandbox) -> None:
        assert "packsy.toml: file not found" in box.run("install", expect=2)

    def test_internal_error_in_one_package(self, box: Sandbox, remote: Remote, monkeypatch: pytest.MonkeyPatch) -> None:
        box.single(remote)
        monkeypatch.setattr("packsy.installer.decide", lambda *_, **__: 1 / 0)
        assert "internal error: ZeroDivisionError" in box.run("install", expect=1)

    def test_internal_error(self, box: Sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("packsy.cli._run", lambda *_: 1 / 0)
        assert "internal error: ZeroDivisionError" in box.run("install", expect=3)

    def test_unusable_cache_directory(self, box: Sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
        blocker = box.base / "file"
        blocker.write_text("")
        monkeypatch.setenv("PACKSY_CACHE", str(blocker / "cache"))
        assert "cannot create the cache directory" in box.run("install", expect=2)

    def test_git_not_installed(self, box: Sandbox, remote: Remote, monkeypatch: pytest.MonkeyPatch) -> None:
        box.single(remote)
        monkeypatch.setenv("PATH", str(box.base))
        assert "git was not found" in box.run("install", expect=2)

    def test_damaged_registration_stops_gc(self, box: Sandbox, remote: Remote) -> None:
        box.single(remote, symlink=True)
        box.run("install")
        for path in (box.cache / ".projects").glob("*.json"):
            path.write_text("{")
        assert "is damaged" in box.run("gc", "--cache", expect=1)
        assert box.snapshots(remote)


def test_launcher_passes_exit_code(box: Sandbox, remote: Remote) -> None:
    import subprocess
    import sys

    if sys.platform != "win32":
        pytest.skip("packsy.cmd is for Windows")
    box.single(remote)
    (box.root / "semver.py").write_text("raise SystemExit(99)")  # must not shadow the real module
    launcher = Path(__file__).parent.parent / "packsy.cmd"
    result = subprocess.run(
        ["cmd", "/c", str(launcher), "check"], cwd=box.root, stdin=subprocess.DEVNULL, capture_output=True, text=True
    )
    assert result.returncode == 1 and "is missing" in result.stdout
