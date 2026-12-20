"""fleet.tune —— 调教：沉淀记忆整理/防腐烂与人格规则块体检。

流水线：snapshot（只读） → audit（体检） → distill（候选 proposal） → apply（人工选择后安全回写）。
全部为确定性本地逻辑，默认不调用任何 LLM；``apply`` 是唯一会写远端的入口。
"""
from __future__ import annotations

from .blocks import L1_MARKER_RE, DANGEROUS_TERMS, format_blocks_report, scan_blocks, validate_block_text
from .memory_apply import (
    BLOCK_HEADER,
    MANAGED_BEGIN,
    MANAGED_END,
    ApplyError,
    apply_proposal,
    apply_replacement,
    build_managed_block,
    candidate_hash,
    extract_managed_entries,
    format_apply_result,
    ledger_keys,
    ledger_path,
    load_ledger,
    make_candidate_id,
    managed_block_span,
    memory_dedup_lines,
    write_ledger,
)
from .memory_audit import audit_memory, format_audit_report, has_blocking_issues
from .memory_distill import (
    distill_memory,
    parse_note,
    proposal_to_json,
    render_proposal_markdown,
    write_proposal,
)
from .memory_policy import (
    DEFAULT_FILE_BUDGETS,
    STANDING_FILES,
    MemoryPolicy,
    StalePattern,
    load_stale_patterns,
    normalize_stale_patterns,
)
from .snapshot import collect_snapshot, latest_snapshot, load_dir, load_snapshot, snapshot_root

__all__ = [
    "MemoryPolicy",
    "StalePattern",
    "STANDING_FILES",
    "DEFAULT_FILE_BUDGETS",
    "load_stale_patterns",
    "normalize_stale_patterns",
    "audit_memory",
    "format_audit_report",
    "has_blocking_issues",
    "distill_memory",
    "parse_note",
    "render_proposal_markdown",
    "write_proposal",
    "proposal_to_json",
    "apply_proposal",
    "apply_replacement",
    "ApplyError",
    "MANAGED_BEGIN",
    "MANAGED_END",
    "BLOCK_HEADER",
    "load_ledger",
    "write_ledger",
    "ledger_path",
    "ledger_keys",
    "candidate_hash",
    "extract_managed_entries",
    "memory_dedup_lines",
    "make_candidate_id",
    "managed_block_span",
    "build_managed_block",
    "format_apply_result",
    "collect_snapshot",
    "load_snapshot",
    "load_dir",
    "latest_snapshot",
    "snapshot_root",
    "scan_blocks",
    "validate_block_text",
    "format_blocks_report",
    "L1_MARKER_RE",
    "DANGEROUS_TERMS",
]
