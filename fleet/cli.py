"""统一命令行入口：``python -m fleet <init|tune|work|collab> ...``。

每个业务域在自己的 ``commands.py`` 里提供 ``register(parser)``；本文件只负责
发现与分发，不包含任何业务逻辑。**按需延迟导入**：选定哪个域才导入哪个域的
commands，这样缺 ``cryptography``/协议文件时仍能运行 ``init status``、``tune blocks``、
``collab status`` 等离线诊断。
"""
from __future__ import annotations

import argparse
import importlib
import sys

from . import __version__, config

DOMAIN_DOCS = {
    "init": "初始化：登录态、环境、协议连通性自检",
    "tune": "调教：人格/规则块体检、沉淀记忆的审计·蒸馏·归档·回写",
    "work": "工作：对话、文件、图片/视频、上传下载与统计",
    "collab": "协同：Telegram 指挥桥自检、离线验收与多智能体治理",
}


def _top_parser() -> argparse.ArgumentParser:
    lines = [f"  {name:<7} {DOMAIN_DOCS[name]}" for name in config.DOMAINS]
    ap = argparse.ArgumentParser(
        prog="python -m fleet",
        description="multi-agent-fleet 统一入口（初始化 / 调教 / 工作 / 协同）",
        epilog="可用模块:\n" + "\n".join(lines) + "\n\n查看某域命令: python -m fleet <域> --help",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--version", action="version", version=f"fleet {__version__}")
    ap.add_argument("domain", nargs="?", metavar="<init|tune|work|collab>", help="业务域")
    return ap


def build_parser(domain: str | None = None) -> argparse.ArgumentParser:
    """返回顶层帮助解析器，或（指定 ``domain`` 时）只导入该域的命令解析器。"""
    if domain is None:
        return _top_parser()
    if domain not in config.DOMAINS:
        raise ValueError(f"unknown domain {domain!r}; expected one of {', '.join(config.DOMAINS)}")
    mod = importlib.import_module(f"fleet.{domain}.commands")
    ap = argparse.ArgumentParser(
        prog=f"python -m fleet {domain}",
        description=DOMAIN_DOCS[domain],
    )
    mod.register(ap)
    return ap


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        _top_parser().print_help()
        return 0 if argv else 2
    if argv[0] == "--version":
        print(f"fleet {__version__}")
        return 0
    domain = argv[0]
    if domain not in config.DOMAINS:
        print(
            f"fleet: error: 未知模块 {domain!r}；可选: {', '.join(config.DOMAINS)}",
            file=sys.stderr,
        )
        return 2
    ap = build_parser(domain)
    ns = ap.parse_args(argv[1:])
    handler = getattr(ns, "handler", None)
    if handler is None:
        ap.print_help()
        return 2
    try:
        result = handler(ns)
    except KeyboardInterrupt:
        print("[fleet] interrupted", file=sys.stderr)
        return 130
    return int(result or 0)
