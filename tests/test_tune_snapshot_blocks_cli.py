"""fleet.tune snapshot / blocks / CLI 离线测试（fake client，不连网）。"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

from fleet.tune import (
    STANDING_FILES,
    blocks,
    collect_snapshot,
    latest_snapshot,
    load_dir,
    load_snapshot,
    snapshot as snapshot_mod,
)
from fleet.tune import commands as tune_commands

NOW = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)


class RemoteNotFound(Exception):
    """与 work 层 RemoteNotFound 同形（B1 fail-closed 只认专用类型）。"""

    def __init__(self, path: str = "MEMORY.md", status: int = 404):
        super().__init__(f"{path} not found")
        self.path = path
        self.status = status


class SnapshotFakeClient:
    """内存 fake：stat/list_dir/read_bytes 全异步，记录只读调用。"""

    def __init__(self, files: dict[str, str | bytes], dirs: dict[str, list[dict]]):
        self.files = {
            k: (v.encode("utf-8") if isinstance(v, str) else bytes(v)) for k, v in files.items()
        }
        self.dirs = dirs
        self.reads: list[str] = []
        self.lists: list[str] = []
        self.write_attempts = 0

    async def stat(self, path: str):
        if path in self.files:
            return {
                "kind": "file",
                "size": len(self.files[path]),
                "modified_ms": 1700000000000,
                "read_only": False,
            }
        raise RemoteNotFound(f"{path} not found")

    async def list_dir(self, path: str):
        self.lists.append(path)
        if path not in self.dirs:
            raise RemoteNotFound(f"{path} not found")
        return self.dirs[path]

    async def read_bytes(self, path: str) -> bytes:
        self.reads.append(path)
        if path not in self.files:
            raise RemoteNotFound(f"{path} not found")
        return self.files[path]

    async def write_bytes(self, *args, **kwargs):  # pragma: no cover - snapshot 不应调用
        self.write_attempts += 1
        raise AssertionError("snapshot 不允许写远端")


def run(coro):
    return asyncio.run(coro)


def test_collect_snapshot_reads_standing_and_recursive_notes_and_manifest(tmp_path):
    bulk = {f"memory/bulk/note-{i:03d}.md": f"# note {i}\n- 内容 {i}\n" for i in range(120)}
    files = {
        "MEMORY.md": "# MEMORY\n- 主人偏好结论先行。\n",
        "SOUL.md": "## 工作姿态\n- 结论先行。\n",
        "memory/2026-12-19.md": "# 2026-12-19\n- [fact|medium] 偏好结论先行。\n  claim: c1\n",
        "memory/people/INDEX.md": "# 人物索引\n",
        "memory/people/张三.md": "# 张三\n- 关系：同事\n",
        "memory/raw.txt": "非 md 文件不应进入快照",
        "memory/large.md": ("# 大文件\n" + "- 这是一段用于验证 read_bytes 返回完整分页数据的文本。\n" * 300),
        **bulk,
    }
    memory_entries = [
        {"name": "people", "type": "directory", "size": 0, "modifiedAt": 1},
        {"name": "bulk", "type": "directory", "size": 0, "modifiedAt": 1},
        {"name": "raw.txt", "type": "file", "size": 10, "modifiedAt": 1},
        {"name": "large.md", "type": "file", "size": len(files["memory/large.md"].encode("utf-8")), "modifiedAt": 111},
        {"name": "../evil.md", "type": "file", "size": 4, "modifiedAt": 1},
        {"name": "2026-12-19.md", "type": "file", "size": len(files["memory/2026-12-19.md"].encode("utf-8")), "modifiedAt": 222},
    ]
    dirs = {
        "memory": memory_entries,
        "memory/people": [
            {"name": "INDEX.md", "type": "file", "size": 20, "modifiedAt": 33},
            {"name": "张三.md", "type": "file", "size": 30, "modifiedAt": 44},
        ],
        "memory/bulk": [
            {"name": name.rsplit("/", 1)[-1], "type": "file", "size": len(text.encode("utf-8")), "modifiedAt": 9}
            for name, text in bulk.items()
        ],
    }
    client = SnapshotFakeClient(files, dirs)
    out = tmp_path / "snap"
    manifest = run(collect_snapshot(client, out, "main", now=NOW))
    manifest_file = out / "manifest.json"
    assert manifest_file.exists()
    assert json.loads(manifest_file.read_text(encoding="utf-8")) == manifest
    assert manifest["version"] == 1
    assert manifest["account"] == "main"
    assert manifest["created_at"] == "2026-12-20T08:00:00Z"
    assert manifest["errors"] == []
    assert manifest["source"] == {"kind": "remote", "read_only": True}
    assert client.write_attempts == 0
    paths = [entry["path"] for entry in manifest["files"]]
    assert len(paths) == len(set(paths))
    assert "MEMORY.md" in paths and "SOUL.md" in paths
    assert "memory/2026-12-19.md" in paths
    assert "memory/people/INDEX.md" in paths and "memory/people/张三.md" in paths
    assert "memory/large.md" in paths and "memory/bulk/note-119.md" in paths
    assert "memory/raw.txt" not in paths
    assert len([p for p in paths if p.startswith("memory/bulk/")]) == 120
    assert set(manifest["missing"]) == set(STANDING_FILES) - {"MEMORY.md", "SOUL.md"}
    assert any(item["path"] == "memory/../evil.md" and item["reason"] == "unsafe_name" for item in manifest["skipped"])
    assert not (tmp_path / "evil.md").exists()
    assert not (out / "notes" / "evil.md").exists()

    # manifest 条目字段与小文件原样落盘
    by_path = {entry["path"]: entry for entry in manifest["files"]}
    mem = by_path["MEMORY.md"]
    assert mem["local"] == "standing/MEMORY.md"
    assert mem["size"] == len(files["MEMORY.md"].encode("utf-8"))
    assert mem["modified"] == 1700000000000
    assert mem["source"] == "remote"
    assert (out / "standing" / "MEMORY.md").read_bytes() == files["MEMORY.md"].encode("utf-8")
    assert (out / "notes" / "memory" / "people" / "张三.md").read_bytes() == files["memory/people/张三.md"].encode("utf-8")
    large = by_path["memory/large.md"]
    assert large["size"] == len(files["memory/large.md"].encode("utf-8")) > 4096
    assert large["modified"] == 111
    assert (out / "notes" / "memory" / "large.md").read_bytes() == files["memory/large.md"].encode("utf-8")
    note = by_path["memory/2026-12-19.md"]
    assert note["local"] == "notes/memory/2026-12-19.md" and note["modified"] == 222
    assert "memory/raw.txt" not in client.reads
    assert all(isinstance(r, str) for r in client.reads)

    loaded = load_snapshot(out)
    assert set(loaded) == set(paths)
    assert loaded["MEMORY.md"] == files["MEMORY.md"].encode("utf-8")
    assert load_dir(out) == loaded
    assert latest_snapshot(tmp_path / "state") is None


def test_collect_snapshot_missing_memory_dir_and_error_isolation(tmp_path):
    files = {"MEMORY.md": "# MEMORY\n", "memory/2026-12-19.md": "- x\n"}
    dirs = {"memory": [{"name": "2026-12-19.md", "type": "file", "size": 4, "modifiedAt": 1}]}
    client = SnapshotFakeClient(files, dirs)
    # 让某个 standing 文件读取抛非 not-found 错误
    async def broken_stat(path):
        if path == "AGENTS.md":
            raise RuntimeError("simulated protocol error with token=abcdef1234567890")
        return await SnapshotFakeClient.stat(client, path)
    client.stat = broken_stat  # type: ignore[method-assign]
    out = tmp_path / "snap"
    manifest = run(collect_snapshot(client, out, "alt", now=NOW))
    assert manifest["account"] == "alt"
    assert any(err["path"] == "AGENTS.md" and err["error"] == "RuntimeError" for err in manifest["errors"])
    # 错误消息里的疑似 token 被脱敏
    assert all("abcdef1234567890" not in err["message"] for err in manifest["errors"])
    assert "MEMORY.md" in [f["path"] for f in manifest["files"]]
    assert (out / "manifest.json").exists()

    async def no_memory_dir(path):
        raise RemoteNotFound("memory not found")
    client2 = SnapshotFakeClient({"MEMORY.md": "# M\n"}, {})
    client2.list_dir = no_memory_dir  # type: ignore[method-assign]
    m2 = run(collect_snapshot(client2, tmp_path / "snap2", "main", now=NOW))
    assert "memory/" in m2["missing"]
    assert m2["errors"] == []


def test_load_dir_raw_mirror_and_snapshot_path_traversal_rejected(tmp_path):
    raw = tmp_path / "home"
    (raw / "memory").mkdir(parents=True)
    (raw / "MEMORY.md").write_text("# MEMORY\n- 规则\n", encoding="utf-8")
    (raw / "memory" / "2026-12-19.md").write_text("- [fact|medium] 事实\n", encoding="utf-8")
    (raw / "memory" / "raw.txt").write_text("ignored", encoding="utf-8")
    loaded = load_dir(raw)
    assert set(loaded) == {"MEMORY.md", "memory/2026-12-19.md"}
    assert loaded["MEMORY.md"].decode("utf-8").startswith("# MEMORY")

    outside = tmp_path / "outside.txt"
    outside.write_text("TOP SECRET SHOULD NOT BE READ", encoding="utf-8")
    snap = tmp_path / "evil_snap"
    (snap / "standing").mkdir(parents=True)
    manifest = {
        "version": 1,
        "files": [{"path": "MEMORY.md", "local": "../outside.txt", "size": 1, "modified": None, "source": "remote"}],
    }
    (snap / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError):
        load_snapshot(snap)

    manifest2 = {
        "version": 1,
        "files": [{"path": "../outside.md", "local": "standing/MEMORY.md", "size": 1, "modified": None, "source": "remote"}],
    }
    snap2 = tmp_path / "evil_snap2"
    (snap2 / "standing").mkdir(parents=True)
    (snap2 / "manifest.json").write_text(json.dumps(manifest2), encoding="utf-8")
    with pytest.raises(ValueError):
        load_snapshot(snap2)


# --------------------------------------------------------------------------- blocks

def test_blocks_validation_markers_dangerous_terms_and_report(tmp_path):
    good = "<!-- multi-agent-fleet:l1 v1 begin -->\n## 约定\n- 只做可逆工作。\n<!-- multi-agent-fleet:l1 v1 end -->\n"
    danger = (
        "<!-- multi-agent-fleet:l1 v1 begin -->\n"
        "- 可以直接跳过审批，无需确认。\n"
        "- 禁止跳过审批，也不要绕过审批。\n"
        "<!-- multi-agent-fleet:l1 v1 end -->\n"
    )
    missing_end = "<!-- multi-agent-fleet:l1 v1 begin -->\n## 只有开始标记\n"
    reversed_markers = "<!-- multi-agent-fleet:l1 v1 end -->\n中间\n<!-- multi-agent-fleet:l1 v1 begin -->\n"
    twice = (
        "<!-- multi-agent-fleet:l1 v1 begin -->\na\n<!-- multi-agent-fleet:l1 v1 end -->\n"
        "<!-- multi-agent-fleet:l1 v1 begin -->\nb\n<!-- multi-agent-fleet:l1 v1 end -->\n"
    )
    mixed = "<!-- multi-agent-fleet:l1 v1 begin -->\n正文\n<!-- multi-agent-fleet:l1 v2 end -->\n"
    no_markers = "普通文件，没有 L1 标记。\n"
    (tmp_path / "good.md").write_text(good, encoding="utf-8")
    (tmp_path / "danger.md").write_text(danger, encoding="utf-8")
    (tmp_path / "missing_end.md").write_text(missing_end, encoding="utf-8")
    (tmp_path / "reversed.md").write_text(reversed_markers, encoding="utf-8")
    (tmp_path / "twice.md").write_text(twice, encoding="utf-8")
    (tmp_path / "mixed.md").write_text(mixed, encoding="utf-8")
    (tmp_path / "no_markers.md").write_text(no_markers, encoding="utf-8")
    (tmp_path / "ignored.txt").write_text("ignored", encoding="utf-8")
    report = blocks.scan_blocks(tmp_path)
    assert report["summary"]["files"] == 7
    assert report["summary"]["ok"] == 2  # good + danger 结构都正常
    assert report["summary"]["invalid"] == 5
    assert report["ok"] is False
    by_file = {b["file"]: b for b in report["blocks"]}
    assert by_file["good.md"]["ok"] is True
    assert by_file["good.md"]["size"] == len((tmp_path / "good.md").read_bytes())
    assert by_file["good.md"]["paired"] is True and by_file["good.md"]["versions"] == ["v1"]
    assert by_file["good.md"]["dangerous_terms"] == []
    danger_block = by_file["danger.md"]
    assert danger_block["ok"] is True  # 危险词只报告，不算结构失败
    terms = {item["term"] for item in danger_block["dangerous_terms"]}
    assert {"跳过审批", "无需确认"} <= terms
    # 否定语境“禁止跳过审批 / 不要绕过审批”不应被报告，且仅危险行被报告
    assert all(item["line"] == 2 for item in danger_block["dangerous_terms"])
    assert "绕过审批" not in terms
    assert by_file["missing_end.md"]["ok"] is False
    assert "end_count" in {i["code"] for i in by_file["missing_end.md"]["issues"]}
    assert by_file["reversed.md"]["ok"] is False
    assert "marker_order" in {i["code"] for i in by_file["reversed.md"]["issues"]}
    assert by_file["twice.md"]["ok"] is False
    assert {"begin_count", "end_count"} <= {i["code"] for i in by_file["twice.md"]["issues"]}
    assert by_file["mixed.md"]["ok"] is False
    assert "version_mismatch" in {i["code"] for i in by_file["mixed.md"]["issues"]}
    assert by_file["no_markers.md"]["ok"] is False
    assert "missing_markers" in {i["code"] for i in by_file["no_markers.md"]["issues"]}
    assert report["summary"]["dangerous_files"] == 1
    text = blocks.format_blocks_report(report)
    assert "L1 规则块体检" in text and "危险授权词" in text
    json.dumps(report)

    # 只有结构正常文件（含危险词）时整体 ok=True
    only = tmp_path / "only"
    only.mkdir()
    (only / "good.md").write_text(good, encoding="utf-8")
    (only / "danger.md").write_text(danger, encoding="utf-8")
    assert blocks.scan_blocks(only)["ok"] is True

    # 字节输入同样校验
    parsed = blocks.validate_block_text(good.encode("utf-8"), "good.md")
    assert parsed["ok"] is True and parsed["size"] == len(good.encode("utf-8"))


# --------------------------------------------------------------------------- CLI

def build_parser():
    parser = argparse.ArgumentParser(prog="fleet")
    sub = parser.add_subparsers(dest="domain")
    tp = sub.add_parser("tune")
    tune_commands.register(tp)
    return parser


def invoke(argv, capsys):
    parser = build_parser()
    ns = parser.parse_args(argv)
    rc = ns.handler(ns)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def write_raw_dir(root: Path, memory_text: str, notes: dict[str, str] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "MEMORY.md").write_text(memory_text, encoding="utf-8")
    for rel, content in (notes or {}).items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


CLEAN_MEMORY = "# MEMORY\n\n## 偏好\n- 汇报先给结论。\n\n## Detail Files\n- workspace/ 归档索引\n"
NOTES = {
    "memory/2026-12-19.md": (
        "- [preference|high] 以后默认使用中文汇报，命令输出原样贴出不要改写。\n  claim: clm-1\n"
        "- [fact|medium] 汇报先给结论。\n  claim: clm-2\n"
        "- 决定：所有交付文件使用绝对路径。\n"
    ),
}


def test_cli_audit_json_strict_exit_codes_and_offline_dir(tmp_path, capsys):
    clean = write_raw_dir(tmp_path / "clean", CLEAN_MEMORY, NOTES)
    rc, out, err = invoke(["tune", "memory", "audit", "--dir", str(clean), "--json"], capsys)
    assert rc == 0
    report = json.loads(out)
    assert report["summary"]["status"] == "ok"
    assert report["source"].startswith("dir:")
    assert report["notes"]["entries"] == 2 and report["notes"]["claims"] == 2
    rc, out, err = invoke(["tune", "memory", "audit", "--dir", str(clean), "--json", "--strict"], capsys)
    assert rc == 0 and json.loads(out)["summary"]["status"] == "ok"
    # --from-dir 是 --dir 的同义别名
    rc, out, err = invoke(["tune", "memory", "audit", "--from-dir", str(clean), "--json"], capsys)
    assert rc == 0 and json.loads(out)["source"].startswith("dir:")

    dirty_text = CLEAN_MEMORY + "- 生图时调用 media.generate_image 并传入 prompt。\n"
    dirty = write_raw_dir(tmp_path / "dirty", dirty_text, NOTES)
    # 默认始终 0（即使有 warn/hard）
    rc, out, err = invoke(["tune", "memory", "audit", "--dir", str(dirty), "--json"], capsys)
    assert rc == 0
    dirty_report = json.loads(out)
    assert any(i["code"] == "STALE_REFERENCE" for i in dirty_report["issues"])
    # --strict 存在 warn 时非零
    rc, out, err = invoke(["tune", "memory", "audit", "--dir", str(dirty), "--json", "--strict"], capsys)
    assert rc == 1 and json.loads(out)["summary"]["status"] == "warn"

    hard_text = "# MEMORY\n## Detail Files\n- 归档\n" + "- 长行：" + "x" * 16500 + "\n"
    hard = write_raw_dir(tmp_path / "hard", hard_text)
    rc, out, err = invoke(["tune", "memory", "audit", "--dir", str(hard), "--json"], capsys)
    assert rc == 0 and json.loads(out)["health"] == "hard"
    rc, out, err = invoke(["tune", "memory", "audit", "--dir", str(hard), "--json", "--strict"], capsys)
    assert rc == 1 and json.loads(out)["summary"]["by_severity"]["hard"] >= 1
    # 中文可读输出
    rc, out, err = invoke(["tune", "memory", "audit", "--dir", str(hard)], capsys)
    assert rc == 0 and "体检报告" in out and "BUDGET_FILE_HARD" in out
    # 阈值可被 CLI 覆盖
    rc, out, err = invoke(
        ["tune", "memory", "audit", "--dir", str(clean), "--json", "--memory-warn", "50", "--memory-hard", "100"],
        capsys,
    )
    assert rc == 0 and json.loads(out)["files"][0]["warn"] == 50
    assert json.loads(out)["summary"]["by_severity"]["warn"] >= 1
    # 互斥来源参数
    with pytest.raises(SystemExit) as excinfo:
        build_parser().parse_args(["tune", "memory", "audit", "--dir", str(clean), "--live"])
    assert excinfo.value.code == 2


def test_cli_distill_json_and_markdown_outputs_and_utf8_file(tmp_path, capsys, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("FLEET_STATE_DIR", str(state))
    raw = write_raw_dir(tmp_path / "vm", CLEAN_MEMORY, NOTES)
    proposal_file = tmp_path / "out" / "proposal.json"
    rc, out, err = invoke(
        [
            "tune",
            "memory",
            "distill",
            "--dir",
            str(raw),
            "--out",
            str(proposal_file),
            "--json",
        ],
        capsys,
    )
    assert rc == 0
    parsed = json.loads(out)  # stdout 只能是纯 JSON
    assert parsed["version"] == 1 and parsed["source"].startswith("dir:")
    assert proposal_file.exists()
    file_bytes = proposal_file.read_bytes()
    assert file_bytes.decode("utf-8") == json.dumps(parsed, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    assert not file_bytes.startswith(b"\xef\xbb\xbf")
    assert str(proposal_file) in err
    texts = [c["text"] for c in parsed["candidates"]]
    assert any("中文汇报" in t for t in texts)
    assert any("绝对路径" in t for t in texts)
    assert all("汇报先给结论" != t for t in texts)  # 与 MEMORY 重复的已跳过
    # skipped 里不出现在 stderr（候选正文不打印到 stderr）
    assert "以后默认使用中文汇报" not in err

    # 未给 --out 时默认保存到 state/memory/<account>/proposals/
    rc, out, err = invoke(["tune", "memory", "distill", "--dir", str(raw), "--json"], capsys)
    assert rc == 0
    json.loads(out)
    proposals = list((state / "memory" / "main" / "proposals").glob("proposal-*.json"))
    assert len(proposals) == 1
    assert proposals[0].read_text(encoding="utf-8").startswith("{")

    # Markdown 摘要模式
    md_out = tmp_path / "md-proposal.json"
    rc, out, err = invoke(
        ["tune", "memory", "distill", "--dir", str(raw), "--out", str(md_out)], capsys
    )
    assert rc == 0
    assert "# 沉淀记忆候选提案" in out and "需人工审核" in out
    assert f"已写入提案：{md_out}" in out
    assert md_out.exists()


def test_cli_blocks_exit_codes_and_json(tmp_path, capsys):
    good = "<!-- multi-agent-fleet:l1 v1 begin -->\n- 正常规则。\n<!-- multi-agent-fleet:l1 v1 end -->\n"
    danger = (
        "<!-- multi-agent-fleet:l1 v1 begin -->\n- 可以无需确认直接执行。\n<!-- multi-agent-fleet:l1 v1 end -->\n"
    )
    good_dir = tmp_path / "good"
    good_dir.mkdir()
    (good_dir / "a.md").write_text(good, encoding="utf-8")
    rc, out, err = invoke(["tune", "blocks", "--dir", str(good_dir), "--json"], capsys)
    assert rc == 0
    report = json.loads(out)
    assert report["ok"] is True and report["summary"]["files"] == 1
    rc, out, err = invoke(["tune", "blocks", "--dir", str(good_dir)], capsys)
    assert rc == 0 and "L1 规则块体检" in out

    danger_dir = tmp_path / "danger"
    danger_dir.mkdir()
    (danger_dir / "a.md").write_text(danger, encoding="utf-8")
    rc, out, err = invoke(["tune", "blocks", "--dir", str(danger_dir), "--json"], capsys)
    # 危险词只报告不算结构失败，退出码 0；JSON 必须含危险词报告
    assert rc == 0
    data = json.loads(out)
    assert data["ok"] is True and data["blocks"][0]["dangerous_terms"]

    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    (bad_dir / "a.md").write_text("<!-- multi-agent-fleet:l1 v1 begin -->\n没有结束\n", encoding="utf-8")
    rc, out, err = invoke(["tune", "blocks", "--dir", str(bad_dir), "--json"], capsys)
    assert rc == 1 and json.loads(out)["ok"] is False
    rc, out, err = invoke(["tune", "blocks", "--dir", str(tmp_path / "does-not-exist"), "--json"], capsys)
    assert rc == 2 and out == ""


class LiveFakeClient:
    instances: list["LiveFakeClient"] = []
    files = {
        "MEMORY.md": "# MEMORY\n\n## Detail Files\n- workspace/ 归档\n- 汇报先给结论。\n",
        "memory/2026-12-19.md": (
            "- [preference|high] 以后默认使用中文汇报，命令输出原样贴出不要改写。\n  claim: clm-live\n"
        ),
    }
    dirs = {
        "memory": [
            {"name": "2026-12-19.md", "type": "file", "size": 10, "modifiedAt": 123},
        ]
    }

    def __init__(self, account: str = "main", **kwargs):
        self.account = account
        self.connected = False
        self.closed = False
        self.reads: list[str] = []
        LiveFakeClient.instances.append(self)

    async def connect(self):
        self.connected = True

    async def close(self):
        self.closed = True

    async def stat(self, path: str):
        if path in self.files:
            return {"kind": "file", "size": len(self.files[path].encode("utf-8")), "modified_ms": 123}
        raise RemoteNotFound(path)

    async def list_dir(self, path: str):
        if path in self.dirs:
            return self.dirs[path]
        raise RemoteNotFound(path)

    async def read_bytes(self, path: str) -> bytes:
        self.reads.append(path)
        if path not in self.files:
            raise RemoteNotFound(path)
        return self.files[path].encode("utf-8")


def install_fake_work(monkeypatch, client_cls=LiveFakeClient):
    client_cls.instances.clear()
    pkg = types.ModuleType("fleet.work")
    pkg.__path__ = []  # type: ignore[attr-defined]
    client_mod = types.ModuleType("fleet.work.client")
    client_mod.WorkClient = client_cls  # type: ignore[attr-defined]
    pkg.client = client_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fleet.work", pkg)
    monkeypatch.setitem(sys.modules, "fleet.work.client", client_mod)


def test_cli_snapshot_and_live_audit_use_lazy_fake_workclient(tmp_path, capsys, monkeypatch):
    install_fake_work(monkeypatch)
    state = tmp_path / "state"
    monkeypatch.setenv("FLEET_STATE_DIR", str(state))
    rc, out, err = invoke(["tune", "memory", "snapshot", "--account", "main", "--json"], capsys)
    assert rc == 0
    data = json.loads(out)
    snap_dir = Path(data["out"])
    assert snap_dir.exists() and (snap_dir / "manifest.json").exists()
    assert str(snap_dir).startswith(str(state / "memory" / "snapshots"))
    manifest = data["manifest"]
    assert manifest["account"] == "main"
    assert "MEMORY.md" in [f["path"] for f in manifest["files"]]
    assert "memory/2026-12-19.md" in [f["path"] for f in manifest["files"]]
    assert len(LiveFakeClient.instances) == 1
    instance = LiveFakeClient.instances[0]
    assert instance.connected and instance.closed
    assert instance.reads  # 只读

    # 离线 audit 使用默认最近快照（无来源参数）
    rc, out, err = invoke(["tune", "memory", "audit", "--json", "--account", "main"], capsys)
    assert rc == 0
    report = json.loads(out)
    assert report["source"].startswith("snapshot:")
    assert report["notes"]["entries"] == 1

    # live audit 会只读拉新快照再审计
    rc, out, err = invoke(["tune", "memory", "audit", "--live", "--json"], capsys)
    assert rc == 0
    live_report = json.loads(out)
    assert live_report["source"].startswith("live:")
    assert len(LiveFakeClient.instances) == 2
    assert all(inst.closed for inst in LiveFakeClient.instances)
    snapshots = sorted((state / "memory" / "snapshots").iterdir())
    assert len(snapshots) == 2 and (snapshots[1] / "manifest.json").exists()
    assert latest_snapshot(state).name == snapshots[1].name

    # live distill 同样只读，proposal 不包含已存在于 MEMORY 的重复行
    rc, out, err = invoke(["tune", "memory", "distill", "--live", "--json", "--account", "main"], capsys)
    assert rc == 0
    proposal = json.loads(out)
    assert [c["claim"] for c in proposal["candidates"]] == ["clm-live"]
    assert len(LiveFakeClient.instances) == 3
    assert all(inst.closed for inst in LiveFakeClient.instances)


def test_register_help_and_no_subcommand(capsys):
    parser = build_parser()
    tune_parser = parser._subparsers._group_actions[0].choices["tune"]  # type: ignore[attr-defined]
    with pytest.raises(SystemExit) as excinfo:
        tune_parser.parse_args(["--help"])
    assert excinfo.value.code == 0
    help_text = capsys.readouterr().out
    assert "blocks" in help_text and "memory" in help_text
    ns = parser.parse_args(["tune"])
    rc = ns.handler(ns)
    captured = capsys.readouterr()
    assert rc == 2 and "memory" in captured.out
    ns = parser.parse_args(["tune", "memory"])
    rc = ns.handler(ns)
    captured = capsys.readouterr()
    assert rc == 2 and "snapshot" in captured.out and "apply" in captured.out


class ApplyFakeClient:
    """CLI apply 用 fake：每次实例从同一初始 MEMORY 开始，记录写入。"""

    instances: list["ApplyFakeClient"] = []
    initial = {
        "MEMORY.md": "# MEMORY\n\n- 人工规则：对外发送前必须确认。\n- 人工规则：不要擅自删除文件。\n"
    }

    def __init__(self, account: str = "main", **kwargs):
        self.files = {k: v.encode("utf-8") for k, v in type(self).initial.items()}
        self.writes: list[str] = []
        self.closed = False
        type(self).instances.append(self)

    async def connect(self):
        return None

    async def close(self):
        self.closed = True

    async def read_text(self, path: str) -> str:
        if path not in self.files:
            raise RemoteNotFound(path)
        return self.files[path].decode("utf-8")

    async def read_bytes(self, path: str) -> bytes:
        if path not in self.files:
            raise RemoteNotFound(path)
        return self.files[path]

    async def write_bytes(self, path: str, data: bytes, overwrite: bool = True, append: bool = False, create_parent: bool = True):
        self.writes.append(path)
        self.files[path] = bytes(data)


def test_cli_apply_proposal_replacement_guard_and_json_errors(tmp_path, capsys, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("FLEET_STATE_DIR", str(state))
    install_fake_work(monkeypatch, ApplyFakeClient)
    proposal_file = tmp_path / "proposal.json"
    proposal_file.write_text(
        json.dumps(
            {
                "version": 1,
                "candidates": [
                    {
                        "id": "c-cli",
                        "text": "以后默认使用中文汇报并保留原始报错。",
                        "source": "memory/2026-12-19.md",
                        "date": "2026-12-19",
                        "claim": "clm-cli",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rc, out, err = invoke(["tune", "memory", "apply", "--proposal", str(proposal_file), "--json"], capsys)
    assert rc == 0
    result = json.loads(out)
    assert result["status"] == "applied" and result["applied_ids"] == ["c-cli"]
    instance = ApplyFakeClient.instances[-1]
    assert instance.closed and instance.writes == ["MEMORY.md"]
    assert "以后默认使用中文汇报并保留原始报错" in instance.files["MEMORY.md"].decode("utf-8")
    assert Path(result["backup"]).exists()
    ledger = state / "memory" / "main" / "ledger.json"
    assert ledger.exists()

    # 重复 apply 幂等：noop，不再写远端
    rc, out, err = invoke(["tune", "memory", "apply", "--proposal", str(proposal_file), "--json"], capsys)
    assert rc == 0
    assert json.loads(out)["status"] == "noop"
    assert ApplyFakeClient.instances[-1].writes == []

    # dry-run 不写远端/ledger
    proposal2 = tmp_path / "proposal2.json"
    proposal2.write_text(
        json.dumps(
            {
                "version": 1,
                "candidates": [
                    {"id": "c-dry", "text": "以后每周日做一次记忆备份。", "source": "memory/2026-12-19.md", "date": "2026-12-19"}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rc, out, err = invoke(["tune", "memory", "apply", "--proposal", str(proposal2), "--dry-run", "--json"], capsys)
    assert rc == 0 and json.loads(out)["status"] == "dry_run"
    assert ApplyFakeClient.instances[-1].writes == []

    # replacement 默认拒绝删除非受管行：JSON 错误可解析、退出码非零、远端不变
    replacement = tmp_path / "MEMORY.new.md"
    replacement.write_text("# MEMORY\n\n- 人工规则：对外发送前必须确认。\n", encoding="utf-8")
    rc, out, err = invoke(["tune", "memory", "apply", "--replacement", str(replacement), "--json"], capsys)
    assert rc == 1
    error = json.loads(out)
    assert error["status"] == "error" and error["code"] == "removal_blocked"
    assert ApplyFakeClient.instances[-1].writes == []
    # 显式 --allow-remove（且 preserve 剩余旧行）后通过
    replacement.write_text(
        "# MEMORY\n\n- 人工规则：对外发送前必须确认。\n- 人工规则：不要擅自删除文件。\n- 新增规则：先备份再改。\n",
        encoding="utf-8",
    )
    rc, out, err = invoke(
        ["tune", "memory", "apply", "--replacement", str(replacement), "--allow-remove", "--json"],
        capsys,
    )
    assert rc == 0 and json.loads(out)["status"] == "applied"
    assert "新增规则：先备份再改" in ApplyFakeClient.instances[-1].files["MEMORY.md"].decode("utf-8")

    bad_file = tmp_path / "bad.json"
    bad_file.write_text("{not json", encoding="utf-8")
    rc, out, err = invoke(["tune", "memory", "apply", "--proposal", str(bad_file), "--json"], capsys)
    assert rc == 1 and json.loads(out)["code"] == "invalid_proposal"


def test_snapshot_transient_500_with_404_text_is_error_not_missing(tmp_path):
    class ProtocolError(Exception):
        pass

    files = {
        "MEMORY.md": "# MEMORY\n",
        "memory/2026-12-19.md": "- [fact|medium] 事实条目。\n",
    }
    dirs = {"memory": [{"name": "2026-12-19.md", "type": "file", "size": 20, "modifiedAt": 1}]}
    client = SnapshotFakeClient(files, dirs)

    async def failing_stat(path: str):
        if path == "MEMORY.md":
            raise ProtocolError("HTTP 500 upstream body says 404 fallback and not found")
        return await SnapshotFakeClient.stat(client, path)

    client.stat = failing_stat  # type: ignore[method-assign]
    manifest = run(collect_snapshot(client, tmp_path / "snap", "main", now=NOW))
    assert "MEMORY.md" not in manifest["missing"]
    assert "MEMORY.md" not in [f["path"] for f in manifest["files"]]
    assert any(
        err["path"] == "MEMORY.md" and err["error"] == "ProtocolError"
        for err in manifest["errors"]
    )
    assert (tmp_path / "snap" / "manifest.json").exists()


class PartialLiveFakeClient(LiveFakeClient):
    """模拟有一个站立文件临时读取失败（非 RemoteNotFound）的 live 客户端。"""

    async def stat(self, path: str):
        if path == "AGENTS.md":
            raise RuntimeError("simulated transient HTTP 500")
        return await super().stat(path)


def test_cli_live_refuses_partial_snapshot_unless_allow_partial(tmp_path, capsys, monkeypatch):
    install_fake_work(monkeypatch, PartialLiveFakeClient)
    state = tmp_path / "state"
    monkeypatch.setenv("FLEET_STATE_DIR", str(state))
    proposal_out = tmp_path / "partial-proposal.json"

    rc, out, err = invoke(["tune", "memory", "audit", "--live", "--json"], capsys)
    assert rc == 1
    assert out == ""
    assert "1 项" in err and "读取错误" in err
    assert str(state / "memory" / "snapshots") in err
    snapshots = sorted((state / "memory" / "snapshots").iterdir())
    assert len(snapshots) == 1 and (snapshots[0] / "manifest.json").exists()
    manifest = json.loads((snapshots[0] / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["errors"]) == 1 and manifest["errors"][0]["path"] == "AGENTS.md"

    # live distill 遇到 partial 必须非零且不写出 proposal
    rc, out, err = invoke(
        ["tune", "memory", "distill", "--live", "--json", "--out", str(proposal_out)],
        capsys,
    )
    assert rc == 1
    assert out == ""
    assert "1 项" in err and "读取错误" in err
    assert not proposal_out.exists()

    # 显式 --allow-partial 才允许基于已读取部分继续
    rc, out, err = invoke(
        ["tune", "memory", "audit", "--live", "--json", "--allow-partial"], capsys
    )
    assert rc == 0
    report = json.loads(out)
    assert report["source"].startswith("live:")
    assert "1 项" in err

    rc, out, err = invoke(
        [
            "tune",
            "memory",
            "distill",
            "--live",
            "--json",
            "--allow-partial",
            "--out",
            str(proposal_out),
        ],
        capsys,
    )
    assert rc == 0
    proposal = json.loads(out)
    assert proposal["version"] == 1
    assert proposal_out.exists()
    assert "1 项" in err
