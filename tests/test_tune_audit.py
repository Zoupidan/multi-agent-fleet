"""fleet.tune 记忆体检（纯函数）离线测试。"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

import pytest

from fleet.tune import MemoryPolicy, audit_memory
from fleet.tune.memory_audit import format_audit_report, has_blocking_issues

NOW = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)
TODAY = date(2026, 12, 20)


def codes(report, code):
    return [issue for issue in report["issues"] if issue["code"] == code]


def test_policy_defaults_and_overrides():
    policy = MemoryPolicy()
    assert policy.budget_for("MEMORY.md") == (8000, 16000)
    assert policy.budget_for("AGENTS.md") == (6000, 12000)
    assert policy.budget_for("SOUL.md") == (3000, 6000)
    assert policy.budget_for("USER.md") == (3000, 6000)
    assert policy.budget_for("IDENTITY.md") == (1500, 3000)
    assert policy.budget_for("PROACTIVE_PREFERENCES.md") == (1200, 2500)
    assert policy.budget_for("TOOLS.md") == (4000, 8000)
    assert policy.budget_for("SOMETHING_ELSE.md") == (4000, 8000)
    assert (policy.standing_warn, policy.standing_hard) == (20000, 32000)
    assert policy.note_max_age_days == 14
    changed = policy.with_budgets(memory_warn=100, memory_hard=200, note_max_age_days=7)
    assert changed.budget_for("MEMORY.md") == (100, 200)
    assert changed.budget_for("AGENTS.md") == (6000, 12000)  # 其它阈值不受影响
    assert changed.note_max_age_days == 7
    assert policy.budget_for("MEMORY.md") == (8000, 16000)  # 原实例未变
    with pytest.raises(ValueError):
        policy.with_budgets(memory_warn=300, memory_hard=200)


def test_budget_file_warn_hard_and_largest():
    base = "# MEMORY\n\n## Detail Files\n- workspace/ 归档\n\n"
    warn_policy = MemoryPolicy().with_budgets(memory_warn=50, memory_hard=100)
    report = audit_memory({"MEMORY.md": base + "x" * 40}, policy=warn_policy, now=NOW)
    file_report = report["files"][0]
    assert file_report["bytes"] > 50
    assert file_report["status"] == "warn"
    assert codes(report, "BUDGET_FILE_WARN")
    assert not codes(report, "BUDGET_FILE_HARD")
    assert report["largest_files"][0]["path"] == "MEMORY.md"
    assert report["recommendations"]
    assert file_report["tokens"] > 0 and file_report["lines"] > 0

    hard_report = audit_memory({"MEMORY.md": base + "x" * 120}, policy=warn_policy, now=NOW)
    assert hard_report["files"][0]["status"] == "hard"
    assert codes(hard_report, "BUDGET_FILE_HARD")
    assert hard_report["health"] == "hard"
    assert hard_report["score"] < 100
    assert hard_report["summary"]["by_severity"]["hard"] >= 1
    assert has_blocking_issues(hard_report)
    assert "BUDGET_FILE_HARD" in format_audit_report(hard_report)
    json.dumps(hard_report)  # 必须 JSON 可序列化


def test_budget_standing_total_warn_and_hard():
    files = {
        "MEMORY.md": "# MEMORY\n## Detail Files\n- 索引\n" + "- a\n",
        "AGENTS.md": "## 约定\n- 条目一\n",
    }
    total = sum(len(v.encode("utf-8")) for v in files.values())
    assert total > 20
    policy = MemoryPolicy(standing_warn=total - 10, standing_hard=total + 10)
    report = audit_memory(files, policy=policy, now=NOW)
    assert report["totals"]["standing_bytes"] == total
    assert report["totals"]["standing_status"] == "warn"
    assert codes(report, "BUDGET_TOTAL_WARN")
    hard = audit_memory(files, policy=MemoryPolicy(standing_warn=total - 20, standing_hard=total - 5), now=NOW)
    assert hard["totals"]["standing_status"] == "hard"
    assert codes(hard, "BUDGET_TOTAL_HARD")


def test_duplicate_canonical_lines_across_files():
    shared = "主人偏好汇报格式固定为结论、证据、下一步，不要写长篇小作文。"
    files = {
        "MEMORY.md": f"# MEMORY\n## Detail Files\n- 归档索引\n- **{shared}**\n",
        "memory/2026-12-19.md": f"# 2026-12-19\n- {shared}\n- 短句重复\n- 短句重复\n",
        "AGENTS.md": f"## 约定\n- {shared.rstrip('。')}\n",
    }
    report = audit_memory(files, now=NOW)
    dups = codes(report, "DUPLICATE_LINE")
    assert len(dups) == 1
    dup = dups[0]
    assert dup["severity"] == "warn"
    assert dup["cross_file"] is True
    assert set(dup["paths"]) == {"MEMORY.md", "memory/2026-12-19.md", "AGENTS.md"}
    assert len(dup["locations"]) == 3
    assert len(dup["evidence"]) <= 90
    # 短行（规范后 <24 字符）不触发重复
    assert all("短句重复" not in issue["evidence"] for issue in dups)
    assert report["duplicates"]
    assert any("重复" in rec for rec in report["recommendations"])


def test_near_duplicate_lines_detected():
    a = "长期规则：所有对外发送、注册、删除与披露私人信息前都必须先向主人确认并留存证据。"
    b = "长期规则：所有对外发送、注册、删除与披露私人信息前，都必须先向主人确认并保留证据。"
    files = {
        "MEMORY.md": f"# MEMORY\n## Detail Files\n- 归档\n- {a}\n",
        "AGENTS.md": f"## 约定\n- {b}\n",
    }
    report = audit_memory(files, now=NOW)
    assert not codes(report, "DUPLICATE_LINE")  # 不是规范后完全相等
    near = codes(report, "NEAR_DUPLICATE_LINE")
    assert len(near) == 1
    assert near[0]["cross_file"] is True
    assert near[0]["similarity"] >= 0.85
    assert set(near[0]["paths"]) == {"MEMORY.md", "AGENTS.md"}


def test_stale_reference_and_negation_context():
    files = {
        "MEMORY.md": (
            "# MEMORY\n## Detail Files\n- 归档索引\n"
            "- 生图时调用 `media.generate_image` 并传 prompt。\n"
            "- 已作废：media.generate_image（旧版，改用 media.image_gen）。\n"
            "- 禁止使用 media.generate_image；不要用旧接口。\n"
            "- 请用 media.image_gen 生成图片。\n"
        ),
        "AGENTS.md": "## 工具\n- 常规工具说明。\n",
    }
    report = audit_memory(files, now=NOW)
    stale = codes(report, "STALE_REFERENCE")
    assert len(stale) == 1
    issue = stale[0]
    assert issue["severity"] == "warn"
    assert issue["file"] == "MEMORY.md"
    assert issue["pattern_id"] == "media.generate_image"
    assert "media.image_gen" in issue["message"]
    assert len(issue["evidence"]) <= 90
    assert has_blocking_issues(report)


def test_stale_custom_patterns_and_bad_regex():
    custom = [{"id": "legacy.tool", "pattern": r"legacy\.tool", "replacement": "new.tool", "message": "旧工具"}]
    files = {
        "MEMORY.md": (
            "# MEMORY\n## Detail Files\n- 归档索引\n"
            "- 调用 legacy.tool 获取数据。\n"
            "- 不要调用 legacy.tool（已作废，改用 new.tool）。\n"
        )
    }
    report = audit_memory(files, stale_patterns=custom, now=NOW)
    stale = codes(report, "STALE_REFERENCE")
    assert len(stale) == 1
    assert stale[0]["pattern_id"] == "legacy.tool"
    assert "new.tool" in stale[0]["message"]
    with pytest.raises(ValueError):
        audit_memory(files, stale_patterns=[{"id": "bad", "pattern": "("}], now=NOW)


def test_long_line_threshold_is_strictly_greater_than_500():
    line_500 = "- " + "甲" * 498
    line_501 = "- " + "乙" * 499
    assert len(line_500) == 500 and len(line_501) == 501
    files = {"MEMORY.md": "# MEMORY\n## Detail Files\n" + line_500 + "\n" + line_501 + "\n"}
    report = audit_memory(files, now=NOW)
    long_issues = codes(report, "LONG_LINE")
    assert len(long_issues) == 1
    assert long_issues[0]["length"] == 501
    assert long_issues[0]["line"] == 4
    assert long_issues[0]["severity"] == "warn"
    assert "…" in long_issues[0]["evidence"] or len(long_issues[0]["evidence"]) <= 70


def test_detail_files_index_and_old_completed_detail_heuristics():
    old_detail = (
        "- 2026-01-05 已完成迁移归档方案：把旧日志与截图全部搬到 workspace/archive/2026-01，"
        "并完成验收、记录结果和后续引用路径，方便以后按索引查找。"
    )
    recent_detail = (
        "- 2026-12-18 已完成当日巡检：检查备份脚本与目录权限并确认全部通过，记录结果和后续引用路径，"
        "方便以后按索引查找。"
    )
    rule_line = "- 自 2026-01-05 起长期有效的规则：对外发送前必须确认目标与内容，不要自动执行任何对外动作，也不要静默省略步骤。"
    in_detail_section = (
        "- 2026-01-01 已完成 Detail Files 专项归档：本条位于索引区内部，应被启发式跳过而不产生提示。"
    )
    assert len(old_detail) >= 60 and len(recent_detail) >= 60 and len(rule_line) >= 60
    files = {
        "MEMORY.md": (
            "# MEMORY\n"
            + old_detail
            + "\n"
            + recent_detail
            + "\n"
            + rule_line
            + "\n## Detail Files\n"
            + in_detail_section
            + "\n"
        )
    }
    report = audit_memory(files, now=NOW)
    hints = codes(report, "OLD_COMPLETED_DETAIL")
    assert len(hints) == 1
    assert hints[0]["severity"] == "info"
    assert hints[0]["line"] == 2
    assert "启发式" in hints[0]["message"]
    assert not codes(report, "MISSING_DETAIL_FILES")

    # 没有 Detail Files 索引时给出 warn
    report2 = audit_memory({"MEMORY.md": "# MEMORY\n- 长期规则：保持简洁。\n"}, now=NOW)
    missing = codes(report2, "MISSING_DETAIL_FILES")
    assert len(missing) == 1 and missing[0]["severity"] == "warn"
    assert has_blocking_issues(report2)


def test_daily_notes_stats_age_and_old_note_info():
    recent = (
        "# 2026-12-18\n"
        "- [fact|medium] 用户偏好先看结论再看证据，不要写小作文。\n"
        "  claim: c1\n"
        "  sources: memory/2026-12-18.md\n"
        "- [decision|high] 以后默认周三备份。\n"
        "  claim: c2\n"
        "- [fact|medium] 长期规则：对外发送前必须确认。\n"
        "  claim: c3\n"
    )
    old = (
        "# 2026-12-01\n"
        "- [preference|low] 用户喜欢简洁直接的中文汇报。\n"
        "  claim: c-old\n"
    )
    files = {
        "memory/2026-12-18.md": recent,
        "memory/2026-12-01.md": old,
        "memory/people/INDEX.md": "- [fact|medium] 这不是每日笔记，不应计入统计。\n  claim: ignored\n",
    }
    report = audit_memory(files, now=TODAY)
    notes = report["notes"]
    assert notes["count"] == 2
    assert notes["date_min"] == "2026-12-01"
    assert notes["date_max"] == "2026-12-18"
    assert notes["old_count"] == 1
    assert notes["old"] == ["memory/2026-12-01.md"]
    assert notes["entries"] == 4
    assert notes["claims"] == 4
    old_issues = codes(report, "OLD_NOTE")
    assert len(old_issues) == 1
    assert old_issues[0]["file"] == "memory/2026-12-01.md"
    assert old_issues[0]["severity"] == "info"  # 仅提示归档

    # 刚好 14 天的笔记不算“超过 14 天”
    boundary = audit_memory({"memory/2026-12-06.md": "- [fact|medium] 刚好十四天。\n"}, now=TODAY)
    assert boundary["notes"]["old_count"] == 0
    assert not codes(boundary, "OLD_NOTE")


def test_report_is_clean_for_small_healthy_files():
    files = {
        "MEMORY.md": "# MEMORY\n\n## 偏好\n- 汇报先给结论。\n\n## Detail Files\n- workspace/ 归档索引\n",
        "AGENTS.md": "## 约定\n- 交付文件给绝对路径。\n",
    }
    report = audit_memory(files, now=NOW)
    assert report["health"] == "ok"
    assert report["score"] == 100
    assert report["summary"]["by_severity"] == {"info": 0, "warn": 0, "hard": 0}
    assert not has_blocking_issues(report)
    text = format_audit_report(report)
    assert "体检报告" in text and "建议" in text
    json.dumps(report)
