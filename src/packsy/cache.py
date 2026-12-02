"""Shared package cache, safe for concurrent use by several threads, processes and projects.

Layout below the cache root:

    <host>/<repository-path>/repo.git      bare repository with all branches, tags and LFS objects
    <host>/<repository-path>/<sha>         read-only snapshot, the target of project symlinks
    <host>/<repository-path>/<sha>.index   Git index of the snapshot, used to detect modifications
    .locks/                                one lock file per repository
    .projects/                             one file per project, listing the revisions it uses
    logs/

Every modification of a repository directory happens under its lock. New content is built in a `.tmp-*` directory and
renamed when complete, so another process never sees partial content and a killed process leaves only garbage behind.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar

from packsy.errors import GitError, PackageError
from packsy.fsutil import (
    FileLock,
    discard_tree,
    is_link,
    iter_files,
    remove_tree,
    rename,
    replace,
    set_read_only,
    write_atomic,
)
from packsy.git import LFS_CONFIG, Git, Progress, ProgressCallback
from packsy.model import RefKind, Resolved
from packsy.urls import cache_key, redact

logger = logging.getLogger("packsy.cache")
T = TypeVar("T")

CACHE_ENV = "PACKSY_CACHE"
REPO_DIR = "repo.git"
_PINS = "refs/packsy/pins"
_FULL_SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_HEX = re.compile(r"[0-9a-f]{7,64}")
_CORRUPTION = re.compile(
    r"corrupt|bad object|missing (blob|tree|commit)|unable to read|loose object|packfile|not a git repository"
    r"|inflate|bad config|invalid object",
    re.IGNORECASE,
)
_SNAPSHOT_CONFIG = ("core.autocrlf=false", "core.bare=false")


def default_cache_root() -> Path:
    configured = os.environ.get(CACHE_ENV)
    return Path(os.path.abspath(configured)) if configured else Path.home() / ".packsy" / "cache"


class CacheEntry:
    """One repository in the cache. Methods marked 'locked' must be called while holding `lock()`."""

    def __init__(self, cache: Cache, key: str) -> None:
        self._git = cache.git
        self.cache_root = cache.root
        self.key = key
        self.dir = cache.root.joinpath(*key.split("/"))
        self.repo = self.dir / REPO_DIR
        digest = hashlib.sha256(key.casefold().encode()).hexdigest()[:32]
        self._lock_path = cache.root / ".locks" / f"{digest}.lock"

    # --- Locking ---

    @contextmanager
    def lock(self, on_wait: Callable[[], None] | None = None) -> Iterator[None]:
        with FileLock(self._lock_path, self._git.cancel, on_wait):
            self._remove_leftovers()
            yield

    @contextmanager
    def try_lock(self) -> Iterator[bool]:
        lock = FileLock(self._lock_path)
        acquired = lock.try_acquire()
        try:
            if acquired:
                self._remove_leftovers()
            yield acquired
        finally:
            lock.release()

    def _remove_leftovers(self) -> None:
        """Delete remains of interrupted operations. Nobody else can be using them while we hold the lock."""
        if not self.dir.is_dir():
            return
        for path in [*self.dir.glob(".tmp-*"), *self.dir.glob(".trash-*")]:
            logger.info("removing leftover %s", path)
            try:
                remove_tree(path) if path.is_dir() or is_link(path) else path.unlink()
            except OSError as e:
                logger.warning("cannot remove leftover %s: %s", path, e)

    # --- Commits ---

    def has_commit(self, sha: str) -> bool:
        if not self.repo.is_dir():
            return False
        try:
            self._git.run(["cat-file", "-e", f"{sha}^{{commit}}"], git_dir=self.repo)
        except GitError:
            return False
        return True

    def ref_sha(self, ref: str) -> str | None:
        """Commit a reference points to, or None. Annotated tags are peeled."""
        if not self.repo.is_dir():
            return None
        try:
            out = self._git.run(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], git_dir=self.repo)
        except GitError:
            return None
        return out.strip() or None

    def ensure_commit(self, url: str, resolved: Resolved, progress: ProgressCallback) -> None:
        """Locked: make a commit available, contacting the remote only if necessary."""
        if not self.has_commit(resolved.sha):
            self.fetch(url, progress)
            if not self.has_commit(resolved.sha):
                self._fetch_single_commit(url, resolved.sha, progress)
        self._git.run(["update-ref", f"{_PINS}/{resolved.sha}", resolved.sha], git_dir=self.repo)

    def fetch(self, url: str, progress: ProgressCallback) -> None:
        """Locked: mirror all branches and tags."""
        if self.repo.is_dir() and not self._is_repository():
            logger.warning("cached repository %s is incomplete, downloading it again", self.repo)
            discard_tree(self.repo, self.dir)
        if self.repo.is_dir():
            self._fetch_into(self.repo, url, progress)
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / f".tmp-{uuid.uuid4().hex[:12]}"
        self._git.run(["init", "--quiet", "--bare", "--template=", str(tmp)])
        # Persistent, because Git does not pass command line options on to the serving side of a local fetch.
        self._git.run(["config", "core.longpaths", "true"], git_dir=tmp)
        self._fetch_into(tmp, url, progress)
        rename(tmp, self.repo)

    def _fetch_into(self, repo: Path, url: str, progress: ProgressCallback) -> None:
        args = ["fetch", "--progress", "--prune", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules"]
        refspecs = ["+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"]
        config = ("fetch.unpackLimit=1",)
        progress(Progress("fetching"))
        self._git.retry_network(
            lambda: self._git.run([*args, "--", url, *refspecs], git_dir=repo, config=config, progress=progress)
        )

    def _fetch_single_commit(self, url: str, sha: str, progress: ProgressCallback) -> None:
        """A commit outside of all branches and tags, e.g. after a force push."""
        args = ["fetch", "--progress", "--no-tags", "--no-write-fetch-head", "--", url, sha]
        try:
            self._git.run(args, git_dir=self.repo, progress=progress)
        except GitError as e:
            raise PackageError(f"commit {sha} does not exist in {redact(url)}") from e

    def _is_repository(self) -> bool:
        try:
            self._git.run(["rev-parse", "--git-dir"], git_dir=self.repo)
        except GitError:
            return False
        return (self.repo / "objects").is_dir()

    def with_recovery(self, action: Callable[[], T]) -> T:
        """Locked: run an action; if the cached repository turns out to be corrupted, discard it and try once more."""
        try:
            return action()
        except GitError as e:
            if not _CORRUPTION.search(e.output) or not self.repo.is_dir() or self._is_intact():
                raise
            logger.warning("cached repository %s is corrupted, downloading it again: %s", self.repo, e)
            discard_tree(self.repo, self.dir)
        return action()

    def _is_intact(self) -> bool:
        if not self._is_repository():
            return False
        try:
            self._git.run(["fsck", "--no-dangling", "--no-progress"], git_dir=self.repo)
        except GitError:
            return False
        return True

    # --- Git LFS ---

    def uses_lfs(self, sha: str) -> bool:
        args = ["grep", "-l", "-e", "filter=lfs", sha, "--", ":(glob)**/.gitattributes"]
        return bool(self._git.run(args, git_dir=self.repo, ok=(0, 1)).strip())

    def fetch_lfs(self, url: str, sha: str, progress: ProgressCallback) -> None:
        """Locked: download missing LFS objects of a commit into the cached repository."""
        try:
            self._git.run(["lfs", "version"])
        except GitError as e:
            raise PackageError("package uses Git LFS, but git-lfs is not installed") from e
        if not self._missing_lfs_objects(sha):
            return
        progress(Progress("downloading LFS"))
        config = (f"remote.origin.url={url}", *LFS_CONFIG)
        self._git.retry_network(
            lambda: self._git.run(["lfs", "fetch", "origin", sha], git_dir=self.repo, config=config, progress=progress)
        )
        missing = self._missing_lfs_objects(sha)
        if missing:
            raise PackageError(f"{len(missing)} Git LFS objects could not be downloaded")

    def lfs_objects(self, sha: str) -> list[str]:
        out = self._git.run(["lfs", "ls-files", "--long", sha], git_dir=self.repo)
        return [line.split()[0] for line in out.splitlines() if line.strip()]

    def _lfs_path(self, git_dir: Path, oid: str) -> Path:
        return git_dir / "lfs" / "objects" / oid[:2] / oid[2:4] / oid

    def _missing_lfs_objects(self, sha: str) -> list[str]:
        return [oid for oid in self.lfs_objects(sha) if not self._lfs_path(self.repo, oid).is_file()]

    def share_lfs_objects(self, sha: str, git_dir: Path) -> None:
        """Locked: make LFS objects available to a clone, hardlinked where possible."""
        for oid in self.lfs_objects(sha):
            target = self._lfs_path(git_dir, oid)
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f"{oid}.{uuid.uuid4().hex[:12]}.tmp")
            try:
                os.link(self._lfs_path(self.repo, oid), tmp)
            except OSError:
                shutil.copyfile(self._lfs_path(self.repo, oid), tmp)
            replace(tmp, target)

    # --- Project checkouts ---

    def clone(self, url: str, dest: Path) -> None:
        """Locked: create an independent clone without checkout. Objects are hardlinked on the same volume."""
        self._git.run(["clone", "--quiet", "--no-checkout", "-c", "core.longpaths=true", str(self.repo), str(dest)])
        self._git.run(["remote", "set-url", "origin", url], repo=dest)

    # --- Snapshots ---

    def snapshot_path(self, sha: str) -> Path:
        return self.dir / sha

    def _index_path(self, sha: str) -> Path:
        return self.dir / f"{sha}.index"

    def snapshots(self) -> list[str]:
        if not self.dir.is_dir():
            return []
        return sorted(p.name for p in self.dir.iterdir() if _FULL_SHA.fullmatch(p.name) and not is_link(p))

    def verify_snapshot(self, sha: str) -> list[str]:
        """Locked: problems of a snapshot. Files added later and regenerated Python bytecode are tolerated."""
        path, index = self.snapshot_path(sha), self._index_path(sha)
        if is_link(path) or not path.is_dir():
            return ["missing"]
        if not index.is_file():
            return ["index missing"]
        if not self.repo.is_dir():
            return ["cached repository missing"]
        try:
            self._run_in_snapshot(["update-index", "-q", "--refresh"], path, index, ok=(0, 1))
            out = self._run_in_snapshot(["diff-files", "--name-only", "-z"], path, index)
        except GitError as e:
            return [str(e)]
        return [name for name in out.split("\0") if name and not name.endswith((".pyc", ".pyo"))]

    def ensure_snapshot(self, url: str, sha: str, progress: ProgressCallback) -> Path:
        """Locked: provide an intact snapshot of a commit which is available in the cached repository."""
        path = self.snapshot_path(sha)
        if os.path.lexists(path):
            progress(Progress("verifying"))
            problems = self.verify_snapshot(sha)
            if not problems:
                return path
            logger.warning("cached snapshot %s is damaged and gets rebuilt: %s", path, ", ".join(problems[:3]))
            self.discard_snapshot(sha)
        if self.uses_lfs(sha):
            self.fetch_lfs(url, sha, progress)

        progress(Progress("writing files"))
        tmp, tmp_index = self.dir / f".tmp-{uuid.uuid4().hex[:12]}", self.dir / f".tmp-{uuid.uuid4().hex[:12]}.index"
        tmp.mkdir()
        self._run_in_snapshot(["read-tree", "-v", "--reset", "-u", sha], tmp, tmp_index, progress=progress)
        for _, file in iter_files(tmp):
            set_read_only(file, True)
        self._run_in_snapshot(["update-index", "-q", "--refresh"], tmp, tmp_index)
        replace(tmp_index, self._index_path(sha))
        rename(tmp, path)
        return path

    def _run_in_snapshot(
        self,
        args: list[str],
        path: Path,
        index: Path,
        *,
        ok: tuple[int, ...] = (0,),
        progress: ProgressCallback | None = None,
    ) -> str:
        config = (*_SNAPSHOT_CONFIG, *LFS_CONFIG)
        return self._git.run(
            args, git_dir=self.repo, work_tree=path, index=index, config=config, ok=ok, progress=progress
        )

    def discard_snapshot(self, sha: str) -> None:
        """Locked: remove a snapshot. Fails without side effects if it is in use (Windows)."""
        path = self.snapshot_path(sha)
        if is_link(path):
            raise PackageError(f"'{path}' is an unexpected link; refusing to remove it")
        if path.exists():
            discard_tree(path, self.dir)
        self._index_path(sha).unlink(missing_ok=True)

    def unpin(self, sha: str) -> None:
        """Locked: allow Git to drop a commit which is not part of any branch or tag."""
        if self.repo.is_dir():
            self._git.run(["update-ref", "-d", f"{_PINS}/{sha}"], git_dir=self.repo)

    def pinned(self) -> list[str]:
        if not self.repo.is_dir():
            return []
        out = self._git.run(["for-each-ref", "--format=%(objectname)", _PINS], git_dir=self.repo)
        return out.split()


class Cache:
    def __init__(self, root: Path, git: Git) -> None:
        self.root = root
        self.git = git
        self._remote_refs: dict[str, dict[str, str]] = {}
        self._remote_locks: dict[str, threading.Lock] = {}
        self._mutex = threading.Lock()

    def entry(self, url: str) -> CacheEntry:
        return CacheEntry(self, cache_key(url))

    def entries(self) -> list[CacheEntry]:
        """All repositories in the cache."""
        found: list[str] = []
        stack = [self.root] if self.root.is_dir() else []
        while stack:
            directory = stack.pop()
            for child in directory.iterdir():
                name = child.name
                if name.startswith(".") or is_link(child) or not child.is_dir():
                    continue
                if name == REPO_DIR:
                    found.append(directory.relative_to(self.root).as_posix())
                elif not _FULL_SHA.fullmatch(name):
                    stack.append(child)
        return [CacheEntry(self, key) for key in sorted(found) if key != "."]

    # --- Reference resolution: tag > branch > commit ---

    def resolve_local(self, url: str, ref: str) -> Resolved | None:
        """Resolve immutable references from the cache. Branches need the remote because they move."""
        entry = self.entry(url)
        sha = entry.ref_sha(f"refs/tags/{ref}")
        if sha:
            return Resolved(RefKind.TAG, f"refs/tags/{ref}", sha)
        if _HEX.fullmatch(ref) and not entry.ref_sha(f"refs/heads/{ref}"):
            sha = entry.ref_sha(ref)
            if sha:
                return Resolved(RefKind.COMMIT, sha, sha)
        return None

    def resolve_remote(self, url: str, ref: str, progress: ProgressCallback) -> Resolved:
        refs = self._list_remote(url)
        for kind, name in ((RefKind.TAG, f"refs/tags/{ref}"), (RefKind.BRANCH, f"refs/heads/{ref}")):
            if name in refs:
                return Resolved(kind, name, refs.get(f"{name}^{{}}", refs[name]))
        if _FULL_SHA.fullmatch(ref):
            return Resolved(RefKind.COMMIT, ref, ref)
        if _HEX.fullmatch(ref):
            entry = self.entry(url)
            with entry.lock(lambda: progress(Progress("waiting for another package or process"))):
                if entry.ref_sha(ref) is None:
                    entry.fetch(url, progress)
                sha = entry.ref_sha(ref)
            if sha:
                return Resolved(RefKind.COMMIT, sha, sha)
        raise PackageError(f"'{ref}' is neither a tag, a branch nor a commit of {redact(url)}")

    def _list_remote(self, url: str) -> dict[str, str]:
        """All remote references, queried once per run and repository."""
        with self._mutex:
            lock = self._remote_locks.setdefault(url, threading.Lock())
        with lock:
            if url not in self._remote_refs:
                args = ["ls-remote", "--heads", "--tags", "--", url]
                out = self.git.retry_network(lambda: self.git.run(args))
                pairs = (line.split("\t", 1) for line in out.splitlines() if "\t" in line)
                self._remote_refs[url] = {name: sha for sha, name in pairs}
            return self._remote_refs[url]


class ProjectRegistration:
    """Records which cached revisions a project uses, so that garbage collection preserves them."""

    def __init__(self, cache_root: Path, project: Path) -> None:
        self._project = os.path.abspath(project)
        digest = hashlib.sha256(os.path.normcase(self._project).encode()).hexdigest()[:32]
        self._path = cache_root / ".projects" / f"{digest}.json"
        self._mutex = threading.Lock()
        self._used = read_registration(self._path)[1] if self._path.exists() else {}

    def add(self, key: str, sha: str) -> None:
        """Must be called while holding the lock of the cache entry, before the revision is used."""
        with self._mutex:
            if sha not in self._used.setdefault(key, set()):
                self._used[key].add(sha)
                self._write()

    def replace(self, used: dict[str, set[str]]) -> None:
        with self._mutex:
            if used != self._used:
                self._used = used
                self._write()

    def _write(self) -> None:
        entries = {key: sorted(shas) for key, shas in sorted(self._used.items())}
        write_atomic(self._path, json.dumps({"project": self._project, "entries": entries}, indent=2) + "\n")


def read_registration(path: Path) -> tuple[Path, dict[str, set[str]]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Path(data["project"]), {key: set(shas) for key, shas in data["entries"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise PackageError(f"project registration {path} is damaged; delete it and run 'packsy install': {e}") from e
