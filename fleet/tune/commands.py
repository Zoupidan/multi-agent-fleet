"""``fleet tune`` 子命令注册与 handler。

命令::

    fleet tune blocks [--dir L1-memory/blocks] [--json]
    fleet tune memory snapshot [--account main] [--out DIR] [--json]
    fleet tune memory audit [--snapshot DIR | --dir DIR | --live] [--json] [--strict]
    fleet tune memory distill [--snapshot DIR | --dir DIR | --live] [--since-days N] [--out FILE] [--json]
    fleet tune memory apply --proposal FILE [--account main] [--dry-run] [--allow-over-budget]
                            [--pick ID]... [--exclude ID]... [--json]
    fleet tune memory apply --replacement FILE [--account main] [--dry-run] [--allow-over-budget]
                            [--allow-remove] [--json]

所有 handler 返回 int。只有 ``--live``（及 snapshot/apply）才延迟 import
``fleet.work.client.WorkClient``；离线 audit/distill/blocks 不依赖 fleet.work。
"""
from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import sys
from pathlib import Path
from typing import Any, Callable

from ..config import normalize_account, state_dir
from . import blocks as blocks_mod
from . import memory_apply, memory_audit, memory_distill, snapshot
from ._common import (
    ApplyError,
    unique_dir,
    utc_now,
    utc_stamp,
)
from ._text import redact_evidence
from .memory_policy import L1_BLOCKS_DIR, MemoryPolicy

__all__ = ["register"]


class LiveSnapshotIncomplete(RuntimeError):
    """--live 快照出现读取错误且未显式 --allow-partial 时用于中止。"""


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def _help_handler(parser: argparse.ArgumentParser) -> Callable[[argparse.Namespace], int]:
    def handler(_ns: argparse.Namespace) -> int:
        parser.print_help()
        return 2

    return handler


# --------------------------------------------------------------------------- 异步客户端（延迟 import）

async def _connect(account: str | None) -> Any:
    from fleet.work.client import WorkClient  # 延迟 import：离线命令不依赖 fleet.work

    client = WorkClient(account=account or "main")
    await client.connect()
    return client


async def _close(client: Any) -> None:
    close = getattr(client, "close", None)
    if close is None:
        return
    try:
        result = close()
        if inspect.isawaitable(result):
            await result
    except Exception:  # noqa: BLE001 - 关闭失败不覆盖主结果
        pass


def _new_snapshot_dir() -> Path:
    return unique_dir(snapshot.snapshot_root() / utc_stamp(utc_now()))


async def _collect_live(
    account: str,
    out: Path | None = None,
    *,
    allow_partial: bool = False,
) -> tuple[dict[str, bytes], str, Path]:
    target = out or _new_snapshot_dir()
    client = await _connect(account)
    try:
        manifest = await snapshot.collect_snapshot(client, target, account)
    finally:
        await _close(client)
    if manifest.get("errors"):
        count = len(manifest["errors"])
        print(
            f"[fleet] 实时快照读取错误 {count} 项；快照：{target}（详见 manifest.json）",
            file=sys.stderr,
        )
        for err in manifest["errors"]:
            print(f"[fleet] 快照警告：{err.get('path')}: {err.get('error')} {err.get('message')}", file=sys.stderr)
        if not allow_partial:
            raise LiveSnapshotIncomplete(
                f"实时快照不完整：{count} 项读取错误，快照：{target}；"
                "默认拒绝基于不完整数据生成报告/提案。如确认要基于部分数据继续，请显式加 --allow-partial。"
            )
    files = snapshot.load_snapshot(target)
    return files, f"live:{target}", target


# --------------------------------------------------------------------------- 输入/策略

def _load_files(ns: argparse.Namespace) -> tuple[dict[str, bytes], str]:
    """按 --snapshot/--dir/--live（或默认最近快照）加载文件。"""
    if getattr(ns, "live", False):
        files, label, target = asyncio.run(
            _collect_live(ns.account, allow_partial=bool(getattr(ns, "allow_partial", False)))
        )
        print(f"[fleet] 已创建只读快照：{target}", file=sys.stderr)
        return files, label
    if getattr(ns, "snapshot", None):
        path = Path(ns.snapshot)
        return snapshot.load_snapshot(path), f"snapshot:{path}"
    if getattr(ns, "dir", None):
        path = Path(ns.dir)
        return snapshot.load_dir(path), f"dir:{path}"
    latest = snapshot.latest_snapshot()
    if latest is None:
        raise FileNotFoundError(
            "未指定来源且本地没有快照；请使用 --snapshot DIR / --dir DIR / --live，"
            "或先运行 `fleet tune memory snapshot`。"
        )
    return snapshot.load_snapshot(latest), f"snapshot:{latest}"


