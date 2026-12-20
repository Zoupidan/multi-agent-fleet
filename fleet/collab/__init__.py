"""协同域：Telegram 指挥桥入口收口 + 多智能体治理目录。

主要 API（均在 :mod:`fleet.collab.service` 实现）：

- :func:`bridge_dir`：定位 ``L2-channel/bridge``。
- :func:`bridge_status`：纯只读检查指挥桥，返回只含路径/布尔/计数的 dict。
- :func:`run_bridge_command`：把白名单命令委托给 bridge 脚本（当前 Python 解释器）。
- :func:`role_catalog`：只读返回 Owner/Manager/Member 静态说明与真实存在的文档路径。

命令行入口见 :mod:`fleet.collab.commands`（``python -m fleet collab --help``）。
"""
from __future__ import annotations

from .service import (
    BRIDGE_COMMANDS,
    REQUIRED_SCRIPTS,
    ROLE_DOCS,
    ROLE_STAGES,
    TIMEOUT_EXIT_CODE,
    bridge_dir,
    bridge_status,
    role_catalog,
    run_bridge_command,
)

__all__ = [
    "BRIDGE_COMMANDS",
    "REQUIRED_SCRIPTS",
    "ROLE_DOCS",
    "ROLE_STAGES",
    "TIMEOUT_EXIT_CODE",
    "bridge_dir",
    "bridge_status",
    "role_catalog",
    "run_bridge_command",
]
