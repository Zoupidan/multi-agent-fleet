"""``python -m fleet work ...`` 子命令。

``register(parser)`` 由 :mod:`fleet.cli` 调用；每个子命令 handler 返回 int 退出码：
0 成功，1 网络/协议/超时等失败。需要联网的命令统一 ``connect()`` + ``finally
close()``，异常只在 CLI 边界转成 stderr 文本 + 非零退出码，不打印 traceback
或凭据明文。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

if TYPE_CHECKING:  # 仅类型检查；运行时延迟导入，缺 crypto/proto 也能注册 CLI
    from .client import WorkClient


# ---------------------------------------------------------------- 通用辅助


def __getattr__(name: str) -> Any:
    """延迟暴露 ``WorkClient``，便于测试 monkeypatch ``commands.WorkClient``。"""

    if name == "WorkClient":
        from .client import WorkClient

        return WorkClient
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def make_client(args: argparse.Namespace) -> "WorkClient":
    """按命令行参数构造客户端；测试可 monkeypatch 本函数或模块级 WorkClient。"""

    client_cls = globals().get("WorkClient")
    if client_cls is None:
        from .client import WorkClient as client_cls
    return client_cls(account=getattr(args, "account", "main") or "main")


def _redact_message(message: str) -> str:
    try:
        from .transport import redact_text

        return redact_text(message)
    except Exception:  # noqa: BLE001 - 脱敏模块不可用时也不要让 CLI 崩
        return message


def _atomic_write_local(path: Path, data: bytes) -> None:
    """同目录临时文件写完再 ``os.replace``；失败清理临时文件且保留旧目标。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".part",
            delete=False,
        ) as fh:
            tmp_name = fh.name
            fh.write(data)
        os.replace(tmp_name, path)
        tmp_name = None
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _report_error(exc: BaseException) -> int:
    message = _redact_message(str(exc))
    # WriteError 的完整消息包含已写块数/字节数与恢复建议，尽量保留到 1200 字符。
    if len(message) > 1200:
        message = message[:1200] + "…"
    print(f"[fleet work] {type(exc).__name__}: {message}", file=sys.stderr)
    return 1


async def _run_with_client(
    args: argparse.Namespace, action: Callable[[Any], Awaitable[int]]
) -> int:
    client = make_client(args)
    try:
        await client.connect()
        return int(await action(client) or 0)
    finally:
        try:
            await client.close()
        except Exception:  # noqa: BLE001 - 关闭失败不掩盖主异常
            pass


def _execute(args: argparse.Namespace, action: Callable[[Any], Awaitable[int]]) -> int:
    try:
        return int(asyncio.run(_run_with_client(args, action)) or 0)
    except KeyboardInterrupt:
        raise
    except Exception as exc:  # noqa: BLE001 - CLI 边界统一转退出码
        return _report_error(exc)


def _emit_say(result: dict, *, verbose: bool = False) -> int:
    text = result.get("text")
    if text:
        print(text)
    if verbose:
        for ev in result.get("media") or []:
            status = "ok" if ev.get("success") else "fail"
            print(
                f"[media seq {ev.get('seq')}] {ev.get('name')} -> {status}: "
                f"{str(ev.get('output'))[:300]}"
            )
    if result.get("timed_out") or not result.get("ok", True):
        error = result.get("error") or "等待 assistant 回复超时"
        print(
            f"[fleet work] {error}（timed_out={bool(result.get('timed_out'))}）",
            file=sys.stderr,
        )
        return 1
    return 0


# ---------------------------------------------------------------- handlers


def _cmd_status(args: argparse.Namespace) -> int:
    try:
        from .transport import describe_local_state

        info = describe_local_state(account=getattr(args, "account", "main") or "main")
    except KeyboardInterrupt:
        raise
    except Exception as exc:  # noqa: BLE001
        return _report_error(exc)
    if getattr(args, "as_json", False):
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    print(f"account: {info['account']}")
    print(f"state_dir: {info['state_dir']}")
    cookie_state = "存在" if info["cookie_exists"] else "不存在"
    print(f"cookie: {info['cookie_file']} [{cookie_state}]")
    if info["cookie_exists"]:
        extra = ""
        if info.get("cookie_error"):
            extra = f", error={info['cookie_error']}"
        hatch = "yes" if info["has_hatch_sess"] else "no"
        print(f"cookies: {info['cookie_count']} (hatch_sess: {hatch}{extra})")
    cache_state = "存在" if info["gateway_cache_exists"] else "不存在"
    valid = "valid" if info["gateway_cache_valid"] else f"invalid ({info['gateway_cache_reason']})"
    print(f"gateway_cache: {info['gateway_cache_file']} [{cache_state}, {valid}]")
    if info.get("gateway_token_age_s") is not None:
        print(f"gateway_token_age_s: {info['gateway_token_age_s']}")
    return 0


