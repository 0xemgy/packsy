"""Filesystem primitives: links, atomic writes, inter-process locks and write protection.

Nothing in this module ever follows a symbolic link or a Windows junction.
"""

from __future__ import annotations

import os
import stat
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from types import TracebackType

from packsy.errors import Cancelled, PackageError

_REPARSE_TAG_SYMLINK = 0xA000000C
_REPARSE_TAG_MOUNT_POINT = 0xA0000003  # junction
_ERROR_PRIVILEGE_NOT_HELD = 1314


# --- Links ----------------------------------------------------------------------------------------------------------


def is_link(path: Path) -> bool:
    """True for symbolic links and Windows junctions, dangling or not."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    return getattr(info, "st_reparse_tag", 0) in (_REPARSE_TAG_SYMLINK, _REPARSE_TAG_MOUNT_POINT)


def link_target(path: Path) -> Path:
    target = os.readlink(path)
    if target.startswith("\\\\?\\"):
        target = target[4:]
    return Path(os.path.abspath(os.path.join(path.parent, target)))


def is_within(path: Path, root: Path) -> bool:
    """Purely lexical containment test (links are not resolved)."""
    child = os.path.normcase(os.path.abspath(path))
    parent = os.path.normcase(os.path.abspath(root))
    return child.startswith(parent.rstrip(os.sep) + os.sep)


def same_path(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def create_dir_link(link: Path, target: Path) -> None:
    """Create a directory link; falls back to a junction on Windows without symlink privilege."""
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError as e:
        if sys.platform != "win32" or e.winerror != _ERROR_PRIVILEGE_NOT_HELD:
            raise
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


def ensure_real_parents(root: Path, path: Path) -> None:
    """Reject paths which would leave `root` through a link in one of their parent directories."""
    current = root
    for part in path.relative_to(root).parts[:-1]:
        current = current / part
        if is_link(current):
            raise PackageError(f"parent directory '{current}' is a link; refusing to follow it")
        if current.exists() and not current.is_dir():
            raise PackageError(f"parent '{current}' is not a directory")


# --- Renaming, writing and deleting ----------------------------------------------------------------------------------


def _with_retry(action: Callable[[], None]) -> None:
    """Retry on Windows sharing violations caused by virus scanners and indexers."""
    attempts = 6 if sys.platform == "win32" else 1
    for attempt in range(attempts):
        try:
            return action()
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05 * 2**attempt)


def rename(src: Path, dst: Path) -> None:
    _with_retry(lambda: os.rename(src, dst))


def replace(src: Path, dst: Path) -> None:
    _with_retry(lambda: os.replace(src, dst))


def write_atomic(path: Path, text: str) -> None:
    """Replace `path` completely or not at all. Line endings are written unchanged."""
    if is_link(path):
        raise PackageError(f"'{path}' is a link; refusing to replace it")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:12]}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def remove_tree(path: Path) -> None:
    """Delete a directory tree; links inside are removed but never followed."""
    if is_link(path):
        os.unlink(path)
        return
    if sys.platform != "win32":
        os.chmod(path, stat.S_IRWXU)
    with os.scandir(path) as entries:
        children = list(entries)
    for entry in children:
        child = Path(entry.path)
        if entry.is_dir(follow_symlinks=False) and not is_link(child):
            remove_tree(child)
        else:
            _remove_file(child)
    _with_retry(lambda: os.rmdir(path))


def _remove_file(path: Path) -> None:
    try:
        os.unlink(path)
    except PermissionError:
        if not is_link(path):
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)  # Windows cannot delete read-only files
        _with_retry(lambda: os.unlink(path))


def discard_tree(path: Path, trash_dir: Path) -> None:
    """Make `path` disappear atomically, then delete it.

    The rename fails as a whole if another process uses a file inside (Windows), so a tree is never left half deleted.
    """
    trash_dir.mkdir(parents=True, exist_ok=True)
    trash = trash_dir / f".trash-{uuid.uuid4().hex[:12]}"
    try:
        rename(path, trash)
    except PermissionError as e:
        raise PackageError(f"'{path}' is in use by another process") from e
    remove_tree(trash)


# --- Write protection ------------------------------------------------------------------------------------------------


def iter_files(root: Path, prefix: str = "") -> Iterator[tuple[str, Path]]:
    """Yield (relative POSIX path, path) of regular files, skipping links and Git metadata."""
    with os.scandir(root) as entries:
        children = sorted(entries, key=lambda e: e.name)
    for entry in children:
        path = Path(entry.path)
        if is_link(path) or entry.name == ".git":
            continue
        if entry.is_dir(follow_symlinks=False):
            yield from iter_files(path, f"{prefix}{entry.name}/")
        elif entry.is_file(follow_symlinks=False):
            yield f"{prefix}{entry.name}", path


def is_writable(path: Path) -> bool:
    return bool(path.lstat().st_mode & stat.S_IWUSR)


def set_read_only(path: Path, read_only: bool) -> None:
    """Toggle the write bits of a file. Directories stay writable so that Git can replace files."""
    mode = stat.S_IMODE(path.lstat().st_mode)
    new = mode & ~0o222 if read_only else mode | stat.S_IWUSR
    if new != mode:
        os.chmod(path, new)


# --- Inter-process lock ----------------------------------------------------------------------------------------------


class FileLock:
    """Exclusive advisory lock between threads and processes. The OS releases it if the owner dies."""

    def __init__(
        self, path: Path, cancel: threading.Event | None = None, on_wait: Callable[[], None] | None = None
    ) -> None:
        self._path = path
        self._cancel = cancel
        self._on_wait = on_wait
        self._fd: int | None = None

    def try_acquire(self) -> bool:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o666)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            os.close(fd)
            return False
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd
        return True

    def acquire(self) -> None:
        waiting = False
        while not self.try_acquire():
            if not waiting and self._on_wait:
                self._on_wait()
            waiting = True
            if self._cancel and self._cancel.is_set():
                raise Cancelled
            time.sleep(0.1)

    def release(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        if sys.platform == "win32":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        os.close(fd)

    def __enter__(self) -> FileLock:
        self.acquire()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.release()
