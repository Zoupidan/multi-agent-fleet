"""Durable byte-level file helpers. stdlib only.

Everything the bridge must not lose goes through here:

* `atomic_write` : tmp -> fsync -> os.replace -> fsync(dir). A crash leaves the
  old content, never a half-written file.
* `append_jsonl` : one whole `json.dumps(...) + "\n"` written with a single
  `os.write`, then optionally fsynced. `O_APPEND` guarantees the offset is the
  end of file, but it does **not** make a multi-process append transactional --
  callers that share a file must hold `fleetlock.locked(...)`.
* `read_jsonl`   : tolerant of a torn final line (crash mid-append), and never
  raises on one bad line.

Torn lines are a real event: 2026-11-26 lost a batch when the VM rebooted.
"""
from __future__ import annotations

import json
import os
import time


def _fsync_dir(path: str) -> None:
    if not hasattr(os, "O_DIRECTORY"):  # Windows has no directory fsync
        return
    try:
        fd = os.open(path, os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write(path: str, data: bytes, *, mode: int = 0o600) -> None:
    path = os.path.abspath(path)
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    try:
        os.chmod(path, mode)
    except OSError:
        pass
    _fsync_dir(parent)


def atomic_write_text(path: str, text: str, *, mode: int = 0o600) -> None:
    atomic_write(path, text.encode("utf-8"), mode=mode)


def atomic_write_json(path: str, obj, *, mode: int = 0o600) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n", mode=mode)


def read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def read_text(path: str, default: str = "") -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return default


def append_jsonl(path: str, obj: dict, *, fsync: bool = True) -> int:
    """Append one line; returns bytes written. Callers sharing a file must lock."""
    path = os.path.abspath(path)
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    blob = line.encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, blob)
        if fsync:
            os.fsync(fd)
    finally:
        os.close(fd)
    return len(blob)


def read_jsonl(path: str) -> list[dict]:
    out: list[dict] = []
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError:
        return out
    for chunk in raw.split(b"\n"):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            obj = json.loads(chunk.decode("utf-8"))
        except ValueError:
            continue  # torn or foreign line: ignore, never abort the scan
        if isinstance(obj, dict):
            out.append(obj)
    return out


def mtime(path: str) -> float | None:
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def age_seconds(path: str, now: float | None = None) -> float | None:
    stamp = mtime(path)
    if stamp is None:
        return None
    return (now if now is not None else time.time()) - stamp
