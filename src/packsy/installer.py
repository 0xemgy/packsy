"""The install and update commands, and removal of packages."""

from __future__ import annotations

import dataclasses
import os
import uuid
from pathlib import Path

from packsy.cache import ProjectRegistration
from packsy.errors import ConfigError, PackageError
from packsy.fsutil import create_dir_link, discard_tree, ensure_real_parents, is_link, rename
from packsy.git import Progress, ProgressCallback
from packsy.gitignore import update_gitignore
from packsy.lockfile import load_lock, now, write_lock
from packsy.manifest import load_manifest
from packsy.model import LockedPackage, PackageSpec, Resolved
from packsy.patterns import select
from packsy.progress import Status
from packsy.project import Outcome, Project, run_parallel
from packsy.workcopy import Action, Kind, State, WorkCopy, decide, obstacle, removal_problem


@dataclasses.dataclass(frozen=True)
class Options:
    patterns: list[str]
    update: bool = False
    force: bool = False
    dry_run: bool = False
    locked: bool = False


def synchronize(project: Project, options: Options) -> dict[str, Outcome]:
    """Bring the installed packages in line with the manifest and the lock file."""
    if options.dry_run:
        return _synchronize(project, options)
    with project.lock():
        return _synchronize(project, options)


def _synchronize(project: Project, options: Options) -> dict[str, Outcome]:
    manifest = load_manifest(project.root)
    lock = load_lock(project.root)
    if options.locked:
        require_locked(manifest, lock)
    orphans = {path: entry for path, entry in lock.items() if path not in manifest} if options.update else {}
    names = select({**manifest, **orphans}, options.patterns)
    registration = None if options.dry_run else ProjectRegistration(project.cache.root, project.root)

    def task(name: str, progress: ProgressCallback) -> Outcome:
        if name in manifest:
            installer = _Installer(project, manifest[name], lock.get(name), registration, options, progress)
            return installer.run()
        return remove_package(project, lock[name], force=options.force, dry_run=options.dry_run)

    if not options.dry_run:
        # Ignore packages before they appear, so that an interrupted run cannot leave them visible to Git.
        update_gitignore(project.root, {**manifest, **lock})
    outcomes = run_parallel(project, names, task)
    if registration is not None:
        finalize(project, manifest, lock, outcomes, registration, keep_lock=options.locked)
    return outcomes


def require_locked(manifest: dict[str, PackageSpec], lock: dict[str, LockedPackage]) -> None:
    stale = [p for p, spec in manifest.items() if p not in lock or lock[p].spec != spec]
    stale += [p for p in lock if p not in manifest]
    if stale:
        raise ConfigError(f"lock file does not match the manifest: {', '.join(sorted(stale))}; run 'packsy install'")


def finalize(
    project: Project,
    manifest: dict[str, PackageSpec],
    lock: dict[str, LockedPackage],
    outcomes: dict[str, Outcome],
    registration: ProjectRegistration,
    *,
    keep_lock: bool = False,
) -> None:
    """Record the results. Failed and skipped packages keep their previous lock entry."""
    new_lock = dict(lock)
    for name, outcome in outcomes.items():
        if outcome.removed:
            new_lock.pop(name, None)
        elif outcome.locked is not None:
            new_lock[name] = outcome.locked
    if not keep_lock:
        write_lock(project.root, new_lock)
    update_gitignore(project.root, {**manifest, **new_lock})

    used: dict[str, set[str]] = {}
    for package in new_lock.values():
        used.setdefault(project.cache.entry(package.spec.url).key, set()).add(package.resolved.sha)
    for name in {**manifest, **new_lock}:  # a link may still point to an older revision if its update failed
        work = project.work_copy(name)
        state = work.inspect() if is_link(work.path) else None
        if state and state.link_key and state.link_sha:
            used.setdefault(state.link_key, set()).add(state.link_sha)
    registration.replace(used)


def remove_package(project: Project, entry: LockedPackage, *, force: bool, dry_run: bool) -> Outcome:
    """Remove a package which is no longer part of the manifest, unless that would destroy local work."""
    work = project.work_copy(entry.spec.path)
    ensure_real_parents(project.root, work.path)
    state = work.inspect()
    if state.kind is Kind.MISSING:
        return Outcome(Status.DONE, "already gone", removed=True)
    blocker = obstacle(state)
    if state.kind is Kind.REPOSITORY and not state.managed:
        blocker = "is a Git repository which was not installed by packsy"
    if blocker:
        raise PackageError(f"is not in the manifest, but {blocker}; remove it manually")
    if state.kind is Kind.REPOSITORY and (problem := removal_problem(work, state, force)):
        raise PackageError(f"is not in the manifest, but {problem}")
    if dry_run:
        return Outcome(Status.DONE, "would remove")
    _remove(project, work, state)
    _remove_empty_parents(project.root, work.path)
    return Outcome(Status.DONE, "removed", removed=True)


