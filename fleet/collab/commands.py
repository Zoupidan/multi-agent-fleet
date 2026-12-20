"""协同域命令行：``python -m fleet collab <子命令> ...``。

入口分三类：

- 只读：``status``（桥目录/脚本/配置存在性，退出码恒 0）、``roles``（角色与文档目录）。
- 离线自检：``accept``（bridge/acceptance.py，离线 6 项验收，不是 pytest 全量）。
- 会读凭据/写文件/联网：``doctor``、``telegram-send``（真实发消息）、``init-env``。
  这三个加上 ``accept`` 都只是把参数原样委托给 bridge 脚本并返回其退出码；
  ``register`` 本身不运行任何脚本，``status`` / ``roles`` 也不会运行它们。

透传说明：argparse 的 ``REMAINDER`` 遇到 ``--probe`` 这类未知选项会先报错，
所以 ``register`` 在 collab 子解析器上预扫描委托类子命令：子命令名之后、第一个
透传参数之前的 ``--bridge-dir`` 与 ``-h/--help`` 由 fleet 处理，``--`` 之后
（或第一个非 fleet 选项开始）的所有 token 原样交给 bridge 脚本，包括形如选项的。
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from . import service as _service

__all__ = ["register"]


# 通过 service 模块间接调用：这样测试既可以 monkeypatch
# ``fleet.collab.commands.run_bridge_command``，也可以 patch
# ``fleet.collab.service.run_bridge_command``，两种方式都会生效。
def bridge_status(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _service.bridge_status(*args, **kwargs)


def role_catalog(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _service.role_catalog(*args, **kwargs)


def run_bridge_command(*args: Any, **kwargs: Any) -> Any:
    return _service.run_bridge_command(*args, **kwargs)


def _format_status(data: dict[str, Any]) -> str:
    lines = [
        "协同（Telegram 指挥桥）状态",
        f"  仓库根目录 : {data['root']}",
        f"  桥目录     : {data['bridge_dir']}",
    ]
    if not data["bridge_dir_exists"]:
        lines.append("  状态       : 未找到桥目录（L2-channel/bridge）")
        lines.append(
            "  说明       : 请确认 --root 指向 fleet 仓库根目录；"
            "状态检查只读，未创建任何文件、未运行任何脚本。"
        )
        return "\n".join(lines)

    total = len(data["scripts"])
    if data["scripts_complete"]:
        lines.append(f"  关键脚本   : 齐全（{total}/{total}）")
    else:
        missing = "、".join(data["missing_scripts"])
        lines.append(
            f"  关键脚本   : 缺失 {len(data['missing_scripts'])}/{total}：{missing}"
        )

    if data["config_env_exists"]:
        lines.append("  config.env : 已存在（仅检查存在性，未读取内容）")
    else:
        lines.append(
            "  config.env : 尚未配置（未发现；需要时手动运行 "
            "python -m fleet collab init-env，它是交互式入口，可能写文件与凭据）"
        )

    if data["token_file_count"]:
        lines.append(
            f"  .token/.token.* : 发现 {data['token_file_count']} 个文件"
            "（仅计数，未读取内容）"
        )
    else:
        lines.append("  .token/.token.* : 未发现（仅计数，未读取内容）")

    lines.append(f"  deploy/    : {'存在' if data['deploy_dir_exists'] else '不存在'}")
    lines.append(f"  cell/      : {'存在' if data['cell_dir_exists'] else '不存在'}")
    if data["tests_dir_exists"]:
        lines.append(f"  tests/     : {data['tests_file_count']} 个文件")
    else:
        lines.append("  tests/     : 目录不存在（0 个文件）")

    if not data["scripts_complete"] or not data["config_env_exists"]:
        lines.append(
            "  提示       : 缺脚本或未配置只是当前状态说明，本命令退出码为 0；"
            "需要修复时按上面的入口手动执行。"
        )
    return "\n".join(lines)


def _format_roles(catalog: dict[str, Any]) -> str:
    lines = ["协同角色与阶段（静态目录，详细规范见下列真实存在的文档）"]
    for role in catalog["roles"]:
        lines.append(
            f"  - {role['role']}（{role['zh']}）｜{role['stage']}：{role['summary']}"
        )
    lines.append("治理与入口文档：")
    if catalog["docs"]:
        for doc in catalog["docs"]:
            lines.append(f"  - {doc['title']}：{doc['path']}")
    else:
        lines.append("  （未找到任何关键文档；未列出不存在的路径）")
    if catalog["missing"]:
        lines.append("未找到的文档：" + "、".join(catalog["missing"]))
    return "\n".join(lines)


def _cmd_status(ns: argparse.Namespace) -> int:
    root = getattr(ns, "root", None)
    data = bridge_status() if root is None else bridge_status(root=root)
    if getattr(ns, "json", False):
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(_format_status(data))
    # status 是信息命令：缺文件、未配置、缺目录都返回 0。
    return 0


def _cmd_roles(ns: argparse.Namespace) -> int:
    root = getattr(ns, "root", None)
    catalog = role_catalog() if root is None else role_catalog(root=root)
    if getattr(ns, "json", False):
        print(json.dumps(catalog, ensure_ascii=False, indent=2))
    else:
        print(_format_roles(catalog))
    return 0


def _run_delegated(ns: argparse.Namespace, service_command: str) -> int:
    """把透传参数交给 bridge 脚本，返回它的退出码（不改写、不吞掉）。"""
    args = list(getattr(ns, "bridge_args", None) or [])
    # 兼容直接带前导 "--" 调用 handler 的情况；正常经 register 预扫描时已剥离。
    if args and args[0] == "--":
        args = args[1:]
    override = getattr(ns, "bridge_dir", None)
    try:
        if override:
            rc = run_bridge_command(service_command, args, bridge_dir_override=override)
        else:
            rc = run_bridge_command(service_command, args)
    except OSError as exc:
        # 只报原因类型/系统描述，不打印环境变量或任何参数内容。
        detail = exc.strerror or type(exc).__name__
        print(
            f"[fleet collab] 无法启动 bridge 脚本（{service_command}）：{detail}",
            file=sys.stderr,
        )
        return 2
    if isinstance(rc, int):
        return rc
    return int(getattr(rc, "returncode", 0) or 0)


def _cmd_doctor(ns: argparse.Namespace) -> int:
    return _run_delegated(ns, "doctor")


def _cmd_accept(ns: argparse.Namespace) -> int:
    return _run_delegated(ns, "accept")


def _cmd_telegram_send(ns: argparse.Namespace) -> int:
    return _run_delegated(ns, "send")


def _cmd_init_env(ns: argparse.Namespace) -> int:
    return _run_delegated(ns, "init-env")


# CLI 子命令名 → (service 白名单命令名, handler)。send 故意不叫 "send"，避免误触。
_DELEGATES: dict[str, tuple[str, Any]] = {
    "doctor": ("doctor", _cmd_doctor),
    "accept": ("accept", _cmd_accept),
    "telegram-send": ("send", _cmd_telegram_send),
    "init-env": ("init-env", _cmd_init_env),
}


def _split_delegated(
    tokens: list[str], parser: argparse.ArgumentParser
) -> tuple[str, str, str | None, list[str]] | None:
    """识别委托类子命令，返回 ``(kind, cli_name, bridge_dir, passthrough)``。

    不是委托类调用时返回 ``None``，交回 argparse 正常解析（status/roles/help）。
    """
    i, n = 0, len(tokens)
    override: str | None = None

    # 子命令之前只接受全局 --bridge-dir；其余非选项 token 才可能是子命令名。
    while i < n:
        tok = tokens[i]
        if tok == "--bridge-dir":
            if i + 1 >= n:
                parser.error("--bridge-dir：需要一个目录参数")
            override = tokens[i + 1]
            i += 2
            continue
        if tok.startswith("--bridge-dir="):
            override = tok.split("=", 1)[1]
            i += 1
            continue
        break
    if i >= n:
        return None
    cli_name = tokens[i]
    if cli_name not in _DELEGATES:
        return None
    i += 1

    passthrough: list[str] = []
    while i < n:
        tok = tokens[i]
        if tok == "--":
            # 显式结束 fleet 选项解析：其后所有内容（含 --help）原样透传。
            passthrough.extend(tokens[i + 1 :])
            break
        if tok in ("-h", "--help"):
            return ("help", cli_name, None, [])
        if tok == "--bridge-dir":
            if i + 1 >= n:
                parser.error("--bridge-dir：需要一个目录参数")
            override = tokens[i + 1]
            i += 2
            continue
        if tok.startswith("--bridge-dir="):
            override = tok.split("=", 1)[1]
            i += 1
            continue
        # 第一个不是 fleet 选项的 token 起，剩余全部属于 bridge 脚本。
        passthrough.extend(tokens[i:])
        break
    return ("run", cli_name, override, passthrough)


def _add_delegated(
    sub: Any,
    cli_name: str,
    *,
    usage: str,
    help_text: str,
    description: str,
    epilog: str,
) -> None:
    p = sub.add_parser(
        cli_name,
        usage=usage,
        help=help_text,
        description=description,
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--bridge-dir",
        dest="bridge_dir",
        default=argparse.SUPPRESS,
        metavar="DIR",
        help="覆盖默认的 L2-channel/bridge 目录（也可写在子命令之前）",
    )
    p.set_defaults(handler=_DELEGATES[cli_name][1])


def register(parser: argparse.ArgumentParser) -> None:
    """在 ``fleet collab`` 子解析器上注册全部协同命令。"""
    parser.description = (
        "协同：Telegram 指挥桥的只读状态、离线验收、真实发送/初始化入口，"
        "以及多智能体治理的角色与文档目录。"
    )
    parser.add_argument(
        "--bridge-dir",
        dest="bridge_dir",
        default=None,
        metavar="DIR",
        help=(
            "覆盖默认的 L2-channel/bridge 目录，作用于 doctor/accept/"
            "telegram-send/init-env；也可写在子命令之后、透传参数之前"
        ),
    )
    sub = parser.add_subparsers(
        dest="collab_command",
        title="协同子命令",
        metavar="<status|doctor|accept|telegram-send|init-env|roles>",
    )

    p_status = sub.add_parser(
        "status",
        help="只读查看指挥桥状态（缺文件/未配置也退出 0）",
        description=(
            "只读检查 L2-channel/bridge：关键脚本是否齐全、config.env 是否存在、"
            ".token/.token.* 有几个、deploy/ 与 cell/ 是否存在、tests/ 文件数。"
            "只检查存在性与计数，不读取任何配置或凭据内容，不联网、不写文件。"
        ),
    )
    p_status.add_argument(
        "--root",
        metavar="DIR",
        default=None,
        help="fleet 仓库根目录（默认：本仓库根目录）",
    )
    p_status.add_argument(
        "--json", action="store_true", help="以 JSON 输出（字段见 bridge_status 文档）"
    )
    p_status.set_defaults(handler=_cmd_status)

    _add_delegated(
        sub,
        "doctor",
        usage="python -m fleet collab doctor [--bridge-dir DIR] [透传参数...]",
        help_text="运行 bridge/doctor.py 本机自检（继承 stdio，返回其退出码）",
        description=(
            "调用 L2-channel/bridge/doctor.py 做本机自检。doctor.py 会读取本机配置、"
            "检查凭据边界/锁/可写性并写入临时探针；因此 status/roles 不会自动运行它，"
            "只有显式执行本命令才会运行。"
        ),
        epilog=(
            "示例：\n"
            "  python -m fleet collab doctor\n"
            "  python -m fleet collab --bridge-dir /path/to/bridge doctor\n"
            "透传：子命令名之后的参数原样交给 doctor.py；`--` 之后一律透传。\n"
            "退出码：doctor.py 的退出码（0 本机可部署，1 有阻塞项）。"
        ),
    )

    _add_delegated(
        sub,
        "accept",
        usage="python -m fleet collab accept [--bridge-dir DIR] [透传参数...]",
        help_text="运行 bridge/acceptance.py 离线验收 6 项（不联网、不调用 pytest 全量）",
        description=(
            "调用 L2-channel/bridge/acceptance.py 运行离线验收 6 项。它把桥脚本复制到"
            "临时目录里运行，不读写真实 bridge 状态、不联网、不发送 Telegram 消息；"
            "这不是 pytest 全量测试入口。"
        ),
        epilog=(
            "示例：\n"
            "  python -m fleet collab accept --verbose\n"
            "  python -m fleet collab accept --keep\n"
            "透传：--verbose / --keep 等参数原样交给 acceptance.py；"
            "`--` 之后一律透传。\n"
            "退出码：acceptance.py 的退出码（0 六项全过，1 有失败）。"
        ),
    )

    _add_delegated(
        sub,
        "telegram-send",
        usage=(
            "python -m fleet collab telegram-send [--bridge-dir DIR] -- "
            "<消息文本> [reply_to_message_id]\n"
            "       python -m fleet collab telegram-send [--bridge-dir DIR] --probe"
        ),
        help_text="【真实发送·联网】调用 bridge/send.py 向 Telegram 群发消息（谨慎使用）",
        description=(
            "警告：这是会真实发送 Telegram 消息的联网命令，并会写入防重门/发送记录。"
            "它委托给 L2-channel/bridge/send.py；只想检查接线而不发送时用 --probe。"
            "为避免误触，fleet 只提供 telegram-send 这个名字，不提供 send 简写。"
        ),
        epilog=(
            "示例：\n"
            "  python -m fleet collab telegram-send -- \"消息文本\"\n"
            "  python -m fleet collab telegram-send -- \"回复文本\" 12345\n"
            "  python -m fleet collab telegram-send --probe   # 只检查配置，不发送\n"
            "send.py 退出码：0 已发送；1 被拒；2 用法/配置错误；"
            "3 结果未知（可能已送达，不要再发）。\n"
            "`--` 之后的所有参数（包括以 - 开头的文本/选项）原样透传给 send.py。"
        ),
    )

    _add_delegated(
        sub,
        "init-env",
        usage="python -m fleet collab init-env [--bridge-dir DIR] [透传参数...]",
        help_text="交互式初始化入口：委托 bridge/init_env.py（涉及凭据/写 config.env，不自动执行）",
        description=(
            "调用 L2-channel/bridge/init_env.py 的交互式配置入口。fleet 只在手动执行本命令"
            "时才运行它，不会自动执行：它会询问/读取 bot token 等凭据、联网校验，"
            "带 --write 时写入 config.env 与 .token；不要在不信任的终端或日志里粘贴凭据。"
        ),
        epilog=(
            "示例：\n"
            "  python -m fleet collab init-env                      # 交互；未带 --write 时只演练\n"
            "  python -m fleet collab init-env --write              # 交互并写入 config.env/.token\n"
            "  python -m fleet collab init-env --token-credential --write\n"
            "透传：参数原样交给 init_env.py；`--` 之后一律透传。\n"
            "退出码：init_env.py 的退出码（0 成功，2 输入/配置错误，3 token 被拒绝）。"
        ),
    )

    p_roles = sub.add_parser(
        "roles",
        help="查看协同角色/阶段与真实存在的治理文档路径",
        description=(
            "只读列出 Owner/Manager/Member 的角色与阶段静态说明，以及真实存在的关键"
            "治理/入口文档路径（L5-fleet/README.md、L2-channel/telegram-bridge.md、"
            "L3-automation/README.md、quickstart/README.md）。不存在的文档不会被列出路径。"
        ),
    )
    p_roles.add_argument(
        "--root",
        metavar="DIR",
        default=None,
        help="fleet 仓库根目录（默认：本仓库根目录）",
    )
    p_roles.add_argument("--json", action="store_true", help="以 JSON 输出目录")
    p_roles.set_defaults(handler=_cmd_roles)

    original_parse_known_args = parser.parse_known_args

    def parse_known_args(arg_strings: Any = None, namespace: Any = None) -> Any:
        tokens = list(sys.argv[1:] if arg_strings is None else arg_strings)
        decision = _split_delegated(tokens, parser)
        if decision is None:
            return original_parse_known_args(arg_strings, namespace)
        kind, cli_name, override, passthrough = decision
        if kind == "help":
            return original_parse_known_args([cli_name, "--help"], namespace)
        ns = namespace if namespace is not None else argparse.Namespace()
        service_command, handler = _DELEGATES[cli_name]
        ns.collab_command = cli_name
        ns.bridge_dir = override
        ns.bridge_args = passthrough
        ns.handler = handler
        # 让 cli.main 里 handler 对应的 service 命令名可见，便于调试/测试。
        ns.collab_service_command = service_command
        return ns, []

    # argparse 的 REMAINDER 不能让未知选项（如 --probe）位于首位；用实例级
    # 预扫描把委托类子命令的剩余 token 全部收下，不改动 fleet/cli.py。
    parser.parse_known_args = parse_known_args  # type: ignore[method-assign]
