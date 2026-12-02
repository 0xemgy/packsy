"""Execution status model and its two renderers (interactive terminal and static log)."""

from __future__ import annotations

import os
import shutil
import sys
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import ClassVar, TextIO

from packsy.git import Progress


class Status(Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    SKIPPED = "skipped"
    FAILED = "failed"

    @property
    def finished(self) -> bool:
        return self in (Status.DONE, Status.SKIPPED, Status.FAILED)


@dataclass
class Job:
    name: str
    status: Status = Status.QUEUED
    message: str = ""
    percent: int | None = None
    started: float = 0.0
    seconds: float = 0.0


@dataclass
class Board:
    """State of all jobs. Every change goes through this class; renderers only observe it."""

    names: list[str]
    renderer: Renderer
    jobs: dict[str, Job] = field(init=False)

    def __post_init__(self) -> None:
        self._lock = threading.RLock()
        self.started = time.monotonic()
        self.jobs = {name: Job(name) for name in self.names}

    def __enter__(self) -> Board:
        self.started = time.monotonic()
        self.renderer.begin(self)
        return self

    def __exit__(self, *_: object) -> None:
        self.renderer.end(self)

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def start(self, name: str) -> None:
        with self._lock:
            job = self.jobs[name]
            job.status, job.message, job.started = Status.RUNNING, "starting", time.monotonic()
            self.renderer.changed(self, job)

    def progress(self, name: str, progress: Progress) -> None:
        with self._lock:
            job = self.jobs[name]
            if job.status is Status.RUNNING:
                job.percent = progress.percent
                job.message = f"{progress.stage} {progress.detail}".strip()
                self.renderer.progressed(self, job, progress)

    def finish(self, name: str, status: Status, message: str) -> None:
        with self._lock:
            job = self.jobs[name]
            job.seconds = time.monotonic() - job.started if job.started else 0.0
            job.status, job.message, job.percent = status, message, None
            self.renderer.changed(self, job)

    def count(self, *statuses: Status) -> int:
        return sum(job.status in statuses for job in self.jobs.values())

    @property
    def finished(self) -> int:
        return sum(job.status.finished for job in self.jobs.values())


class Renderer:
    """Observer of a board. Calls are serialized by the board."""

    def begin(self, board: Board) -> None: ...

    def changed(self, board: Board, job: Job) -> None: ...

    def progressed(self, board: Board, job: Job, progress: Progress) -> None: ...

    def end(self, board: Board) -> None: ...

    def print(self, text: str = "") -> None: ...


# --- Static -----------------------------------------------------------------------------------------------------------


class StaticRenderer(Renderer):
    """Append-only log without any control characters, for CI systems and pipes."""

    _LABELS: ClassVar[dict[Status, str]] = {
        Status.RUNNING: "START",
        Status.DONE: "DONE ",
        Status.SKIPPED: "SKIP ",
        Status.FAILED: "FAIL ",
    }
    _STEP = 25  # report progress of a stage in steps of this many percent ...
    _MIN_SECONDS = 3.0  # ... but not more often than this

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self._lock = threading.Lock()
        self._reported: dict[str, tuple[str, int, float]] = {}

    def print(self, text: str = "") -> None:
        with self._lock:
            self._stream.write(_encodable(text, self._stream) + "\n")
            self._stream.flush()

    def changed(self, board: Board, job: Job) -> None:
        if job.status is Status.RUNNING:
            self._log(board, self._LABELS[job.status], job.name)
        else:
            message = " ".join(job.message.split())
            self._log(board, self._LABELS[job.status], f"{job.name}: {message} ({job.seconds:.1f}s)")

    def progressed(self, board: Board, job: Job, progress: Progress) -> None:
        step = (progress.percent or 0) // self._STEP * self._STEP
        stage, last_step, last_time = self._reported.get(job.name, ("", 0, 0.0))
        same_stage = stage == progress.stage
        if same_stage and (step == last_step or time.monotonic() - last_time < self._MIN_SECONDS):
            return
        self._reported[job.name] = (progress.stage, step, time.monotonic())
        percent = "" if progress.percent is None else f" {progress.percent}%"
        self._log(board, "RUN  ", f"{job.name}: {progress.stage}{percent}")

    def _log(self, board: Board, label: str, text: str) -> None:
        total = len(board.jobs)
        self.print(f"[{board.finished:>{len(str(total))}}/{total}] {label} {text}")


# --- Interactive ------------------------------------------------------------------------------------------------------


_JOB_BAR = 20
_TOTAL_BAR = 24


class InteractiveRenderer(Renderer):
    """Live table of all jobs, redrawn in place."""

    _INTERVAL = 0.1
    _COLORS: ClassVar[dict[Status, str]] = {
        Status.QUEUED: "90",
        Status.RUNNING: "36",
        Status.DONE: "32",
        Status.SKIPPED: "33",
        Status.FAILED: "31",
    }

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self._lock = threading.Lock()
        self._board: Board | None = None
        self._height = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        unicode = _can_encode("▕▏▎▍▌▋▊▉█✔✖⠋", stream)
        self._eighths = " ▏▎▍▌▋▊▉█" if unicode else None
        self._spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏" if unicode else "|/-\\"
        self._icons = {
            Status.QUEUED: "·" if unicode else ".",
            Status.DONE: "✔" if unicode else "+",
            Status.SKIPPED: "»" if unicode else ">",
            Status.FAILED: "✖" if unicode else "x",
        }

    def begin(self, board: Board) -> None:
        self._board = board
        self._stop.clear()
        self._stream.write("\x1b[?25l")
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def end(self, board: Board) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join()
        self._draw(final=True)
        with self._lock:
            self._height = 0
            self._board = None
            self._stream.write("\x1b[?25h")
            self._stream.flush()

    def print(self, text: str = "") -> None:
        with self._lock:
            self._stream.write(self._erase() + _encodable(text, self._stream) + "\n")
            self._height = 0
            self._stream.flush()

    def _loop(self) -> None:
        while not self._stop.wait(self._INTERVAL):
            self._draw()

    def _erase(self) -> str:
        return f"\x1b[{self._height}A\r\x1b[J" if self._height else ""

    def _draw(self, final: bool = False) -> None:
        board = self._board
        if board is None:
            return
        columns, rows = shutil.get_terminal_size((100, 30))
        with board.lock:
            lines = self._render(board, columns - 1, None if final else max(rows - 2, 4))
        with self._lock:
            self._stream.write(self._erase() + "".join(line + "\n" for line in lines))
            self._height = len(lines)
            self._stream.flush()

    def _render(self, board: Board, columns: int, max_lines: int | None) -> list[str]:
        jobs = list(board.jobs.values())
        hidden = 0
        if max_lines is not None and len(jobs) + 1 > max_lines:
            priority = [Status.RUNNING, Status.FAILED, Status.QUEUED, Status.SKIPPED, Status.DONE]
            keep = sorted(jobs, key=lambda j: priority.index(j.status))[: max_lines - 2]
            hidden = len(jobs) - len(keep)
            jobs = [job for job in jobs if job in keep]
        width = min(max((len(job.name) for job in jobs), default=0), max(columns // 2, 10))
        lines = [self._header(board, columns)]
        lines += [self._row(job, width, columns) for job in jobs]
        if hidden:
            lines.append(_clip(f"   ... {hidden} more", columns))
        return lines

    def _header(self, board: Board, columns: int) -> str:
        total, done = len(board.jobs), board.finished
        text = f" {done}/{total}   {format_duration(time.monotonic() - board.started)}"
        for status in (Status.RUNNING, Status.QUEUED, Status.SKIPPED, Status.FAILED):
            if count := board.count(status):
                text += f"   {count} {status.value}"
        return f"{self._bar(done * 100 // max(total, 1), _TOTAL_BAR)}{_clip(text, columns - _TOTAL_BAR - 2)}"

    def _row(self, job: Job, width: int, columns: int) -> str:
        seconds = job.seconds
        if job.status is Status.RUNNING:
            now = time.monotonic()
            icon, seconds = self._spinner[int(now * 10) % len(self._spinner)], now - job.started
        else:
            icon = self._icons[job.status]
        text = f"{job.name:<{width}}  {job.status.value:<7}  "
        if job.status is Status.RUNNING and job.percent is not None:
            text += f"{self._bar(job.percent, _JOB_BAR)} {job.percent:>3}%  "
        message = " ".join(job.message.split())
        if job.status is not Status.QUEUED:
            text += f"{seconds:5.1f}s  {message}"
        return f"\x1b[{self._COLORS[job.status]}m {icon} {_clip(text, columns - 3)}\x1b[0m"

    def _bar(self, percent: int, width: int) -> str:
        """A bar of `width` characters between two borders. From 13 characters on, every percent is visible."""
        percent = min(max(percent, 0), 100)
        if self._eighths is None:
            filled = percent * width // 100
            return f"[{'#' * filled}{'-' * (width - filled)}]"
        full, rest = divmod(percent * width * 8 // 100, 8)
        return f"▕{('█' * full + (self._eighths[rest] if rest else '')).ljust(width)}▏"


def format_duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, rest = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02}m {rest:02}s" if hours else f"{minutes}m {rest:02}s"


def _clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(width - 1, 0)] + "~"


def _can_encode(text: str, stream: TextIO) -> bool:
    try:
        text.encode(stream.encoding or "ascii")
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def _encodable(text: str, stream: TextIO) -> str:
    encoding = stream.encoding or "utf-8"
    return text.encode(encoding, "backslashreplace").decode(encoding)


def create_renderer(stream: TextIO, static: bool) -> InteractiveRenderer | StaticRenderer:
    return StaticRenderer(stream) if static or not supports_interaction(stream) else InteractiveRenderer(stream)


def supports_interaction(stream: TextIO) -> bool:
    if os.environ.get("CI") or os.environ.get("TERM") == "dumb" or not stream.isatty():
        return False
    return _enable_ansi_on_windows() if sys.platform == "win32" else True


def _enable_ansi_on_windows() -> bool:
    if sys.platform != "win32":
        return True
    import ctypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.GetStdHandle(-11)
    mode = ctypes.c_ulong()
    if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return False
    return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
