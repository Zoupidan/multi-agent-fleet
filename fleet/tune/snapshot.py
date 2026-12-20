"""只读快照：从远端拉取站立文件与 ``memory/**/*.md``，原子落盘并写 manifest。

快照目录结构（默认只落在 gitignore 的 ``state/memory/snapshots/<UTC时间戳>/``）::

    manifest.json
    standing/MEMORY.md, AGENTS.md, ...
    notes/memory/YYYY-MM-DD.md, notes/memory/people/INDEX.md, ...

manifest 的每个文件记录 ``path``（远端相对路径）、``local``（本地相对路径）、
``size``、``modified``、``source``。内容私密，不应提交/分享快照目录。
本模块对远端只调用 ``stat`` / ``list_dir`` / ``read_bytes``，绝不写入远端。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Mapping

from ..config import normalize_account
from ._common import (
    atomic_write_bytes,
    atomic_write_text,
    is_not_found,
    iso_utc,
    resolve_state,
    safe_local_path,
    safe_relpath,
    utc_now,
    utc_stamp,
)
from ._text import redact_evidence
from .memory_policy import STANDING_FILES

__all__ = [
    "STANDING_FILES",
    "collect_snapshot",
    "load_snapshot",
    "load_dir",
    "latest_snapshot",
    "snapshot_root",
]

SNAPSHOT_VERSION = 1
_MAX_DEPTH = 8
_MAX_FILES = 5000
_SAFE_SEGMENT_RE = re.compile(r'[\x00-\x1f<>:"|?*\\/]')
_RESERVED_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def _valid_segment(name: Any) -> bool:
    """远端单段文件名合法性：防止 ``../``、绝对路径、Windows 非法名等。"""
    if not isinstance(name, str) or not name or name in (".", ".."):
        return False
    if len(name) > 200 or _SAFE_SEGMENT_RE.search(name):
        return False
    if name.endswith(".") or name.endswith(" "):
        return False
    if name.split(".")[0].lower() in _RESERVED_NAMES:
        return False
    return True


def _modified_from(mapping: Any, *keys: str) -> Any:
    if not isinstance(mapping, Mapping):
        return None
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _entry_type(entry: Mapping[str, Any]) -> str:
    raw = entry.get("type", entry.get("kind", ""))
    value = str(raw or "").strip().lower()
    if value in ("directory", "dir", "folder"):
        return "directory"
    if value in ("file", "regular", "regular_file"):
        return "file"
    return value


async def collect_snapshot(
    client: Any,
    out_dir: Path | str,
    account: str | None = "main",
    *,
    now: Any = None,
) -> dict[str, Any]:
    """只读采集一份快照并返回 manifest（同时写入 ``out_dir/manifest.json``）。

    - 站立文件逐个 ``stat``；不存在记入 ``missing``；存在则 ``read_bytes`` 全文落盘；
    - ``memory/`` 递归 ``list_dir``（深度上限 8、文件数上限 5000），只取 ``*.md``；
    - 远端非法文件名记录到 ``skipped``，不会写到本地目录之外；
    - 非“文件不存在”的读取错误记录到 ``errors`` 并继续（manifest 仍写出，调用方可据此判断）；
    - fake client 只需实现异步 ``stat``/``list_dir``/``read_bytes``。
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    moment = utc_now(now)
    created_at = iso_utc(moment)
    name = normalize_account(account)
    files: list[dict[str, Any]] = []
    missing: list[str] = []
    skipped: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []

    def record_error(path: str, exc: BaseException) -> None:
        errors.append(
            {
                "path": path,
                "error": type(exc).__name__,
                "message": redact_evidence(str(exc), 160),
            }
        )

    # ---- 站立文件
    for filename in STANDING_FILES:
        if not _valid_segment(filename):  # pragma: no cover - 常量本身安全
            continue
        try:
            info = await client.stat(filename)
        except Exception as exc:  # noqa: BLE001 - 区分 not-found 与其他错误
            if is_not_found(exc):
                missing.append(filename)
            else:
                record_error(filename, exc)
            continue
        if info is None:
            missing.append(filename)
            continue
        if isinstance(info, Mapping):
            kind = str(info.get("kind") or info.get("type") or "").strip().lower()
            if kind in ("missing", "not_found") or info.get("exists") is False:
                missing.append(filename)
                continue
        try:
            data = await client.read_bytes(filename)
        except Exception as exc:  # noqa: BLE001
            if is_not_found(exc):
                missing.append(filename)
            else:
                record_error(filename, exc)
            continue
        if isinstance(data, str):  # 容错：read_bytes 理论上返回 bytes
            data = data.encode("utf-8")
        data = bytes(data)
        local_rel = f"standing/{filename}"
        try:
            target = safe_local_path(out, local_rel)
            atomic_write_bytes(target, data)
        except (ValueError, OSError) as exc:
            record_error(filename, exc)
            continue
        files.append(
            {
                "path": filename,
                "local": local_rel,
                "size": len(data),
                "modified": _modified_from(info, "modified_ms", "modified", "modifiedAt", "mtime"),
                "source": "remote",
            }
        )

    # ---- memory/**/*.md
    state = {"count": 0}

    async def walk(remote_dir: str, depth: int, visited: set[str]) -> None:
        if depth > _MAX_DEPTH or remote_dir in visited:
            skipped.append({"path": remote_dir, "reason": "too_deep_or_loop"})
            return
        visited.add(remote_dir)
        try:
            entries = await client.list_dir(remote_dir)
        except Exception as exc:  # noqa: BLE001
            if is_not_found(exc):
                if depth == 0:
                    missing.append("memory/")
            else:
                record_error(remote_dir, exc)
            return
        if isinstance(entries, Mapping):
            entries = entries.get("items") or entries.get("entries") or []
        if not isinstance(entries, list):
            errors.append({"path": remote_dir, "error": "InvalidListing", "message": "list_dir 未返回列表"})
            return
        try:
            entries = sorted(entries, key=lambda e: str(e.get("name", "")) if isinstance(e, Mapping) else "")
        except Exception:  # pragma: no cover
            pass
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            ent_name = entry.get("name")
            if not _valid_segment(ent_name):
                skipped.append({"path": f"{remote_dir}/{ent_name}", "reason": "unsafe_name"})
                continue
            assert isinstance(ent_name, str)
            remote_path = f"{remote_dir}/{ent_name}"
            kind = _entry_type(entry)
            if kind == "directory":
                await walk(remote_path, depth + 1, visited)
                continue
            if kind != "file":
                continue
            if not ent_name.lower().endswith(".md"):
                continue
            if state["count"] >= _MAX_FILES:
                skipped.append({"path": remote_path, "reason": "file_limit"})
                continue
            try:
                data = await client.read_bytes(remote_path)
            except Exception as exc:  # noqa: BLE001
                if is_not_found(exc):
                    # 列表后消失：记录 missing 而不是伪造空文件
                    missing.append(remote_path)
                else:
                    record_error(remote_path, exc)
                continue
            if isinstance(data, str):
                data = data.encode("utf-8")
            data = bytes(data)
            local_rel = f"notes/{remote_path}"
            try:
                safe_relpath(local_rel)
                target = safe_local_path(out, local_rel)
                atomic_write_bytes(target, data)
            except (ValueError, OSError) as exc:
                record_error(remote_path, exc)
                continue
            state["count"] += 1
            files.append(
                {
                    "path": remote_path,
                    "local": local_rel,
                    "size": len(data),
                    "modified": _modified_from(entry, "modifiedAt", "modified", "modified_ms", "mtime"),
                    "source": "remote",
                }
            )

    await walk("memory", 0, set())

    files.sort(key=lambda item: (0 if item["path"] in STANDING_FILES else 1, item["path"]))
    manifest: dict[str, Any] = {
        "version": SNAPSHOT_VERSION,
        "account": name,
        "created_at": created_at,
        "source": {"kind": "remote", "read_only": True},
        "files": files,
        "missing": missing,
        "skipped": skipped,
        "errors": errors,
    }
    manifest_file = out / "manifest.json"
    atomic_write_text(manifest_file, json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    return manifest


# --------------------------------------------------------------------------- 离线读取

def load_snapshot(snapshot_dir: Path | str) -> dict[str, bytes]:
    """读取快照目录：返回 ``{远端相对路径: 原始字节}``。

    只信任 manifest 中经过校验的 ``path``/``local``；任何逃出快照目录的 local
    或非法远端路径都会抛 ValueError。
    """
    root = Path(snapshot_dir).resolve()
    manifest_file = root / "manifest.json"
    if not manifest_file.is_file():
        raise FileNotFoundError(f"快照缺少 manifest.json: {root}")
    data = json.loads(manifest_file.read_text(encoding="utf-8"))
    raw_files = data.get("files") if isinstance(data, Mapping) else None
    if not isinstance(raw_files, list):
        raise ValueError(f"快照 manifest 格式错误: {manifest_file}")
    out: dict[str, bytes] = {}
    for entry in raw_files:
        if not isinstance(entry, Mapping):
            raise ValueError("manifest.files 条目必须是对象")
        remote = entry.get("path")
        local = entry.get("local")
        if not isinstance(remote, str) or not isinstance(local, str):
            raise ValueError("manifest 条目缺少 path/local")
        remote_norm = safe_relpath(remote)
        target = safe_local_path(root, local)
        out[remote_norm] = target.read_bytes()
    return out


def load_dir(directory: Path | str) -> dict[str, bytes]:
    """离线读取：若目录是快照（有 manifest.json + standing/notes）走 load_snapshot，
    否则按远端家目录镜像递归读取 ``*.md``（相对路径作为 key）。

    跳过符号链接，防止经链接读到目录外文件。
    """
    root = Path(directory).resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"目录不存在: {root}")
    manifest_file = root / "manifest.json"
    if manifest_file.is_file() and ((root / "standing").is_dir() or (root / "notes").is_dir()):
        return load_snapshot(root)
    out: dict[str, bytes] = {}
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not (Path(current) / d).is_symlink())
        for filename in sorted(files):
            if not filename.lower().endswith(".md"):
                continue
            path = Path(current) / filename
            if path.is_symlink():
                continue
            rel = path.relative_to(root).as_posix()
            try:
                safe_relpath(rel)
            except ValueError:
                continue
            out[rel] = path.read_bytes()
    return out


def snapshot_root(state: Path | str | None = None) -> Path:
    """默认快照根目录 ``state/memory/snapshots``。"""
    return resolve_state(state) / "memory" / "snapshots"


def latest_snapshot(state: Path | str | None = None) -> Path | None:
    """返回最近一份含 manifest.json 的本地快照目录（按目录名时间戳排序）。"""
    base = snapshot_root(state)
    if not base.is_dir():
        return None
    candidates = sorted(
        (p for p in base.iterdir() if p.is_dir() and (p / "manifest.json").is_file()),
        key=lambda p: p.name,
    )
    return candidates[-1] if candidates else None
