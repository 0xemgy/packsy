"""The unprotect and protect commands."""

from __future__ import annotations

from packsy.errors import PackageError
from packsy.fsutil import ensure_real_parents
from packsy.git import ProgressCallback
from packsy.manifest import load_manifest
from packsy.patterns import select
from packsy.progress import Status
from packsy.project import Outcome, Project, run_parallel
from packsy.workcopy import Kind, obstacle


def set_unprotected(project: Project, patterns: list[str], *, unprotected: bool) -> dict[str, Outcome]:
    with project.lock():
        manifest = load_manifest(project.root)
        names = select(manifest, patterns)

        def task(name: str, progress: ProgressCallback) -> Outcome:
            # Symlinked packages picked by a wildcard are passed over; naming one explicitly is an error.
            if manifest[name].symlink and name not in patterns:
                return Outcome(Status.SKIPPED, "symlinked packages are always read-only")
            return _set_unprotected(project, name, unprotected)

        return run_parallel(project, names, task)


def _set_unprotected(project: Project, name: str, unprotected: bool) -> Outcome:
    work = project.work_copy(name)
    ensure_real_parents(project.root, work.path)
    state = work.inspect()
    if state.kind is Kind.CACHE_LINK:
        raise PackageError(
            "is a symlink into the shared cache; set symlink = false and run 'packsy install' to edit it"
        )
    if problem := obstacle(state):
        raise PackageError(problem)
    if state.kind is not Kind.REPOSITORY:
        raise PackageError("is not installed; run 'packsy install'")
    if not state.managed:
        raise PackageError("is a Git repository which was not installed by packsy")
    if not unprotected:
        if state.modified:
            raise PackageError(f"has {state.modified} modified file(s); commit or discard them first")
        if state.head and (unpushed := work.unpushed(state)):
            raise PackageError(f"has {unpushed} unpushed commit(s); push them first")
    work.set_unprotected(unprotected)
    where = f"branch '{state.branch}'" if state.branch else "detached HEAD; create a branch before committing"
    return Outcome(Status.DONE, f"unprotected ({where})" if unprotected else "protected")
