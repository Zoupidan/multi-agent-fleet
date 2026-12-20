"""fleet.tune 安全回写（候选合并 + replacement + 备份/并发/恢复/ledger）离线测试。"""
from __future__ import annotations

import asyncio
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from fleet.tune import (
    BLOCK_HEADER,
    MANAGED_BEGIN,
    MANAGED_END,
    ApplyError,
    MemoryPolicy,
    apply_proposal,
    apply_replacement,
    build_managed_block,
    candidate_hash,
)
from fleet.tune._common import is_not_found

NOW = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)


class RemoteNotFound(Exception):
    """与 work 层 RemoteNotFound 同形（B1 fail-closed 只认专用类型）。"""

    def __init__(self, path: str = "MEMORY.md", status: int = 404):
        super().__init__(f"{path} not found")
        self.path = path
        self.status = status


class FakeClient:
    """最小异步 fake：内存文件、记录读写、可注入并发改写/回读损坏/写失败。"""

    def __init__(
        self,
        files: dict[str, str | bytes] | None = None,
        *,
        mutate_after_reads: dict[str, tuple[int, str]] | None = None,
        corrupt_readback_after_write: bool = False,
        append_after_write: str | None = None,
        transform_after_write: Any = None,
        fail_write_calls: set[int] | None = None,
    ) -> None:
        self.files: dict[str, bytes] = {}
        for name, content in (files or {}).items():
            self.files[name] = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        self.mutate_after_reads = dict(mutate_after_reads or {})
        self.corrupt_readback_after_write = corrupt_readback_after_write
        self.append_after_write = append_after_write
        self.transform_after_write = transform_after_write
        self.fail_write_calls = set(fail_write_calls or set())
        self.writes: list[tuple[str, bytes]] = []
        self.writes_ok: list[tuple[str, bytes]] = []
        self.deletes: list[str] = []
        self.read_text_calls = 0
        self.write_calls = 0
        self._corrupted_once = False

    async def read_text(self, path: str) -> str:
        self.read_text_calls += 1
        if path not in self.files:
            raise RemoteNotFound(f"{path} not found")
        text = self.files[path].decode("utf-8")
        # 模拟平台后台在基线读取之后重写文件
        mutation = self.mutate_after_reads.get(path)
        if mutation is not None and self.read_text_calls == mutation[0]:
            self.files[path] = mutation[1].encode("utf-8")
        if self.write_calls == 1 and not self._corrupted_once and self.read_text_calls >= 3:
            if self.corrupt_readback_after_write:
                # 真正存储损坏版本（截断），模拟本次写入内容损坏而非瞬时读抖动
                corrupted = text[:-12] if len(text) > 12 else "corrupted"
                self.files[path] = corrupted.encode("utf-8")
                self._corrupted_once = True
                return corrupted
            if self.append_after_write is not None:
                # 模拟平台后台在写入与回读之间追加新行（并已落盘）
                appended = text + self.append_after_write
                self.files[path] = appended.encode("utf-8")
                self._corrupted_once = True
                return appended
            if self.transform_after_write is not None:
                # 模拟平台在写入与回读之间删行/换序等真实更新（并已落盘）
                transformed = self.transform_after_write(text)
                self.files[path] = transformed.encode("utf-8")
                self._corrupted_once = True
                return transformed
        return text

    async def read_bytes(self, path: str) -> bytes:
        if path not in self.files:
            raise RemoteNotFound(f"{path} not found")
        return self.files[path]

    async def write_bytes(
        self,
        path: str,
        data: bytes,
        overwrite: bool = True,
        append: bool = False,
        create_parent: bool = True,
    ) -> None:
        self.write_calls += 1
        if self.write_calls in self.fail_write_calls:
            raise OSError("simulated write failure")
        payload = bytes(data)
        self.writes.append((path, payload))
        existing = self.files.get(path)
        if append and existing is not None:
            payload = existing + payload
        if existing is not None and not append and not overwrite:
            raise OSError("file exists")
        self.files[path] = payload
        self.writes_ok.append((path, payload))

    async def delete_file(self, path: str) -> None:
        self.deletes.append(path)
        self.files.pop(path, None)

    async def stat(self, path: str):  # pragma: no cover - apply 不需要
        raise NotImplementedError

    async def list_dir(self, path: str):  # pragma: no cover
        raise NotImplementedError


def cand(cid: str, text: str, *, date: str = "2026-12-19", source: str = "memory/2026-12-19.md", claim=None) -> dict:
    return {
        "id": cid,
        "text": text,
        "source": source,
        "date": date,
        "tags": ["fact", "medium"],
        "claim": claim,
        "suggest_detail": False,
        "score": 0.8,
    }


def proposal(*candidates: dict) -> dict:
    return {
        "version": 1,
        "created_at": "2026-12-20T07:00:00Z",
        "source": "test",
        "existing_memory_bytes": 0,
        "candidates": list(candidates),
        "skipped": [],
        "stats": {},
    }


def run(coro):
    return asyncio.run(coro)


OLD = "# MEMORY\n\n## 偏好\n- 人工规则：不要擅自外发。\n"
C1 = cand("c-001", "以后默认使用中文汇报，命令输出原样贴出不要改写。", claim="clm-1")
C2 = cand(
    "c-002",
    "交付文件给绝对路径，失败带原始报错。",
    date="2026-12-18",
    source="memory/2026-12-18.md",
    claim="clm-2",
)
C3 = cand("c-003", "所有定时任务只用 cron 工具创建，最小间隔一分钟。", source="memory/2026-12-19.md")