def _policy_from_args(ns: argparse.Namespace) -> MemoryPolicy:
    policy = MemoryPolicy()
    return policy.with_budgets(
        memory_warn=getattr(ns, "memory_warn", None),
        memory_hard=getattr(ns, "memory_hard", None),
        standing_warn=getattr(ns, "standing_warn", None),
        standing_hard=getattr(ns, "standing_hard", None),
        note_max_age_days=getattr(ns, "note_max_age_days", None),
    )


def _add_source_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--snapshot", metavar="DIR", help="读取本地快照目录（含 manifest.json）")
    group.add_argument(
        "--dir",
        "--from-dir",
        dest="dir",
        metavar="DIR",
        help="读取与远端家目录同构的离线目录（--from-dir 为同义别名）",
    )
    group.add_argument("--live", action="store_true", help="只读拉取远端生成新快照再分析（不写远端）")


# --------------------------------------------------------------------------- blocks

def _cmd_blocks(ns: argparse.Namespace) -> int:
    directory = Path(ns.dir) if getattr(ns, "dir", None) else L1_BLOCKS_DIR
    try:
        report = blocks_mod.scan_blocks(directory)
    except (OSError, ValueError) as exc:
        print(f"[fleet] blocks 体检失败：{exc}", file=sys.stderr)
        return 2
    if getattr(ns, "json", False):
        _print_json(report)
    else:
        print(blocks_mod.format_blocks_report(report))
    return 0 if report.get("ok") else 1


# --------------------------------------------------------------------------- snapshot

def _cmd_snapshot(ns: argparse.Namespace) -> int:
    try:
        account = normalize_account(ns.account)
        out = Path(ns.out) if getattr(ns, "out", None) else _new_snapshot_dir()

        async def run() -> dict[str, Any]:
            client = await _connect(account)
            try:
                return await snapshot.collect_snapshot(client, out, account)
            finally:
                await _close(client)

        manifest = asyncio.run(run())
    except Exception as exc:  # noqa: BLE001 - CLI 边界统一转成非零退出
        print(f"[fleet] 快照失败：{type(exc).__name__}: {redact_evidence(str(exc), 200)}", file=sys.stderr)
        return 1
    standing = [f for f in manifest["files"] if "/" not in f["path"]]
    notes = [f for f in manifest["files"] if f["path"].startswith("memory/")]
    if getattr(ns, "json", False):
        _print_json({"out": str(out), "manifest": manifest})
    else:
        print("=== 只读记忆快照 ===")
        print(f"输出目录：{out}")
        print(f"站立文件 {len(standing)} 个；memory 笔记 {len(notes)} 个；合计 {sum(f['size'] for f in manifest['files'])} bytes")
        if manifest["missing"]:
            print(f"缺失（不存在）：{', '.join(manifest['missing'])}")
        if manifest["skipped"]:
            print(f"跳过的不安全/超限条目：{len(manifest['skipped'])}")
        if manifest["errors"]:
            print(f"读取错误：{len(manifest['errors'])}（见 manifest.json）")
        print("远端只读，本地内容私密，请勿提交快照目录。")
    return 1 if manifest.get("errors") else 0


# --------------------------------------------------------------------------- audit

