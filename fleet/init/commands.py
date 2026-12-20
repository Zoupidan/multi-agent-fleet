"""``fleet init`` 子命令：status / doctor / login / check。"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from typing import Any

from fleet import config

from .service import format_report, run_doctor, run_status


def _error(message: str) -> None:
    print(f"[fleet init] {message}", file=sys.stderr)


def _account_or_error(raw: str | None) -> tuple[str | None, int]:
    try:
        return config.normalize_account(raw), 0
    except ValueError as exc:
        _error(str(exc))
        return None, 2


def _json_requested(ns: argparse.Namespace) -> bool:
    return bool(getattr(ns, "json_mode", getattr(ns, "json", False)))


def _emit(report: dict[str, Any], json_mode: bool) -> int:
    print(format_report(report, json_mode=json_mode))
    return 0 if report.get("ok") else 1


def _returncode(proc: Any) -> int:
    if isinstance(proc, int):
        return proc
    value = getattr(proc, "returncode", 0)
    return int(value or 0)


def cmd_status(ns: argparse.Namespace) -> int:
    account, code = _account_or_error(getattr(ns, "account", "main"))
    if account is None:
        return code
    report = run_status(account, root=config.REPO_ROOT)
    return _emit(report, _json_requested(ns))


def cmd_doctor(ns: argparse.Namespace) -> int:
    account, code = _account_or_error(getattr(ns, "account", "main"))
    if account is None:
        return code
    report = run_doctor(
        account,
        live=bool(getattr(ns, "live", False)),
        root=config.REPO_ROOT,
    )
    return _emit(report, _json_requested(ns))


def _install_passthrough(parser: argparse.ArgumentParser) -> None:
    """让 login 解析器容忍未知的未来参数，并把它们原样留给 login.py。

    ``fleet.cli`` 在 handler 之前用顶层 ``parse_args`` 解析参数；这里包装
    login 子解析器的 ``parse_known_args``，把无法识别的参数收进 namespace，
    避免顶层 argparse 因 login.py 透传参数报错。
    """
    original = parser.parse_known_args

    def parse_known_args(
        args: list[str] | None = None,
        namespace: argparse.Namespace | None = None,
    ) -> tuple[argparse.Namespace, list[str]]:
        parsed, extras = original(args, namespace)
        previous = list(getattr(parsed, "_login_passthrough", []) or [])
        parsed._login_passthrough = previous + list(extras)
        return parsed, []

    parser.parse_known_args = parse_known_args  # type: ignore[method-assign]


def _login_args(ns: argparse.Namespace, account: str) -> list[str]:
    args: list[str] = []
    for option, attribute in (
        ("--email", "email"),
        ("--code", "code"),
        ("--region", "region"),
        ("--token", "token"),
        ("--proxy", "proxy"),
        ("--out", "out"),
        ("--src", "src"),
    ):
        value = getattr(ns, attribute, None)
        if value is not None:
            args.extend([option, str(value)])
    for flag, attribute in (
        ("--probe", "probe"),
        ("--check", "check"),
        ("--dump", "dump"),
        ("--show", "show"),
        ("--no-banner", "no_banner"),
    ):
        if getattr(ns, attribute, False):
            args.append(flag)

    # login.py 只认默认 state/auth/muse.cookies.json；按 fleet.config 显式传入
    # --out，既隔离非 main 账号，也让 FLEET_STATE_DIR 生效。
    if getattr(ns, "out", None) is None:
        args.extend(["--out", str(config.cookie_path(account))])

    extras = getattr(ns, "_login_passthrough", None) or []
    args.extend(str(item) for item in extras)
    return args


def cmd_login(ns: argparse.Namespace) -> int:
    account, code = _account_or_error(getattr(ns, "account", "main"))
    if account is None:
        return code
    root = config.REPO_ROOT
    command = [
        sys.executable,
        str(root / "onboard" / "tools" / "login.py"),
        *_login_args(ns, account),
    ]
    try:
        proc = subprocess.run(command, cwd=str(root))
    except OSError as exc:
        _error(f"无法启动登录脚本（{type(exc).__name__}）")
        return 1
    return _returncode(proc)


def cmd_check(ns: argparse.Namespace) -> int:
    account, code = _account_or_error(getattr(ns, "account", "main"))
    if account is None:
        return code
    root = config.REPO_ROOT
    command = [
        sys.executable,
        str(root / "onboard" / "tools" / "verify.py"),
        "--cookie-file",
        str(config.cookie_path(account)),
    ]
    json_mode = _json_requested(ns)
    try:
        if json_mode:
            proc = subprocess.run(
                command,
                cwd=str(root),
                capture_output=True,
                text=True,
                errors="replace",
            )
        else:
            proc = subprocess.run(command, cwd=str(root))
    except OSError as exc:
        if json_mode:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "account": account,
                        "returncode": 1,
                        "stdout": "",
                        "stderr": f"无法启动校验脚本（{type(exc).__name__}）",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1
        _error(f"无法启动校验脚本（{type(exc).__name__}）")
        return 1
    returncode = _returncode(proc)
    if json_mode:
        print(
            json.dumps(
                {
                    "ok": returncode == 0,
                    "account": account,
                    "returncode": returncode,
                    "stdout": getattr(proc, "stdout", "") or "",
                    "stderr": getattr(proc, "stderr", "") or "",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return returncode


def register(parser: argparse.ArgumentParser) -> None:
    """向 ``fleet init`` 域解析器注册子命令。"""
    sub = parser.add_subparsers(
        dest="init_command",
        metavar="<status|doctor|login|check>",
    )

    p_status = sub.add_parser("status", help="离线检查环境与账号")
    p_status.add_argument("--account", default="main", help="账号名（默认 main）")
    p_status.add_argument("--json", dest="json_mode", action="store_true", help="输出 JSON")
    p_status.set_defaults(handler=cmd_status)

    p_doctor = sub.add_parser("doctor", help="完整自检；--live 时才联网")
    p_doctor.add_argument("--account", default="main", help="账号名（默认 main）")
    p_doctor.add_argument("--live", action="store_true", help="额外执行只读 /identity 检查")
    p_doctor.add_argument("--json", dest="json_mode", action="store_true", help="输出 JSON")
    p_doctor.set_defaults(handler=cmd_doctor)

    p_login = sub.add_parser(
        "login",
        help="委托 onboard/tools/login.py 登录（继承交互终端）",
        description="登录参数（--email/--code/--probe/--dump 等）透传给 onboard/tools/login.py。",
    )
    p_login.add_argument("--account", default="main", help="账号名（默认 main）")
    p_login.add_argument("--email", help="预填邮箱")
    p_login.add_argument("--code", help="邮箱验证码（不填则交互输入）")
    p_login.add_argument("--region", help="区域，例如 US / SG")
    p_login.add_argument("--token", help="已有 frl_access_token，直接激活")
    p_login.add_argument("--proxy", help="http://user:pass@host:port")
    p_login.add_argument("--out", help="覆盖 cookie 输出路径（默认按账号隔离）")
    p_login.add_argument("--probe", action="store_true", help="只跑 restart 验链路")
    p_login.add_argument("--check", action="store_true", help="验现有 cookie")
    p_login.add_argument("--dump", action="store_true", help="抽本机浏览器 cookie")
    p_login.add_argument("--src", help=argparse.SUPPRESS)
    p_login.add_argument("--show", action="store_true", help="登录后打印完整 cookie 值")
    p_login.add_argument("--no-banner", action="store_true", help="不显示 banner")
    p_login.set_defaults(handler=cmd_login)
    _install_passthrough(p_login)

    p_check = sub.add_parser("check", help="委托 verify.py 检查现有登录态")
    p_check.add_argument("--account", default="main", help="账号名（默认 main）")
    p_check.add_argument("--json", dest="json_mode", action="store_true", help="输出 JSON 结果")
    p_check.set_defaults(handler=cmd_check)


__all__ = ["register"]