def test_apply_proposal_creates_managed_block_backup_and_ledger(tmp_path):
    state = tmp_path / "state"
    client = FakeClient({"MEMORY.md": OLD})
    result = run(apply_proposal(client, proposal(C1, C2, C3), state=state, now=NOW))
    assert result["status"] == "applied"
    assert result["applied_ids"] == ["c-001", "c-002", "c-003"]
    assert result["bytes_before"] == len(OLD.encode("utf-8"))
    assert result["bytes_after"] == len(client.files["MEMORY.md"])
    assert result["bytes_after"] > result["bytes_before"]
    assert len(result["baseline_sha256"]) == 64
    assert result["warnings"] == []
    assert result["ledger_updated"] is True
    new = client.files["MEMORY.md"].decode("utf-8")
    assert new.startswith(OLD)  # 人工内容原样保留
    assert new.count(MANAGED_BEGIN) == 1 and new.count(MANAGED_END) == 1
    assert new.index(MANAGED_BEGIN) < new.index(BLOCK_HEADER) < new.index(MANAGED_END)
    assert "- [2026-12-19] 以后默认使用中文汇报，命令输出原样贴出不要改写。（来源 memory/2026-12-19.md）" in new
    assert "- [2026-12-18] 交付文件给绝对路径，失败带原始报错。（来源 memory/2026-12-18.md）" in new
    assert "- [2026-12-19] 所有定时任务只用 cron 工具创建，最小间隔一分钟。（来源 memory/2026-12-19.md）" in new
    assert len(client.writes) == 1 and client.writes[0][0] == "MEMORY.md"
    assert client.read_text_calls >= 3  # 基线 + 写入前并发重读 + 回读

    backup = Path(result["backup"])
    assert backup.exists()
    assert backup.read_text(encoding="utf-8") == OLD
    assert backup.name == "MEMORY-20261220T080000Z.md"
    assert backup.parent.name == "20261220T080000Z"
    assert backup.parent.parent.name == "main"
    assert backup.parent.parent.parent.name == "backups"
    assert result["archive"] is None  # 新建区块不涉及替换旧区块

    ledger_file = state / "memory" / "main" / "ledger.json"
    assert ledger_file.exists()
    ledger = json.loads(ledger_file.read_text(encoding="utf-8"))
    assert ledger["version"] == 1 and ledger["account"] == "main"
    assert len(ledger["entries"]) == 3
    by_id = {e["candidate_id"]: e for e in ledger["entries"]}
    for c in (C1, C2, C3):
        entry = by_id[c["id"]]
        assert entry["claim"] == c["claim"]
        assert entry["hash"] == candidate_hash(c["text"])
        assert entry["applied_at"] == "2026-12-20T08:00:00Z"
        assert entry["source"] == c["source"]
    assert list(ledger_file.parent.glob("*.tmp")) == []
    json.dumps(result)


def test_apply_proposal_is_idempotent_with_ledger(tmp_path):
    state = tmp_path / "state"
    client = FakeClient({"MEMORY.md": OLD})
    run(apply_proposal(client, proposal(C1, C2, C3), state=state, now=NOW))
    first_text = client.files["MEMORY.md"]
    result = run(apply_proposal(client, proposal(C1, C2, C3), state=state, now=NOW + timedelta(seconds=1)))
    assert result["status"] == "noop"
    assert result["applied_ids"] == []
    assert result["backup"] is None and result["archive"] is None
    assert len(client.writes) == 1
    assert client.files["MEMORY.md"] == first_text
    reasons = {item["id"]: item["reason"] for item in result["skipped"]}
    assert reasons["c-001"] == "duplicate_ledger_claim"
    assert reasons["c-002"] == "duplicate_ledger_claim"
    assert reasons["c-003"] == "duplicate_ledger_hash"
    ledger = json.loads((state / "memory" / "main" / "ledger.json").read_text(encoding="utf-8"))
    assert len(ledger["entries"]) == 3
    # noop 不创建新备份目录
    backups = list((state / "memory" / "backups" / "main").iterdir())
    assert len(backups) == 1


def test_apply_proposal_skips_candidate_already_manually_in_memory(tmp_path):
    old = OLD
    client = FakeClient({"MEMORY.md": old})
    dup = cand("c-dup", "人工规则：不要擅自外发。")
    result = run(apply_proposal(client, proposal(dup), state=tmp_path / "state", now=NOW))
    assert result["status"] == "noop"
    assert result["skipped"] == [{"id": "c-dup", "reason": "duplicate_existing"}]
    assert client.writes == []
    assert not (tmp_path / "state" / "memory" / "backups").exists()
    assert not (tmp_path / "state" / "memory" / "main" / "ledger.json").exists()


def test_apply_proposal_replaces_existing_block_retains_old_and_archives(tmp_path):
    state = tmp_path / "state"
    old_block = build_managed_block(
        ["- [2026-12-01] 旧受管条目：之前沉淀的长期规则。（来源 memory/2026-12-01.md）"]
    )
    old = f"# MEMORY\n- 人工前置规则：保留。\n\n{old_block}\n\n## 人工尾部\n- 尾部规则必须保留\n"
    client = FakeClient({"MEMORY.md": old})
    result = run(apply_proposal(client, proposal(C3), state=state, now=NOW))
    assert result["status"] == "applied"
    new = client.files["MEMORY.md"].decode("utf-8")
    assert new.startswith("# MEMORY\n- 人工前置规则：保留。\n")
    assert new.endswith("## 人工尾部\n- 尾部规则必须保留\n")
    assert "旧受管条目：之前沉淀的长期规则" in new  # 既有受管条目保留，不会被二次应用清空
    assert C3["text"] in new
    assert new.count(MANAGED_BEGIN) == 1 and new.count(MANAGED_END) == 1
    assert new.index("旧受管条目") < new.index(C3["text"])
    backup = Path(result["backup"])
    assert backup.read_text(encoding="utf-8") == old
    archive = Path(result["archive"])
    assert archive.exists()
    archived = archive.read_text(encoding="utf-8")
    assert old_block.strip() in archived
    assert "旧受管条目：之前沉淀的长期规则" in archived
    assert C3["text"] not in archived
    ledger = json.loads((state / "memory" / "main" / "ledger.json").read_text(encoding="utf-8"))
    assert [e["candidate_id"] for e in ledger["entries"]] == ["c-003"]