def _cmd_audit(ns: argparse.Namespace) -> int:
    try:
        files, label = _load_files(ns)
        policy = _policy_from_args(ns)
        report = memory_audit.audit_memory(files, policy=policy)
    except LiveSnapshotIncomplete as exc:
        print(f"[fleet] {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, json.JSONDecodeError, ImportError) as exc:
        print(f"[fleet] 记忆体检失败：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - live 网络/协议错误
        print(f"[fleet] 记忆体检失败：{type(exc).__name__}: {redact_evidence(str(exc), 200)}", file=sys.stderr)
        return 1
    report["source"] = label
    if getattr(ns, "json", False):
        _print_json(report)
    else:
        print(memory_audit.format_audit_report(report))
    if getattr(ns, "strict", False) and memory_audit.has_blocking_issues(report):
        return 1
    return 0


# --------------------------------------------------------------------------- distill

def _cmd_distill(ns: argparse.Namespace) -> int:
    try:
        files, label = _load_files(ns)
        account = normalize_account(ns.account)
        ledger = memory_apply.load_ledger(account)
        proposal = memory_distill.distill_memory(
            files,
            policy=MemoryPolicy(),
            since_days=getattr(ns, "since_days", None),
            ledger=ledger,
            source=label,
        )
        out = (
            Path(ns.out)
            if getattr(ns, "out", None)
            else state_dir() / "memory" / account / "proposals" / f"proposal-{utc_stamp(utc_now())}.json"
        )
        memory_distill.write_proposal(out, proposal)
    except LiveSnapshotIncomplete as exc:
        print(f"[fleet] {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, json.JSONDecodeError, ImportError) as exc:
        print(f"[fleet] 蒸馏失败：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - live 网络/协议错误
        print(f"[fleet] 蒸馏失败：{type(exc).__name__}: {redact_evidence(str(exc), 200)}", file=sys.stderr)
        return 1
    if getattr(ns, "json", False):
        # stdout 只有可解析的 proposal JSON；文件路径提示走 stderr
        _print_json(proposal)
        print(f"[fleet] 提案已写入：{out}", file=sys.stderr)
    else:
        print(memory_distill.render_proposal_markdown(proposal), end="")
        print(f"\n已写入提案：{out}")
    return 0


# --------------------------------------------------------------------------- apply

def _cmd_apply(ns: argparse.Namespace) -> int:
    account = normalize_account(ns.account)
    json_mode = bool(getattr(ns, "json", False))

    async def run() -> dict[str, Any]:
        client = await _connect(account)
        try:
            if ns.proposal:
                path = Path(ns.proposal)
                raw = path.read_bytes()
                try:
                    proposal = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ApplyError("invalid_proposal", f"提案文件不是合法 UTF-8 JSON：{exc}") from exc
                return await memory_apply.apply_proposal(
                    client,
                    proposal,
                    account=account,
                    dry_run=bool(ns.dry_run),
                    allow_over_budget=bool(ns.allow_over_budget),
                    pick=getattr(ns, "pick", None),
                    exclude=getattr(ns, "exclude", None),
                )
            # replacement 模式：把原始字节交给 apply_replacement 做 UTF-8 校验
            raw = Path(ns.replacement).read_bytes()
            return await memory_apply.apply_replacement(
                client,
                raw,
                account=account,
                dry_run=bool(ns.dry_run),
                allow_over_budget=bool(ns.allow_over_budget),
                allow_remove=bool(ns.allow_remove),
            )
        finally:
            await _close(client)

    try:
        result = asyncio.run(run())
    except ApplyError as exc:
        if json_mode:
            _print_json({"status": "error", "code": exc.code, "error": str(exc)})
        else:
            print(f"[fleet] 回写被拒绝/失败（{exc.code}）：{exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        if json_mode:
            _print_json({"status": "error", "code": "io_error", "error": str(exc)})
        else:
            print(f"[fleet] 回写失败（io_error）：{exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - 网络/协议/import 错误
        if json_mode:
            _print_json(
                {"status": "error", "code": "runtime_error", "error": f"{type(exc).__name__}: {redact_evidence(str(exc), 200)}"}
            )
        else:
            print(
                f"[fleet] 回写失败（{type(exc).__name__}）：{redact_evidence(str(exc), 200)}",
                file=sys.stderr,
            )
        return 1
    if json_mode:
        _print_json(result)
    else:
        print(memory_apply.format_apply_result(result))
    return 0


# --------------------------------------------------------------------------- 注册

def register(parser: argparse.ArgumentParser) -> None:
    """在 ``fleet tune`` 子解析器上注册 blocks 与 memory 子命令。"""
    parser.set_defaults(handler=_help_handler(parser))
    sub = parser.add_subparsers(dest="tune_command", metavar="<blocks|memory>", title="子命令")

    # ---- blocks
    b = sub.add_parser(
        "blocks",
        help="体检 L1-memory/blocks 的 L1 标记块（只读）",
        description="列出/校验 L1 标记块 begin/end 成对、文件大小、危险授权词（只报告，不修改）。",
    )
    b.add_argument("--dir", metavar="DIR", default=None, help="块目录（默认仓库 L1-memory/blocks）")
    b.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    b.set_defaults(handler=_cmd_blocks)

    # ---- memory
    m = sub.add_parser(
        "memory",
        help="沉淀记忆流水线：snapshot → audit → distill → apply",
        description="本地确定性记忆整理/防腐烂工具：不调用 LLM，不替代平台后台蒸馏。",
    )
    m.set_defaults(handler=_help_handler(m))
    ms = m.add_subparsers(dest="memory_command", metavar="<snapshot|audit|distill|apply>", title="记忆子命令")

    # snapshot
    sp = ms.add_parser(
        "snapshot",
        help="只读拉取站立文件与 memory/**/*.md 到本地快照",
        description="连接远端只读拉取站立文件与 memory/ 下 *.md，写入 state/memory/snapshots 或 --out。",
    )
    sp.add_argument("--account", default="main", help="账号名（默认 main）")
    sp.add_argument("--out", metavar="DIR", default=None, help="本地输出目录（默认 state/memory/snapshots/<UTC时间戳>）")
    sp.add_argument("--json", action="store_true", help="输出 manifest JSON")
    sp.set_defaults(handler=_cmd_snapshot)

    # audit
    ap = ms.add_parser(
        "audit",
        help="体检记忆：预算/重复/废弃引用/长行/旧笔记",
        description="本地纯函数审计，默认退出码 0；--strict 时存在 warn/hard 返回非零。",
    )
    _add_source_args(ap)
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    ap.add_argument("--strict", action="store_true", help="存在 warn/hard 时返回非零")
    ap.add_argument(
        "--allow-partial",
        action="store_true",
        help="--live 快照存在读取错误时仍基于已读取数据继续（默认非零退出，不产出不完整报告/提案）",
    )
    ap.add_argument("--account", default="main", help="账号名（默认 main）")
    ap.add_argument("--memory-warn", type=int, default=None, help="覆盖 MEMORY.md warn 字节阈值")
    ap.add_argument("--memory-hard", type=int, default=None, help="覆盖 MEMORY.md hard 字节阈值")
    ap.add_argument("--standing-warn", type=int, default=None, help="覆盖站立文件合计 warn 阈值")
    ap.add_argument("--standing-hard", type=int, default=None, help="覆盖站立文件合计 hard 阈值")
    ap.add_argument("--note-max-age-days", type=int, default=None, help="覆盖每日笔记“旧笔记”天数")
    ap.set_defaults(handler=_cmd_audit)

    # distill
    dp = ms.add_parser(
        "distill",
        help="从每日笔记提取候选并去重，产出 proposal（不写远端）",
        description="确定性本地蒸馏：解析每日笔记结构化条目，对比 MEMORY.md 与 ledger 去重，产出 JSON/Markdown。",
    )
    _add_source_args(dp)
    dp.add_argument("--since-days", type=int, default=None, help="只考虑最近 N 天的每日笔记")
    dp.add_argument(
        "--allow-partial",
        action="store_true",
        help="--live 快照存在读取错误时仍基于已读取数据继续生成提案（默认非零退出）",
    )
    dp.add_argument("--out", metavar="FILE", default=None, help="proposal JSON 输出路径（默认 state/memory/<account>/proposals/）")
    dp.add_argument("--json", action="store_true", help="stdout 输出机器可读 proposal JSON")
    dp.add_argument("--account", default="main", help="账号名（默认 main）")
    dp.set_defaults(handler=_cmd_distill)

    # apply
    pp = ms.add_parser(
        "apply",
        help="把候选/全量替换安全写回远端 MEMORY.md（备份+并发检测+回读）",
        description="安全回写：默认只允许把 proposal 候选并入受管区块；replacement 需显式指定且默认拒绝删除非受管行。",
    )
    target = pp.add_mutually_exclusive_group(required=True)
    target.add_argument("--proposal", metavar="FILE", help="distill 产出的 proposal JSON")
    target.add_argument("--replacement", metavar="FILE", help="本地新 MEMORY.md 全文（深度整理/压缩）")
    pp.add_argument("--account", default="main", help="账号名（默认 main）")
    pp.add_argument("--dry-run", action="store_true", help="只打印将做什么；不写远端、ledger、备份")
    pp.add_argument("--allow-over-budget", action="store_true", help="允许合并/替换后超过 MEMORY.md hard 阈值")
    pp.add_argument("--allow-remove", action="store_true", help="replacement 时允许删除/改写非受管原有行（仍会归档）")
    pp.add_argument("--pick", action="append", default=[], metavar="ID", help="只应用指定候选 id（可重复/逗号分隔）")
    pp.add_argument("--exclude", action="append", default=[], metavar="ID", help="排除指定候选 id（可重复/逗号分隔）")
    pp.add_argument("--json", action="store_true", help="输出机器可读结果 JSON")
    pp.set_defaults(handler=_cmd_apply)
