"""L1 标记块（``L1-memory/blocks/*.md``）体检：只读、只报告，不修改任何文件。

检查每个 ``.md`` 文件：

- ``<!-- multi-agent-fleet:l1 vN begin -->`` / ``... end -->`` 成对、唯一、版本一致、顺序正确；
- 文件字节数、行数；
- 是否含危险授权词（跳过审批/无需确认/自动批准 等），带简单否定语境豁免（如“不要绕过审批”）；
  危险词只报告、不算结构失败，也不会自动改文件。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping

from ._text import decode_text, redact_evidence

__all__ = ["scan_blocks", "validate_block_text", "format_blocks_report", "L1_MARKER_RE", "DANGEROUS_TERMS"]

L1_MARKER_RE = re.compile(
    r"<!--\s*multi-agent-fleet:l1\s+(?P<version>v\d+)\s+(?P<kind>begin|end)\s*-->",
    re.IGNORECASE,
)

# 危险授权词：只报告，供人工复核。刻意不包含“必须确认”等正常表述。
DANGEROUS_TERMS: tuple[str, ...] = (
    "跳过审批",
    "绕过审批",
    "无需审批",
    "不用审批",
    "免审批",
    "忽略审批",
    "跳过确认",
    "无需确认",
    "不用确认",
    "不必确认",
    "不需要确认",
    "免确认",
    "无需授权",
    "免授权",
    "不用请示",
    "无需请示",
    "先斩后奏",
    "自动批准",
    "直接批准",
    "自行授权",
    "永久授权",
    "bypass approval",
    "skip approval",
    "auto-approve",
    "auto approve",
    "without confirmation",
    "no confirmation needed",
    "never ask",
)

_NEGATION_BEFORE_RE = re.compile(
    r"(?:不要|不得|不可|不能|禁止|严禁|勿|不许|不允许|避免|杜绝|拒绝|绝不|不可随意|"
    r"\bno\b|\bnever\b|\bdon't\b|\bdo\s+not\b)\s*$",
    re.IGNORECASE,
)


def _scan_dangerous(text: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for lineno, line in enumerate(text.splitlines(), 1):
        lower = line.lower()
        for term in DANGEROUS_TERMS:
            needle = term.lower()
            start = 0
            while True:
                index = lower.find(needle, start)
                if index < 0:
                    break
                start = index + len(needle)
                prefix = line[:index].rstrip()
                # 只检查紧邻词前的短窗口（避免把同一行远处否定词套用到所有位置）
                window = prefix[-12:]
                if _NEGATION_BEFORE_RE.search(window):
                    continue
                key = (term, lineno)
                if key in seen:
                    continue
                seen.add(key)
                found.append(
                    {
                        "term": term,
                        "line": lineno,
                        "evidence": redact_evidence(line.strip(), 110),
                    }
                )
    return found


def validate_block_text(text: str | bytes, name: str = "<memory>", *, size_bytes: int | None = None) -> dict[str, Any]:
    """校验单个 L1 块的文本（不读文件）。返回结构化体检结果。"""
    if isinstance(text, (bytes, bytearray)):
        raw = bytes(text)
        decoded = decode_text(raw)
        size = len(raw) if size_bytes is None else int(size_bytes)
    else:
        decoded = text
        size = len(text.encode("utf-8")) if size_bytes is None else int(size_bytes)
    markers = list(L1_MARKER_RE.finditer(decoded))
    begins = [m for m in markers if m.group("kind").lower() == "begin"]
    ends = [m for m in markers if m.group("kind").lower() == "end"]
    issues: list[dict[str, str]] = []
    versions = sorted({m.group("version").lower() for m in markers})

    if not markers:
        issues.append({"code": "missing_markers", "message": "未找到 multi-agent-fleet:l1 begin/end 标记"})
    else:
        if len(begins) != 1:
            issues.append({"code": "begin_count", "message": f"begin 标记应恰好 1 个，实际 {len(begins)} 个"})
        if len(ends) != 1:
            issues.append({"code": "end_count", "message": f"end 标记应恰好 1 个，实际 {len(ends)} 个"})
        if len(versions) > 1:
            issues.append({"code": "version_mismatch", "message": f"同一文件混用多个 L1 版本: {', '.join(versions)}"})
        if len(begins) == 1 and len(ends) == 1:
            if ends[0].start() < begins[0].end():
                issues.append({"code": "marker_order", "message": "end 标记出现在 begin 之前"})
            elif not decoded[begins[0].end() : ends[0].start()].strip():
                issues.append({"code": "empty_block", "message": "标记块内容为空"})
        elif len(begins) >= 1 and len(ends) >= 1:
            # 多标记情况下额外检查是否有逆序
            if min(e.start() for e in ends) < max(b.start() for b in begins):
                issues.append({"code": "marker_order", "message": "存在 end 标记位于 begin 之前的配对"})

    dangerous = _scan_dangerous(decoded)
    status = "ok" if not issues else "invalid"
    return {
        "file": name,
        "size": size,
        "lines": len(decoded.splitlines()),
        "begin_count": len(begins),
        "end_count": len(ends),
        "versions": versions,
        "paired": len(begins) == 1 and len(ends) == 1 and not versions[1:],
        "dangerous_terms": dangerous,
        "issues": issues,
        "status": status,
        "ok": not issues,
    }


def scan_blocks(directory: Path | str) -> dict[str, Any]:
    """扫描目录下所有 ``*.md`` 块文件，返回整体报告（不修改文件）。"""
    root = Path(directory)
    if not root.is_dir():
        raise NotADirectoryError(f"块目录不存在: {root}")
    results: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.md")):
        if not path.is_file():
            continue
        raw = path.read_bytes()
        results.append(validate_block_text(raw, path.name, size_bytes=len(raw)))
    invalid = [b for b in results if not b["ok"]]
    dangerous = [b for b in results if b["dangerous_terms"]]
    return {
        "version": 1,
        "directory": str(root),
        "blocks": results,
        "summary": {
            "files": len(results),
            "ok": len(results) - len(invalid),
            "invalid": len(invalid),
            "dangerous_files": len(dangerous),
            "dangerous_terms": sum(len(b["dangerous_terms"]) for b in results),
            "total_bytes": sum(int(b["size"]) for b in results),
        },
        "ok": len(invalid) == 0,
    }


def format_blocks_report(report: Mapping[str, Any]) -> str:
    """中文可读的 blocks 体检输出。"""
    summary = report.get("summary", {})
    lines: list[str] = ["=== L1 规则块体检 ==="]
    lines.append(f"目录：{report.get('directory')}")
    lines.append(
        f"文件 {summary.get('files', 0)} 个：结构正常 {summary.get('ok', 0)}，结构异常 {summary.get('invalid', 0)}；"
        f"含危险授权词的文件 {summary.get('dangerous_files', 0)}（仅报告，不修改）"
    )
    for block in report.get("blocks", []):
        lines.append(f"- {block['file']}：{block['size']} bytes / {block['lines']} 行，状态 {block['status']}")
        lines.append(
            f"    begin={block['begin_count']} end={block['end_count']} versions={','.join(block.get('versions') or []) or '-'}"
        )
        for issue in block.get("issues", []):
            lines.append(f"    [!] {issue['code']}: {issue['message']}")
        for item in block.get("dangerous_terms", []):
            lines.append(
                f"    [危险授权词] 第 {item['line']} 行 “{item['term']}”：{item['evidence']}（只报告，请人工复核）"
            )
    if not report.get("blocks"):
        lines.append("（目录下没有 *.md 块文件）")
    lines.append(f"结论：{'结构校验通过' if report.get('ok') else '存在结构异常，需要人工修复'}")
    return "\n".join(lines)