def test_apply_proposal_budget_warn_hard_and_allow_over_budget(tmp_path):
    huge_text = "以后默认规则：" + "规" * 6000  # 远超 16000 bytes
    huge = cand("c-huge", huge_text)
    client = FakeClient({"MEMORY.md": OLD})
    state = tmp_path / "state"
    with pytest.raises(ApplyError) as excinfo:
        run(apply_proposal(client, proposal(huge), state=state, now=NOW))
    assert excinfo.value.code == "over_budget"
    assert client.writes == []
    assert client.files["MEMORY.md"].decode("utf-8") == OLD
    # 同账号锁文件会先创建；拒绝发生在备份/ledger 之前
    assert not (state / "memory" / "backups").exists()
    assert not (state / "memory" / "main" / "ledger.json").exists()

    result = run(apply_proposal(client, proposal(huge), state=state, now=NOW, allow_over_budget=True))
    assert result["status"] == "applied"
    assert any("BUDGET_FILE_HARD" in w for w in result["warnings"])
    assert result["bytes_after"] > 16000

    # 只超过 warn（未超 hard）：写入成功但带警告
    warn_client = FakeClient({"MEMORY.md": "# MEMORY\n- 人工规则：保持简洁。\n"})
    warn_policy = MemoryPolicy().with_budgets(memory_warn=60, memory_hard=5000)
    small = cand("c-warn", "以后默认中文汇报并保留原始报错。")
    warn_result = run(
        apply_proposal(
            warn_client,
            proposal(small),
            state=tmp_path / "state-warn",
            now=NOW,
            policy=warn_policy,
        )
    )
    assert warn_result["status"] == "applied"
    assert warn_result["bytes_after"] > 60
    assert any("BUDGET_FILE_WARN" in w for w in warn_result["warnings"])


def test_apply_proposal_conflict_aborts_before_write(tmp_path):
    state = tmp_path / "state"
    mutated = "# MEMORY\n- 平台后台刚写入的新内容，优先级更高。\n"
    client = FakeClient({"MEMORY.md": OLD}, mutate_after_reads={"MEMORY.md": (1, mutated)})
    with pytest.raises(ApplyError) as excinfo:
        run(apply_proposal(client, proposal(C1), state=state, now=NOW))
    assert excinfo.value.code == "conflict"
    assert client.writes == []
    assert client.files["MEMORY.md"].decode("utf-8") == mutated
    assert not (state / "memory" / "main" / "ledger.json").exists()


def test_apply_proposal_verification_failure_restores_and_reports(tmp_path):
    state = tmp_path / "state"
    client = FakeClient({"MEMORY.md": OLD}, corrupt_readback_after_write=True)
    with pytest.raises(ApplyError) as excinfo:
        run(apply_proposal(client, proposal(C1), state=state, now=NOW))
    assert excinfo.value.code == "verification_failed"
    assert "恢复" in str(excinfo.value)
    assert client.files["MEMORY.md"].decode("utf-8") == OLD
    assert len(client.writes) == 2  # 第一次写新内容，校验失败后写回旧文
    assert client.writes[1][1].decode("utf-8") == OLD
    assert not (state / "memory" / "main" / "ledger.json").exists()


def test_apply_proposal_write_failure_restores_old(tmp_path):
    state = tmp_path / "state"
    client = FakeClient({"MEMORY.md": OLD}, fail_write_calls={1})
    with pytest.raises(ApplyError) as excinfo:
        run(apply_proposal(client, proposal(C1), state=state, now=NOW))
    assert excinfo.value.code == "write_failed"
    assert client.files["MEMORY.md"].decode("utf-8") == OLD
    # H3 保守策略：读回仍等于旧基线 → 写未生效、无需也不应再次写回旧文
    assert client.write_calls == 1
    assert "旧基线" in str(excinfo.value) and "无需回滚" in str(excinfo.value)
    assert not (state / "memory" / "main" / "ledger.json").exists()


def test_apply_proposal_dry_run_writes_nothing(tmp_path):
    state = tmp_path / "state"
    client = FakeClient({"MEMORY.md": OLD})
    result = run(apply_proposal(client, proposal(C1, C3), state=state, dry_run=True, now=NOW))
    assert result["status"] == "dry_run"
    assert result["planned_ids"] == ["c-001", "c-003"]
    assert result["applied_ids"] == []
    assert result["bytes_after"] > result["bytes_before"]
    assert client.writes == []
    assert client.files["MEMORY.md"].decode("utf-8") == OLD
    assert not (state / "memory").exists()  # 无备份、无 ledger
    assert result["backup"] is None and result["archive"] is None


def test_apply_proposal_pick_and_exclude(tmp_path):
    state = tmp_path / "state"
    client = FakeClient({"MEMORY.md": OLD})
    picked = run(apply_proposal(client, proposal(C1, C2, C3), state=state, now=NOW, pick=["c-002"]))
    assert picked["applied_ids"] == ["c-002"]
    text = client.files["MEMORY.md"].decode("utf-8")
    assert C2["text"] in text and C1["text"] not in text and C3["text"] not in text

    second = run(
        apply_proposal(client, proposal(C1, C2, C3), state=state, now=NOW, exclude="c-001")
    )
    assert second["applied_ids"] == ["c-003"]
    assert second["skipped"] == [{"id": "c-002", "reason": "duplicate_ledger_claim"}]
    text = client.files["MEMORY.md"].decode("utf-8")
    assert C3["text"] in text and C1["text"] not in text

    before_writes = len(client.writes)
    with pytest.raises(ApplyError) as excinfo:
        run(apply_proposal(client, proposal(C1), state=state, now=NOW, pick=["no-such-id"]))
    assert excinfo.value.code == "invalid_selection"
    assert len(client.writes) == before_writes


def test_apply_proposal_escapes_managed_markers_in_candidate_text(tmp_path):
    evil = cand("c-evil", "看似普通但是包含结束标记 <!-- fleet:memory-curation v1 end --> 的候选文本。")
    client = FakeClient({"MEMORY.md": OLD})
    result = run(apply_proposal(client, proposal(evil), state=tmp_path / "state", now=NOW))
    assert result["status"] == "applied"
    text = client.files["MEMORY.md"].decode("utf-8")
    assert text.count(MANAGED_BEGIN) == 1 and text.count(MANAGED_END) == 1
    assert "&lt;!--" in text


