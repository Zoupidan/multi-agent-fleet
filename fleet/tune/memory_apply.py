"""安全回写 MEMORY.md：受管沉淀区块合并 + 全量替换 + 本地备份/归档 + ledger。

设计要点：

- 只写远端 ``MEMORY.md`` 一个文件；远端 managed block 之外的文字原样保留；
- 写入前读基线、先做本地备份，再在写入前紧邻时刻重读做乐观并发检测；
- 合并后超过 MEMORY.md 的 hard 预算默认拒绝（``allow_over_budget`` 可显式绕过）；
- 写后 read_text 回读，要求与新全文一致且包含新区块/所有新条目，否则尝试恢复旧文并报错；
- 被替换的旧受管区块、被 replacement 删除的行都归档到本地备份目录；
- 成功后原子更新 ``state/memory/<account>/ledger.json``；``--dry-run`` 不写远端/ledger/备份。

注意：远端协议没有 CAS（compare-and-swap），乐观并发只能在“写入前重读”处发现变更，
无法消除重读与写入之间极短的竞争窗口；平台后台仍可能在写入后覆盖，因此写后回读校验
是最后一道防线。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import threading
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any

from ..config import normalize_account
from ._common import (
    ApplyError,
    account_dir,
    atomic_write_bytes,
    atomic_write_text,
    is_not_found,
    iso_utc,
    resolve_state,
    utc_now,
    utc_stamp,
)
from ._text import normalize_match, redact_evidence, sha256_text
from .memory_policy import MemoryPolicy

__all__ = [
    "ApplyError",
    "MANAGED_BEGIN",
    "MANAGED_END",
    "BLOCK_HEADER",
    "LEDGER_VERSION",
    "apply_proposal",
    "apply_replacement",
    "load_ledger",
    "write_ledger",
    "ledger_path",
    "ledger_keys",
    "candidate_hash",
    "make_candidate_id",
    "managed_block_span",
    "build_managed_block",
    "format_apply_result",
    "normalize_ledger",
    "extract_managed_entries",
    "memory_dedup_lines",
]

MANAGED_BEGIN = "<!-- fleet:memory-curation v1 begin -->"
MANAGED_END = "<!-- fleet:memory-curation v1 end -->"
BLOCK_HEADER = "## 沉淀补编（fleet memory-curator）"

_BEGIN_RE = re.compile(r"<!--\s*fleet:memory-curation\s+v1\s+begin\s*-->", re.IGNORECASE)
_END_RE = re.compile(r"<!--\s*fleet:memory-curation\s+v1\s+end\s*-->", re.IGNORECASE)
LEDGER_VERSION = 1
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MANAGED_ENTRY_RE = re.compile(r"^\s*-\s*\[(?P<date>\d{4}-\d{2}-\d{2})\]\s*(?P<rest>.+?)\s*$")
_MANAGED_SOURCE_SUFFIX_RE = re.compile(r"（来源 [^（）]*）\s*$")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_ABOUT_THIS_FILE_RE = re.compile(r"^\s*>?\s*\*{0,2}\s*About\s+this\s+file\b", re.IGNORECASE)
_LOCAL_LOCKS: dict[str, threading.Lock] = {}
_LOCAL_LOCKS_GUARD = threading.Lock()


# --------------------------------------------------------------------------- 基础工具

def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    raise TypeError(f"远端返回了非文本内容: {type(value).__name__}")


def candidate_hash(text: str) -> str:
    """候选内容 hash：基于去标点/空白的规范文本，抗排版变化。"""
    norm = normalize_match(text)
    return sha256_text(norm if norm else str(text).strip())


def make_candidate_id(text: str, claim: str | None = None) -> str:
    """确定性候选 id：有 claim 用 claim，否则用规范文本。"""
    if claim:
        return "c-" + sha256_text(f"claim:{claim}")[:12]
    return "c-" + sha256_text(f"text:{normalize_match(text)}")[:12]


def memory_root(state: Path | str | None = None) -> Path:
    return resolve_state(state) / "memory"


def ledger_path(account: str | None = "main", state: Path | str | None = None) -> Path:
    """``state/memory/<account>/ledger.json``。"""
    return account_dir(account, state) / "ledger.json"


def normalize_ledger(data: Any) -> dict[str, Any]:
    """把 None/list/dict 规整为 ``{"version": 1, "entries": [...]}``。"""
    if data is None:
        return {"version": LEDGER_VERSION, "entries": []}
    if isinstance(data, Mapping):
        raw_entries = data.get("entries", [])
        if raw_entries is None:
            raw_entries = []
        if not isinstance(raw_entries, list):
            raise ValueError("ledger.entries 必须是列表")
        out: dict[str, Any] = {"version": int(data.get("version") or LEDGER_VERSION)}
        for key, value in data.items():
            if key not in ("entries", "version"):
                out[key] = value
        entries: list[dict[str, Any]] = []
        for raw in raw_entries:
            if not isinstance(raw, Mapping):
                raise ValueError("ledger 条目必须是对象")
            entry = dict(raw)
            entries.append(entry)
        out["entries"] = entries
        return out
    if isinstance(data, list):
        return {"version": LEDGER_VERSION, "entries": [dict(x) for x in data if isinstance(x, Mapping)]}
    raise ValueError(f"无法识别的 ledger 结构: {type(data).__name__}")


def load_ledger(
    account: str | None = "main",
    state: Path | str | None = None,
    *,
    path: Path | str | None = None,
) -> dict[str, Any]:
    """读取 ledger；不存在返回空 ledger（不创建文件）。损坏时抛 ValueError。"""
    target = Path(path) if path is not None else ledger_path(account, state)
    if not target.exists():
        return {"version": LEDGER_VERSION, "entries": []}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"ledger 无法读取/解析: {target}: {exc}") from exc
    return normalize_ledger(data)


def write_ledger(ledger: Any, account: str | None = "main", state: Path | str | None = None) -> Path:
    """原子写入 ledger（同目录临时文件 + os.replace）。"""
    name = normalize_account(account)
    out = normalize_ledger(ledger)
    out["version"] = LEDGER_VERSION
    out["account"] = name
    target = ledger_path(name, state)
    text = json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    atomic_write_text(target, text)
    return target


def ledger_keys(ledger: Any) -> tuple[set[str], set[str], set[str]]:
    """返回 ledger 中已使用的 (claim 集合, hash 集合, candidate_id 集合)。"""
    entries = normalize_ledger(ledger).get("entries", [])
    claims: set[str] = set()
    hashes: set[str] = set()
    ids: set[str] = set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        claim = entry.get("claim")
        if isinstance(claim, str) and claim.strip():
            claims.add(claim.strip())
        digest = entry.get("hash")
        if isinstance(digest, str) and digest.strip():
            hashes.add(digest.strip())
        cid = entry.get("candidate_id") or entry.get("id")
        if isinstance(cid, str) and cid.strip():
            ids.add(cid.strip())
    return claims, hashes, ids


# --------------------------------------------------------------------------- 受管区块

def managed_block_span(text: str) -> tuple[int, int, str] | None:
    """定位唯一的 fleet 受管区块，返回 (start, end, 原文)。

    没有区块返回 None；标记缺失配对/重复/顺序颠倒抛 ApplyError，防止破坏性写入。
    """
    begins = list(_BEGIN_RE.finditer(text))
    ends = list(_END_RE.finditer(text))
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1:
        raise ApplyError(
            "malformed_managed_block",
            f"MEMORY.md 中 fleet 受管区块标记不成对/重复（begin={len(begins)}, end={len(ends)}）；拒绝写入，请先人工修复。",
        )
    b, e = begins[0], ends[0]
    if b.end() > e.start():
        raise ApplyError("malformed_managed_block", "MEMORY.md 中 fleet 受管区块 end 标记位于 begin 之前；拒绝写入。")
    return b.start(), e.end(), text[b.start() : e.end()]


def _block_payload(old_block: str) -> list[str]:
    """旧受管区块内的保留内容行（去掉标记、空行与固定标题）。"""
    inner = _BEGIN_RE.sub("", old_block)
    inner = _END_RE.sub("", inner)
    payload: list[str] = []
    for line in inner.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped == BLOCK_HEADER:
            continue
        payload.append(line.rstrip())
    return payload


def build_managed_block(payload_lines: Sequence[str]) -> str:
    """生成规范受管区块（begin/header/entries/end，单换行分隔）。"""
    lines = [MANAGED_BEGIN, BLOCK_HEADER]
    lines.extend(str(x).rstrip() for x in payload_lines if str(x).strip())
    lines.append(MANAGED_END)
    return "\n".join(lines)


def _escape_inline(text: str, *, limit: int | None = None) -> str:
    s = re.sub(r"\s+", " ", str(text)).strip()
    # 防止候选文本伪造/闭合受管标记
    s = s.replace("<!--", "&lt;!--").replace("-->", "--&gt;")
    if limit is not None and len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def _clean_source(source: Any) -> str:
    s = str(source or "").replace("（", "(").replace("）", ")")
    # 与候选正文共用同一套转义：换行折叠、HTML 注释/受管标记边界安全、长度截断
    return _escape_inline(s, limit=240)


def _candidate_date(raw_date: Any, fallback: date) -> str:
    if isinstance(raw_date, str) and _DATE_RE.match(raw_date.strip()):
        try:
            return date.fromisoformat(raw_date.strip()).isoformat()
        except ValueError:
            pass
    return fallback.isoformat()


def _format_entry(text: str, source: Any, day: str) -> str:
    clean = _escape_inline(text)
    src = _clean_source(source)
    suffix = f"（来源 {src}）" if src else ""
    return f"- [{day}] {clean}{suffix}"


def _append_block(old_text: str, block: str) -> str:
    """无受管区块时追加到末尾；保留旧文并保证合理的空行分隔与结尾换行。"""
    if not old_text:
        return block + "\n"
    if old_text.endswith("\n\n"):
        sep = ""
    elif old_text.endswith("\n"):
        sep = "\n"
    else:
        sep = "\n\n"
    return old_text + sep + block + "\n"


# --------------------------------------------------------------------------- 候选选择/校验

def _flatten_ids(value: str | Iterable[str] | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw = [value]
    else:
        raw = list(value)
    out: list[str] = []
    for item in raw:
        for part in str(item).split(","):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    return out


def _validate_proposal(proposal: Any) -> list[dict[str, Any]]:
    if not isinstance(proposal, Mapping):
        raise ApplyError("invalid_proposal", "提案必须是 JSON 对象")
    version = proposal.get("version", 1)
    if version != 1:
        raise ApplyError("unsupported_proposal_version", f"不支持的提案版本: {version!r}（仅支持 version=1）")
    raw = proposal.get("candidates")
    if not isinstance(raw, list):
        raise ApplyError("invalid_proposal", "提案缺少 candidates 列表")
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise ApplyError("invalid_proposal", f"candidates[{index}] 必须是对象")
        cid = item.get("id")
        text = item.get("text")
        if not isinstance(cid, str) or not cid.strip():
            raise ApplyError("invalid_proposal", f"candidates[{index}].id 必须是非空字符串")
        if not isinstance(text, str) or not text.strip():
            raise ApplyError("invalid_proposal", f"candidates[{index}].text 必须是非空字符串")
        if cid in seen_ids:
            raise ApplyError("invalid_proposal", f"提案中候选 id 重复: {cid}")
        seen_ids.add(cid)
        claim = item.get("claim")
        if claim is not None and not isinstance(claim, str):
            claim = str(claim)
        out.append(
            {
                "id": cid.strip(),
                "text": text.strip(),
                "source": item.get("source"),
                "date": item.get("date"),
                "claim": claim.strip() if isinstance(claim, str) and claim.strip() else None,
            }
        )
    return out


def _is_duplicate_of_lines(
    norm: str,
    line_norms: Sequence[str],
    min_chars: int,
    containment_ratio: float = 0.5,
) -> bool:
    """候选是否已存在于 MEMORY 现有行：相等，或达到长度比例的包含关系。"""
    if not norm:
        return False
    for ln in line_norms:
        if not ln:
            continue
        if norm == ln:
            return True
        if (
            len(norm) >= min_chars
            and norm in ln
            and len(ln) > 0
            and len(norm) / len(ln) >= containment_ratio
        ):
            return True
        if (
            len(ln) >= min_chars
            and ln in norm
            and len(norm) > 0
            and len(ln) / len(norm) >= containment_ratio
        ):
            return True
    return False


def _managed_entry_text(line: str) -> str | None:
    """从一行受管条目 ``- [YYYY-MM-DD] 正文（来源 …）`` 提取候选正文。"""
    match = _MANAGED_ENTRY_RE.match(line)
    if not match:
        return None
    rest = match.group("rest").strip()
    rest = _MANAGED_SOURCE_SUFFIX_RE.sub("", rest).strip()
    return rest or None


def extract_managed_entries(text: str) -> list[str]:
    """提取 MEMORY.md 受管区块内条目的候选正文（去掉日期前缀与来源后缀）。

    用于 ledger 丢失后仍能识别短候选是否已沉淀；区块非法时返回空列表
    （需要严格校验的写入路径会先调用 ``managed_block_span`` 抛错）。
    """
    try:
        span = managed_block_span(text)
    except ApplyError:
        return []
    if span is None:
        return []
    inner = _BEGIN_RE.sub("", span[2])
    inner = _END_RE.sub("", inner)
    out: list[str] = []
    for line in inner.splitlines():
        if line.strip() == BLOCK_HEADER:
            continue
        body = _managed_entry_text(line)
        if body:
            out.append(body)
    return out


def _nonempty_raw_lines(text: str) -> list[str]:
    """保留原始缩进/顺序的非空行（仅统一换行；空白行忽略）。"""
    return [line for line in _normalize_newlines(text).split("\n") if line.strip()]


def _strip_managed_region(text: str) -> str:
    """去掉受管区块（含标记）本身，返回其余原文；保留换行结构。"""
    try:
        span = managed_block_span(text)
    except ApplyError:
        return _normalize_newlines(text)
    if span is None:
        return _normalize_newlines(text)
    start, end, _ = span
    normalized = _normalize_newlines(text)
    # span 基于归一化后的文本重新定位（长度一致，仅为保险）
    try:
        span = managed_block_span(normalized)
    except ApplyError:  # pragma: no cover - normalized 与原文标记一致
        return normalized
    if span is None:  # pragma: no cover
        return normalized
    start, end, _ = span
    return normalized[:start] + "\n" + normalized[end:]


def memory_dedup_lines(memory_text: str) -> list[str]:
    """从 MEMORY.md 提取用于候选去重的正文行。

    排除 HTML 注释、平台 ``About this file`` 样板块、标题/分隔线、受管元数据；
    受管区块只把条目正文提取出来参与比较（不带日期/来源），从而短候选在
    ledger 丢失后仍能判重，同时避免长样板吞掉正常候选。
    """
    out: list[str] = []
    unmanaged = _strip_managed_region(memory_text)
    unmanaged = _HTML_COMMENT_RE.sub("", unmanaged)
    skip_blockquote = False
    for raw_line in unmanaged.splitlines():
        line = raw_line.rstrip("\r")
        if _ABOUT_THIS_FILE_RE.match(line):
            skip_blockquote = True
            continue
        if skip_blockquote:
            if line.lstrip().startswith(">"):
                continue
            skip_blockquote = False
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(">"):
            # 其余 blockquote 多为平台提示/引用样板，不作为候选去重来源
            continue
        if re.match(r"^#{1,6}\s+", stripped):
            continue
        if re.fullmatch(r"[-*_]{3,}", stripped):
            continue
        if stripped.startswith("|") and set(stripped) <= set("|-: "):
            continue
        out.append(line)
    out.extend(extract_managed_entries(memory_text))
    return out


async def _read_baseline(client: Any) -> tuple[str, bool]:
    """读取 MEMORY.md 基线；明确 RemoteNotFound 返回 ("", False)。

    其他任何错误（HTTP 500、超时、协议错误等）都 fail-closed 抛
    ``ApplyError("baseline_read_failed")``，绝不当作“文件不存在”。
    """
    try:
        raw = await client.read_text("MEMORY.md")
    except Exception as exc:
        if is_not_found(exc):
            return "", False
        raise ApplyError(
            "baseline_read_failed",
            f"读取 MEMORY.md 基线失败，拒绝写入：{type(exc).__name__}: {redact_evidence(str(exc), 200)}",
        ) from exc
    return _as_text(raw), True


async def _read_optional(client: Any) -> tuple[str, bool]:
    return await _read_baseline(client)


def _budget_check(
    new_bytes: int,
    old_bytes: int,
    policy: MemoryPolicy,
    allow_over_budget: bool,
) -> list[str]:
    """返回警告列表；超过 MEMORY.md hard 阈值且未允许时抛 ApplyError("over_budget")。"""
    warn, hard = policy.budget_for("MEMORY.md")
    warnings: list[str] = []
    if new_bytes > warn:
        warnings.append(
            f"BUDGET_FILE_WARN: 写入后 MEMORY.md 约 {new_bytes} bytes，超过 warn 阈值 {warn}（原 {old_bytes} bytes）"
        )
    if new_bytes > hard:
        msg = (
            f"BUDGET_FILE_HARD: 写入后 MEMORY.md 约 {new_bytes} bytes，超过 hard 阈值 {hard}"
            f"（原 {old_bytes} bytes）；默认拒绝写入。"
        )
        if not allow_over_budget:
            raise ApplyError(
                "over_budget",
                msg + " 请先整理/下沉旧内容，或显式使用 --allow-over-budget。",
            )
        warnings.append(msg + " 已按 --allow-over-budget 放行。")
    return warnings


def _prepare_backup_dir(account: str, state: Path | str | None, moment: Any) -> tuple[Path, str]:
    """原子抢占唯一备份目录（mkdir exist_ok=False 循环；同秒重名加 -2/-3…）。"""
    stamp = utc_stamp(moment)
    base = memory_root(state) / "backups" / normalize_account(account)
    base.mkdir(parents=True, exist_ok=True)
    for index in range(1, 10000):
        name = stamp if index == 1 else f"{stamp}-{index}"
        directory = base / name
        try:
            directory.mkdir(exist_ok=False)
            return directory, stamp
        except FileExistsError:
            continue
    raise FileExistsError(f"无法为 {base / stamp} 抢占唯一备份目录")  # pragma: no cover


def _write_backup(directory: Path, stamp: str, old_bytes: bytes) -> Path:
    path = directory / f"MEMORY-{stamp}.md"
    atomic_write_bytes(path, old_bytes)
    return path


def _lock_file_handle(fh: Any) -> None:
    """在文件句柄上取得独占 OS 锁（阻塞直到成功）。"""
    if os.name == "nt":
        import msvcrt
        import time

        while True:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                time.sleep(0.05)
    else:
        import fcntl

        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)


def _unlock_file_handle(fh: Any) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:  # pragma: no cover - 释放失败不覆盖主异常
        pass


@asynccontextmanager
async def _account_apply_lock(account: str, state: Path | str | None):
    """同账号 apply 串行化：本地线程锁 + OS 文件锁 ``state/memory/<account>/.apply.lock``。

    覆盖整个「读基线 → 预算 → 备份 → 重读 → 写 → 回读 → ledger」段；异常/取消时
    在 finally 中释放。本地线程锁的等待放到 worker thread，绝不阻塞事件循环；
    等待期间被取消时，由后台任务完成回调在最终取得锁后自动 release。dry-run
    不进入此上下文，因此不会创建 state 目录。
    """
    path = account_dir(account, state) / ".apply.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    key = str(path.resolve())
    with _LOCAL_LOCKS_GUARD:
        local_lock = _LOCAL_LOCKS.setdefault(key, threading.Lock())

    async def acquire_local() -> bool:
        """在线程中获取 local_lock；被取消时安排“取得后自动释放”，不泄漏。"""
        task = asyncio.create_task(asyncio.to_thread(local_lock.acquire))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            def _release_when_acquired(done: "asyncio.Task[bool]") -> None:
                try:
                    acquired = done.result()
                except BaseException:  # noqa: BLE001 - 后台获取失败则没有锁可释放
                    return
                if acquired:
                    try:
                        local_lock.release()
                    except RuntimeError:  # pragma: no cover - 防御性
                        pass

            task.add_done_callback(_release_when_acquired)
            raise
        return True

    local_acquired = False
    fh: Any = None
    locked = False
    ownership_transferred = False
    try:
        # 同进程多线程/多事件循环先互斥（Windows 文件锁是同进程/句柄语义的补充）
        await acquire_local()
        local_acquired = True
        fh = open(path, "a+b")
        if os.name == "nt":
            # msvcrt.locking 需要文件至少 1 字节
            fh.seek(0)
            if fh.read(1) == b"":
                fh.write(b"\0")
                fh.flush()
        lock_task = asyncio.create_task(asyncio.to_thread(_lock_file_handle, fh))
        try:
            await asyncio.shield(lock_task)
        except asyncio.CancelledError:
            # OS 锁仍在后台线程等待：等它最终取得后解锁、关句柄并释放本地锁
            def _cleanup_after_os_lock(done: "asyncio.Task[None]") -> None:
                try:
                    done.result()
                except BaseException:  # noqa: BLE001
                    pass
                else:
                    _unlock_file_handle(fh)
                try:
                    fh.close()
                except OSError:  # pragma: no cover
                    pass
                try:
                    local_lock.release()
                except RuntimeError:  # pragma: no cover
                    pass

            lock_task.add_done_callback(_cleanup_after_os_lock)
            ownership_transferred = True
            raise
        locked = True
        try:
            yield
        finally:
            if locked:
                _unlock_file_handle(fh)
                locked = False
    finally:
        if not ownership_transferred:
            if fh is not None:
                try:
                    fh.close()
                except OSError:  # pragma: no cover
                    pass
            if local_acquired:
                try:
                    local_lock.release()
                except RuntimeError:  # pragma: no cover
                    pass


def _ledger_entry(candidate: Mapping[str, Any], applied_at: str) -> dict[str, Any]:
    return {
        "claim": candidate.get("claim"),
        "hash": candidate_hash(str(candidate["text"])),
        "candidate_id": candidate["id"],
        "applied_at": applied_at,
        "source": candidate.get("source"),
    }


def _now_moment(now: Any) -> Any:
    return utc_now(now if isinstance(now, (str, type(None))) or hasattr(now, "hour") else None)


# --------------------------------------------------------------------------- 回读校验与恢复

def _verify_curated(got: str, expected: str, entries: Sequence[str]) -> list[str]:
    problems: list[str] = []
    got_n = _normalize_newlines(got)
    exp_n = _normalize_newlines(expected)
    if got_n != exp_n:
        problems.append(
            f"回读内容与预期不一致（预期 {len(exp_n.encode('utf-8'))} bytes，实际 {len(got_n.encode('utf-8'))} bytes）"
        )
    # 与 managed_block_span 共用同一组编译正则（识别大小写/多空格变体），不再混用字面 count
    if len(_BEGIN_RE.findall(got_n)) != 1 or len(_END_RE.findall(got_n)) != 1:
        problems.append("回读内容中受管区块起止标记不是恰好一对")
    else:
        try:
            managed_block_span(got_n)
        except ApplyError as exc:
            problems.append(f"回读后的受管区块标记异常: {exc}")
    for entry in entries:
        if _normalize_newlines(entry) not in got_n:
            problems.append(f"回读内容缺少候选条目: {_escape_inline(entry, limit=60)}")
            break
    return problems


def _verify_full(got: str, expected: str) -> list[str]:
    got_n = _normalize_newlines(got)
    exp_n = _normalize_newlines(expected)
    problems: list[str] = []
    if got_n != exp_n:
        problems.append(
            f"回读内容与替换全文不一致（预期 {len(exp_n.encode('utf-8'))} bytes，实际 {len(got_n.encode('utf-8'))} bytes）"
        )
    # 如果新文包含受管区块，确认没有被回读破坏
    try:
        span = managed_block_span(got_n)
    except ApplyError as exc:
        problems.append(f"回读后的受管区块标记异常: {exc}")
        span = None
    if span is not None and (len(_BEGIN_RE.findall(got_n)) != 1 or len(_END_RE.findall(got_n)) != 1):
        problems.append("回读后的受管区块标记数量异常")
    return problems


def _readback_kind(current: str, expected: str, old_text: str, existed: bool = True) -> str:
    """保守判断回读到的远端内容归属。

    返回四类：

    - ``ok``：当前内容已等于本次 expected（可能只是一次读抖动）；
    - ``old``：基线原本存在且当前仍等于旧基线（写入未生效，无需恢复/不写旧文）；
    - ``own``：当前是本次 expected 的**严格前缀**（明显截断损坏）；只有这一类
      允许回滚旧基线，missing 基线时也只在这一类尝试删除本次创建的文件；
    - ``foreign``：其余一切与 expected 不同的内容，包括平台删除/重排/缩进旧行、
      追加新行、包裹、夹杂其他内容等，一律报 conflict 并保留现场。

    不再用“行集合都属于 expected/old”这种过宽判定：平台仅删除一条旧行或交换
    两行顺序虽然仍只含旧行文本，但已经是对远端内容的真实更新，绝不能回滚覆盖。
    """
    c = _normalize_newlines(current).strip()
    e = _normalize_newlines(expected).strip()
    o = _normalize_newlines(old_text).strip()
    if c == e:
        return "ok"
    if existed and c == o:
        return "old"
    # 只接受“非空 expected 的严格前缀”；不是前缀的删除/重排/追加/包裹全部是第三方
    if e and len(c) < len(e) and e.startswith(c):
        return "own"
    return "foreign"


async def _try_delete_created(client: Any) -> tuple[bool, str]:
    """基线不存在且校验失败时，尽力删除本次创建的 MEMORY.md（客户端有删除接口才做）。"""
    for method_name in ("delete_file", "delete", "remove", "unlink"):
        method = getattr(client, method_name, None)
        if not callable(method):
            continue
        try:
            result = method("MEMORY.md")
            if inspect.isawaitable(result):
                await result
        except Exception as exc:  # noqa: BLE001
            return False, f"调用 {method_name} 删除失败: {redact_evidence(str(exc), 120)}"
        try:
            await client.read_text("MEMORY.md")
            return False, f"调用 {method_name} 后回读仍存在 MEMORY.md，删除未确认"
        except Exception as exc:  # noqa: BLE001
            if is_not_found(exc):
                return True, "已删除本次创建的 MEMORY.md 并回读确认不存在"
            return False, f"调用 {method_name} 后回读异常，删除未确认: {redact_evidence(str(exc), 120)}"
    return False, "客户端没有删除接口，无法自动删除本次创建的 MEMORY.md"


async def _restore_old(client: Any, old_text: str, existed: bool) -> tuple[bool, str]:
    """失败后尝试恢复现场并**回读验证**。返回 (是否确认恢复, 说明)。

    - 基线存在：写回旧全文后 read_text 必须等于旧文才算恢复；
    - 基线不存在：尝试删除本次创建的文件（客户端支持时），并回读确认不存在；
      无删除接口时明确说明“远端已创建、未自动回滚”，不谎称未创建。
    """
    if not existed:
        deleted, detail = await _try_delete_created(client)
        if deleted:
            return True, detail
        return False, f"远端已创建 MEMORY.md，但未自动回滚（{detail}）"
    try:
        await client.write_bytes(
            "MEMORY.md",
            old_text.encode("utf-8"),
            overwrite=True,
            append=False,
            create_parent=True,
        )
    except Exception as exc:  # noqa: BLE001 - 恢复失败也要报告
        return False, f"写回旧内容失败: {redact_evidence(str(exc), 160)}"
    try:
        raw = await client.read_text("MEMORY.md")
        got = _as_text(raw)
    except Exception as exc:  # noqa: BLE001
        return False, f"写回旧内容后回读失败，未确认恢复: {redact_evidence(str(exc), 160)}"
    if _normalize_newlines(got) == _normalize_newlines(old_text):
        return True, "已写回旧内容并回读确认恢复成功"
    return False, "写回旧内容后回读与旧文不一致，恢复未确认"


async def _write_and_verify(
    client: Any,
    expected: str,
    old_text: str,
    existed: bool,
    verify: Any,
    failure_code: str,
) -> None:
    """写远端并回读；按“是否本次写入内容”决定安全回滚，避免覆盖平台新写。

    ``verify(got) -> list[str]`` 返回问题列表，空列表即成功。
    - 写/读异常或校验失败后先重读远端当前内容再判定归属；
    - 当前是 expected（一次读抖动）→ 视为成功；
    - 当前仍等于旧基线（old）→ 报告写入未生效，不重复写旧文；
    - 当前是 expected 的严格前缀/截断损坏（own）→ 回滚并回读确认；
    - 当前出现第三方新内容（foreign）→ 抛 ``conflict``，保留现场不覆盖；
    - 基线不存在且需回滚 → 尝试删除并回读确认；做不到则明确报告“远端已创建、未自动回滚”。
    """

    async def read_current() -> str:
        raw = await client.read_text("MEMORY.md")
        return _as_text(raw)

    async def handle_failure(raw_detail: str, code: str, original: BaseException | None = None) -> None:
        """重读归属并采取安全动作；总是抛 ApplyError。"""
        try:
            current = await read_current()
        except Exception as read_exc:  # noqa: BLE001
            # 连当前内容都读不到：无法归因，不覆盖现场，明确报告未回滚
            detail = (
                f"{raw_detail}；失败后重读远端也失败（{type(read_exc).__name__}: "
                f"{redact_evidence(str(read_exc), 120)}），无法判断内容归属，未自动回滚。"
            )
            err = ApplyError(code, detail)
            if original is not None:
                raise err from original
            raise err
        kind = _readback_kind(current, expected, old_text, existed)
        if kind == "ok":
            # 第一次读抖动了，但当前远端内容已完整等于预期：按成功处理
            return
        if kind == "old":
            # 基线未变（写入没生效）：无需也不应再写回旧文，直接报告失败
            detail = (
                f"{raw_detail}；重读确认远端仍等于写入前的旧基线（本次写入未生效），"
                "无需回滚覆盖；请排查写入失败原因后重试（ledger 未更新）。"
            )
            err = ApplyError(code, detail)
            if original is not None:
                raise err from original
            raise err
        if kind == "foreign":
            detail = (
                f"{raw_detail}；重读发现远端出现第三方/平台新内容（既不等于预期写入，也不只是本次写入内容），"
                "为保留现场已中止且未回滚覆盖；请重新读取 MEMORY.md 后再决定下一步（ledger 未更新）。"
            )
            err = ApplyError("conflict", detail)
            if original is not None:
                raise err from original
            raise err
        restored, restore_detail = await _restore_old(client, old_text, existed)
        detail = f"{raw_detail}；{restore_detail}"
        err = ApplyError(code, detail)
        if original is not None:
            raise err from original
        raise err

    try:
        await client.write_bytes(
            "MEMORY.md",
            expected.encode("utf-8"),
            overwrite=True,
            append=False,
            create_parent=True,
        )
    except Exception as exc:  # noqa: BLE001 - 写入异常：重读判断真实状态
        try:
            current = await read_current()
        except Exception as read_exc:  # noqa: BLE001
            detail = (
                f"写入异常: {type(exc).__name__}: {redact_evidence(str(exc), 160)}；"
                f"随后回读失败（{type(read_exc).__name__}: {redact_evidence(str(read_exc), 120)}），"
                "无法判断远端状态，未自动回滚。"
            )
            raise ApplyError("write_failed", detail) from exc
        if not list(verify(current)):
            return  # 写入超时但实际已完整落盘并回读确认
        await handle_failure(
            f"写入异常: {type(exc).__name__}: {redact_evidence(str(exc), 160)}",
            "write_failed",
            exc,
        )
        return  # pragma: no cover - handle_failure 总是抛出或已确认成功

    try:
        got = await read_current()
        problems = list(verify(got))
    except Exception as exc:  # noqa: BLE001
        await handle_failure(
            f"写入后回读异常: {type(exc).__name__}: {redact_evidence(str(exc), 160)}",
            "verification_failed",
            exc,
        )
        return
    if not problems:
        return
    await handle_failure("写后校验失败：" + "；".join(problems), failure_code)


# --------------------------------------------------------------------------- 候选合并

async def _apply_proposal_session(
    client: Any,
    selected: Sequence[dict[str, Any]],
    name: str,
    state_path: Path,
    policy: MemoryPolicy,
    moment: Any,
    today: date,
    dry_run: bool,
    allow_over_budget: bool,
    backup: bool,
) -> dict[str, Any]:
    """apply_proposal 的实际会话；非 dry-run 时由调用方持有同账号 OS 锁。"""
    # ledger 在锁内重新加载，避免两个本地 apply 进程用旧 ledger 互相覆盖
    ledger = load_ledger(name, state_path)
    seen_claims, seen_hashes, seen_ids = ledger_keys(ledger)

    old_text, existed = await _read_baseline(client)
    old_bytes_text = old_text.encode("utf-8")
    block_span = managed_block_span(old_text)
    old_block = block_span[2] if block_span else None
    old_payload = _block_payload(old_block) if old_block else []

    # 当前 MEMORY 中已有正文行用于去重：排除 HTML 注释、平台 About 样板、标题与受管元数据；
    # 受管区块只提取条目正文（短候选 ledger 丢失后仍可识别），避免长样板/元数据吞掉候选。
    existing_line_norms: list[str] = []
    for line in memory_dedup_lines(old_text):
        norm_line = normalize_match(line)
        if norm_line:
            existing_line_norms.append(norm_line)

    min_chars = policy.distill_match_min_chars
    containment_ratio = policy.containment_min_ratio
    new_entries: list[tuple[dict[str, Any], str]] = []
    skipped: list[dict[str, str]] = []
    batch_claims: set[str] = set()
    batch_hashes: set[str] = set()
    batch_ids: set[str] = set()
    batch_norms: list[str] = []

    for cand in selected:
        cid = cand["id"]
        claim = cand["claim"]
        digest = candidate_hash(cand["text"])
        norm = normalize_match(cand["text"])
        reason: str | None = None
        if claim and claim in seen_claims:
            reason = "duplicate_ledger_claim"
        elif digest in seen_hashes:
            reason = "duplicate_ledger_hash"
        elif cid in seen_ids:
            reason = "duplicate_ledger_id"
        elif _is_duplicate_of_lines(norm, existing_line_norms, min_chars, containment_ratio):
            reason = "duplicate_existing"
        elif claim and claim in batch_claims:
            reason = "duplicate_batch_claim"
        elif digest in batch_hashes or cid in batch_ids:
            reason = "duplicate_batch"
        elif any(
            norm == other
            or (
                len(norm) >= min_chars
                and norm in other
                and len(norm) / len(other) >= containment_ratio
            )
            or (
                len(other) >= min_chars
                and other in norm
                and len(other) / len(norm) >= containment_ratio
            )
            for other in batch_norms
        ):
            reason = "duplicate_batch"
        if reason is not None:
            skipped.append({"id": cid, "reason": reason})
            continue
        entry = _format_entry(cand["text"], cand.get("source"), _candidate_date(cand.get("date"), today))
        new_entries.append((cand, entry))
        batch_claims.update([claim] if claim else [])
        batch_hashes.add(digest)
        batch_ids.add(cid)
        batch_norms.append(norm)

    result: dict[str, Any] = {
        "mode": "proposal",
        "status": "noop",
        "account": name,
        "applied_ids": [],
        "planned_ids": [c["id"] for c, _ in new_entries],
        "skipped": skipped,
        "bytes_before": len(old_bytes_text),
        "bytes_after": len(old_bytes_text),
        "baseline_sha256": sha256_text(old_text),
        "backup": None,
        "archive": None,
        "warnings": [],
        "ledger_updated": False,
        "message": "",
    }

    if not new_entries:
        result["message"] = (
            f"无需改动：没有可新增的候选（共 {len(selected)} 条参与选择，跳过 {len(skipped)} 条重复/已应用）。"
        )
        return result

    new_payload = list(old_payload) + [entry for _, entry in new_entries]
    new_block = build_managed_block(new_payload)
    if block_span is not None:
        start, end, _ = block_span
        candidate_text = old_text[:start] + new_block + old_text[end:]
        if end == len(old_text) and not candidate_text.endswith("\n"):
            candidate_text += "\n"
        archive_needed = old_block != new_block
    else:
        candidate_text = _append_block(old_text, new_block)
        archive_needed = False
    new_bytes = len(candidate_text.encode("utf-8"))
    warnings = _budget_check(new_bytes, len(old_bytes_text), policy, allow_over_budget)
    result["bytes_after"] = new_bytes
    result["warnings"] = warnings

    if dry_run:
        result["status"] = "dry_run"
        result["planned_ids"] = [c["id"] for c, _ in new_entries]
        result["message"] = (
            f"[dry-run] 将在受管区块新增 {len(new_entries)} 条候选（预计 {len(old_bytes_text)} → {new_bytes} bytes）；"
            "不写远端、不写备份、不更新 ledger。"
        )
        return result

    # 1) 本地备份旧全文（先备份再写远端）；备份目录 mkdir(exist_ok=False) 原子抢占
    backup_path_str: str | None = None
    archive_path_str: str | None = None
    if backup and existed:
        backup_dir, stamp = _prepare_backup_dir(name, state_path, moment)
        backup_path = _write_backup(backup_dir, stamp, old_bytes_text)
        backup_path_str = str(backup_path)
        if archive_needed and old_block is not None:
            # 归档被替换的旧受管区块原文，避免“替换区块内容”静默丢数据
            archive_path = backup_dir / f"managed-block-{stamp}.md"
            atomic_write_text(archive_path, old_block + "\n")
            archive_path_str = str(archive_path)
        result["backup"] = backup_path_str
        result["archive"] = archive_path_str

    # 2) 紧接写入前的乐观并发检查
    pre_text, pre_existed = await _read_optional(client)
    if pre_existed != existed or pre_text != old_text:
        raise ApplyError(
            "conflict",
            "MEMORY.md 在读取基线之后、写入之前发生了变化（可能是平台后台重写或另一进程写入）；"
            "已中止本次写入，未修改远端/ledger。请重新 snapshot/蒸馏后再试。",
        )

    # 3) 写远端 + 回读校验（按归属安全回滚/保留第三方现场）
    entries_text = [entry for _, entry in new_entries]
    await _write_and_verify(
        client,
        candidate_text,
        old_text,
        existed,
        lambda got: _verify_curated(got, candidate_text, entries_text),
        "verification_failed",
    )

    # 4) 成功后才更新 ledger（锁内重新加载的 ledger + 原子写）
    applied_at = iso_utc(moment)
    updated = normalize_ledger(ledger)
    updated["version"] = LEDGER_VERSION
    updated["account"] = name
    updated["entries"].extend(_ledger_entry(cand, applied_at) for cand, _ in new_entries)
    try:
        write_ledger(updated, name, state_path)
    except OSError as exc:
        raise ApplyError(
            "ledger_write_failed",
            f"远端 MEMORY.md 已写入并通过回读校验，但本地 ledger 写入失败：{redact_evidence(str(exc), 160)}；"
            "本次新增内容已在远端但去重账本未记录，请修复 ledger/状态后再继续，勿直接重复应用同一提案。",
        ) from exc

    result["status"] = "applied"
    result["applied_ids"] = [c["id"] for c, _ in new_entries]
    result["ledger_updated"] = True
    result["message"] = (
        f"已写入 MEMORY.md 受管区块：新增 {len(new_entries)} 条候选；"
        f"{len(old_bytes_text)} → {new_bytes} bytes；回读校验通过，ledger 已更新。"
    )
    return result


async def apply_proposal(
    client: Any,
    proposal: Mapping[str, Any],
    *,
    account: str | None = "main",
    state: Path | str | None = None,
    dry_run: bool = False,
    allow_over_budget: bool = False,
    pick: str | Iterable[str] | None = None,
    exclude: str | Iterable[str] | None = None,
    now: Any = None,
    policy: MemoryPolicy | None = None,
    backup: bool = True,
) -> dict[str, Any]:
    """把提案候选安全合并进远端 ``MEMORY.md`` 的受管区块。

    - 默认应用全部候选；``pick``/``exclude`` 按候选 id 过滤（可传逗号分隔字符串或集合）。
    - 已有受管区块时保留其中既有条目（避免二次应用把已沉淀内容清空），新条目追加；
      旧区块原文/旧全文会备份归档。
    - 已按 ledger（claim/hash/candidate_id）或当前 MEMORY 行去重的候选会跳过，不重复添加。
    - 没有任何可新增条目时返回 status=noop，不写远端/不备份/不改 ledger。
    - 非 dry-run 时持有同账号 OS 文件锁（state/memory/<account>/.apply.lock），覆盖
      读基线→预算→备份→重读→写→回读→ledger 全段；dry-run 不取锁、不创建 state 目录。
    - 返回 JSON 可序列化结果 dict。
    """
    policy = policy or MemoryPolicy()
    if not isinstance(proposal, Mapping):
        raise ApplyError("invalid_proposal", "提案必须是 JSON 对象")
    moment = _now_moment(now)
    today = moment.date()
    name = normalize_account(account)
    state_path = resolve_state(state)
    candidates = _validate_proposal(proposal)

    pick_ids = _flatten_ids(pick)
    exclude_ids = _flatten_ids(exclude)
    known_ids = {c["id"] for c in candidates}
    unknown_pick = [x for x in pick_ids if x not in known_ids]
    unknown_exclude = [x for x in exclude_ids if x not in known_ids]
    if unknown_pick or unknown_exclude:
        raise ApplyError(
            "invalid_selection",
            f"--pick/--exclude 引用了提案中不存在的候选 id: {', '.join(unknown_pick + unknown_exclude)}",
        )
    pick_set, exclude_set = set(pick_ids), set(exclude_ids)
    selected = [c for c in candidates if (not pick_set or c["id"] in pick_set) and c["id"] not in exclude_set]

    async def run_session() -> dict[str, Any]:
        return await _apply_proposal_session(
            client,
            selected,
            name,
            state_path,
            policy,
            moment,
            today,
            dry_run,
            allow_over_budget,
            backup,
        )

    if dry_run:
        return await run_session()
    async with _account_apply_lock(name, state_path):
        return await run_session()


# --------------------------------------------------------------------------- 全量替换

def _missing_lines_in_order(old_lines: Sequence[str], new_lines: Sequence[str]) -> list[str]:
    """按原始行（保留缩进/空格/顺序）做有序子序列匹配，返回旧文里缺失/被改写的行。

    精确行相等才匹配；旧行必须按原顺序出现在新行中。重排、改缩进、加注释前缀、
    移入受管区块等都会让对应旧行无法匹配，从而被视为删除/修改。
    """
    new_index = 0
    removed: list[str] = []
    for old in old_lines:
        found = -1
        for index in range(new_index, len(new_lines)):
            if new_lines[index] == old:
                found = index
                break
        if found < 0:
            removed.append(old)
        else:
            new_index = found + 1
    return removed


async def _apply_replacement_session(
    client: Any,
    new_text: str,
    name: str,
    state_path: Path,
    policy: MemoryPolicy,
    moment: Any,
    dry_run: bool,
    allow_over_budget: bool,
    allow_remove: bool,
    backup: bool,
) -> dict[str, Any]:
    old_text, existed = await _read_baseline(client)
    old_bytes_text = old_text.encode("utf-8")
    new_bytes_text = new_text.encode("utf-8")
    result: dict[str, Any] = {
        "mode": "replacement",
        "status": "noop",
        "account": name,
        "applied_ids": [],
        "planned_ids": [],
        "skipped": [],
        "bytes_before": len(old_bytes_text),
        "bytes_after": len(new_bytes_text),
        "baseline_sha256": sha256_text(old_text),
        "backup": None,
        "archive": None,
        "warnings": [],
        "ledger_updated": False,
        "removed_count": 0,
        "removed_unmanaged_count": 0,
        "unmanaged_changed": False,
        "message": "",
    }
    if new_text == old_text:
        result["message"] = "新全文与远端 MEMORY.md 完全一致，无需写入。"
        return result

    unmanaged_old = _strip_managed_region(old_text)
    unmanaged_new = _strip_managed_region(new_text)
    # 默认护栏（H4）：两侧先去掉受管区块，仅统一换行并忽略末尾空白/换行后，
    # 非受管区必须逐字符完全相同；任何删除/改写/重排/缩进/新增/包裹（HTML 注释、
    # 代码围栏等）都是对非受管内容的改动，必须显式 --allow-remove。
    old_unmanaged_guard = _normalize_newlines(unmanaged_old).rstrip()
    new_unmanaged_guard = _normalize_newlines(unmanaged_new).rstrip()
    unmanaged_changed = old_unmanaged_guard != new_unmanaged_guard
    # 原文行仍按保留缩进/顺序的精确匹配，用于归档被删/改写的旧行
    old_unmanaged_lines = _nonempty_raw_lines(unmanaged_old)
    new_unmanaged_lines = _nonempty_raw_lines(unmanaged_new)
    old_full_lines = _nonempty_raw_lines(old_text)
    new_full_lines = _nonempty_raw_lines(new_text)
    removed_unmanaged = _missing_lines_in_order(old_unmanaged_lines, new_unmanaged_lines)
    removed_all = _missing_lines_in_order(old_full_lines, new_full_lines)
    archived_lines: list[str] = []
    for line in [*removed_all, *removed_unmanaged]:
        if line not in archived_lines:
            archived_lines.append(line)
    if unmanaged_changed and not archived_lines:
        # 纯新增/包裹（旧行文本都还在，只是非受管区被改动）时也归档旧非受管原文，
        # 确保 --allow-remove 放行后仍可在本地回溯改动前的非受管内容。
        archived_lines = list(old_unmanaged_lines) or list(old_full_lines)
    result["removed_count"] = len(archived_lines)
    result["removed_unmanaged_count"] = len(removed_unmanaged)
    result["unmanaged_changed"] = unmanaged_changed

    if unmanaged_changed and not allow_remove:
        if removed_unmanaged:
            reason = f"将删除/改写/重排 {len(removed_unmanaged)} 行非受管原有内容"
            sample_lines = removed_unmanaged[:3]
        else:
            added_lines = [line for line in new_unmanaged_lines if line not in old_unmanaged_lines]
            reason = "非受管区与旧文不再完全相同（新增非受管行、包裹进 HTML 注释/代码围栏或其它改写）"
            sample_lines = (added_lines or old_unmanaged_lines)[:3]
        sample = "；".join(redact_evidence(line, 50) for line in sample_lines)
        raise ApplyError(
            "removal_blocked",
            f"replacement {reason}（示例：{sample}）；"
            "包括删除、改缩进、重排、移入受管区块、用多行 HTML 注释/代码围栏包裹，"
            "以及仅在非受管末尾新增一行。默认拒绝以免误改人工记忆。"
            "如确认，请加 --allow-remove；旧全文与被改动/删除行会被归档。",
        )

    warnings = _budget_check(len(new_bytes_text), len(old_bytes_text), policy, allow_over_budget)
    result["warnings"] = warnings

    if dry_run:
        result["status"] = "dry_run"
        result["message"] = (
            f"[dry-run] 将用新全文替换 MEMORY.md：{len(old_bytes_text)} → {len(new_bytes_text)} bytes，"
            f"归档/改动 {len(archived_lines)} 行（其中非受管删除/改写 {len(removed_unmanaged)} 行，"
            f"非受管区是否改动={unmanaged_changed}）；不写远端/备份/ledger。"
        )
        return result

    # 1) 本地备份旧全文 + 归档被删除/改写的行
    backup_path_str: str | None = None
    archive_path_str: str | None = None
    if backup and existed:
        backup_dir, stamp = _prepare_backup_dir(name, state_path, moment)
        backup_path = _write_backup(backup_dir, stamp, old_bytes_text)
        backup_path_str = str(backup_path)
        if archived_lines:
            archive_path = backup_dir / f"removed-lines-{stamp}.md"
            header = "# 被 replacement 删除/改写的旧行（归档，非活跃记忆）\n\n"
            atomic_write_text(archive_path, header + "\n".join(archived_lines) + "\n")
            archive_path_str = str(archive_path)
        result["backup"] = backup_path_str
        result["archive"] = archive_path_str

    # 2) 乐观并发
    pre_text, pre_existed = await _read_optional(client)
    if pre_existed != existed or pre_text != old_text:
        raise ApplyError(
            "conflict",
            "MEMORY.md 在读取基线之后、写入之前发生了变化；已中止 replacement，未修改远端/ledger。"
            "请重新读取最新版本后再整理。",
        )

    # 3) 写入 + 回读校验（按归属安全回滚/保留第三方现场）
    await _write_and_verify(
        client,
        new_text,
        old_text,
        existed,
        lambda got: _verify_full(got, new_text),
        "verification_failed",
    )
    result["status"] = "applied"
    result["message"] = (
        f"已用本地新全文替换 MEMORY.md：{len(old_bytes_text)} → {len(new_bytes_text)} bytes；"
        f"归档/改动 {len(archived_lines)} 行（非受管删除/改写 {len(removed_unmanaged)} 行，"
        f"非受管区是否改动={unmanaged_changed}，均已归档）；回读校验通过。"
    )
    return result


async def apply_replacement(
    client: Any,
    new_text: str | bytes | bytearray,
    *,
    account: str | None = "main",
    state: Path | str | None = None,
    dry_run: bool = False,
    allow_over_budget: bool = False,
    allow_remove: bool = False,
    now: Any = None,
    policy: MemoryPolicy | None = None,
    backup: bool = True,
) -> dict[str, Any]:
    """用本地新全文替换远端 MEMORY.md（人工/agent 深度整理压缩用）。

    护栏：
    - 非空、合法 UTF-8 文本、受管标记成对；
    - 默认拒绝任何非受管内容改动（``allow_remove=True`` 才放行）：两侧先去受管
      区块，仅统一换行并忽略末尾空白/换行后，非受管区必须完全相同；删除、改写、
      重排、缩进改动、移入受管区块、多行 HTML 注释/代码围栏包裹、仅在非受管
      末尾新增一行都算改动，需要 allow_remove；
    - 删除的行（含被替换的旧受管条目）与旧全文归档到本地备份目录；
    - 超过 MEMORY.md hard 预算默认拒绝（``allow_over_budget`` 放行）；
    - 并发检测、回读校验、失败恢复旧文与 apply_proposal 相同；ledger 不变。
    """
    policy = policy or MemoryPolicy()
    moment = _now_moment(now)
    name = normalize_account(account)
    state_path = resolve_state(state)
    if isinstance(new_text, (bytes, bytearray)):
        try:
            new_text = bytes(new_text).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ApplyError("invalid_encoding", f"replacement 文件不是合法 UTF-8：{exc}") from exc
    if not isinstance(new_text, str):
        raise ApplyError("invalid_replacement", "replacement 必须是文本")
    if new_text.startswith("\ufeff"):
        new_text = new_text[1:]
    if "\x00" in new_text:
        raise ApplyError("invalid_encoding", "replacement 内容包含 NUL 字节，拒绝写入")
    if not new_text.strip():
        raise ApplyError("empty_replacement", "replacement 内容为空，拒绝清空 MEMORY.md")
    # 受管标记必须合法（若有），防止写入后无法识别区块
    managed_block_span(new_text)

    async def run_session() -> dict[str, Any]:
        return await _apply_replacement_session(
            client,
            new_text,
            name,
            state_path,
            policy,
            moment,
            dry_run,
            allow_over_budget,
            allow_remove,
            backup,
        )

    if dry_run:
        return await run_session()
    async with _account_apply_lock(name, state_path):
        return await run_session()


# --------------------------------------------------------------------------- 人类可读输出

def format_apply_result(result: Mapping[str, Any]) -> str:
    """把 apply_proposal/apply_replacement 的返回渲染为中文摘要。"""
    mode = result.get("mode", "proposal")
    status = result.get("status", "")
    lines: list[str] = []
    title = "候选合并" if mode == "proposal" else "全量替换"
    lines.append(f"=== 记忆回写结果（{title}）===")
    lines.append(f"状态：{status}")
    lines.append(f"大小：{result.get('bytes_before', 0)} → {result.get('bytes_after', 0)} bytes")
    if result.get("applied_ids"):
        lines.append(f"已应用候选（{len(result['applied_ids'])}）：{', '.join(result['applied_ids'])}")
    if status == "dry_run" and result.get("planned_ids"):
        lines.append(f"计划应用候选（{len(result['planned_ids'])}）：{', '.join(result['planned_ids'])}")
    skipped = result.get("skipped") or []
    if skipped:
        reasons = Counter(str(item.get("reason")) for item in skipped)
        summary = "，".join(f"{k}×{v}" for k, v in sorted(reasons.items()))
        lines.append(f"跳过（{len(skipped)}）：{summary}")
        for item in skipped[:10]:
            lines.append(f"  - {item.get('id')}: {item.get('reason')}")
    if mode == "replacement":
        lines.append(
            f"删除/改写行数：{result.get('removed_count', 0)}（其中非受管 {result.get('removed_unmanaged_count', 0)}）"
        )
    if result.get("backup"):
        lines.append(f"旧全文备份：{result['backup']}")
    if result.get("archive"):
        lines.append(f"移除内容归档：{result['archive']}")
    for warning in result.get("warnings") or []:
        lines.append(f"警告：{warning}")
    if result.get("message"):
        lines.append(str(result["message"]))
    return "\n".join(lines)
