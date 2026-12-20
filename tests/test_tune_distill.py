"""fleet.tune 每日笔记蒸馏（纯离线、确定性）测试。"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from fleet.tune import (
    MemoryPolicy,
    build_managed_block,
    distill_memory,
    parse_note,
    proposal_to_json,
    render_proposal_markdown,
    write_proposal,
)
from fleet.tune.memory_apply import candidate_hash, make_candidate_id

NOW = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)


def reasons(proposal):
    return proposal["stats"]["by_reason"]


def test_parse_note_merges_continuations_subitems_claim_sources():
    text = """# 2026-12-19 笔记

- [fact|medium] 用户偏好先看结论再看证据，不要写小作文。
  claim: clm-1
  sources: memory/2026-12-19.md
  - 子项补充：交付文件给绝对路径
    续行说明：失败带原始报错
- [preference|high] 默认中文汇报。
  claim: clm-2
  sources:
    - memory/a.md
    - memory/b.md
  - 子项：命令输出原样贴出
- 决定：以后周三备份。
- About: 本文件自动生成
- 说明：仅记录流水
- 今日检查了 3 次服务状态。
- [progress|low] 今天调用了 12 次工具，生成 3 张图。
"""
    entries = parse_note(text, "memory/2026-12-19.md", "2026-12-19")
    assert len(entries) == 7
    first = entries[0]
    assert first["tags"] == ["fact", "medium"]
    assert first["claim"] == "clm-1"
    assert first["source"] == "memory/2026-12-19.md"
    assert first["date"] == "2026-12-19"
    assert first["text"].startswith("用户偏好先看结论再看证据")
    assert "子项补充：交付文件给绝对路径" in first["text"]
    assert "续行说明：失败带原始报错" in first["text"]
    assert "claim" not in first["text"] and "sources" not in first["text"]
    assert "memory/2026-12-19.md" not in first["text"]

    second = entries[1]
    assert second["tags"] == ["preference", "high"]
    assert second["claim"] == "clm-2"
    assert "memory/a.md" not in second["text"] and "memory/b.md" not in second["text"]
    assert "命令输出原样贴出" in second["text"]

    plain = entries[2]
    assert plain["tag"] is None and plain["tags"] == [] and plain["claim"] is None
    assert plain["text"] == "决定：以后周三备份。"
    assert entries[3]["text"].startswith("About")
    assert entries[4]["text"].startswith("说明")
    assert entries[6]["tag"] == "progress" and entries[6]["level"] == "low"


def test_distill_filters_about_progress_plain_and_merges_fields():
    long_text = "决定：" + "长" * 450
    files = {
        "MEMORY.md": "# MEMORY\n## Detail Files\n- workspace/ 归档索引\n",
        "memory/2026-12-19.md": (
            "# 2026-12-19\n"
            "- [fact|medium] 用户偏好先看结论再看证据，不要写小作文。\n"
            "  claim: clm-1\n"
            "  sources: memory/2026-12-19.md\n"
            "  - 子项补充：交付文件给绝对路径\n"
            "- [preference|high] 默认中文汇报。\n"
            "  claim: clm-2\n"
            "- 决定：以后周三备份。\n"
            "- About this file: 本文件自动生成\n"
            "- 说明：仅记录流水\n"
            "- 今日检查了服务状态。\n"
            "- 今天调用了 12 次工具。\n"
            "- 当前调用了 12 次工具，仍然在排队。\n"
            "- [progress|low] 今天调用了 12 次工具，生成 3 张图。\n"
            f"- [fact|medium] {long_text}\n"
            "  claim: clm-long\n"
        ),
    }
    proposal = distill_memory(files, now=NOW, source="unit-test")
    texts = [c["text"] for c in proposal["candidates"]]
    assert any(t.startswith("用户偏好先看结论再看证据") for t in texts)
    merged = next(c for c in proposal["candidates"] if c["claim"] == "clm-1")
    assert "子项补充：交付文件给绝对路径" in merged["text"]
    assert "sources" not in merged["text"] and "memory/2026-12-19.md" not in merged["text"]
    assert merged["source"] == "memory/2026-12-19.md"
    assert merged["date"] == "2026-12-19"
    assert merged["tags"] == ["fact", "medium"]
    plain = next(c for c in proposal["candidates"] if c["text"] == "决定：以后周三备份。")
    assert plain["tags"] == [] and plain["claim"] is None and plain["source"] == "memory/2026-12-19.md"
    long_cand = next(c for c in proposal["candidates"] if c["claim"] == "clm-long")
    assert long_cand["suggest_detail"] is True
    assert len(long_cand["text"]) > 400
    assert all(0.0 <= c["score"] <= 1.0 for c in proposal["candidates"])
    assert proposal["stats"]["suggest_detail"] == 1

    assert reasons(proposal)["about_line"] == 1
    assert reasons(proposal)["progress_log"] == 3
    assert reasons(proposal)["no_persistent_signal"] == 2
    skipped_texts = {s["text"]: s["reason"] for s in proposal["skipped"]}
    assert skipped_texts["About this file: 本文件自动生成"] == "about_line"
    assert skipped_texts["说明：仅记录流水"] == "no_persistent_signal"
    assert skipped_texts["今天调用了 12 次工具。"] == "progress_log"
    assert skipped_texts["今日检查了服务状态。"] == "no_persistent_signal"
    assert "今天调用了 12 次工具，生成 3 张图。" not in texts
    assert proposal["existing_memory_bytes"] == len(files["MEMORY.md"].encode("utf-8"))


def test_distill_dedup_against_existing_memory_similarity_and_containment():
    existing = "主人偏好汇报格式固定为结论、证据、下一步，不要写长篇小作文。"
    near_existing = "长期规则：所有对外发送、注册、删除与披露私人信息前都必须先向主人确认并留存证据。"
    near_candidate = "长期规则：所有对外发送、注册、删除与披露私人信息前都必须先向主人确认并保留证据。"
    files = {
        "MEMORY.md": (
            "# MEMORY\n## Detail Files\n- 归档\n"
            f"- {existing}\n"
            f"- {near_existing}\n"
            "- 汇报格式固定为结论、证据、下一步\n"
        ),
        "memory/2026-12-19.md": (
            f"- [fact|medium] {existing}\n"
            f"- [fact|medium] {near_candidate}\n"
            "- [fact|medium] 汇报格式固定为结论、证据、下一步\n"
            "- [preference|high] 汇报格式固定为结论、证据、下一步，并且必须附上原始证据。\n"
            "- [preference|high] 以后默认使用中文汇报并给绝对路径。\n"
        ),
    }
    proposal = distill_memory(files, now=NOW)
    assert [c["text"] for c in proposal["candidates"]] == ["以后默认使用中文汇报并给绝对路径。"]
    assert reasons(proposal)["duplicate_existing"] == 4
    assert proposal["stats"]["with_claim"] == 0


def test_distill_dedup_against_ledger_claim_hash_and_id():
    a = "以后默认使用中文汇报，命令输出原样贴出不要改写。"
    b = "长期规则：所有对外发送前必须确认目标与内容。"
    c = "以后周三备份，失败时带原始报错。"
    files = {
        "memory/2026-12-19.md": (
            f"- [preference|high] {a}\n  claim: clm-a\n"
            f"- [rule|high] {b}\n  claim: clm-b\n"
            f"- [decision|high] {c}\n  claim: clm-c\n"
        ),
    }
    ledger = {
        "version": 1,
        "entries": [
            {"claim": "clm-a", "hash": "other", "candidate_id": "other"},
            {"claim": "other", "hash": candidate_hash(b), "candidate_id": "other"},
            {"claim": "other2", "hash": "other", "candidate_id": make_candidate_id(c, "clm-c")},
        ],
    }
    proposal = distill_memory(files, now=NOW, ledger=ledger)
    assert proposal["candidates"] == []
    assert reasons(proposal) == {
        "duplicate_ledger_claim": 1,
        "duplicate_ledger_hash": 1,
        "duplicate_ledger_id": 1,
    }
    # list 形式的 ledger 也接受
    proposal2 = distill_memory(files, now=NOW, ledger=ledger["entries"])
    assert proposal2["candidates"] == []


def test_distill_batch_dedup_keeps_newest_note_and_claim_conflicts():
    newest = "以后所有交付文件都使用绝对路径，命令输出必须原样贴出不改写。"
    older_same = "以后所有交付文件都使用绝对路径，命令输出必须原样贴出不改动。"
    files = {
        "memory/2026-12-20.md": f"- [preference|high] {newest}\n  claim: clm-new\n",
        "memory/2026-12-18.md": f"- [preference|high] {newest}\n  claim: clm-old\n",
        "memory/2026-12-17.md": f"- [preference|high] {older_same}\n  claim: clm-new\n",
    }
    proposal = distill_memory(files, now=NOW)
    assert len(proposal["candidates"]) == 1
    kept = proposal["candidates"][0]
    assert kept["date"] == "2026-12-20"
    assert kept["source"] == "memory/2026-12-20.md"
    assert kept["claim"] == "clm-new"
    by_reason = reasons(proposal)
    assert by_reason.get("duplicate_batch", 0) >= 1
    assert by_reason.get("duplicate_batch_claim", 0) == 1
    assert proposal["stats"]["candidates"] == 1
    assert proposal["stats"]["entries_parsed"] == 3


def test_distill_since_days_filters_notes():
    files = {
        "memory/2026-12-20.md": "- [fact|medium] 最新事实：主人偏好结论先行并给出证据。\n",
        "memory/2026-12-18.md": "- [fact|medium] 三天内事实：主人长期使用中文并保留原始报错。\n",
        "memory/2026-12-01.md": "- [fact|medium] 过期事实：主人不喜欢在深夜收到无变化播报。\n",
    }
    proposal = distill_memory(files, now=NOW, since_days=2)
    assert {c["date"] for c in proposal["candidates"]} == {"2026-12-20", "2026-12-18"}
    assert proposal["stats"]["notes_total"] == 3
    assert proposal["stats"]["notes_considered"] == 2
    assert proposal["stats"]["notes_skipped_by_age"] == 1
    all_notes = distill_memory(files, now=NOW)
    assert all_notes["stats"]["notes_considered"] == 3
    with pytest.raises(ValueError):
        distill_memory(files, now=NOW, since_days=-1)


def test_proposal_schema_stable_json_markdown_and_utf8_write(tmp_path):
    files = {
        "MEMORY.md": "# MEMORY\n## Detail Files\n- 归档\n",
        "memory/2026-12-19.md": (
            "- [fact|medium] 用户偏好先看结论再看证据，不要写小作文。\n  claim: clm-1\n"
            "- [preference|high] 默认中文汇报。\n  claim: clm-2\n"
        ),
    }
    p1 = distill_memory(files, now=NOW, source="test-source")
    p2 = distill_memory(files, now=NOW, source="test-source")
    assert p1 == p2
    assert p1["version"] == 1
    assert p1["created_at"] == "2026-12-20T08:00:00Z"
    assert p1["source"] == "test-source"
    assert set(p1) == {"version", "created_at", "source", "existing_memory_bytes", "candidates", "skipped", "stats"}
    assert set(p1["candidates"][0]) == {"id", "text", "source", "date", "tags", "claim", "suggest_detail", "score"}
    for item in p1["skipped"]:
        assert set(item) == {"text", "reason"}
    text1 = proposal_to_json(p1)
    assert text1 == proposal_to_json(p2)
    assert json.loads(text1) == p1
    assert "\\u" not in text1  # ensure_ascii=False
    out = tmp_path / "proposal.json"
    written = write_proposal(out, p1)
    assert written == out
    raw = out.read_bytes()
    assert raw.decode("utf-8") == text1
    assert not raw.startswith(b"\xef\xbb\xbf")
    md = render_proposal_markdown(p1)
    assert "# 沉淀记忆候选提案" in md
    assert "需人工审核" in md
    assert p1["candidates"][0]["id"] in md


def test_distill_skipped_list_truncates_but_stats_counts_all():
    lines = "\n".join(f"- 普通进展记录第 {i} 条，没有持久信号词。" for i in range(5))
    policy = MemoryPolicy(max_skipped=2)
    proposal = distill_memory({"memory/2026-12-19.md": lines + "\n"}, policy=policy, now=NOW)
    assert len(proposal["skipped"]) == 2
    assert proposal["stats"]["skipped"] == 5
    assert proposal["stats"]["skipped_truncated"] is True
    assert reasons(proposal) == {"no_persistent_signal": 5}


def test_short_managed_entry_dedup_without_ledger():
    memory = (
        "# MEMORY\n\n## Detail Files\n- 归档\n\n"
        + build_managed_block(["- [2026-12-19] 以后用中文（来源 memory/2026-12-19.md）"])
        + "\n"
    )
    files = {
        "MEMORY.md": memory,
        "memory/2026-12-20.md": "- [preference|high] 以后用中文\n  claim: c-short\n",
    }
    proposal = distill_memory(files, now=NOW)
    assert proposal["candidates"] == []
    assert reasons(proposal) == {"duplicate_existing": 1}


def test_about_boilerplate_and_long_line_do_not_swallow_real_candidate():
    candidate_text = "主人偏好汇报先给结论，再看证据，不要写长篇小作文"
    boilerplate = (
        "> **About this file.** This curated memory file is maintained automatically. "
        "For presentation examples only, the platform boilerplate mentions: "
        + candidate_text
        + " and then continues with unrelated notice text repeated for length.\n"
        "> More platform boilerplate notice and history."
    )
    files = {
        "MEMORY.md": "# MEMORY\n\n" + boilerplate + "\n\n## Detail Files\n- workspace/\n",
        "memory/2026-12-19.md": f"- [preference|high] {candidate_text}\n  claim: c-boiler\n",
    }
    proposal = distill_memory(files, now=NOW)
    assert [c["claim"] for c in proposal["candidates"]] == ["c-boiler"]
    assert "duplicate_existing" not in proposal["stats"]["by_reason"]

    # 非样板的长正文即使包含候选子串，长度比例不足也不能判为重复
    long_line = (
        "- 平台导出说明背景记录：" + candidate_text
        + " 上述内容来自某次平台导出说明，仅用于示例展示格式，不是规则，"
        "后面还混杂大量无关记录用于拉长整行长度，避免短真实候选被长行吞掉。"
    )
    files2 = {
        "MEMORY.md": "# MEMORY\n\n" + long_line + "\n\n## Detail Files\n- workspace/\n",
        "memory/2026-12-19.md": f"- [preference|high] {candidate_text}\n  claim: c-longline\n",
    }
    proposal2 = distill_memory(files2, now=NOW)
    assert [c["claim"] for c in proposal2["candidates"]] == ["c-longline"]
    assert "duplicate_existing" not in proposal2["stats"]["by_reason"]


def test_only_explicit_about_boilerplate_or_about_tag_is_skipped():
    files = {
        "memory/2026-12-19.md": (
            "- [fact|medium] 注：以后默认晚上十点后不发消息。\n  claim: c-note1\n"
            "- [fact|medium] 说明：以后交付先给结论再给证据。\n  claim: c-note2\n"
            "- 注：以后默认保留原始报错。\n"
            "- 说明：以后交付必须给绝对路径。\n"
            "- 注：临时记录一条。\n"
            "- About this file: 本文件自动生成，只是平台样板说明。\n"
            "- [说明|low] tag 明确是说明的结构化条目应跳过。\n"
        )
    }
    proposal = distill_memory(files, now=NOW)
    texts = [c["text"] for c in proposal["candidates"]]
    claims = {c["claim"] for c in proposal["candidates"] if c["claim"]}
    assert claims == {"c-note1", "c-note2"}
    assert "注：以后默认保留原始报错。" in texts
    assert "说明：以后交付必须给绝对路径。" in texts
    assert all(not t.startswith("About this file") for t in texts)
    assert all("tag 明确是说明" not in t for t in texts)
    assert proposal["stats"]["by_reason"].get("about_line") == 2
    assert proposal["stats"]["by_reason"].get("no_persistent_signal") == 1
