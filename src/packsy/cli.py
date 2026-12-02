"""Command line interface."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from packsy import __version__
from packsy.cache import Cache, default_cache_root
from packsy.check import Severity, check
from packsy.dependencies import check_dependencies
from packsy.errors import (
    EXIT_FAILED,
    EXIT_INTERNAL,
    EXIT_INTERRUPTED,
    EXIT_OK,
    EXIT_USAGE,
    Cancelled,
    ConfigError,
    PacksyError,
)
from packsy.gc import gc_cache, gc_project
from packsy.git import Git
from packsy.installer import Options, synchronize
from packsy.lockfile import load_lock
from packsy.manifest import load_manifest
from packsy.patterns import select
from packsy.progress import InteractiveRenderer, StaticRenderer, Status, create_renderer, format_duration
from packsy.project import Outcome, Project
from packsy.protection import set_unprotected

DEFAULT_JOBS = 4
_KEPT_LOGS = 20
logger = logging.getLogger("packsy")

_PATTERN_HELP = "package path, directory or name; wildcards allowed, quote them in Unix shells (default: all)"


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-v", "--verbose", action="count", default=0, help="more output (-vv: every Git command)")
    common.add_argument("--static", action="store_true", help="plain log lines, default without a terminal and in CI")
    common.add_argument("-j", "--jobs", type=_positive, default=DEFAULT_JOBS, help="parallel jobs (default: 4)")

    parser = argparse.ArgumentParser(prog="packsy", description="Git package manager for embedded software projects")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    def add(name: str, text: str, *, nargs: str = "*") -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=text, description=text, parents=[common])
        sub.add_argument("patterns", nargs=nargs, metavar="pattern", help=_PATTERN_HELP)
        return sub

    def add_changes(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--force", action="store_true", help="discard uncommitted changes in packages")
        sub.add_argument("-n", "--dry-run", action="store_true", help="only show what would be done")

    install = add("install", "install packages as recorded in the lock file")
    add_changes(install)
    install.add_argument("--locked", action="store_true", help="fail if the lock file does not match the manifest")
    add_changes(add("update", "update packages to the newest revision of their reference"))
    check_parser = add("check", "verify manifest, lock file, installed packages and dependencies")
    check_parser.add_argument("--remote", action="store_true", help="also report outdated packages (needs the network)")
    gc_parser = add("gc", "remove packages which are no longer in the manifest")
    add_changes(gc_parser)
    gc_parser.add_argument("--cache", action="store_true", help="remove unused revisions from the shared cache instead")
    add("unprotect", "make packages writable for development", nargs="+")
    add("protect", "make unprotected packages read-only again", nargs="+")
    return parser


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cancel = threading.Event()
    ui = create_renderer(sys.stdout, args.static)
    handlers: list[logging.Handler] = []
    try:
        cache_root = default_cache_root()
        handlers = _setup_logging(cache_root, args.verbose, ui)
        logger.info("packsy %s %s", __version__, args.command)
        static = isinstance(ui, StaticRenderer)
        git = Git(cancel, batch_ssh=static)
        project = Project(Path.cwd(), git, Cache(cache_root, git), ui, args.jobs)
        code = _run(args, project)
        return EXIT_INTERRUPTED if cancel.is_set() else code
    except (KeyboardInterrupt, Cancelled):
        _error("interrupted")
        return EXIT_INTERRUPTED
    except ConfigError as e:
        _error(str(e))
        return EXIT_USAGE
    except (PacksyError, OSError) as e:
        logger.debug("failed", exc_info=True)
        _error(str(e))
        return EXIT_FAILED
    except Exception as e:
        logger.exception("internal error")
        _error(f"internal error: {type(e).__name__}: {e}")
        return EXIT_INTERNAL
    finally:
        for handler in handlers:
            logger.removeHandler(handler)
            handler.close()


def _error(message: str) -> None:
    print(f"packsy: error: {message}", file=sys.stderr, flush=True)


def _run(args: argparse.Namespace, project: Project) -> int:
    started = time.monotonic()
    if args.command == "check":
        return _run_check(args, project, started)
    if args.command in ("install", "update"):
        options = Options(
            args.patterns,
            update=args.command == "update",
            force=args.force,
            dry_run=args.dry_run,
            locked=getattr(args, "locked", False),
        )
        outcomes = synchronize(project, options)
    elif args.command == "gc" and args.cache:
        outcomes = gc_cache(project, args.patterns, dry_run=args.dry_run)
    elif args.command == "gc":
        outcomes = gc_project(project, args.patterns, force=args.force, dry_run=args.dry_run)
    else:
        outcomes = set_unprotected(project, args.patterns, unprotected=args.command == "unprotect")
    _summarize(project, outcomes, time.monotonic() - started)
    if args.command in ("install", "update") and not args.dry_run:
        _hints(args, project)
    return EXIT_FAILED if any(o.status is Status.FAILED for o in outcomes.values()) else EXIT_OK


def _summarize(project: Project, outcomes: dict[str, Outcome], seconds: float) -> None:
    ui = project.ui
    for status in (Status.SKIPPED, Status.FAILED):
        for name, outcome in outcomes.items():
            if outcome.status is status:
                ui.print(f"{status.value}: {name}: {outcome.message}")
                if status is Status.FAILED and os.environ.get("GITHUB_ACTIONS"):
                    message = outcome.message.replace("%", "%25").replace("\n", "%0A")
                    ui.print(f"::error file=packsy.toml::{name}: {message}")
    counts = {s: sum(o.status is s for o in outcomes.values()) for s in (Status.DONE, Status.SKIPPED, Status.FAILED)}
    ui.print(
        f"{len(outcomes)} package(s): {counts[Status.DONE]} done, {counts[Status.SKIPPED]} skipped, "
        f"{counts[Status.FAILED]} failed in {format_duration(seconds)}"
    )


def _hints(args: argparse.Namespace, project: Project) -> None:
    """Show dependency problems and orphans after an installation. They do not influence the exit code."""
    manifest = load_manifest(project.root)
    for problem in check_dependencies(project.root, manifest, select(manifest, [])):
        project.ui.print(f"warning: {problem.package}: {problem.message}")
    for path in sorted(load_lock(project.root).keys() - manifest.keys()):
        if args.command == "install":
            project.ui.print(f"warning: {path}: is not in packsy.toml anymore; run 'packsy gc' to remove it")


def _run_check(args: argparse.Namespace, project: Project, started: float) -> int:
    issues = check(project, args.patterns, remote=args.remote)
    for issue in issues:
        project.ui.print(str(issue))
        if os.environ.get("GITHUB_ACTIONS"):
            project.ui.print(issue.github_annotation())
    errors = sum(issue.severity is Severity.ERROR for issue in issues)
    result = f"{errors} error(s), {len(issues) - errors} warning(s)" if issues else "everything is consistent"
    project.ui.print(f"{result}, checked in {format_duration(time.monotonic() - started)}")
    return EXIT_FAILED if errors else EXIT_OK


# --- Logging ----------------------------------------------------------------------------------------------------------


class _JsonFormatter(logging.Formatter):
    """One JSON object per line."""

    _FIELDS = ("command", "returncode", "seconds")

    def format(self, record: logging.LogRecord) -> str:
        data: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "thread": record.threadName,
            "message": record.getMessage(),
        }
        data.update({key: getattr(record, key) for key in self._FIELDS if hasattr(record, key)})
        if record.exc_info:
            data["exception"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False)


class _ConsoleHandler(logging.Handler):
    """Prints through the renderer, so that log lines never destroy the live display."""

    def __init__(self, level: int, ui: InteractiveRenderer | StaticRenderer) -> None:
        super().__init__(level)
        self._ui = ui

    def emit(self, record: logging.LogRecord) -> None:
        text = f"{record.levelname.lower()}: {record.getMessage()}"
        if hasattr(record, "command"):
            text += f": {record.command} -> {getattr(record, 'returncode', '?')}"
        self._ui.print(text)


def _setup_logging(cache_root: Path, verbosity: int, ui: InteractiveRenderer | StaticRenderer) -> list[logging.Handler]:
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    console = _ConsoleHandler([logging.WARNING, logging.INFO, logging.DEBUG][min(verbosity, 2)], ui)
    handlers: list[logging.Handler] = [console]
    directory = cache_root / "logs"
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ConfigError(f"cannot create the cache directory {cache_root}: {e}") from e
    for old in sorted(directory.glob("packsy-*.jsonl"))[: -_KEPT_LOGS + 1]:
        try:
            old.unlink()
        except OSError:  # still written by another process
            continue
    name = f"packsy-{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}.jsonl"
    file = logging.FileHandler(directory / name, encoding="utf-8", errors="backslashreplace")
    file.setFormatter(_JsonFormatter())
    handlers.append(file)
    for handler in handlers:
        logger.addHandler(handler)
    return handlers
