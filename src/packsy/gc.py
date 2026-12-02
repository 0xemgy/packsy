"""Garbage collection of project installations and of the shared cache."""

from __future__ import annotations

import logging
from pathlib import Path

from packsy.cache import Cache, CacheEntry, ProjectRegistration, read_registration
from packsy.errors import PackageError, PacksyError
from packsy.fsutil import discard_tree
from packsy.git import ProgressCallback
from packsy.installer import finalize, remove_package
from packsy.lockfile import load_lock
from packsy.manifest import load_manifest
from packsy.patterns import select
from packsy.progress import Status
from packsy.project import Outcome, Project, run_parallel

logger = logging.getLogger("packsy.gc")


def gc_project(project: Project, patterns: list[str], *, force: bool, dry_run: bool) -> dict[str, Outcome]:
    """Remove installed packages which are no longer in the manifest."""
    if dry_run:
        return _gc_project(project, patterns, force, dry_run)
    with project.lock():
        return _gc_project(project, patterns, force, dry_run)


def _gc_project(project: Project, patterns: list[str], force: bool, dry_run: bool) -> dict[str, Outcome]:
    manifest = load_manifest(project.root)
    lock = load_lock(project.root)
    orphans = {path: entry for path, entry in lock.items() if path not in manifest}
    names = select(orphans, patterns) if orphans else []

    def task(name: str, progress: ProgressCallback) -> Outcome:
        return remove_package(project, orphans[name], force=force, dry_run=dry_run)

    outcomes = run_parallel(project, names, task)
    if not dry_run and names:
        finalize(project, manifest, lock, outcomes, ProjectRegistration(project.cache.root, project.root))
    return outcomes


def gc_cache(project: Project, patterns: list[str], *, dry_run: bool) -> dict[str, Outcome]:
    """Remove cached revisions which no project uses."""
    entries = {entry.key: entry for entry in project.cache.entries()}
    names = select(entries, patterns) if entries else []

    def task(name: str, progress: ProgressCallback) -> Outcome:
        return _collect(project.cache, entries[name], dry_run)

    return run_parallel(project, names, task)


def used_revisions(cache: Cache) -> dict[str, set[str]]:
    """Revisions in use by any registered project: what it has installed plus what its lock file refers to."""
    used: dict[str, set[str]] = {}
    for path in sorted((cache.root / ".projects").glob("*.json")):
        project_root, entries = read_registration(path)
        if not project_root.exists() and _volume_available(project_root):
            logger.info("project %s does not exist anymore", project_root)
            continue
        for key, shas in entries.items():
            used.setdefault(key, set()).update(shas)
        try:
            for package in load_lock(project_root).values():
                used.setdefault(cache.entry(package.spec.url).key, set()).add(package.resolved.sha)
        except (PacksyError, OSError) as e:
            logger.warning("cannot read the lock file of %s, keeping its registered revisions: %s", project_root, e)
    return used


def _volume_available(path: Path) -> bool:
    """A missing project on an unplugged drive or an offline share must not count as deleted."""
    return Path(path.anchor).exists()


def _collect(cache: Cache, entry: CacheEntry, dry_run: bool) -> Outcome:
    with entry.try_lock() as acquired:
        if not acquired:
            return Outcome(Status.SKIPPED, "in use by another process")
        # Read under the lock: projects register revisions while holding it.
        used = used_revisions(cache).get(entry.key)
        unused = [sha for sha in entry.snapshots() if sha not in (used or set())]
        if used is None:
            return _remove_repository(entry, unused, dry_run)
        stale_pins = [sha for sha in entry.pinned() if sha not in used]
        if not unused and not stale_pins:
            return Outcome(Status.DONE, "in use")
        text = ", ".join(sha[:8] for sha in unused) or "unused pins"
        if dry_run:
            return Outcome(Status.DONE, f"would remove {text}")
        busy = _discard_all(entry, unused)
        for sha in stale_pins:
            entry.unpin(sha)
        if busy:
            return Outcome(Status.SKIPPED, f"in use by another process: {', '.join(sha[:8] for sha in busy)}")
        return Outcome(Status.DONE, f"removed {text}")


def _remove_repository(entry: CacheEntry, snapshots: list[str], dry_run: bool) -> Outcome:
    if dry_run:
        return Outcome(Status.DONE, f"would remove repository and {len(snapshots)} snapshot(s)")
    busy = _discard_all(entry, snapshots)
    if busy:
        return Outcome(Status.SKIPPED, f"in use by another process: {', '.join(sha[:8] for sha in busy)}")
    discard_tree(entry.repo, entry.dir)
    for directory in [entry.dir, *entry.dir.parents]:
        if directory == entry.cache_root or any(directory.iterdir()):
            break
        directory.rmdir()
    return Outcome(Status.DONE, f"removed repository and {len(snapshots)} snapshot(s)")


def _discard_all(entry: CacheEntry, snapshots: list[str]) -> list[str]:
    """Returns the snapshots which could not be removed because they are in use."""
    busy = []
    for sha in snapshots:
        try:
            entry.discard_snapshot(sha)
        except PackageError as e:
            logger.info("%s", e)
            busy.append(sha)
    return busy