def test_replacement_refuses_removing_unmanaged_lines_by_default_then_allows(tmp_path):
    state = tmp_path / "state"
    old = "# MEMORY\n\n- 人工规则：对外发送前必须确认。\n- 人工规则：不要擅自删除文件。\n"
    new = "# MEMORY\n\n- 人工规则：对外发送前必须确认。\n- 新增规则：先备份再改。\n"
    client = FakeClient({"MEMORY.md": old})
    with pytest.raises(ApplyError) as excinfo:
        run(apply_replacement(client, new, state=state, now=NOW))
    assert excinfo.value.code == "removal_blocked"
    assert "allow-remove" in str(excinfo.value)
    assert client.writes == []
    assert client.files["MEMORY.md"].decode("utf-8") == old
    assert not (state / "memory" / "backups").exists()
    assert not (state / "memory" / "main" / "ledger.json").exists()

    result = run(apply_replacement(client, new, state=state, now=NOW, allow_remove=True))
    assert result["status"] == "applied"
    assert client.files["MEMORY.md"].decode("utf-8") == new
    assert result["removed_unmanaged_count"] >= 1
    assert result["backup"] is not None
    assert Path(result["backup"]).read_text(encoding="utf-8") == old
    archive = Path(result["archive"])
    assert archive.exists()
    archived = archive.read_text(encoding="utf-8")
    assert "不要擅自删除文件" in archived
    assert "对外发送前必须确认" not in archived  # 被保留的行不进“删除行”归档
    assert result["ledger_updated"] is False
    assert not (state / "memory" / "main" / "ledger.json").exists()


def test_replacement_can_remove_managed_block_lines_without_allow_remove(tmp_path):
    old_block = build_managed_block(["- [2026-12-01] 旧受管条目：允许被 replacement 移除。（来源 memory/2026-12-01.md）"])
    old = f"# MEMORY\n- 人工规则：保留我。\n\n{old_block}\n"
    new = "# MEMORY\n- 人工规则：保留我。\n"
    client = FakeClient({"MEMORY.md": old})
    result = run(apply_replacement(client, new, state=tmp_path / "state", now=NOW))
    assert result["status"] == "applied"
    assert result["removed_unmanaged_count"] == 0
    assert result["removed_count"] >= 1
    assert client.files["MEMORY.md"].decode("utf-8") == new
    archived = Path(result["archive"]).read_text(encoding="utf-8")
    assert "旧受管条目：允许被 replacement 移除" in archived
    assert Path(result["backup"]).read_text(encoding="utf-8") == old


def test_replacement_validation_budget_dry_run_noop_and_conflict(tmp_path):
    state = tmp_path / "state"
    old = "# MEMORY\n- 人工规则：保持简洁。\n"
    client = FakeClient({"MEMORY.md": old})

    for bad, code in [(b"\xff\xfe\x00bad", "invalid_encoding"), ("   \n\t", "empty_replacement")]:
        with pytest.raises(ApplyError) as excinfo:
            run(apply_replacement(client, bad, state=state, now=NOW))
        assert excinfo.value.code == code
    assert client.writes == []

    same = run(apply_replacement(client, old, state=state, now=NOW))
    assert same["status"] == "noop" and client.writes == []

    new = old + "- 新增规则：所有输出保留原始报错。\n"
    dry = run(apply_replacement(client, new, state=state, dry_run=True, now=NOW, allow_remove=True))
    assert dry["status"] == "dry_run" and dry["bytes_after"] > dry["bytes_before"]
    assert client.writes == []
    # 锁文件会创建，但不应有备份/ledger 落盘
    assert not (state / "memory" / "backups").exists()
    assert not (state / "memory" / "main" / "ledger.json").exists()

    huge_new = old + "- 新规则：" + "长" * 6000 + "\n"
    with pytest.raises(ApplyError) as excinfo:
        run(apply_replacement(client, huge_new, state=state, now=NOW, allow_remove=True))
    assert excinfo.value.code == "over_budget"
    assert client.writes == []
    over = run(
        apply_replacement(
            client, huge_new, state=state, now=NOW, allow_over_budget=True, allow_remove=True
        )
    )
    assert over["status"] == "applied"
    assert any("BUDGET_FILE_HARD" in w for w in over["warnings"])

    conflict_client = FakeClient(
        {"MEMORY.md": old},
        mutate_after_reads={"MEMORY.md": (1, "# MEMORY\n- 平台后台改写。\n")},
    )
    new2 = old + "- 另一条新增规则。\n"
    with pytest.raises(ApplyError) as excinfo:
        run(
            apply_replacement(
                conflict_client, new2, state=tmp_path / "state-conflict", now=NOW, allow_remove=True
            )
        )
    assert excinfo.value.code == "conflict"
    assert conflict_client.writes == []


def test_replacement_verification_failure_restores_old(tmp_path):
    old = "# MEMORY\n- 人工规则：保持简洁。\n"
    new = old + "- 新增规则：先备份再改。\n"
    client = FakeClient({"MEMORY.md": old}, corrupt_readback_after_write=True)
    with pytest.raises(ApplyError) as excinfo:
        run(apply_replacement(client, new, state=tmp_path / "state", now=NOW, allow_remove=True))
    assert excinfo.value.code == "verification_failed"
    assert client.files["MEMORY.md"].decode("utf-8") == old
    assert len([w for w in client.writes if w[0] == "MEMORY.md"]) == 2


def test_apply_rejects_malformed_existing_managed_block(tmp_path):
    broken = "# MEMORY\n- 人工规则\n<!-- fleet:memory-curation v1 begin -->\n- 丢失结束标记\n"
    client = FakeClient({"MEMORY.md": broken})
    with pytest.raises(ApplyError) as excinfo:
        run(apply_proposal(client, proposal(C1), state=tmp_path / "state", now=NOW))
    assert excinfo.value.code == "malformed_managed_block"
    assert client.writes == []


def test_apply_proposal_creates_memory_when_missing(tmp_path):
    state = tmp_path / "state"
    client = FakeClient({})
    result = run(apply_proposal(client, proposal(C1), state=state, now=NOW))
    assert result["status"] == "applied"
    text = client.files["MEMORY.md"].decode("utf-8")
    assert text.startswith(MANAGED_BEGIN) and C1["text"] in text
    assert result["backup"] is None
    ledger = json.loads((state / "memory" / "main" / "ledger.json").read_text(encoding="utf-8"))
    assert len(ledger["entries"]) == 1


# --------------------------------------------------------------------------- 对抗审查回归（B1 / H1 / H2 / H3 / H4 / M1 / M2）

class ProtocolError(Exception):
    """普通协议异常：即使消息里含 404/not found 也不能被当作 RemoteNotFound。"""