def _cmd_identity(args: argparse.Namespace) -> int:
    async def action(client: Any) -> int:
        info = await client.identity()
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0

    return _execute(args, action)


def _cmd_approvals(args: argparse.Namespace) -> int:
    async def action(client: Any) -> int:
        pending = await client.pending_approvals()
        print(f"pending={len(pending)}")
        for approval in pending:
            line = json.dumps(approval, ensure_ascii=False)
            if len(line) > 4000:
                line = line[:4000] + "…"
            print(line)
        return 0

    return _execute(args, action)


def _cmd_fs_list(args: argparse.Namespace) -> int:
    async def action(client: Any) -> int:
        entries = await client.list_dir(args.path)
        for entry in entries:
            name = entry.get("name", "?")
            kind = entry.get("type") or ("directory" if entry.get("is_dir") else "file")
            parts = [str(kind), str(name)]
            for key in ("size", "modified_ms", "modifiedAt"):
                if entry.get(key) is not None:
                    parts.append(f"{key}={entry[key]}")
            print("\t".join(parts))
        return 0

    return _execute(args, action)


def _cmd_fs_read(args: argparse.Namespace) -> int:
    async def action(client: Any) -> int:
        raw = await client.read_bytes(args.path)
        out = getattr(args, "out", None)
        if out:
            target = Path(out)
            _atomic_write_local(target, raw)
            print(f"saved {out} ({len(raw)} bytes)")
            return 0
        text = raw.decode("utf-8", "replace")
        max_chars = max(1, int(getattr(args, "max_chars", 6000) or 6000))
        if len(text) > max_chars:
            sys.stdout.write(text[:max_chars])
            if not text[:max_chars].endswith("\n"):
                sys.stdout.write("\n")
            print(
                f"[fleet work] truncated: 只输出 {max_chars}/{len(text)} chars "
                f"({len(raw)} bytes total)；使用 --out FILE 保存完整内容",
                file=sys.stderr,
            )
        else:
            sys.stdout.write(text)
            if text and not text.endswith("\n"):
                sys.stdout.write("\n")
        return 0

    return _execute(args, action)


def _cmd_fs_write(args: argparse.Namespace) -> int:
    async def action(client: Any) -> int:
        raw = Path(args.file).read_bytes()
        result = await client.write_bytes(args.path, raw, append=bool(getattr(args, "append", False)))
        written = result.get("bytes_written", len(raw)) if isinstance(result, dict) else len(raw)
        chunks = result.get("chunks", "?") if isinstance(result, dict) else "?"
        print(f"wrote {written} bytes -> {args.path} ({chunks} chunk(s))")
        return 0

    return _execute(args, action)


def _cmd_say(args: argparse.Namespace) -> int:
    async def action(client: Any) -> int:
        result = await client.say(args.text, timeout=args.timeout)
        return _emit_say(result, verbose=bool(getattr(args, "verbose", False)))

    return _execute(args, action)


def _cmd_image(args: argparse.Namespace) -> int:
    async def action(client: Any) -> int:
        result = await client.image(args.prompt)
        return _emit_say(result, verbose=bool(getattr(args, "verbose", False)))

    return _execute(args, action)


def _cmd_edit(args: argparse.Namespace) -> int:
    async def action(client: Any) -> int:
        result = await client.edit_image(args.path, args.instruction)
        return _emit_say(result, verbose=bool(getattr(args, "verbose", False)))

    return _execute(args, action)


def _cmd_video(args: argparse.Namespace) -> int:
    async def action(client: Any) -> int:
        result = await client.video(args.prompt)
        return _emit_say(result, verbose=bool(getattr(args, "verbose", False)))

    return _execute(args, action)


