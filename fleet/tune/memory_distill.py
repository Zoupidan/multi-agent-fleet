"""从每日笔记提取持久候选，并与 MEMORY.md/ledger/同批候选去重（纯本地、无 LLM）。

输入 ``{相对路径: 文本或字节}``，只解析 ``memory/YYYY-MM-DD.md`` 每日笔记：

- 结构化的 ``- [tag|level] text`` 主条目，续行与缩进子项归并进 text；
  ``claim: ...`` / ``sources: ...`` 子行保留 claim id 但不进入正文；
- 没有结构化标记的普通 bullet 只有在含“持久信号词”时才作为候选；
- About/说明行、进度流水账（progress 类 tag、纯工具调用计数、超长日志）跳过；
- 与 MEMORY.md 现有行用规范化字符 bigram Dice（默认 >=0.72）或包含关系去重；
- 与 ledger 已应用 claim/hash/candidate_id 去重；同批候选按日期新→旧处理，重复保留最新；
- 超过 400 字符的候选标记 ``suggest_detail=True``（建议人工确认是否下沉 Detail Files）；
- 输出确定性、JSON 可序列化的 proposal 与中文 Markdown 摘要。不会调用任何 LLM。
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

from ._common import atomic_write_text, iso_utc, resolve_today, utc_now
from ._text import bigram_similarity, decode_text, normalize_match, truncate_text
from .memory_apply import (
    candidate_hash,
    ledger_keys,
    make_candidate_id,
    memory_dedup_lines,
    normalize_ledger,
)
from .memory_policy import MemoryPolicy

__all__ = [
    "distill_memory",
    "render_proposal_markdown",
    "write_proposal",
    "proposal_to_json",
    "parse_note",
    "NOTE_RE",
]

PROPOSAL_VERSION = 1
NOTE_RE = re.compile(r"^memory/(\d{4}-\d{2}-\d{2})\.md$")

# 主条目：- [tag|level] text（也允许 * / +；tag/level 不含 ] |）
_STRUCTURED_RE = re.compile(
    r"^(?P<indent>[ \t]*)[-*+]\s+\[(?P<tag>[^\[\]|\r\n]+)\|(?P<level>[^\[\]|\r\n]+)\]\s*(?P<text>.+?)\s*$"
)
_BULLET_RE = re.compile(r"^(?P<indent>[ \t]*)[-*+]\s+(?P<text>.+?)\s*$")
_CLAIM_RE = re.compile(r"^[ \t]*(?:[-*+]\s+)?(?P<key>claim|sources?)\s*[:：]\s*(?P<value>.*?)\s*$", re.IGNORECASE)
_HEADING_RE = re.compile(r"^[ \t]{0,3}#{1,6}\s")
_FENCE_RE = re.compile(r"^[ \t]*(?:```|~~~)")
_BLOCK_START_RE = re.compile(r"^[ \t]*(?:>|\||```|---|\*\*\*|___)")
_BLANK_RE = re.compile(r"^\s*$")

_SIGNAL_RE = re.compile(
    r"决定|定稿|确认|以后|取消|改为|不要|必须|实测|当前|结论|规则|偏好|约定|禁止|长期|永久|始终|一律|"
    r"默认|要求|记住|明确|最终|拍板|生效|不再|改用|采用|选择|标准|"
    r"decided|confirmed|must|never|always|prefer|preference|rule|conclusion|from\s+now\s+on|cancel|instead",
    re.IGNORECASE,
)
# 更强的“持久决定”词：判断进度流水时用于豁免（例如“实测 3 次后得出结论”）
_STRONG_SIGNAL_RE = re.compile(
    r"决定|定稿|确认|以后|取消|改为|不要|必须|结论|规则|偏好|约定|禁止|长期|永久|一律|默认|要求|记住|"
    r"拍板|最终|生效|不再|改用|采用|标准|始终|永不|严禁|"
    r"decided|confirmed|must|never|always|prefer|rule|conclusion|cancel|instead",
    re.IGNORECASE,
)
_ABOUT_TAGS = {"about", "说明", "meta", "disclaimer"}
# 仅匹配明确的“About this file”平台样板；不再把“注：/说明：/备注：”等普通正文当 About
_ABOUT_RE = re.compile(
    r"^\s*\*{0,2}\s*About\s+this\s+file\b",
    re.IGNORECASE,
)
_PROGRESS_TAGS = {
    "progress",
    "log",
    "trace",
    "debug",
    "worklog",
    "流水",
    "进度",
    "工具调用",
    "tool_calls",
    "tool_calls_log",
    "chore",
}
_TOOL_COUNT_RE = re.compile(
    r"(?:调用|执行|尝试|提交|请求|运行|轮询|检查|重试|生成)(?:了)?\s*\d+\s*次|"
    r"(?:工具调用|tool[_ ]?calls?|attempts?|retries?)\s*[:：=]?\s*\d+|"
    r"\b\d+\s*(?:calls?|attempts?|retries?)\b",
    re.IGNORECASE,
)
_LOG_MARKER_RE = re.compile(
    r"\b(?:INFO|DEBUG|WARN|WARNING|ERROR|TRACE)\b|traceback|tool_call|step\s*\d+\s*[:：]|"
    r"^\s*\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------- 解析

def _indent_width(text: str) -> int:
    return len(text.expandtabs(4))


def _about_line(text: str, tag: str | None) -> bool:
    """结构化条目只按 tag ∈ _ABOUT_TAGS；普通 bullet 只匹配明确 About this file 样板。"""
    if tag is not None:
        return tag.strip().lower() in _ABOUT_TAGS
    return bool(_ABOUT_RE.match(text.strip()))


def _looks_like_progress(text: str, tag: str | None) -> bool:
    """进度流水账启发式：progress tag、纯工具调用计数、或超长日志且无强持久信号词。"""
    tag_l = (tag or "").strip().lower()
    if tag_l in _PROGRESS_TAGS:
        return True
    strong = bool(_STRONG_SIGNAL_RE.search(text))
    if len(text) > 1500 and _LOG_MARKER_RE.search(text) and not strong:
        return True
    # 没有结构化 tag 的普通 bullet：工具调用次数流水且无明确持久决定词则跳过
    if tag is None and _TOOL_COUNT_RE.search(text) and not strong:
        return True
    return False


def _finish_entry(
    text: str,
    tag: str | None,
    level: str | None,
    claim: str | None,
    source: str,
    day: str,
    lineno: int,
) -> dict[str, Any]:
    tags: list[str] = []
    if tag is not None:
        tags.append(tag.strip().lower())
        if level is not None:
            tags.append(level.strip().lower())
    return {
        "text": re.sub(r"\s+", " ", text).strip(),
        "tag": tag.strip().lower() if tag is not None else None,
        "level": level.strip().lower() if level is not None else None,
        "tags": tags,
        "claim": claim.strip() if isinstance(claim, str) and claim.strip() else None,
        "source": source,
        "date": day,
        "line": lineno,
    }


def parse_note(text: str, source: str, day: str) -> list[dict[str, Any]]:
    """解析一篇每日笔记的条目（主条目 + 续行/子项归并 + claim/sources 子行）。

    返回条目列表，每项含 text/tag/level/tags/claim/source/date/line。纯解析，
    不做筛选/去重（由 ``distill_memory`` 完成）。
    """
    lines = decode_text(text).splitlines()
    entries: list[dict[str, Any]] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if _BLANK_RE.match(line) or _HEADING_RE.match(line) or _FENCE_RE.match(line):
            i += 1
            continue
        sm = _STRUCTURED_RE.match(line)
        bm = None if sm else _BULLET_RE.match(line)
        match = sm or bm
        if match is None:
            i += 1
            continue
        groups = match.groupdict()
        base_indent = _indent_width(groups.get("indent") or "")
        text = (groups.get("text") or "").strip()
        tag = groups.get("tag") if sm else None
        level = groups.get("level") if sm else None
        claim: str | None = None
        lineno = i + 1
        i += 1
        in_sources = False
        source_indent = 0
        while i < n:
            nxt = lines[i]
            if _BLANK_RE.match(nxt) or _HEADING_RE.match(nxt) or _FENCE_RE.match(nxt):
                break
            cm = _CLAIM_RE.match(nxt)
            if cm:
                key = cm.group("key").lower()
                if key == "claim":
                    if claim is None:
                        claim = cm.group("value").strip()
                    in_sources = False
                    source_indent = 0
                else:
                    # 仅当 sources: 后没有内联值时才进入“来源列表”跳过模式
                    if cm.group("value").strip():
                        in_sources = False
                        source_indent = 0
                    else:
                        in_sources = True
                        source_indent = _indent_width(nxt[: len(nxt) - len(nxt.lstrip())])
                i += 1
                continue
            sub_bullet = _BULLET_RE.match(nxt)
            if sub_bullet is not None:
                sub_indent = _indent_width(sub_bullet.group("indent") or "")
                if sub_indent > base_indent:
                    if in_sources and sub_indent > source_indent:
                        # sources: 列表下的子项属于来源，不并入正文
                        i += 1
                        continue
                    in_sources = False
                    text = f"{text} {sub_bullet.group('text').strip()}".strip()
                    i += 1
                    continue
                break
            if nxt[:1] in (" ", "\t"):
                line_indent = _indent_width(nxt[: len(nxt) - len(nxt.lstrip())])
                if in_sources and line_indent > source_indent:
                    i += 1
                    continue
                in_sources = False
                if line_indent <= base_indent:
                    break
                text = f"{text} {nxt.strip()}".strip()
                i += 1
                continue
            if _BLOCK_START_RE.match(nxt):
                break
            if in_sources:
                # 无缩进的普通行意味着 sources 块结束、条目也结束
                break
            # 无缩进的续行（markdown 软换行）
            text = f"{text} {nxt.strip()}".strip()
            i += 1
        entries.append(_finish_entry(text, tag, level, claim, source, day, lineno))
    return entries


# --------------------------------------------------------------------------- 去重/评分

def _candidate_score(entry: Mapping[str, Any], suggest_detail: bool) -> float:
    score = 0.4
    tag = entry.get("tag")
    if tag is not None:
        score += 0.2
    if entry.get("claim"):
        score += 0.15
    if tag in {"decision", "preference", "rule", "fact", "定稿", "决定", "偏好", "规则"}:
        score += 0.1
    if _SIGNAL_RE.search(str(entry.get("text") or "")):
        score += 0.1
    if suggest_detail:
        score -= 0.05
    return round(max(0.0, min(1.0, score)), 2)


def _matches_line(
    norm: str,
    line_norm: str,
    threshold: float,
    min_chars: int,
    containment_ratio: float = 0.5,
) -> bool:
    if not norm or not line_norm:
        return False
    if norm == line_norm:
        return True
    if (
        len(norm) >= min_chars
        and norm in line_norm
        and len(norm) / len(line_norm) >= containment_ratio
    ):
        return True
    if (
        len(line_norm) >= min_chars
        and line_norm in norm
        and len(line_norm) / len(norm) >= containment_ratio
    ):
        return True
    shorter, longer = (norm, line_norm) if len(norm) <= len(line_norm) else (line_norm, norm)
    if len(longer) and len(shorter) / len(longer) < 0.45:
        return False
    return bigram_similarity(norm, line_norm, normalized=True) >= threshold


def distill_memory(
    files: Mapping[str, str | bytes],
    *,
    policy: MemoryPolicy | None = None,
    now: Any = None,
    since_days: int | None = None,
    ledger: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    source: str = "memory/",
) -> dict[str, Any]:
    """从每日笔记生成候选 proposal（不写远端、不写文件）。

    :param files: ``{相对路径: 文本或字节}``；只读取 ``memory/YYYY-MM-DD.md`` 与 ``MEMORY.md``。
    :param now: 用于 created_at 与 since_days 的当前时间（测试可注入）。
    :param since_days: 只考虑不超过 N 天的每日笔记；None 表示全部。
    :param ledger: 已应用 ledger（dict/list/None），用于 claim/hash/id 去重。
    :param source: 写入 proposal 顶层 source 的来源标签。
    """
    policy = policy or MemoryPolicy()
    moment = utc_now(now if isinstance(now, (str, type(None))) or hasattr(now, "hour") else None)
    today = resolve_today(now)
    if since_days is not None:
        since_days = int(since_days)
        if since_days < 0:
            raise ValueError("since_days 不能为负")

    # ---- 规整文件输入
    texts: dict[str, str] = {}
    for raw_path, content in (files or {}).items():
        key = str(raw_path).replace("\\", "/")
        while key.startswith("./"):
            key = key[2:]
        if not key or key.startswith("/") or ".." in key.split("/"):
            continue
        if isinstance(content, str):
            texts[key] = content
        elif isinstance(content, (bytes, bytearray)):
            texts[key] = bytes(content).decode("utf-8", errors="replace")

    notes: list[tuple[str, str, date]] = []
    for path in sorted(texts):
        match = NOTE_RE.match(path)
        if not match:
            continue
        try:
            day = date.fromisoformat(match.group(1))
        except ValueError:
            continue
        notes.append((path, match.group(1), day))
    total_notes = len(notes)
    cutoff: date | None = today - timedelta(days=since_days) if since_days is not None else None
    considered = [n for n in notes if cutoff is None or n[2] >= cutoff]
    notes_skipped_by_age = total_notes - len(considered)
    # 日期新→旧；同日按路径降序，保证确定性且冲突时保留更新笔记
    considered.sort(key=lambda item: (item[2], item[0]), reverse=True)

    memory_text = texts.get("MEMORY.md", "")
    existing_memory_bytes = len(memory_text.encode("utf-8"))
    existing_lines: list[str] = []
    # 排除 HTML 注释、平台 About 样板、标题与受管元数据；受管区块仅取条目正文。
    for line in memory_dedup_lines(memory_text):
        norm_line = normalize_match(line)
        if norm_line:
            existing_lines.append(norm_line)

    ledger_norm = normalize_ledger(ledger) if ledger is not None else normalize_ledger(None)
    ledger_claims, ledger_hashes, ledger_ids = ledger_keys(ledger_norm)

    candidates: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    by_reason: Counter[str] = Counter()
    skipped_truncated = False
    entries_parsed = 0

    def skip(entry_text: str, reason: str) -> None:
        nonlocal skipped_truncated
        by_reason[reason] += 1
        if len(skipped) < policy.max_skipped:
            skipped.append({"text": truncate_text(entry_text, 200), "reason": reason})
        else:
            skipped_truncated = True

    batch_norms: list[str] = []
    batch_claims: set[str] = set()
    batch_hashes: set[str] = set()
    batch_ids: set[str] = set()
    min_chars = policy.distill_match_min_chars
    containment_ratio = policy.containment_min_ratio

    for path, day_str, _day in considered:
        parsed = parse_note(texts[path], path, day_str)
        entries_parsed += len(parsed)
        for entry in parsed:
            text = entry["text"]
            tag = entry["tag"]
            if _about_line(text, tag):
                skip(text, "about_line")
                continue
            if _looks_like_progress(text, tag):
                skip(text, "progress_log")
                continue
            structured = tag is not None
            has_signal = bool(_SIGNAL_RE.search(text))
            if not structured and not has_signal:
                skip(text, "no_persistent_signal")
                continue

            norm = normalize_match(text)
            suggest_detail = len(text) > policy.detail_chars
            claim = entry["claim"]
            digest = candidate_hash(text)
            cid = make_candidate_id(text, claim)

            reason: str | None = None
            if claim and claim in ledger_claims:
                reason = "duplicate_ledger_claim"
            elif digest in ledger_hashes:
                reason = "duplicate_ledger_hash"
            elif cid in ledger_ids:
                reason = "duplicate_ledger_id"
            elif any(
                _matches_line(
                    norm,
                    line_norm,
                    policy.distill_similarity,
                    min_chars,
                    containment_ratio,
                )
                for line_norm in existing_lines
            ):
                reason = "duplicate_existing"
            elif claim and claim in batch_claims:
                reason = "duplicate_batch_claim"
            elif digest in batch_hashes or cid in batch_ids:
                reason = "duplicate_batch"
            elif any(
                (norm and other == norm)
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
                or (
                    len(other) > 0
                    and len(norm) > 0
                    and min(len(norm), len(other)) / max(len(norm), len(other)) >= 0.45
                    and bigram_similarity(norm, other, normalized=True) >= policy.distill_similarity
                )
                for other in batch_norms
            ):
                reason = "duplicate_batch"
            if reason is not None:
                skip(text, reason)
                continue

            candidates.append(
                {
                    "id": cid,
                    "text": text,
                    "source": path,
                    "date": day_str,
                    "tags": entry["tags"],
                    "claim": claim,
                    "suggest_detail": bool(suggest_detail),
                    "score": _candidate_score(entry, suggest_detail),
                }
            )
            batch_norms.append(norm)
            if claim:
                batch_claims.add(claim)
            batch_hashes.add(digest)
            batch_ids.add(cid)

    total_skipped = sum(by_reason.values())
    proposal: dict[str, Any] = {
        "version": PROPOSAL_VERSION,
        "created_at": iso_utc(moment),
        "source": source,
        "existing_memory_bytes": existing_memory_bytes,
        "candidates": candidates,
        "skipped": skipped,
        "stats": {
            "notes_total": total_notes,
            "notes_considered": len(considered),
            "notes_skipped_by_age": notes_skipped_by_age,
            "entries_parsed": entries_parsed,
            "candidates": len(candidates),
            "skipped": total_skipped,
            "skipped_truncated": bool(skipped_truncated),
            "by_reason": dict(sorted(by_reason.items())),
            "suggest_detail": sum(1 for c in candidates if c["suggest_detail"]),
            "with_claim": sum(1 for c in candidates if c["claim"]),
        },
    }
    return proposal


# --------------------------------------------------------------------------- 输出

def proposal_to_json(proposal: Mapping[str, Any]) -> str:
    """确定性 JSON 文本（sort_keys、UTF-8、2 空格缩进、结尾换行）。"""
    return json.dumps(proposal, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def write_proposal(path: Path | str, proposal: Mapping[str, Any]) -> Path:
    """原子写入 UTF-8 proposal JSON。"""
    return atomic_write_text(Path(path), proposal_to_json(proposal))


def render_proposal_markdown(proposal: Mapping[str, Any], *, max_text_chars: int = 220) -> str:
    """把 proposal 渲染成中文 Markdown 摘要（供人工审核）。"""
    stats = proposal.get("stats") or {}
    candidates = proposal.get("candidates") or []
    lines: list[str] = []
    lines.append("# 沉淀记忆候选提案")
    lines.append("")
    lines.append(f"- 生成时间（UTC）：{proposal.get('created_at')}")
    lines.append(f"- 来源：{proposal.get('source')}")
    lines.append(f"- 现有 MEMORY.md：{proposal.get('existing_memory_bytes', 0)} bytes")
    lines.append(
        f"- 每日笔记：{stats.get('notes_total', 0)} 篇（纳入 {stats.get('notes_considered', 0)} 篇，"
        f"按时间过滤 {stats.get('notes_skipped_by_age', 0)} 篇）；解析条目 {stats.get('entries_parsed', 0)}"
    )
    lines.append(
        f"- 候选 {len(candidates)} 条；跳过 {stats.get('skipped', 0)} 条"
        + ("（跳过列表已截断）" if stats.get("skipped_truncated") else "")
        + f"；建议下沉 Detail Files {stats.get('suggest_detail', 0)} 条"
    )
    if stats.get("by_reason"):
        reasons = "，".join(f"{k}={v}" for k, v in stats["by_reason"].items())
        lines.append(f"- 跳过原因：{reasons}")
    lines.append("")
    lines.append("## 候选（需人工审核；本工具不会自动写入，apply 时才回写受管区块）")
    lines.append("")
    if not candidates:
        lines.append("（无新候选）")
    for index, cand in enumerate(candidates, 1):
        tags = "/".join(str(t) for t in (cand.get("tags") or [])) or "plain"
        claim = cand.get("claim")
        claim_part = f"，claim={claim}" if claim else ""
        detail_part = "，**建议下沉 Detail Files**" if cand.get("suggest_detail") else ""
        lines.append(
            f"{index}. `{cand.get('id')}` [{cand.get('date')}]（{tags}，score={cand.get('score')}{claim_part}{detail_part}）"
        )
        lines.append(f"   - 来源：{cand.get('source')}")
        lines.append(f"   - 内容：{truncate_text(str(cand.get('text', '')), max_text_chars)}")
    if proposal.get("skipped"):
        lines.append("")
        lines.append("## 已跳过（截断展示）")
        lines.append("")
        for item in proposal["skipped"][:30]:
            lines.append(f"- [{item.get('reason')}] {truncate_text(str(item.get('text', '')), 100)}")
        if len(proposal["skipped"]) > 30:
            lines.append(f"- …其余 {len(proposal['skipped']) - 30} 条见 proposal JSON")
    return "\n".join(lines) + "\n"
