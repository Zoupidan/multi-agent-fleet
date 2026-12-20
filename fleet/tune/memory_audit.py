"""沉淀记忆体检（纯函数）：预算、重复、失效引用、长行、索引与旧笔记。

输入是 ``{相对路径: 文本或字节}``（如 ``MEMORY.md``、``memory/2026-12-19.md``），
输出 JSON 可序列化的结构化报告。不读网络、不调用 LLM、不修改任何文件。
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Any, Iterable, Mapping

from ._common import iso_utc, resolve_today, utc_now
from ._text import (
    bigram_similarity,
    canonical_line,
    decode_text,
    estimate_tokens,
    normalize_match,
    redact_evidence,
)
from .memory_policy import MemoryPolicy, StalePattern, normalize_stale_patterns

__all__ = [
    "audit_memory",
    "format_audit_report",
    "has_blocking_issues",
    "NOTE_DATE_RE",
    "STRUCTURED_ENTRY_RE",
    "CLAIM_LINE_RE",
]

REPORT_VERSION = 1

NOTE_PATH_RE = re.compile(r"^memory/(\d{4}-\d{2}-\d{2})\.md$")
NOTE_DATE_RE = NOTE_PATH_RE  # 兼容别名
STRUCTURED_ENTRY_RE = re.compile(r"^\s*[-*+]\s*\[[^\]\|\r\n]+\|[^\]\|\r\n]+\]\s*\S")
CLAIM_LINE_RE = re.compile(r"^\s*(?:[-*+]\s+)?claim\s*[:：]\s*\S", re.IGNORECASE)
DETAIL_INDEX_RE = re.compile(r"detail\s+files", re.IGNORECASE)
DATE_RE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
COMPLETION_RE = re.compile(
    r"已完成|完成|已归档|归档到|已修复|已解决|已上线|已交付|已处理|已验收|已部署|已落地|落地|结案|已关闭"
)
NOT_DONE_RE = re.compile(r"未完成|尚未|待完成|待办|计划中|计划于|进行中|TODO|TBD", re.IGNORECASE)

# 同一行出现这些词说明是在警告/否定/替代旧工具，不算失效引用。
NEGATION_CONTEXT_RE = re.compile(
    r"作废|旧版|旧名|旧称|旧接口|旧工具|已废弃|废弃|弃用|停用|已删除|已移除|已下线|已替换|"
    r"取代|代替|替代|不要|勿用|别用|禁用|禁止|不再|改用|改为|替换为|迁移到|"
    r"deprecated|obsolete|removed|replaced|do\s+not\s+use|don't\s+use|no\s+longer",
    re.IGNORECASE,
)

_SEVERITIES = ("info", "warn", "hard")
_SEVERITY_WEIGHT = {"info": 1, "warn": 4, "hard": 15}


def _normalize_key(raw: Any) -> str:
    """把输入键规整为受控 POSIX 相对路径；非法则抛 ValueError。"""
    if not isinstance(raw, str):
        raise ValueError(f"路径必须是字符串: {raw!r}")
    key = raw.replace("\\", "/")
    while key.startswith("./"):
        key = key[2:]
    return key


def _is_safe_key(key: str) -> bool:
    if not key or key.startswith("/") or re.match(r"^[A-Za-z]:", key):
        return False
    parts = key.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    return True


def _parse_date(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def audit_memory(
    files: Mapping[str, str | bytes],
    *,
    policy: MemoryPolicy | None = None,
    now: Any = None,
    stale_patterns: Iterable[Any] | Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """体检一组记忆文件，返回结构化报告。

    :param files: ``{相对路径: 文本或字节}``；非 ``.md`` 文件忽略。
    :param policy: 预算/阈值；默认 ``MemoryPolicy()``。
    :param now: 用于判断“旧笔记/旧完成细节”的日期（date/datetime/ISO 字符串）。
    :param stale_patterns: 自定义废弃引用规则（dict/StalePattern 列表）；None 用内置 JSON。
    """
    policy = policy or MemoryPolicy()
    moment = utc_now(now if isinstance(now, (str, type(None))) or hasattr(now, "hour") else None)
    today = resolve_today(now)
    generated_at = iso_utc(moment)

    texts: dict[str, str] = {}
    sizes: dict[str, int] = {}
    ignored_paths: list[str] = []
    for raw_key, content in (files or {}).items():
        try:
            key = _normalize_key(raw_key)
        except ValueError:
            ignored_paths.append(str(raw_key))
            continue
        if not _is_safe_key(key):
            ignored_paths.append(key)
            continue
        if isinstance(content, str):
            text = content
            size = len(content.encode("utf-8"))
        elif isinstance(content, (bytes, bytearray)):
            raw = bytes(content)
            size = len(raw)
            text = raw.decode("utf-8", errors="replace")
        else:
            ignored_paths.append(key)
            continue
        if not key.lower().endswith(".md"):
            ignored_paths.append(key)
            continue
        texts[key] = text
        sizes[key] = size

    patterns: list[StalePattern] = normalize_stale_patterns(stale_patterns)
    compiled: list[tuple[StalePattern, re.Pattern[str]]] = [
        (p, re.compile(p.pattern, re.IGNORECASE)) for p in patterns
    ]

    issues: list[dict[str, Any]] = []

    def add_issue(
        severity: str,
        code: str,
        file: str,
        message: str,
        evidence: str = "",
        **extra: Any,
    ) -> None:
        issue: dict[str, Any] = {
            "severity": severity,
            "code": code,
            "file": file,
            "message": message,
            "evidence": evidence,
        }
        issue.update(extra)
        issues.append(issue)

    # ------------------------------------------------------------------ 文件分类
    standing_paths: list[str] = []
    note_paths: list[str] = []
    other_paths: list[str] = []
    for path in sorted(texts):
        if "/" not in path:
            standing_paths.append(path)
        elif NOTE_PATH_RE.match(path):
            note_paths.append(path)
        else:
            other_paths.append(path)

    file_reports: list[dict[str, Any]] = []
    for path in sorted(texts):
        text = texts[path]
        size = sizes[path]
        lines = len(text.splitlines())
        tokens = estimate_tokens(text)
        if "/" not in path:
            warn, hard = policy.budget_for(path)
            status = "hard" if size > hard else "warn" if size > warn else "ok"
            if status == "hard":
                add_issue(
                    "hard",
                    "BUDGET_FILE_HARD",
                    path,
                    f"{path} 为 {size} 字节，超过 hard 阈值 {hard} 字节（{lines} 行），建议立即下沉/压缩旧细节。",
                    f"{size} bytes / {lines} lines / ~{tokens} tokens",
                )
            elif status == "warn":
                add_issue(
                    "warn",
                    "BUDGET_FILE_WARN",
                    path,
                    f"{path} 为 {size} 字节，超过 warn 阈值 {warn} 字节（{lines} 行），建议整理旧细节。",
                    f"{size} bytes / {lines} lines / ~{tokens} tokens",
                )
            file_reports.append(
                {
                    "path": path,
                    "group": "standing",
                    "bytes": size,
                    "lines": lines,
                    "tokens": tokens,
                    "warn": warn,
                    "hard": hard,
                    "status": status,
                }
            )
        else:
            file_reports.append(
                {
                    "path": path,
                    "group": "note" if path in note_paths else "other",
                    "bytes": size,
                    "lines": lines,
                    "tokens": tokens,
                    "warn": None,
                    "hard": None,
                    "status": "ok",
                }
            )

    standing_bytes = sum(sizes[p] for p in standing_paths)
    standing_status = (
        "hard"
        if standing_bytes > policy.standing_hard
        else "warn"
        if standing_bytes > policy.standing_warn
        else "ok"
    )
    if standing_status == "hard":
        add_issue(
            "hard",
            "BUDGET_TOTAL_HARD",
            "(standing)",
            f"站立文件合计 {standing_bytes} 字节，超过 hard 阈值 {policy.standing_hard} 字节；每轮注入上下文过长会导致注意力稀释。",
            f"{len(standing_paths)} files / {standing_bytes} bytes",
        )
    elif standing_status == "warn":
        add_issue(
            "warn",
            "BUDGET_TOTAL_WARN",
            "(standing)",
            f"站立文件合计 {standing_bytes} 字节，超过 warn 阈值 {policy.standing_warn} 字节，建议把旧细节下沉。",
            f"{len(standing_paths)} files / {standing_bytes} bytes",
        )

    # ------------------------------------------------------------------ 每日笔记
    note_stats: dict[str, Any] = {
        "count": len(note_paths),
        "bytes": sum(sizes[p] for p in note_paths),
        "date_min": None,
        "date_max": None,
        "entries": 0,
        "fact_entries": 0,
        "claims": 0,
        "old_count": 0,
        "old": [],
        "max_age_days": policy.note_max_age_days,
    }
    cutoff_date = today - timedelta(days=policy.note_max_age_days)
    note_dates: list[date] = []
    for path in note_paths:
        match = NOTE_PATH_RE.match(path)
        assert match is not None
        day = _parse_date(match.group(1))
        if day is not None:
            note_dates.append(day)
        text = texts[path]
        for line in text.splitlines():
            if STRUCTURED_ENTRY_RE.match(line):
                note_stats["entries"] += 1
                note_stats["fact_entries"] += 1
            if CLAIM_LINE_RE.match(line):
                note_stats["claims"] += 1
        if day is not None and day < cutoff_date:
            note_stats["old"].append(path)
            add_issue(
                "info",
                "OLD_NOTE",
                path,
                f"每日笔记 {match.group(1)} 距今天超过 {policy.note_max_age_days} 天，可归档到 Detail Files 或外部归档（仅提示，不自动删除）。",
                f"date={match.group(1)} / {sizes[path]} bytes",
            )
    note_stats["old_count"] = len(note_stats["old"])
    if note_dates:
        note_stats["date_min"] = min(note_dates).isoformat()
        note_stats["date_max"] = max(note_dates).isoformat()

    # ------------------------------------------------------------------ 行级扫描（重复/长行/失效引用）
    entries: list[dict[str, Any]] = []
    for path in sorted(texts):
        in_fence = False
        for lineno, line in enumerate(texts[path].splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_fence = not in_fence
                continue
            if not stripped:
                continue
            # 失效引用：即使代码围栏里也检查；注释/分隔符/表格分隔线跳过
            if not stripped.startswith("<!--"):
                for pattern, regex in compiled:
                    if regex.search(line) and not NEGATION_CONTEXT_RE.search(line):
                        replacement = pattern.replacement
                        msg = pattern.message or f"引用了已废弃的 {pattern.id}"
                        if replacement:
                            msg += f"，现行工具为 {replacement}"
                        add_issue(
                            "warn",
                            "STALE_REFERENCE",
                            path,
                            f"{msg}；如为故意保留的旧名说明，请在行内注明“已作废/旧版/取代”等警告语境。",
                            redact_evidence(stripped, 90),
                            line=lineno,
                            pattern_id=pattern.id,
                        )
            if in_fence:
                continue
            if stripped.startswith("<!--"):
                continue
            if len(line) > policy.long_line_chars:
                add_issue(
                    "warn",
                    "LONG_LINE",
                    path,
                    f"第 {lineno} 行长度 {len(line)} 字符，超过 {policy.long_line_chars}；建议拆成要点或下沉 Detail Files/每日笔记。",
                    redact_evidence(stripped, 70),
                    line=lineno,
                    length=len(line),
                )
            if stripped.startswith("|") and set(stripped) <= set("|-: "):
                continue
            canon = canonical_line(line)
            if len(canon) < policy.duplicate_min_chars:
                continue
            norm = normalize_match(line)
            if len(norm) < 4:
                continue
            entries.append(
                {
                    "path": path,
                    "line": lineno,
                    "raw": stripped,
                    "canon": canon,
                    "norm": norm,
                }
            )

    duplicates: list[dict[str, Any]] = []
    duplicate_issue_cap = 100

    # 完全重复（规范后相等）
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for entry in entries:
        groups[entry["canon"]].append(entry)
    canon_multi: set[str] = set()
    for canon, group in groups.items():
        if len(group) < 2:
            continue
        canon_multi.add(canon)
        paths = sorted({g["path"] for g in group})
        locations = [f"{g['path']}:{g['line']}" for g in group]
        cross_file = len(paths) > 1
        dup = {
            "kind": "canonical",
            "similarity": 1.0,
            "paths": paths,
            "locations": locations,
            "count": len(group),
            "cross_file": cross_file,
            "excerpt": redact_evidence(group[0]["raw"], 80),
        }
        duplicates.append(dup)
        if sum(1 for d in duplicates if d["kind"] == "canonical") <= duplicate_issue_cap:
            add_issue(
                "warn",
                "DUPLICATE_LINE",
                group[0]["path"],
                f"发现规范后完全相同的重复行 {len(group)} 次（{'跨文件' if cross_file else '同文件'}）；建议保留一处权威表述。",
                dup["excerpt"],
                paths=paths,
                locations=locations,
                similarity=1.0,
                cross_file=cross_file,
            )

    # 近重复：对不在完全重复组里的行做贪心聚类
    near_groups: list[dict[str, Any]] = []
    threshold = policy.duplicate_similarity
    for entry in entries:
        if entry["canon"] in canon_multi:
            continue
        norm = entry["norm"]
        placed = False
        for cluster in near_groups:
            rep = cluster["rep"]
            rnorm = rep["norm"]
            # 长度差异过大时 Dice 不会高，先剪枝
            if min(len(norm), len(rnorm)) / max(1, max(len(norm), len(rnorm))) < 0.35:
                continue
            sim = bigram_similarity(norm, rnorm, normalized=True)
            if sim >= threshold:
                cluster["members"].append(entry)
                cluster["scores"].append(sim)
                placed = True
                break
        if not placed:
            near_groups.append({"rep": entry, "members": [entry], "scores": [1.0]})
    for cluster in near_groups:
        members = cluster["members"]
        if len(members) < 2:
            continue
        best_sim = max(cluster["scores"])
        paths = sorted({m["path"] for m in members})
        locations = [f"{m['path']}:{m['line']}" for m in members]
        cross_file = len(paths) > 1
        dup = {
            "kind": "near",
            "similarity": round(best_sim, 3),
            "paths": paths,
            "locations": locations,
            "count": len(members),
            "cross_file": cross_file,
            "excerpt": redact_evidence(cluster["rep"]["raw"], 80),
        }
        duplicates.append(dup)
        if sum(1 for d in duplicates if d["kind"] == "near") <= duplicate_issue_cap:
            add_issue(
                "warn",
                "NEAR_DUPLICATE_LINE",
                members[0]["path"],
                f"发现高相似近重复行 {len(members)} 处（最高 bigram 相似度 {best_sim:.2f}）；建议核对并合并为一条。",
                dup["excerpt"],
                paths=paths,
                locations=locations,
                similarity=dup["similarity"],
                cross_file=cross_file,
            )

    # ------------------------------------------------------------------ MEMORY.md 结构启发式
    memory_text = texts.get("MEMORY.md")
    detail_hints = 0
    missing_detail_index = False
    if memory_text is not None and memory_text.strip():
        if not DETAIL_INDEX_RE.search(memory_text):
            missing_detail_index = True
            add_issue(
                "warn",
                "MISSING_DETAIL_FILES",
                "MEMORY.md",
                "MEMORY.md 未包含 `Detail Files` 索引；建议保留该入口，把长细节与长期规则分层，避免上下文腐烂。",
                "未找到 'Detail Files'",
            )
        in_detail_section = False
        hint_cutoff = today - timedelta(days=policy.detail_min_age_days)
        for lineno, line in enumerate(memory_text.splitlines(), 1):
            stripped = line.strip()
            if re.match(r"^#{1,6}\s+", stripped):
                in_detail_section = bool(DETAIL_INDEX_RE.search(stripped))
                continue
            if in_detail_section:
                continue
            if len(stripped) < policy.detail_min_line_chars:
                continue
            if not COMPLETION_RE.search(stripped) or NOT_DONE_RE.search(stripped):
                continue
            old_dates: list[date] = []
            for match in DATE_RE.finditer(stripped):
                day = _parse_date(f"{match.group(1)}-{match.group(2)}-{match.group(3)}")
                if day is not None and day <= hint_cutoff:
                    old_dates.append(day)
            if not old_dates:
                continue
            if detail_hints >= policy.max_detail_hints:
                continue
            detail_hints += 1
            add_issue(
                "info",
                "OLD_COMPLETED_DETAIL",
                "MEMORY.md",
                f"第 {lineno} 行是带旧日期（{min(old_dates).isoformat()}）的完成细节，可考虑下沉到 Detail Files（启发式提示，不是错误）。",
                redact_evidence(stripped, 80),
                line=lineno,
            )

    # ------------------------------------------------------------------ 汇总/评分/建议
    counts = Counter(issue["severity"] for issue in issues)
    by_severity = {sev: int(counts.get(sev, 0)) for sev in _SEVERITIES}
    health = "hard" if by_severity["hard"] else "warn" if by_severity["warn"] else "ok"
    score = max(0, 100 - sum(_SEVERITY_WEIGHT[s] * by_severity[s] for s in _SEVERITIES))
    score = min(100, score)

    largest_files = [
        {"path": r["path"], "bytes": r["bytes"]}
        for r in sorted(file_reports, key=lambda r: (-r["bytes"], r["path"]))[:5]
    ]
    recommendations: list[str] = []
    over_budget = [r for r in file_reports if r["group"] == "standing" and r["status"] != "ok"]
    if over_budget:
        worst = sorted(over_budget, key=lambda r: (-r["bytes"], r["path"]))[0]
        recommendations.append(
            f"优先整理 {worst['path']}（{worst['bytes']} bytes，状态 {worst['status']}）：把旧完成细节下沉到 Detail Files/每日笔记，合并重复规则，再考虑蒸馏。"
        )
    if standing_status != "ok":
        recommendations.append(
            f"站立文件合计 {standing_bytes} bytes（{standing_status}）；站立文件每轮都注入，优先压缩重复与低价值细节。"
        )
    dup_count = len(duplicates)
    if dup_count:
        recommendations.append(f"发现 {dup_count} 组重复/近重复行：保留一处权威表述，其余删除或改为引用。")
    stale_count = by_severity_code(issues, "STALE_REFERENCE")
    if stale_count:
        recommendations.append(f"修正 {stale_count} 处已废弃/失效的工具引用，统一为现行名称；若是历史说明请补“已作废/旧版”警告语境。")
    long_count = by_severity_code(issues, "LONG_LINE")
    if long_count:
        recommendations.append(f"有 {long_count} 行超过 {policy.long_line_chars} 字符：拆成要点或下沉 Detail Files。")
    if missing_detail_index:
        recommendations.append("在 MEMORY.md 增加/保留 `Detail Files` 索引，让 MEMORY.md 只留长期规则与索引。")
    if detail_hints:
        recommendations.append(f"有 {detail_hints} 条带日期的旧完成细节可考虑下沉 Detail Files。")
    if note_stats["old_count"]:
        recommendations.append(
            f"有 {note_stats['old_count']} 篇每日笔记超过 {policy.note_max_age_days} 天：可作为旧笔记候选归档（工具不会自动删除）。"
        )
    if not recommendations:
        recommendations.append("未发现明显记忆腐坏信号；可继续定期 snapshot → audit → distill → apply（人工审核候选后）。")

    report: dict[str, Any] = {
        "version": REPORT_VERSION,
        "generated_at": generated_at,
        "files": file_reports,
        "totals": {
            "standing_files": len(standing_paths),
            "standing_bytes": standing_bytes,
            "standing_warn": policy.standing_warn,
            "standing_hard": policy.standing_hard,
            "standing_status": standing_status,
            "note_count": len(note_paths),
            "notes_bytes": note_stats["bytes"],
            "all_bytes": sum(sizes.values()),
            "files_ignored": len(ignored_paths),
        },
        "notes": note_stats,
        "duplicates": duplicates,
        "issues": issues,
        "largest_files": largest_files,
        "recommendations": recommendations,
        "policy": policy.to_dict(),
        "score": score,
        "health": health,
        "summary": {
            "status": health,
            "health": health,
            "score": score,
            "issues_total": len(issues),
            "by_severity": by_severity,
            "files": len(file_reports),
            "standing_bytes": standing_bytes,
            "note_count": len(note_paths),
            "duplicates": dup_count,
            "old_notes": note_stats["old_count"],
            "stale_references": stale_count,
            "detail_hints": detail_hints,
        },
    }
    return report


def by_severity_code(issues: Iterable[Mapping[str, Any]], code: str) -> int:
    """统计指定 code 的 issue 数量。"""
    return sum(1 for issue in issues if issue.get("code") == code)


def has_blocking_issues(report: Mapping[str, Any]) -> bool:
    """--strict 语义：存在 warn 或 hard 即返回 True（info 不算）。"""
    by = report.get("summary", {}).get("by_severity", {})
    return bool(int(by.get("warn", 0)) or int(by.get("hard", 0)))


def format_audit_report(report: Mapping[str, Any]) -> str:
    """把审计报告渲染为中文可读文本。"""
    summary = report.get("summary", {})
    totals = report.get("totals", {})
    notes = report.get("notes", {})
    lines: list[str] = []
    lines.append("=== 沉淀记忆体检报告 ===")
    lines.append(
        f"结论：health={report.get('health', 'ok')}，score={report.get('score', 100)}/100，"
        f"问题 {summary.get('issues_total', 0)} 条（hard {summary.get('by_severity', {}).get('hard', 0)} / "
        f"warn {summary.get('by_severity', {}).get('warn', 0)} / info {summary.get('by_severity', {}).get('info', 0)}）"
    )
    lines.append(
        f"范围：{len(report.get('files', []))} 个文件；站立文件合计 {totals.get('standing_bytes', 0)} bytes"
        f"（warn {totals.get('standing_warn')} / hard {totals.get('standing_hard')}，状态 {totals.get('standing_status')}）"
    )
    lines.append("文件占用：")
    for item in report.get("files", []):
        budget = ""
        if item.get("warn") is not None:
            budget = f" / 预算 {item.get('warn')}-{item.get('hard')}"
        lines.append(
            f"  - {item['path']}：{item['bytes']} bytes，{item['lines']} 行，~{item['tokens']} tokens，"
            f"状态 {item['status']}{budget}"
        )
    if not report.get("files"):
        lines.append("  （无文件）")
    lines.append(
        f"每日笔记：{notes.get('count', 0)} 篇，{notes.get('bytes', 0)} bytes，"
        f"日期范围 {notes.get('date_min') or '-'} ~ {notes.get('date_max') or '-'}；"
        f"结构化条目 {notes.get('entries', 0)}，claim 行 {notes.get('claims', 0)}，"
        f"超过 {notes.get('max_age_days', 14)} 天的旧笔记 {notes.get('old_count', 0)} 篇"
    )
    if report.get("largest_files"):
        top = report["largest_files"][0]
        lines.append(f"最大占用项：{top['path']}（{top['bytes']} bytes）")
    lines.append(f"问题（{len(report.get('issues', []))}）：")
    if not report.get("issues"):
        lines.append("  （未发现问题）")
    for issue in report.get("issues", []):
        lines.append(f"  [{issue.get('severity')}] {issue.get('code')} @ {issue.get('file')}：{issue.get('message')}")
        if issue.get("evidence"):
            lines.append(f"        证据：{issue['evidence']}")
    lines.append("建议：")
    for advice in report.get("recommendations", []):
        lines.append(f"  - {advice}")
    return "\n".join(lines)