def _remove(project: Project, work: WorkCopy, state: State) -> None:
    if state.kind is Kind.CACHE_LINK:
        os.unlink(work.path)
    elif state.kind is Kind.EMPTY:
        work.path.rmdir()
    else:
        discard_tree(work.path, project.tmp)


def _remove_empty_parents(root: Path, path: Path) -> None:
    for parent in path.parents:
        if parent == root or any(parent.iterdir()):
            return
        parent.rmdir()


class _Installer:
    """Processes one package."""

    def __init__(
        self,
        project: Project,
        spec: PackageSpec,
        previous: LockedPackage | None,
        registration: ProjectRegistration | None,
        options: Options,
        progress: ProgressCallback,
    ) -> None:
        self.project = project
        self.spec = spec
        self.previous = previous
        self.registration = registration
        self.options = options
        self.progress = progress
        self.entry = project.cache.entry(spec.url)
        self.work = project.work_copy(spec.path)

    def run(self) -> Outcome:
        ensure_real_parents(self.project.root, self.work.path)
        target, fresh = self._resolve()
        state = self.work.inspect()
        if self._needs_objects(state, target) and not self.options.dry_run:
            self._import_commit(target)
        decision = decide(
            self.work,
            state,
            self.spec,
            target,
            self.entry.snapshot_path(target.sha),
            fresh=fresh,
            force=self.options.force,
        )
        if decision.action is Action.REFUSE:
            return Outcome(Status.FAILED, decision.reason)
        if decision.action is Action.SKIP:
            return Outcome(Status.SKIPPED, decision.reason)
        if self.options.dry_run:
            return self._describe(decision.action, state, target)
        message = self._apply(decision.action, state, target, fresh)
        return Outcome(Status.DONE, message, self._lock_entry(target))

    # --- Resolution ---

    def _resolve(self) -> tuple[Resolved, bool]:
        """The wanted commit, and whether it was just read from the remote."""
        if not self.options.update:
            if self.previous and self.previous.satisfies(self.spec):
                return self.previous.resolved, False
            local = self.project.cache.resolve_local(self.spec.url, self.spec.ref)
            if local:
                return local, False
        return self.project.cache.resolve_remote(self.spec.url, self.spec.ref, self.progress), True

    def _lock_entry(self, target: Resolved) -> LockedPackage:
        entry = LockedPackage(self.spec, target, now())
        return self.previous if self.previous and entry.same_state(self.previous) else entry

    # --- Execution ---

    def _needs_objects(self, state: State, target: Resolved) -> bool:
        return (
            state.kind is Kind.REPOSITORY
            and not self.spec.symlink
            and self.work.same_repository(state, self.spec.url)
            and not self.work.has_commit(target.sha)
        )

    def _describe(self, action: Action, state: State, target: Resolved) -> Outcome:
        short = target.sha[:8]
        if action is Action.NONE:
            return Outcome(Status.DONE, f"up to date {short}")
        verb = {
            Action.CREATE: "install",
            Action.REPLACE: "replace with",
            Action.CHECKOUT: f"update {(state.head or '')[:8]} to",
        }[action]
        return Outcome(Status.DONE, f"would {verb} {short}")

    def _apply(self, action: Action, state: State, target: Resolved, fresh: bool) -> str:
        short = target.sha[:8]
        if action is Action.NONE and not self.spec.symlink:
            # Nothing to do; neither the network nor the cache is accessed.
            if self.previous is None or state.managed_sha != target.sha:
                self.work.mark_managed(target)
            if not state.unprotected:
                self.work.set_protection(True)
            if state.url != self.spec.url:
                self.work.set_origin(self.spec.url)
            return f"up to date {short}" + (" (unprotected)" if state.unprotected else "")
        if self.spec.symlink:
            return self._apply_link(action, state, target)
        if action is Action.CHECKOUT:
            return self._apply_checkout(state, target, fresh)
        self._create(state, target, fresh)
        return f"{'replaced by' if state.kind in (Kind.CACHE_LINK, Kind.REPOSITORY) else 'installed'} {short}"

    def _on_wait(self) -> None:
        self.progress(Progress("waiting for another package or process"))

    def _apply_link(self, action: Action, state: State, target: Resolved) -> str:
        assert self.registration is not None
        path = self.work.path
        with self.entry.lock(self._on_wait):

            def provide() -> Path:
                if not (self.entry.repo.is_dir() and self.entry.has_commit(target.sha)):
                    self.entry.ensure_commit(self.spec.url, target, self.progress)
                return self.entry.ensure_snapshot(self.spec.url, target.sha, self.progress)

            snapshot = self.entry.with_recovery(provide)
            # Registered before the lock is released: garbage collection can never see an unused snapshot.
            self.registration.add(self.entry.key, target.sha)
            if action is Action.NONE:
                return f"up to date {target.sha[:8]} (link)"
            path.parent.mkdir(parents=True, exist_ok=True)
            self.project.tmp.mkdir(parents=True, exist_ok=True)
            tmp = self.project.tmp / f"link-{uuid.uuid4().hex[:12]}"
            create_dir_link(tmp, snapshot)
            self._make_room(state)
            rename(tmp, path)
        return f"linked {target.sha[:8]}"

    def _create(self, state: State, target: Resolved, fresh: bool) -> None:
        """Build the checkout aside and move it into place when it is complete."""
        tmp = WorkCopy(self.project.git, self.project.tmp / f"clone-{uuid.uuid4().hex[:12]}", self.project.cache.root)
        tmp.path.parent.mkdir(parents=True, exist_ok=True)
        with self.entry.lock(self._on_wait):
            self.entry.with_recovery(lambda: self._build(tmp, target, fresh))
            self._register(target)
        self.work.path.parent.mkdir(parents=True, exist_ok=True)
        self._make_room(state)
        rename(tmp.path, self.work.path)

    def _build(self, tmp: WorkCopy, target: Resolved, fresh: bool) -> None:
        if tmp.path.exists():  # second attempt after the cached repository was replaced
            discard_tree(tmp.path, self.project.tmp)
        self.entry.ensure_commit(self.spec.url, target, self.progress)
        self.entry.clone(self.spec.url, tmp.path)
        self._prepare_lfs(tmp, target)
        tmp.check_out(target, fresh=fresh, force=False, progress=self.progress)
        tmp.mark_managed(target)
        tmp.set_unprotected(False)

    def _apply_checkout(self, state: State, target: Resolved, fresh: bool) -> str:
        if state.url != self.spec.url:
            self.work.set_origin(self.spec.url)
        with self.entry.lock(self._on_wait):
            if self.entry.has_commit(target.sha):
                self._prepare_lfs(self.work, target)
            self._register(target)
        backup = self.work.check_out(target, fresh=fresh, force=self.options.force, progress=self.progress)
        self.work.mark_managed(target)
        if not state.unprotected:
            self.work.set_protection(True)
        same = state.head == target.sha
        message = f"restored {target.sha[:8]}" if same else f"updated {(state.head or '')[:8]} to {target.sha[:8]}"
        return message + (f", local commits saved in branch '{backup}'" if backup else "")

    def _import_commit(self, target: Resolved) -> None:
        with self.entry.lock(self._on_wait):

            def provide() -> None:
                self.entry.ensure_commit(self.spec.url, target, self.progress)
                source = f"refs/packsy/pins/{target.sha}"
                args = ["fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules"]
                self.work.run([*args, str(self.entry.repo), source])
                if target.ref.startswith("refs/tags/") and self.entry.ref_sha(target.ref):
                    self.work.run([*args, str(self.entry.repo), f"+{target.ref}:{target.ref}"])

            self.entry.with_recovery(provide)
            self._register(target)

    def _prepare_lfs(self, work: WorkCopy, target: Resolved) -> None:
        if not self.entry.uses_lfs(target.sha):
            return
        self.entry.fetch_lfs(self.spec.url, target.sha, self.progress)
        self.entry.share_lfs_objects(target.sha, work.path / ".git")
        work.install_lfs_filters()

    def _register(self, target: Resolved) -> None:
        assert self.registration is not None
        self.registration.add(self.entry.key, target.sha)

    def _make_room(self, state: State) -> None:
        """Remove what was inspected before; fails if something else appeared in the meantime."""
        if self.work.inspect() != state:
            raise PackageError("changed while packsy was running; try again")
        if state.kind is not Kind.MISSING:
            _remove(self.project, self.work, state)
