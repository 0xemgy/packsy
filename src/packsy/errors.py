"""Exception hierarchy and process exit codes."""

from __future__ import annotations

EXIT_OK = 0
EXIT_FAILED = 1  # at least one package failed, or `check` found errors
EXIT_USAGE = 2  # invalid command line, manifest or lock file
EXIT_INTERNAL = 3  # unexpected error (a bug)
EXIT_INTERRUPTED = 130


class PacksyError(Exception):
    """Base of all expected errors. The message is shown to the user as is."""


class ConfigError(PacksyError):
    """Manifest, lock file, pattern or environment is invalid: nothing can be processed."""


class PackageError(PacksyError):
    """One package cannot be processed; other packages are unaffected."""


class Cancelled(PacksyError):
    """The run was interrupted by the user."""

    def __init__(self) -> None:
        super().__init__("cancelled")


class GitError(PackageError):
    def __init__(self, command: str, returncode: int, output: str) -> None:
        self.command = command
        self.returncode = returncode
        self.output = output
        super().__init__(f"git {command} failed ({returncode}): {_summarize(output)}")


def _summarize(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    important = [line for line in lines if line.lower().startswith(("fatal:", "error:"))]
    return " | ".join((important or lines)[-3:]) or "no output"
