"""The only place that starts Git processes."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from packsy.errors import Cancelled, ConfigError, GitError
from packsy.urls import redact

logger = logging.getLogger("packsy.git")


@dataclass(frozen=True)
class Progress:
    stage: str
    percent: int | None = None
    detail: str = ""


ProgressCallback = Callable[[Progress], None]

_PROGRESS = re.compile(r"^(?:remote: )?(?P<stage>[A-Z][\w ]+):\s+(?P<percent>\d+)% \([^)]*\)(?:, (?P<detail>.*?))?$")
_STAGES = {
    "Receiving objects": "downloading",
    "Resolving deltas": "resolving",
    "Updating files": "writing files",
    "Filtering content": "writing LFS files",
    "Downloading LFS objects": "downloading LFS",
}
_PERMANENT_ERRORS = (
    "not found",
    "does not exist",
    "does not appear to be a git repository",
    "authentication failed",
    "permission denied",
    "could not read username",
    "couldn't find remote ref",
    "host key verification failed",
    "not our ref",
)
# Variables which would redirect Git to another repository, e.g. when packsy is started by a Git hook.
_SCRUBBED_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
)
_BASE_CONFIG = (
    "core.longpaths=true",
    "gc.auto=0",
    "maintenance.auto=false",
    "advice.detachedHead=false",
    "http.lowSpeedLimit=1000",
    "http.lowSpeedTime=60",
)
LFS_CONFIG = (
    "filter.lfs.clean=git-lfs clean -- %f",
    "filter.lfs.smudge=git-lfs smudge -- %f",
    "filter.lfs.process=git-lfs filter-process",
    "filter.lfs.required=true",
)


class Git:
    """Runs Git commands; safe to use from several threads."""

    def __init__(self, cancel: threading.Event | None = None, *, batch_ssh: bool = False) -> None:
        self.cancel = cancel or threading.Event()
        self._processes: set[subprocess.Popen[bytes]] = set()
        self._lock = threading.Lock()
        self._env = {k: v for k, v in os.environ.items() if k.upper() not in _SCRUBBED_ENV}
        self._env.update(LC_ALL="C", GIT_TERMINAL_PROMPT="0", GIT_LFS_SKIP_SMUDGE="0", GIT_LFS_FORCE_PROGRESS="1")
        if batch_ssh and not ({"GIT_SSH", "GIT_SSH_COMMAND"} & self._env.keys()) and not self._has_ssh_command():
            self._env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"

    def _has_ssh_command(self) -> bool:
        return bool(self.run(["config", "--get", "core.sshCommand"], ok=(0, 1)).strip())

    def run(
        self,
        args: list[str],
        *,
        repo: Path | None = None,
        git_dir: Path | None = None,
        work_tree: Path | None = None,
        index: Path | None = None,
        config: tuple[str, ...] = (),
        ok: tuple[int, ...] = (0,),
        progress: ProgressCallback | None = None,
        stdin: str | None = None,
    ) -> str:
        """Run Git and return its output.

        `repo` is a directory with its own `.git`. Passing the directory explicitly prevents Git from silently
        operating on an enclosing repository (usually the user's project).
        """
        if repo is not None:
            git_dir, work_tree = repo / ".git", repo
        cmd = ["git"]
        for item in (*_BASE_CONFIG, *config):
            cmd += ["-c", item]
        # Relative to the working directory, because Git limits the length of these options on Windows.
        cwd = work_tree or git_dir
        if git_dir is not None and cwd is not None:
            cmd.append(f"--git-dir={os.path.relpath(git_dir, cwd)}")
        if work_tree is not None:
            cmd.append("--work-tree=.")
        cmd += args
        env = self._env if index is None else {**self._env, "GIT_INDEX_FILE": str(index)}
        return self._execute(cmd, args[0], cwd, env, ok, progress, stdin)

    def retry_network(self, action: Callable[[], str]) -> str:
        """Repeat an action on transient network problems."""
        for delay in (1, 3):
            try:
                return action()
            except GitError as e:
                if any(text in e.output.lower() for text in _PERMANENT_ERRORS):
                    raise
                logger.warning("%s; retrying in %ds", e, delay)
                if self.cancel.wait(delay):
                    raise Cancelled from e
        return action()

    def terminate_all(self) -> None:
        self.cancel.set()
        with self._lock:
            for process in self._processes:
                process.kill()

    def _execute(
        self,
        cmd: list[str],
        name: str,
        cwd: Path | None,
        env: dict[str, str],
        ok: tuple[int, ...],
        progress: ProgressCallback | None,
        stdin: str | None,
    ) -> str:
        if self.cancel.is_set():
            raise Cancelled
        started = time.perf_counter()
        try:
            process = subprocess.Popen(
                cmd,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT if progress else subprocess.PIPE,
            )
        except FileNotFoundError as e:
            if cwd is not None and not cwd.exists():
                raise GitError(name, -1, f"fatal: directory {cwd} does not exist") from e
            raise ConfigError("git was not found on PATH") from e
        with self._lock:
            self._processes.add(process)
        try:
            if progress:
                out, err = self._pump(process, progress), ""
            else:
                raw_out, raw_err = process.communicate(None if stdin is None else os.fsencode(stdin))
                out, err = _decode(raw_out), _decode(raw_err)
            returncode = process.wait()
        except BaseException:
            process.kill()
            process.wait()
            raise
        finally:
            with self._lock:
                self._processes.discard(process)
        logger.debug(
            "git",
            extra={
                "command": redact(subprocess.list2cmdline(cmd)),
                "returncode": returncode,
                "seconds": round(time.perf_counter() - started, 3),
            },
        )
        if returncode not in ok:
            if self.cancel.is_set():
                raise Cancelled
            raise GitError(name, returncode, redact((err.strip() or out.strip()) if not progress else out))
        return out

    @staticmethod
    def _pump(process: subprocess.Popen[bytes], progress: ProgressCallback) -> str:
        """Report progress lines (terminated by CR) and return the remaining output."""
        assert process.stdout is not None
        lines: list[str] = []
        buffer = b""
        while chunk := os.read(process.stdout.fileno(), 65536):
            *complete, buffer = re.split(rb"[\r\n]", buffer + chunk)
            for raw in complete:
                _handle_line(_decode(raw).strip(), lines, progress)
        _handle_line(_decode(buffer).strip(), lines, progress)
        process.stdout.close()
        return "\n".join(lines)


def _handle_line(line: str, lines: list[str], progress: ProgressCallback) -> None:
    match = _PROGRESS.match(line)
    if not match:
        if line:
            lines.append(line)
    elif match["stage"] in _STAGES:
        detail = (match["detail"] or "").removesuffix("done.").strip().rstrip(",.")
        progress(Progress(_STAGES[match["stage"]], int(match["percent"]), detail))


def _decode(data: bytes) -> str:
    return os.fsdecode(data) if sys.platform != "win32" else data.decode("utf-8", "surrogateescape")
