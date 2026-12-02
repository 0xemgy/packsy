"""Project context and parallel execution shared by all commands."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from packsy.cache import Cache
from packsy.errors import Cancelled, PackageError, PacksyError
from packsy.fsutil import FileLock, is_link, remove_tree
from packsy.git import Git, ProgressCallback
from packsy.model import LockedPackage
from packsy.progress import Board, InteractiveRenderer, StaticRenderer, Status
from packsy.workcopy import WorkCopy

logger = logging.getLogger("packsy.project")


@dataclass(frozen=True)
class Outcome:
    status: Status
    message: str
    locked: LockedPackage | None = None  # new lock entry, if the package is in this state now
    removed: bool = False


@dataclass
class Project:
    root: Path
    git: Git
    cache: Cache
    ui: InteractiveRenderer | StaticRenderer
    jobs: int = 4
    warnings: list[str] = field(default_factory=list)

    @property
    def tmp(self) -> Path:
        """Scratch space on the project's volume, so that finished checkouts can be renamed into place."""
        return self.root / ".packsy" / "tmp"

    def work_copy(self, package: str) -> WorkCopy:
        return WorkCopy(self.git, self.root.joinpath(*package.split("/")), self.cache.root)

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Only one packsy process modifies a project at a time."""
        directory = self.root / ".packsy"
        if is_link(directory):
            raise PackageError(f"'{directory}' is a link; refusing to follow it")
        with FileLock(
            directory / "lock", self.git.cancel, lambda: self.ui.print("waiting for another packsy process ...")
        ):
            if is_link(self.tmp):
                raise PackageError(f"'{self.tmp}' is a link; refusing to follow it")
            if self.tmp.is_dir():
                remove_tree(self.tmp)  # remains of an interrupted run
            yield


Task = Callable[[str, ProgressCallback], Outcome]


def run_parallel(project: Project, names: list[str], task: Task) -> dict[str, Outcome]:
    """Run a task for every package. A failure affects only its own package. Results are ordered by name."""
    outcomes: dict[str, Outcome] = {}
    mutex = threading.Lock()

    def job(name: str) -> None:
        if project.git.cancel.is_set():
            outcome = Outcome(Status.FAILED, "cancelled")
        else:
            board.start(name)
            outcome = _guard(lambda: task(name, lambda p: board.progress(name, p)), name)
        with mutex:
            outcomes[name] = outcome
        board.finish(name, outcome.status, outcome.message)

    with Board(sorted(names), project.ui) as board, ThreadPoolExecutor(max_workers=max(project.jobs, 1)) as pool:
        futures = [pool.submit(job, name) for name in sorted(names)]
        try:
            while wait(futures, timeout=0.2).not_done:  # a wait without timeout ignores Ctrl+C on Windows
                pass
        except KeyboardInterrupt:
            project.git.terminate_all()
            wait(futures)
    for future in futures:
        future.result()
    return dict(sorted(outcomes.items()))


def _guard(action: Callable[[], Outcome], name: str) -> Outcome:
    try:
        return action()
    except (PacksyError, OSError) as e:
        if not isinstance(e, Cancelled):
            logger.info("%s failed", name, exc_info=True)
        return Outcome(Status.FAILED, str(e))
    except Exception as e:
        logger.exception("internal error while processing %s", name)
        return Outcome(Status.FAILED, f"internal error: {type(e).__name__}: {e} (see log file)")
