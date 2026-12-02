"""Project checkouts: genuine Git working copies inside the project.

Packsy stores its own state in the local Git configuration of the checkout (`packsy.*`), so it follows the checkout and
never shows up in its history.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from enum import Enum, auto
from pathlib import Path

from packsy.errors import ConfigError, GitError, PackageError
from packsy.fsutil import is_link, is_within, is_writable, iter_files, link_target, same_path, set_read_only
from packsy.git import Git, Progress, ProgressCallback
from packsy.model import PackageSpec, RefKind, Resolved
from packsy.urls import cache_key, is_sha

_OPERATIONS = {
    "MERGE_HEAD": "merge",
    "rebase-merge": "rebase",
    "rebase-apply": "rebase",
    "CHERRY_PICK_HEAD": "cherry-pick",
    "REVERT_HEAD": "revert",
    "BISECT_LOG": "bisect",
}


class Kind(Enum):
    MISSING = auto()
    EMPTY = auto()  # a directory without content
    CACHE_LINK = auto()  # a link into the packsy cache: created by packsy
    REPOSITORY = auto()
    # Everything below was not created by packsy and is never touched.
    FOREIGN_LINK = auto()
    FILE = auto()
    DIRECTORY = auto()  # has content, but no Git repository of its own
    WORKTREE = auto()  # `.git` is a file or a link: a Git worktree or submodule
    UNREADABLE = auto()  # Git cannot read the repository: damaged, or owned by somebody else


@dataclass(frozen=True)
class State:
    """What is installed at a package path."""

    kind: Kind
    link: Path | None = None
    link_key: str | None = None  # cached repository and revision a CACHE_LINK points to
    link_sha: str | None = None
    detail: str = ""
    head: str | None = None
    branch: str | None = None  # None: detached HEAD
    modified: int = 0  # changed tracked files
    untracked: int = 0
    operation: str | None = None  # unfinished merge, rebase, ...
    url: str | None = None
    managed: bool = False
    managed_sha: str | None = None
    managed_branch: str | None = None
    unprotected: bool = False


def obstacle(state: State) -> str | None:
    """Why packsy must not touch a path, or None if it may."""
    if state.kind is Kind.FOREIGN_LINK and state.link is not None:
        dangling = "" if os.path.lexists(state.link) else " which does not exist"
        return f"is an unexpected link to '{state.link}'{dangling}"
    return {
        Kind.FILE: "is a file instead of a directory",
        Kind.DIRECTORY: "is a directory without a Git repository",
        Kind.WORKTREE: "is a Git worktree or submodule instead of a Git repository",
        Kind.UNREADABLE: f"is an unreadable Git repository ({state.detail})",
    }.get(state.kind)


class WorkCopy:
    def __init__(self, git: Git, path: Path, cache_root: Path) -> None:
        self._git = git
        self._cache_root = cache_root
        self.path = path

    def run(self, args: list[str], progress: ProgressCallback | None = None, ok: tuple[int, ...] = (0,)) -> str:
        return self._git.run(args, repo=self.path, progress=progress, ok=ok)

    # --- Inspection ---

    def inspect(self) -> State:
        path = self.path
        if is_link(path):
            return self._inspect_link(link_target(path))
        if not path.exists():
            return State(Kind.MISSING)
        if not path.is_dir():
            return State(Kind.FILE)
        git_dir = path / ".git"
        if is_link(git_dir) or git_dir.is_file():
            return State(Kind.WORKTREE)
        if not git_dir.is_dir():
            return State(Kind.DIRECTORY if any(path.iterdir()) else Kind.EMPTY)
        try:
            return self._inspect_repository()
        except GitError as e:
            return State(Kind.UNREADABLE, detail=str(e))

    def _inspect_link(self, target: Path) -> State:
        if not is_within(target, self._cache_root):
            return State(Kind.FOREIGN_LINK, link=target)
        if not is_sha(target.name):
            return State(Kind.CACHE_LINK, link=target)
        key = os.path.relpath(target.parent, self._cache_root).replace(os.sep, "/")
        return State(Kind.CACHE_LINK, link=target, link_key=key, link_sha=target.name)

    def _inspect_repository(self) -> State:
        head = branch = None
        modified = untracked = 0
        status = ["status", "--porcelain=v2", "--branch", "-z", "--untracked-files=normal", "--ignore-submodules=all"]
        records = iter(self.run(status).split("\0"))
        for record in records:
            if record.startswith("# branch.oid "):
                head = record.removeprefix("# branch.oid ")
            elif record.startswith("# branch.head "):
                branch = record.removeprefix("# branch.head ")
            elif record.startswith("?"):
                untracked += 1
            elif record[:1] in ("1", "2", "u"):
                modified += 1
                if record[0] == "2":
                    next(records, None)  # original path of a rename
        config = self._config()
        return State(
            Kind.REPOSITORY,
            head=None if head == "(initial)" else head,
            branch=None if branch == "(detached)" else branch,
            modified=modified,
            untracked=untracked,
            operation=next((name for f, name in _OPERATIONS.items() if (self.path / ".git" / f).exists()), None),
            url=config.get("remote.origin.url"),
            managed="packsy.sha" in config,
            managed_sha=config.get("packsy.sha"),
            managed_branch=config.get("packsy.branch") or None,
            unprotected=config.get("packsy.unprotected") == "true",
        )

    def _config(self) -> dict[str, str]:
        out = self.run(["config", "--local", "-z", "--get-regexp", r"^(packsy\..*|remote\.origin\.url)$"], ok=(0, 1))
        pairs = (item.partition("\n") for item in out.split("\0") if item)
        return {key: value for key, _, value in pairs}

    def same_repository(self, state: State, url: str) -> bool:
        try:
            return state.url is not None and cache_key(state.url) == cache_key(url)
        except ConfigError:  # an origin which packsy does not support cannot be the package
            return False

    def unpushed(self, state: State, *revisions: str) -> int:
        """Number of commits which exist only locally."""
        base = [f"^{state.managed_sha}"] if state.managed_sha and self.has_commit(state.managed_sha) else []
        out = self.run(["rev-list", "--count", *(revisions or ("HEAD",)), *base, "--not", "--remotes"])
        return int(out)

    def unsaved_work(self, state: State) -> str | None:
        """Work which deleting the checkout would destroy irrecoverably, for example commits on any local branch."""
        commits = self.unpushed(state, "HEAD", "--branches")
        if commits:
            return f"{commits} unpushed commit(s)"
        if self.run(["stash", "list"]).strip():
            return "stashed changes"
        return None

    def has_commit(self, sha: str) -> bool:
        try:
            self.run(["cat-file", "-e", f"{sha}^{{commit}}"])
        except GitError:
            return False
        return True

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        base = self.run(["merge-base", ancestor, descendant], ok=(0, 1)).strip()
        return base == ancestor

    def ref_exists(self, ref: str) -> bool:
        return bool(self.run(["rev-parse", "--verify", "--quiet", ref], ok=(0, 1)).strip())

    # --- Modification ---

    def check_out(self, resolved: Resolved, *, fresh: bool, force: bool, progress: ProgressCallback) -> str | None:
        """Switch to a commit which is available locally. Returns the name of a backup branch, if one was created.

        `fresh` tells that the reference was just read from the remote, so the remote-tracking branch can be updated.
        """
        state = self._inspect_repository()
        backup = None
        if force and state.head and self.unpushed(state):
            backup = self._create_backup("HEAD")
        branch = resolved.branch
        if branch is not None:
            local = f"refs/heads/{branch}"
            if state.branch != branch and self.ref_exists(local):
                local_sha = self._sha(local)
                if not self.is_ancestor(local_sha, resolved.sha) and self.unpushed(state, local_sha):
                    if not force:
                        raise PackageError(f"local branch '{branch}' has unpushed commits")
                    backup = self._create_backup(local)
            tracking = f"refs/remotes/origin/{branch}"
            if fresh or not self.ref_exists(tracking):
                self.run(["update-ref", tracking, resolved.sha])
        progress(Progress("checking out"))
        options = ["--progress", "--no-overwrite-ignore", *(["--force"] if force else [])]
        if branch is not None:
            self.run(["checkout", *options, "--no-track", "-B", branch, resolved.sha, "--"], progress)
            self.run(["branch", "--quiet", f"--set-upstream-to=origin/{branch}", branch])
        else:
            self.run(["checkout", *options, "--detach", resolved.sha, "--"], progress)
        return backup

    def _sha(self, ref: str) -> str:
        return self.run(["rev-parse", "--verify", f"{ref}^{{commit}}"]).strip()

    def _create_backup(self, revision: str) -> str:
        base = f"packsy-backup/{datetime.now():%Y%m%d-%H%M%S}"
        name, i = base, 1
        while self.ref_exists(f"refs/heads/{name}"):
            name, i = f"{base}-{i}", i + 1
        self.run(["branch", "--no-track", name, revision])
        return name

    def mark_managed(self, resolved: Resolved) -> None:
        self.run(["config", "--local", "packsy.branch", resolved.branch or ""])
        self.run(["config", "--local", "packsy.sha", resolved.sha])

    def set_origin(self, url: str) -> None:
        self.run(["remote", "set-url", "origin", url])

    def install_lfs_filters(self) -> None:
        """Make LFS work for manual Git commands too, including the pre-push hook."""
        self.run(["lfs", "install", "--local"])

    # --- Protection ---

    def set_unprotected(self, unprotected: bool) -> None:
        self.run(["config", "--local", "packsy.unprotected", "true" if unprotected else "false"])
        self.set_protection(not unprotected)

    def set_protection(self, protected: bool) -> None:
        """Toggle the write permission of all tracked files. Untracked files, links and `.git` are left alone."""
        for file in self._tracked_files():
            set_read_only(file, protected)

    def writable_files(self) -> int:
        return sum(is_writable(file) for file in self._tracked_files())

    def _tracked_files(self) -> list[Path]:
        tracked = set(self.run(["ls-files", "-z"]).split("\0"))
        return [file for name, file in iter_files(self.path) if name in tracked]


# --- Decision ---------------------------------------------------------------------------------------------------------


class Action(Enum):
    NONE = auto()
    CREATE = auto()  # nothing installed yet
    REPLACE = auto()  # remove what packsy created, then create
    CHECKOUT = auto()  # switch the existing working copy
    SKIP = auto()  # local work in an unprotected package: expected, not an error
    REFUSE = auto()


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str = ""


def decide(
    work: WorkCopy,
    state: State,
    spec: PackageSpec,
    target: Resolved,
    snapshot: Path,
    *,
    fresh: bool,
    force: bool,
) -> Decision:
    """The complete state machine of a package. Has no side effects."""
    if state.kind in (Kind.MISSING, Kind.EMPTY):
        return Decision(Action.CREATE)
    if problem := obstacle(state):
        return Decision(Action.REFUSE, f"{problem}; move it away")
    if state.kind is Kind.CACHE_LINK:
        if spec.symlink and state.link and same_path(state.link, snapshot):
            return Decision(Action.NONE)
        return Decision(Action.REPLACE)
    if spec.symlink or not work.same_repository(state, spec.url):
        return _decide_removal(work, state, force)
    return _decide_checkout(work, state, target, fresh, force)


def _decide_removal(work: WorkCopy, state: State, force: bool) -> Decision:
    if not state.managed:
        return Decision(Action.REFUSE, "is a Git repository which was not installed by packsy; move it away")
    problem = removal_problem(work, state, force)
    return Decision(Action.REFUSE, problem) if problem else Decision(Action.REPLACE)


def removal_problem(work: WorkCopy, state: State, force: bool) -> str | None:
    """Why a checkout must not be deleted. Unpushed commits and stashes are never deleted, not even with --force."""
    if state.operation:
        return f"a {state.operation} is in progress"
    unsaved = work.unsaved_work(state) if state.head else None
    if unsaved:
        return f"has {unsaved}; push or remove them first"
    if (state.modified or state.untracked) and not force:
        return f"has {state.modified} modified and {state.untracked} untracked file(s); use --force to delete them"
    return None


def _decide_checkout(work: WorkCopy, state: State, target: Resolved, fresh: bool, force: bool) -> Decision:
    if state.operation:
        return Decision(Action.REFUSE, f"a {state.operation} is in progress; finish or abort it first")
    if state.head is None:
        return Decision(Action.REFUSE, "has no commits")
    at_target = state.head == target.sha
    attached = state.branch == target.branch
    if at_target and not state.modified and (attached or state.unprotected):
        return Decision(Action.NONE) if state.managed else Decision(Action.CHECKOUT, "adopted")
    if force:
        return Decision(Action.CHECKOUT, "forced")
    if state.modified:
        if state.unprotected:
            return Decision(Action.SKIP, f"{state.modified} locally modified file(s)")
        return Decision(
            Action.REFUSE,
            f"{state.modified} file(s) modified although protected; 'packsy unprotect' keeps them, --force discards",
        )

    unpushed = work.unpushed(state)
    known = work.has_commit(target.sha)
    same_branch = target.kind is RefKind.BRANCH and attached
    behind = known and work.is_ancestor(state.head, target.sha)
    ahead = known and work.is_ancestor(target.sha, state.head)
    # An unknown target is a new remote commit; with local commits on the same branch, both sides moved.
    if unpushed and same_branch and not ahead and not behind:
        return Decision(Action.REFUSE, f"diverged from the remote ({unpushed} unpushed commit(s)); rebase or merge")
    if unpushed:
        action = Action.SKIP if state.unprotected else Action.REFUSE
        return Decision(action, f"{unpushed} unpushed commit(s)")
    moved = state.branch is None and state.head != state.managed_sha
    if state.managed and not at_target and (state.branch != state.managed_branch or moved):
        where = f"on unexpected branch '{state.branch}'" if state.branch else "on a detached HEAD"
        return Decision(Action.REFUSE, f"is {where}; switch back or use --force")
    if state.unprotected and same_branch and ahead and not at_target:
        if not fresh:
            return Decision(Action.SKIP, "ahead of the lock file; run 'packsy update'")
        return Decision(Action.REFUSE, "the remote branch was reset to an older commit; use --force to follow")
    if state.unprotected and same_branch and known and not behind:
        return Decision(Action.REFUSE, "the remote branch was rewritten; rebase or use --force")
    return Decision(Action.CHECKOUT)
