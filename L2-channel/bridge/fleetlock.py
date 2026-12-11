"""Advisory exclusive lock that works on POSIX and on Windows.

Why this file exists
--------------------
The pre-fix `reply_gate.py` did `import fcntl` at module top. That makes the
script unimportable and unrunnable on Windows, and it also means the gate's
concurrency claim could never be exercised on a developer machine. One lock
primitive, one place, testable everywhere.

Semantics
---------
* POSIX  : fcntl.flock(fd, LOCK_EX | LOCK_NB)
* Windows: msvcrt.locking(fd, LK_NBLCK, 1) over byte 0 of the lock file

Both are **advisory** and **per open file description**. A process that never
asks for the lock is not stopped by it. Every writer in this bridge asks.

Not provided on purpose
-----------------------
No re-entrancy, no shared/read mode, no lock over NFS. If the bridge directory
lives on NFS, flock is unreliable; the bridge is specified to live on local
disk, and `liveness.py` reports the filesystem if it cannot tell.
"""
from __future__ import annotations

import errno
import os
import time

try:  # POSIX
    import fcntl  # type: ignore
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore

try:  # Windows
    import msvcrt  # type: ignore
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore


class LockTimeout(RuntimeError):
    """Raised when the lock could not be taken inside the timeout."""


class LockUnavailable(RuntimeError):
    """Raised when the host has neither flock nor msvcrt (cannot be safe)."""


def _have_primitive() -> bool:
    return fcntl is not None or msvcrt is not None


class FileLock:
    """Exclusive lock on `path`, created if missing, mode 0600."""

    def __init__(self, path: str, timeout: float = 15.0, poll: float = 0.02):
        self.path = os.path.abspath(path)
        self.timeout = float(timeout)
        self.poll = float(poll)
        self._fd: int | None = None
        self._held = False

    # -- internals ---------------------------------------------------
    def _try_once(self) -> bool:
        fd = self._fd
        assert fd is not None
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except OSError as exc:
                if exc.errno in (errno.EACCES, errno.EAGAIN):
                    return False
                raise
        if msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                return False
        raise LockUnavailable("host has neither fcntl nor msvcrt; refusing to run unlocked")

    def acquire(self) -> "FileLock":
        if self._held:
            raise RuntimeError("lock already held by this object")
        if not _have_primitive():
            raise LockUnavailable("host has neither fcntl nor msvcrt; refusing to run unlocked")
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + self.timeout
        while True:
            if self._try_once():
                self._held = True
                return self
            if time.monotonic() >= deadline:
                os.close(self._fd)
                self._fd = None
                raise LockTimeout(f"could not lock {self.path} within {self.timeout}s")
            time.sleep(self.poll)

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            if self._held and fcntl is not None:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            elif self._held and msvcrt is not None:
                os.lseek(self._fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        finally:
            os.close(self._fd)
            self._fd = None
            self._held = False

    # -- context manager ---------------------------------------------
    def __enter__(self) -> "FileLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def locked(path: str, timeout: float = 15.0):
    return FileLock(path, timeout=timeout)