def _cmd_upload(args: argparse.Namespace) -> int:
    async def action(client: Any) -> int:
        result = await client.upload(args.local, args.vm_path)
        written = result.get("bytes_written", "?") if isinstance(result, dict) else "?"
        print(f"uploaded {written} bytes -> {args.vm_path}")
        return 0

    return _execute(args, action)


def _cmd_download(args: argparse.Namespace) -> int:
    async def action(client: Any) -> int:
        result = await client.download(args.vm_path, args.local)
        written = result.get("bytes_written", "?") if isinstance(result, dict) else "?"
        print(f"saved {args.local} ({written} bytes)")
        return 0

    return _execute(args, action)


def _cmd_stats(args: argparse.Namespace) -> int:
    async def action(client: Any) -> int:
        result = await client.stats()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    return _execute(args, action)


# ---------------------------------------------------------------- 注册


def register(parser: argparse.ArgumentParser) -> None:
    """给 ``fleet work`` 子解析器挂上所有 work 子命令并设置 handler。"""

    sub = parser.add_subparsers(dest="work_command", metavar="<command>")

    def add(name: str, help_text: str, handler: Callable[[argparse.Namespace], int]) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text, description=help_text)
        p.add_argument("--account", default="main", help="账号名（默认 main，见 fleet.config）")
        p.set_defaults(handler=handler)
        return p

    p = add("status", "本地登录态/缓存状态（不联网，不输出凭据值）", _cmd_status)
    p.add_argument("--json", action="store_true", dest="as_json", help="以 JSON 输出")

    add("identity", "GET /identity 查看 VM 身份", _cmd_identity)
    add("approvals", "列出待审批项（只读）", _cmd_approvals)

    p = add("fs-list", "列出 VM 目录", _cmd_fs_list)
    p.add_argument("path", help="VM 内路径（相对 home）")

    p = add("fs-read", "读取 VM 文件（默认截断输出；--out 保存完整内容）", _cmd_fs_read)
    p.add_argument("path", help="VM 内路径")
    p.add_argument("--out", metavar="FILE", help="保存到本地文件的完整路径")
    p.add_argument(
        "--max-chars",
        type=int,
        default=6000,
        dest="max_chars",
        help="不指定 --out 时 stdout 最多输出多少字符（默认 6000）",
    )

    p = add("fs-write", "把本地文件写入 VM", _cmd_fs_write)
    p.add_argument("path", help="VM 内路径")
    p.add_argument("--file", required=True, metavar="LOCAL", help="本地来源文件")
    p.add_argument("--append", action="store_true", help="追加写入（默认覆盖）")

    p = add("say", "发送对话并等待 assistant 最终回复", _cmd_say)
    p.add_argument("text", help="要发送的消息")
    p.add_argument("--timeout", type=float, default=300.0, help="等待回复收敛的超时秒数（默认 300）")
    p.add_argument("--verbose", action="store_true", help="附加打印 media 工具调用")

    p = add("image", "让 VM 用 media.image_gen 生成图片", _cmd_image)
    p.add_argument("prompt", help="图片描述")
    p.add_argument("--verbose", action="store_true", help="附加打印 media 工具调用")

    p = add("edit", "让 VM 用 media.image_gen 编辑图片", _cmd_edit)
    p.add_argument("path", help="VM 内图片路径")
    p.add_argument("instruction", help="编辑要求")
    p.add_argument("--verbose", action="store_true", help="附加打印 media 工具调用")

    p = add("video", "让 VM 用 media.generate_video 生成视频", _cmd_video)
    p.add_argument("prompt", help="视频描述")
    p.add_argument("--verbose", action="store_true", help="附加打印 media 工具调用")

    p = add("upload", "上传本地文件到 VM", _cmd_upload)
    p.add_argument("local", help="本地文件路径")
    p.add_argument("vm_path", help="VM 内目标路径")

    p = add("download", "从 VM 下载文件到本地", _cmd_download)
    p.add_argument("vm_path", help="VM 内源路径")
    p.add_argument("local", help="本地目标文件路径")

    add("stats", "统计主聊天 session 的消息/工具/媒体调用", _cmd_stats)


__all__ = ["register", "make_client"]