def test_is_not_found_fail_closed_only_remote_not_found():
    assert is_not_found(RemoteNotFound("MEMORY.md", 404)) is True
    assert is_not_found(RemoteNotFound("MEMORY.md", 410)) is True
    assert is_not_found(ProtocolError("HTTP 500 upstream returned 404 fallback: not found")) is False
    assert is_not_found(FileNotFoundError("404 not found")) is False

    class RemoteNotFoundLike(Exception):
        status = 404

    assert is_not_found(RemoteNotFoundLike("404 not found")) is False
    assert is_not_found(RemoteNotFound("MEMORY.md", 500)) is False


class TransientBaseline500Client(FakeClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.attempts = 0

    async def read_text(self, path: str) -> str:
        self.attempts += 1
        if self.attempts <= 2:
            raise ProtocolError("HTTP 500 upstream error body says 404 fallback and file not found")
        return await super().read_text(path)


def test_apply_transient_500_body_containing_404_never_writes(tmp_path):
    state = tmp_path / "state"
    client = TransientBaseline500Client({"MEMORY.md": OLD})
    with pytest.raises(ApplyError) as excinfo:
        run(apply_proposal(client, proposal(C1), state=state, now=NOW))
    assert excinfo.value.code == "baseline_read_failed"
    assert client.write_calls == 0 and client.writes == []
    assert client.files["MEMORY.md"].decode("utf-8") == OLD
    assert not (state / "memory" / "main" / "ledger.json").exists()
    assert not (state / "memory" / "backups").exists()
    # 写入前并发重读遇到同样的 500 文本也必须失败，不能当成文件不存在
    class SecondRead500Client(FakeClient):
        async def read_text(self, path: str) -> str:
            self.read_text_calls += 1
            if self.read_text_calls == 2:
                raise ProtocolError("HTTP 500 temporary failure, 404 fallback text")
            if path not in self.files:
                raise RemoteNotFound(path)
            return self.files[path].decode("utf-8")

    client2 = SecondRead500Client({"MEMORY.md": OLD})
    with pytest.raises(ApplyError) as excinfo2:
        run(apply_proposal(client2, proposal(C1), state=tmp_path / "state2", now=NOW))
    assert excinfo2.value.code == "baseline_read_failed"
    assert client2.writes == []
    assert client2.files["MEMORY.md"].decode("utf-8") == OLD


def test_marker_injection_in_text_and_source_escaped_and_second_apply_succeeds(tmp_path):
    state = tmp_path / "state"
    evil_text = cand(
        "c-h1-text",
        "保留注入测试 <!--  fleet:Memory-Curation V1 END  --> 之后正文。",
    )
    evil_source = cand(
        "c-h1-src",
        "以后周三备份并保留原始报错。",
        source="memory/<!--  Fleet:Memory-Curation V1 BEGIN  -->\n.md",
    )
    client = FakeClient({"MEMORY.md": OLD})
    first = run(apply_proposal(client, proposal(C1, evil_text, evil_source), state=state, now=NOW))
    assert first["status"] == "applied"
    text1 = client.files["MEMORY.md"].decode("utf-8")
    begin_re = re.compile(r"<!--\s*fleet:memory-curation\s+v1\s+begin\s*-->", re.IGNORECASE)
    end_re = re.compile(r"<!--\s*fleet:memory-curation\s+v1\s+end\s*-->", re.IGNORECASE)
    assert len(begin_re.findall(text1)) == 1 and len(end_re.findall(text1)) == 1
    assert "&lt;!--" in text1  # 注入标记被转义为可读实体
    assert "&lt;!--  fleet:Memory-Curation V1 END  --&gt;" not in text1  # 空白已折叠
    assert "<!--  fleet:Memory-Curation" not in text1
    assert evil_source["text"] in text1

    # 第二次 apply 仍能正确定位唯一区块，不会因注入永久 malformed
    second = run(
        apply_proposal(client, proposal(C2), state=state, now=NOW + timedelta(seconds=1))
    )
    assert second["status"] == "applied"
    text2 = client.files["MEMORY.md"].decode("utf-8")
    assert len(begin_re.findall(text2)) == 1 and len(end_re.findall(text2)) == 1
    assert C1["text"] in text2 and C2["text"] in text2 and evil_source["text"] in text2
    assert second["archive"] is not None and Path(second["archive"]).exists()


def test_existing_uppercase_multispace_markers_recognized_and_replaced(tmp_path):
    old_block = (
        "<!--   FLEET:Memory-Curation   V1   BEGIN   -->\n"
        "## 沉淀补编（fleet memory-curator）\n"
        "- [2026-12-01] 旧受管条目：保留旧内容。（来源 memory/2026-12-01.md）\n"
        "<!--  Fleet:Memory-Curation V1 END  -->"
    )
    old = "# MEMORY\n- 人工规则：保留。\n\n" + old_block + "\n"
    client = FakeClient({"MEMORY.md": old})
    result = run(apply_proposal(client, proposal(C1), state=tmp_path / "state", now=NOW))
    assert result["status"] == "applied"
    new = client.files["MEMORY.md"].decode("utf-8")
    begin_re = re.compile(r"<!--\s*fleet:memory-curation\s+v1\s+begin\s*-->", re.IGNORECASE)
    end_re = re.compile(r"<!--\s*fleet:memory-curation\s+v1\s+end\s*-->", re.IGNORECASE)
    assert len(begin_re.findall(new)) == 1 and len(end_re.findall(new)) == 1
    assert new.startswith("# MEMORY\n- 人工规则：保留。\n")
    assert "旧受管条目：保留旧内容" in new and C1["text"] in new
    assert new.count("沉淀补编（fleet memory-curator）") == 1
    assert result["archive"] is not None
    archived = Path(result["archive"]).read_text(encoding="utf-8")
    assert "旧受管条目：保留旧内容" in archived and "FLEET:Memory-Curation" in archived
    # 规范区块被写回后，下一次 apply 也正常
    result2 = run(apply_proposal(client, proposal(C3), state=tmp_path / "state", now=NOW + timedelta(seconds=1)))
    assert result2["status"] == "applied"
    final = client.files["MEMORY.md"].decode("utf-8")
    assert len(begin_re.findall(final)) == 1 and len(end_re.findall(final)) == 1
    assert "旧受管条目：保留旧内容" in final and C1["text"] in final and C3["text"] in final


class SharedRemote:
    def __init__(self, text: str):
        self.lock = threading.Lock()
        self.files = {"MEMORY.md": text.encode("utf-8")}


class SharedFakeClient:
    """线程安全的内存远端：放大读写竞争窗口以验证本地 OS 锁串行化。"""

    def __init__(self, remote: SharedRemote):
        self.remote = remote
        self.read_calls = 0
        self.writes = 0

    async def read_text(self, path: str) -> str:
        self.read_calls += 1
        with self.remote.lock:
            if path not in self.remote.files:
                raise RemoteNotFound(path)
            text = self.remote.files[path].decode("utf-8")
        # 基线/写入前重读故意变慢：无锁时两个线程会同时持有旧基线
        await asyncio.sleep(0.06 if self.read_calls <= 2 else 0.01)
        return text

    async def read_bytes(self, path: str) -> bytes:
        with self.remote.lock:
            if path not in self.remote.files:
                raise RemoteNotFound(path)
            return self.remote.files[path]

    async def write_bytes(self, path: str, data: bytes, overwrite: bool = True, append: bool = False, create_parent: bool = True) -> None:
        self.writes += 1
        with self.remote.lock:
            self.remote.files[path] = bytes(data)


def test_same_account_concurrent_apply_threads_serialized_no_lost_update(tmp_path):
    state = tmp_path / "state"
    remote = SharedRemote(OLD)
    results: list[dict] = []
    errors: list[BaseException] = []

    def worker(prop: dict) -> None:
        try:
            results.append(
                asyncio.run(apply_proposal(SharedFakeClient(remote), prop, state=state, now=NOW))
            )
        except BaseException as exc:  # noqa: BLE001 - 收集线程异常
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(proposal(C1),)),
        threading.Thread(target=worker, args=(proposal(C3),)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert not any(t.is_alive() for t in threads)
    assert errors == []
    assert len(results) == 2 and all(r["status"] == "applied" for r in results)
    final = remote.files["MEMORY.md"].decode("utf-8")
    assert C1["text"] in final and C3["text"] in final
    assert final.count(MANAGED_BEGIN) == 1 and final.count(MANAGED_END) == 1
    ledger = json.loads((state / "memory" / "main" / "ledger.json").read_text(encoding="utf-8"))
    assert {e["candidate_id"] for e in ledger["entries"]} == {"c-001", "c-003"}
    backups = sorted((state / "memory" / "backups" / "main").iterdir())
    assert len(backups) == 2 and len({p.name for p in backups}) == 2
    names = {p.name for p in backups}
    assert "20261220T080000Z" in names and "20261220T080000Z-2" in names
    backup_files = [next(p.glob("MEMORY-*.md")) for p in backups]
    assert len({str(p) for p in backup_files}) == 2
    contents = [p.read_text(encoding="utf-8") for p in backup_files]
    assert OLD in contents  # 第一个进程备份原始基线
    assert any(C1["text"] in c or C3["text"] in c for c in contents)  # 第二个备份第一个进程写入后的内容
    assert (state / "memory" / "main" / ".apply.lock").exists()


def test_readback_platform_append_is_preserved_as_conflict_not_overwritten(tmp_path):
    state = tmp_path / "state"
    platform_suffix = "\n- 平台后台 upkeep 追加：2026-12-20 的维护记录必须保留。\n"
    client = FakeClient({"MEMORY.md": OLD}, append_after_write=platform_suffix)
    with pytest.raises(ApplyError) as excinfo:
        run(apply_proposal(client, proposal(C1), state=state, now=NOW))
    assert excinfo.value.code == "conflict"
    assert "保留现场" in str(excinfo.value)
    final = client.files["MEMORY.md"].decode("utf-8")
    assert platform_suffix.strip() in final
    assert C1["text"] in final
    assert final != OLD
    assert client.write_calls == 1 and len(client.writes) == 1  # 只有本次写入，没有回滚覆盖平台新行
    assert client.deletes == []
    assert not (state / "memory" / "main" / "ledger.json").exists()


class NoDeleteFakeClient(FakeClient):
    delete_file = None  # type: ignore[assignment]


def test_missing_baseline_verify_failure_reports_created_not_rolled_back(tmp_path):
    state = tmp_path / "state"
    client = NoDeleteFakeClient({}, corrupt_readback_after_write=True)
    with pytest.raises(ApplyError) as excinfo:
        run(apply_proposal(client, proposal(C1), state=state, now=NOW))
    assert excinfo.value.code == "verification_failed"
    message = str(excinfo.value)
    assert "远端已创建" in message and "未自动回滚" in message
    assert "恢复成功" not in message
    assert "MEMORY.md" in client.files and client.files["MEMORY.md"]  # 文件确实已被创建（损坏内容）
    assert not (state / "memory" / "main" / "ledger.json").exists()

    # 客户端提供删除接口时：尝试删除本次创建的文件并回读确认不存在
    state2 = tmp_path / "state2"
    client2 = FakeClient({}, corrupt_readback_after_write=True)
    with pytest.raises(ApplyError) as excinfo2:
        run(apply_proposal(client2, proposal(C1), state=state2, now=NOW))
    message2 = str(excinfo2.value)
    assert "已删除本次创建的 MEMORY.md" in message2 and "回读确认不存在" in message2
    assert client2.deletes == ["MEMORY.md"]
    assert "MEMORY.md" not in client2.files
    assert not (state2 / "memory" / "main" / "ledger.json").exists()


def test_replacement_guard_blocks_moving_line_into_managed_block_or_comment_or_reindent_or_reorder(tmp_path):
    old = "# MEMORY\n\n- 人工规则：对外发送前必须确认。\n- 人工规则：不要擅自删除文件。\n"
    moved_into_block = (
        "# MEMORY\n\n- 人工规则：对外发送前必须确认。\n\n"
        "<!-- fleet:memory-curation v1 begin -->\n"
        "## 沉淀补编（fleet memory-curator）\n"
        "- [2026-12-20] 人工规则：不要擅自删除文件。\n"
        "<!-- fleet:memory-curation v1 end -->\n"
    )
    commented_out = (
        "# MEMORY\n\n- 人工规则：对外发送前必须确认。\n"
        "<!-- - 人工规则：不要擅自删除文件。 -->\n"
    )
    reindented = (
        "# MEMORY\n\n- 人工规则：对外发送前必须确认。\n"
        "  - 人工规则：不要擅自删除文件。\n"
    )
    reordered = (
        "# MEMORY\n\n- 人工规则：不要擅自删除文件。\n"
        "- 人工规则：对外发送前必须确认。\n"
    )
    for index, candidate_new in enumerate([moved_into_block, commented_out, reindented, reordered]):
        client = FakeClient({"MEMORY.md": old})
        with pytest.raises(ApplyError) as excinfo:
            run(
                apply_replacement(
                    client,
                    candidate_new,
                    state=tmp_path / f"state-{index}",
                    now=NOW,
                )
            )
        assert excinfo.value.code == "removal_blocked", candidate_new
        assert client.writes == []
        assert client.files["MEMORY.md"].decode("utf-8") == old

    # 显式 --allow-remove 后才通过，并归档被移走的原始人工行
    client = FakeClient({"MEMORY.md": old})
    state = tmp_path / "state-allowed"
    result = run(apply_replacement(client, moved_into_block, state=state, now=NOW, allow_remove=True))
    assert result["status"] == "applied"
    assert client.files["MEMORY.md"].decode("utf-8") == moved_into_block
    archived = Path(result["archive"]).read_text(encoding="utf-8")
    assert "- 人工规则：不要擅自删除文件。" in archived
    assert Path(result["backup"]).read_text(encoding="utf-8") == old


def test_short_candidate_not_duplicated_after_ledger_loss(tmp_path):
    state = tmp_path / "state"
    client = FakeClient({"MEMORY.md": OLD})
    short = cand("c-short", "以后用中文", source="memory/2026-12-19.md")
    assert len(short["text"]) < 12
    first = run(apply_proposal(client, proposal(short), state=state, now=NOW))
    assert first["status"] == "applied"
    text1 = client.files["MEMORY.md"]
    assert "以后用中文" in text1.decode("utf-8")
    ledger_file = state / "memory" / "main" / "ledger.json"
    assert ledger_file.exists()
    ledger_file.unlink()  # 模拟 ledger 丢失/损坏
    second = run(
        apply_proposal(client, proposal(short), state=state, now=NOW + timedelta(seconds=1))
    )
    assert second["status"] == "noop"
    assert second["skipped"] == [{"id": "c-short", "reason": "duplicate_existing"}]
    assert client.files["MEMORY.md"] == text1
    assert len(client.writes) == 1
    assert not ledger_file.exists()
    assert (client.files["MEMORY.md"].decode("utf-8")).count("以后用中文") == 1


def test_platform_boilerplate_does_not_swallow_real_candidate_in_apply(tmp_path):
    candidate_text = "主人偏好汇报先给结论，再看证据，不要写长篇小作文"
    boilerplate = (
        "> **About this file.** This curated memory file is maintained automatically. "
        "For presentation examples only, the platform boilerplate mentions: "
        + candidate_text
        + " and then continues with unrelated notice text repeated for length."
    )
    old = "# MEMORY\n\n" + boilerplate + "\n> More platform boilerplate notice.\n\n## Detail Files\n- workspace/\n"
    client = FakeClient({"MEMORY.md": old})
    item = cand("c-boiler", candidate_text)
    result = run(apply_proposal(client, proposal(item), state=tmp_path / "state", now=NOW))
    assert result["status"] == "applied" and result["applied_ids"] == ["c-boiler"]
    assert candidate_text in client.files["MEMORY.md"].decode("utf-8")


def test_ledger_write_failure_message_does_not_rely_on_unreliable_dedup(tmp_path, monkeypatch):
    import fleet.tune.memory_apply as memory_apply_mod

    client = FakeClient({"MEMORY.md": OLD})

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(memory_apply_mod, "write_ledger", boom)
    with pytest.raises(ApplyError) as excinfo:
        run(apply_proposal(client, proposal(C1), state=tmp_path / "state", now=NOW))
    assert excinfo.value.code == "ledger_write_failed"
    message = str(excinfo.value)
    assert "勿直接重复应用" in message
    assert "依赖 MEMORY 现有行去重" not in message
    assert client.files["MEMORY.md"] != OLD.encode("utf-8")


def test_same_event_loop_gather_two_same_account_applies_no_deadlock(tmp_path):
    """H2：同一事件循环 asyncio.gather 两个同账号 apply 不得因同步线程锁获取死锁。"""
    state = tmp_path / "state"
    remote = SharedRemote(OLD)

    async def main():
        first = apply_proposal(SharedFakeClient(remote), proposal(C1), state=state, now=NOW)
        second = apply_proposal(SharedFakeClient(remote), proposal(C3), state=state, now=NOW)
        return await asyncio.wait_for(asyncio.gather(first, second), timeout=3.0)

    results = asyncio.run(main())
    assert [r["status"] for r in results] == ["applied", "applied"]
    final = remote.files["MEMORY.md"].decode("utf-8")
    assert C1["text"] in final and C3["text"] in final
    assert final.count(MANAGED_BEGIN) == 1 and final.count(MANAGED_END) == 1
    ledger = json.loads((state / "memory" / "main" / "ledger.json").read_text(encoding="utf-8"))
    assert {e["candidate_id"] for e in ledger["entries"]} == {"c-001", "c-003"}
    assert sorted(p.name for p in (state / "memory" / "backups" / "main").iterdir()) == [
        "20261220T080000Z",
        "20261220T080000Z-2",
    ]


class BlockingBaselineClient(SharedFakeClient):
    """第一次 read_text 等 release 事件，用于让持锁者停留在会话中。"""

    def __init__(self, remote: SharedRemote, started: Any, release: Any):
        super().__init__(remote)
        self.started = started
        self.release = release
        self.blocked = False

    async def read_text(self, path: str) -> str:
        if not self.blocked:
            self.blocked = True
            self.started.set()
            await self.release.wait()
        return await super().read_text(path)


def test_cancelled_lock_waiter_does_not_leak_local_lock(tmp_path):
    """H2：取消等待中的第二个 apply 后，后台线程取得锁必须自动 release，后续 apply 仍成功。"""
    state = tmp_path / "state"
    remote = SharedRemote(OLD)

    async def main():
        started = asyncio.Event()
        release = asyncio.Event()
        holder = asyncio.create_task(
            apply_proposal(BlockingBaselineClient(remote, started, release), proposal(C1), state=state, now=NOW)
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)  # holder 已持有本地/OS 锁并读基线
        waiter = asyncio.create_task(
            apply_proposal(SharedFakeClient(remote), proposal(C3), state=state, now=NOW)
        )
        await asyncio.sleep(0.1)  # 让 waiter 进入 to_thread 等待 local_lock
        assert not waiter.done()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        release.set()
        holder_result = await asyncio.wait_for(holder, timeout=3.0)
        assert holder_result["status"] == "applied"
        # 让取消掉的 waiter 的后台线程在 holder 释放后取得锁并由 done callback 自动释放
        await asyncio.sleep(0.15)
        third = await asyncio.wait_for(
            apply_proposal(SharedFakeClient(remote), proposal(C2), state=state, now=NOW),
            timeout=3.0,
        )
        return holder_result, third

    holder_result, third = asyncio.run(main())
    assert holder_result["status"] == "applied" and third["status"] == "applied"
    final = remote.files["MEMORY.md"].decode("utf-8")
    assert C1["text"] in final and C2["text"] in final
    assert C3["text"] not in final  # 被取消的等待者没有执行任何写入
    ledger = json.loads((state / "memory" / "main" / "ledger.json").read_text(encoding="utf-8"))
    assert {e["candidate_id"] for e in ledger["entries"]} == {"c-001", "c-002"}


def test_readback_deleted_old_line_or_swapped_old_lines_is_conflict_not_rollback(tmp_path):
    """H3：平台仅删除一条旧行/仅交换两条旧行顺序都是第三方更新，必须 conflict 保留现场。"""
    old = "# MEMORY\n- 规则A：对外发送前必须确认。\n- 规则B：不要擅自删除文件。\n"
    delete_a = lambda text: text.replace("- 规则A：对外发送前必须确认。\n", "", 1)
    swap_old = lambda text: text.replace(
        "- 规则A：对外发送前必须确认。\n- 规则B：不要擅自删除文件。\n",
        "- 规则B：不要擅自删除文件。\n- 规则A：对外发送前必须确认。\n",
        1,
    )
    for index, transform in enumerate([delete_a, swap_old]):
        state = tmp_path / f"state-{index}"
        client = FakeClient({"MEMORY.md": old}, transform_after_write=transform)
        with pytest.raises(ApplyError) as excinfo:
            run(apply_proposal(client, proposal(C1), state=state, now=NOW))
        assert excinfo.value.code == "conflict"
        final = client.files["MEMORY.md"].decode("utf-8")
        assert C1["text"] in final  # 本次写入仍在
        assert "- 规则B：不要擅自删除文件。" in final
        if index == 0:
            assert "- 规则A：对外发送前必须确认。" not in final  # 平台删行被保留
        else:
            assert final.index("- 规则B") < final.index("- 规则A")  # 平台换序被保留
        assert client.write_calls == 1  # 仅本次写入，没有回滚覆盖
        assert not (state / "memory" / "main" / "ledger.json").exists()


def test_truncated_corruption_still_restores_or_deletes(tmp_path):
    """H3：真正的严格前缀/截断损坏仍触发回滚/删除（与平台删改区分）。"""
    state = tmp_path / "state"
    client = FakeClient({"MEMORY.md": OLD}, corrupt_readback_after_write=True)
    with pytest.raises(ApplyError) as excinfo:
        run(apply_proposal(client, proposal(C1), state=state, now=NOW))
    assert excinfo.value.code == "verification_failed"
    assert "回读确认恢复成功" in str(excinfo.value)
    assert client.files["MEMORY.md"].decode("utf-8") == OLD
    assert len(client.writes) == 2  # 写新内容 + 回滚旧文
    assert not (state / "memory" / "main" / "ledger.json").exists()

    state2 = tmp_path / "state2"
    client2 = FakeClient({}, corrupt_readback_after_write=True)
    with pytest.raises(ApplyError) as excinfo2:
        run(apply_proposal(client2, proposal(C1), state=state2, now=NOW))
    assert excinfo2.value.code == "verification_failed"
    assert "已删除本次创建的 MEMORY.md" in str(excinfo2.value)
    assert "MEMORY.md" not in client2.files


def test_replacement_guard_blocks_multiline_html_comment_code_fence_and_nonmanaged_append(tmp_path):
    """H4：包裹进多行 HTML 注释/三反引号围栏、或仅新增非受管行，默认都必须 blocked。"""
    old = (
        "# MEMORY\n\n"
        "- 人工规则：对外发送前必须确认。\n"
        "- 人工规则：不要擅自删除文件。\n"
    )
    wrapped_html = (
        "# MEMORY\n\n<!--\n"
        "- 人工规则：对外发送前必须确认。\n"
        "- 人工规则：不要擅自删除文件。\n"
        "-->\n"
    )
    wrapped_fence = (
        "# MEMORY\n\n```\n"
        "- 人工规则：对外发送前必须确认。\n"
        "- 人工规则：不要擅自删除文件。\n"
        "```\n"
    )
    appended_line = old + "- 新增非受管行：以后先备份再改。\n"
    variants = [wrapped_html, wrapped_fence, appended_line]
    for index, candidate_new in enumerate(variants):
        client = FakeClient({"MEMORY.md": old})
        with pytest.raises(ApplyError) as excinfo:
            run(
                apply_replacement(
                    client,
                    candidate_new,
                    state=tmp_path / f"state-blocked-{index}",
                    now=NOW,
                )
            )
        assert excinfo.value.code == "removal_blocked"
        assert "allow-remove" in str(excinfo.value)
        assert client.writes == []
        assert client.files["MEMORY.md"].decode("utf-8") == old

        # --allow-remove 才通过，并归档受影响的旧非受管原文
        allowed_state = tmp_path / f"state-allowed-{index}"
        allowed_client = FakeClient({"MEMORY.md": old})
        result = run(
            apply_replacement(
                allowed_client,
                candidate_new,
                state=allowed_state,
                now=NOW,
                allow_remove=True,
            )
        )
        assert result["status"] == "applied"
        assert allowed_client.files["MEMORY.md"].decode("utf-8") == candidate_new
        assert result["archive"] is not None
        archived = Path(result["archive"]).read_text(encoding="utf-8")
        assert "- 人工规则：对外发送前必须确认。" in archived
        assert "- 人工规则：不要擅自删除文件。" in archived
        assert Path(result["backup"]).read_text(encoding="utf-8") == old
