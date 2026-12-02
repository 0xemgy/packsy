"""The check command: compares manifest, lock file, installed packages and dependencies. Never modifies the project."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from packsy import gitignore
from packsy.dependencies import check_dependencies
from packsy.errors import PackageError, PacksyError
from packsy.fsutil import ensure_real_parents
from packsy.git import Progress, ProgressCallback
from packsy.lockfile import LOCK_NAME, first_difference, load_lock
from packsy.manifest import MANIFEST_NAME, find_line, load_manifest
from packsy.model import LockedPackage, PackageSpec
from packsy.patterns import select
from packsy.progress import Status
from packsy.project import Outcome, Project, run_parallel
from packsy.urls import redact
from packsy.workcopy import Kind, State, WorkCopy, obstacle


class Severity(Enum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True)
class Issue:
    severity: Severity
    package: str
    message: str
    file: str = MANIFEST_NAME
    line: int = 1

    def __str__(self) -> str:
        prefix = f"[{self.package}] " if self.package else ""
        return f"{self.file}:{self.line}: {self.severity.value}: {prefix}{self.message}"

    def github_annotation(self) -> str:
        text = f"[{self.package}] {self.message}" if self.package else self.message
        text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        return f"::{self.severity.value} file={self.file},line={self.line}::{text}"


Report = Callable[[Severity, str], None]


def check(project: Project, patterns: list[str], *, remote: bool) -> list[Issue]:
    manifest = load_manifest(project.root)
    lock = load_lock(project.root)
    orphans = {path: entry for path, entry in lock.items() if path not in manifest}
    names = select({**manifest, **orphans}, patterns)
    lines = {name: find_line(project.root, name) for name in names}
    found: dict[str, list[Issue]] = {name: [] for name in names}

    def task(name: str, progress: ProgressCallback) -> Outcome:
        def report(severity: Severity, message: str) -> None:
            file = MANIFEST_NAME if name in manifest else LOCK_NAME
            found[name].append(Issue(severity, name, message, file, lines[name]))

        try:
            if name in manifest:
                status = _check_package(project, manifest[name], lock.get(name), report, progress)
                if remote:
                    _check_outdated(project, manifest[name], lock.get(name), report, progress)
            else:
                status = "orphaned"
                report(Severity.ERROR, "is locked but not in packsy.toml; run 'packsy update' or 'packsy gc'")
        except (PacksyError, OSError) as e:
            status = "failed"
            report(Severity.ERROR, str(e))
        errors = sum(issue.severity is Severity.ERROR for issue in found[name])
        warnings = len(found[name]) - errors
        counts = [f"{n} {text}(s)" for n, text in ((errors, "error"), (warnings, "warning")) if n]
        return Outcome(Status.FAILED if errors else Status.DONE, ", ".join([status, *counts]))

    run_parallel(project, names, task)

    issues = [issue for name in names for issue in found[name]]
    selected = [name for name in names if name in manifest]
    for problem in check_dependencies(project.root, manifest, selected):
        file = os.path.relpath(problem.manifest, project.root).replace(os.sep, "/")
        issues.append(Issue(Severity.ERROR, problem.package, problem.message, file))
    if (project.root / LOCK_NAME).exists() and (line := first_difference(project.root, lock)):
        message = "was modified manually (order, format or comments); run 'packsy install' to restore it"
        issues.append(Issue(Severity.WARNING, "", message, LOCK_NAME, line))
    try:
        if not gitignore.is_current(project.root, {**manifest, **lock}):
            issues.append(Issue(Severity.WARNING, "", "packsy block is outdated; run 'packsy install'", ".gitignore"))
    except PacksyError as e:
        issues.append(Issue(Severity.WARNING, "", str(e), ".gitignore"))
    return issues


def _check_package(
    project: Project, spec: PackageSpec, locked: LockedPackage | None, report: Report, progress: ProgressCallback
) -> str:
    """Report issues of one package and return a short description of its state."""
    if locked is None:
        report(Severity.ERROR, "is not in the lock file; run 'packsy install'")
    elif locked.spec != spec:
        report(Severity.ERROR, "settings differ from the lock file; run 'packsy install'")
    work = project.work_copy(spec.path)
    try:
        ensure_real_parents(project.root, work.path)
    except PackageError as e:
        report(Severity.ERROR, str(e))
        return "invalid parent directory"
    state = work.inspect()
    if state.kind is Kind.MISSING:
        report(Severity.ERROR, "is missing; run 'packsy install'")
        return "missing"
    if state.kind is Kind.EMPTY:
        report(Severity.ERROR, "is an empty directory; run 'packsy install'")
        return "empty directory"
    if problem := obstacle(state):
        report(Severity.ERROR, problem)
        return _OBSTACLES[state.kind]
    if problem := _wrong_repository(project, work, spec, state):
        report(Severity.ERROR, problem)
        return "wrong repository"
    if (state.kind is Kind.CACHE_LINK) != spec.symlink:
        actual = "symlink" if state.kind is Kind.CACHE_LINK else "working copy"
        report(Severity.ERROR, f"is a {actual}, but symlink = {str(spec.symlink).lower()} is configured")
        return "wrong installation type"
    if state.kind is Kind.CACHE_LINK:
        return _check_link(project, spec, locked, state, report, progress)
    return _check_working_copy(work, locked, state, report)


_OBSTACLES = {
    Kind.FOREIGN_LINK: "unexpected link",
    Kind.FILE: "file instead of directory",
    Kind.DIRECTORY: "directory without repository",
    Kind.WORKTREE: "worktree or submodule",
    Kind.UNREADABLE: "unreadable repository",
}


def _wrong_repository(project: Project, work: WorkCopy, spec: PackageSpec, state: State) -> str | None:
    expected = project.cache.entry(spec.url).key
    if state.kind is Kind.CACHE_LINK:
        if state.link_key is None:
            return f"links to '{state.link}' in the cache, which is not a package"
        if state.link_key.casefold() != expected.casefold():
            return f"links to repository '{state.link_key}' instead of '{expected}'"
    elif state.url is None:
        return "is a Git repository without remote 'origin'"
    elif not work.same_repository(state, spec.url):
        return f"is a checkout of '{redact(state.url)}' instead of '{redact(spec.url)}'"
    return None


def _check_link(
    project: Project,
    spec: PackageSpec,
    locked: LockedPackage | None,
    state: State,
    report: Report,
    progress: ProgressCallback,
) -> str:
    assert state.link is not None
    entry = project.cache.entry(spec.url)
    if locked is not None and state.link_sha != locked.resolved.sha:
        report(Severity.ERROR, f"links to {state.link.name[:8]}, but {locked.resolved.sha[:8]} is locked")
        return "wrong revision"
    if not state.link.is_dir():
        report(Severity.ERROR, "link target is missing from the cache; run 'packsy install'")
        return "dangling link"
    if locked is None:
        return "symlink"
    progress(Progress("verifying"))
    with entry.lock(lambda: progress(Progress("waiting for another package or process"))):
        problems = entry.verify_snapshot(locked.resolved.sha)
    if problems:
        report(Severity.ERROR, f"cached snapshot is damaged ({', '.join(problems[:3])}); run 'packsy install'")
        return "damaged snapshot"
    return "symlink"


def _check_working_copy(work: WorkCopy, locked: LockedPackage | None, state: State, report: Report) -> str:
    # In an unprotected package, local work is intended: it is worth knowing, but not an error.
    severity = Severity.WARNING if state.unprotected else Severity.ERROR
    labels = ["unprotected" if state.unprotected else "protected"]
    if not state.managed:
        report(Severity.ERROR, "is a Git repository which was not installed by packsy")
        labels = ["not installed by packsy"]
    if state.operation:
        report(severity, f"a {state.operation} is in progress")
        labels.append(f"{state.operation} in progress")
    if state.modified:
        report(severity, f"{state.modified} modified file(s)" + ("" if state.unprotected else " although protected"))
        labels.append("modified")
    if state.untracked:
        report(Severity.WARNING, f"{state.untracked} untracked file(s)")
    if state.head is None:
        report(Severity.ERROR, "has no commits")
        return ", ".join([*labels, "no commits"])
    if unpushed := work.unpushed(state):
        report(severity, f"{unpushed} unpushed commit(s)")
        labels.append("unpushed")
    if locked:
        if state.head != locked.resolved.sha:
            report(severity, f"is at {state.head[:8]}, but {locked.resolved.sha[:8]} is locked")
            labels.append("wrong revision")
        if state.branch != locked.resolved.branch:
            expected = f"branch '{locked.resolved.branch}'" if locked.resolved.branch else "a detached HEAD"
            actual = f"branch '{state.branch}'" if state.branch else "a detached HEAD"
            report(severity, f"is on {actual} instead of {expected}")
            labels.append("wrong branch")
    if state.managed and not state.unprotected and (writable := work.writable_files()):
        report(Severity.WARNING, f"{writable} file(s) are writable although protected; run 'packsy protect'")
    return ", ".join(labels)


def _check_outdated(
    project: Project, spec: PackageSpec, locked: LockedPackage | None, report: Report, progress: ProgressCallback
) -> None:
    if locked is None or not locked.satisfies(spec):
        return
    progress(Progress("querying remote"))
    latest = project.cache.resolve_remote(spec.url, spec.ref, progress)
    if latest.sha != locked.resolved.sha:
        report(
            Severity.ERROR,
            f"is outdated: {spec.ref} is {latest.sha[:8]}, but {locked.resolved.sha[:8]} is locked; "
            "run 'packsy update'",
        )
