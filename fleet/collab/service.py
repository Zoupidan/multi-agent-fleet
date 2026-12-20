"""``fleet.collab`` 服务层：只读状态、白名单桥命令委托与治理文档目录。

边界
----
- :func:`bridge_status` / :func:`role_catalog` 只检查路径是否存在、统计目录项，
  不打开 ``config.env``、``.token``、``.token.*`` 或治理文档，也不运行脚本、
  不联网、不写任何文件。
- :func:`run_bridge_command` 只把白名单命令映射为 bridge 里的 Python 脚本，
  用当前解释器 ``sys.executable`` 启动，不 import bridge 模块，不复制其逻辑。

``bridge_status`` 返回的 dict 字段::

    root                 仓库根目录（绝对路径字符串）
    bridge_dir           bridge 目录（绝对路径字符串）
    bridge_dir_exists    bridge 目录是否存在
    scripts              {脚本文件名: 是否存在}
    scripts_complete     关键脚本是否齐全
    missing_scripts      缺失的关键脚本文件名列表
    config_env_exists    bridge/config.env 是否存在（只布尔，不读内容）
    token_file_count     bridge/.token 与 bridge/.token.* 的文件数（只计数，不读内容）
    deploy_dir_exists    bridge/deploy 是否存在
    cell_dir_exists      bridge/cell 是否存在
    tests_dir_exists     bridge/tests 是否存在
    tests_file_count     bridge/tests 下的文件数（仅直接子文件）
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from ..config import REPO_ROOT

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

BRIDGE_RELATIVE = Path("L2-channel") / "bridge"

#: 允许委托给 bridge 的命令名 → bridge 目录内的脚本文件名。
BRIDGE_COMMANDS: dict[str, str] = {
    "doctor": "doctor.py",
    "accept": "acceptance.py",
    "send": "send.py",
    "init-env": "init_env.py",
    "reply-gate": "reply_gate.py",
    "liveness": "liveness.py",
    "broker": "broker.py",
    "poller": "poller.py",
}

#: 判定 bridge 是否“关键脚本齐全”的文件清单。除显式入口外，也包含
#: ``acceptance.py`` 离线验收与 ``doctor.py`` 自检所依赖的桥内模块。
REQUIRED_SCRIPTS: tuple[str, ...] = (
    "doctor.py",
    "send.py",
    "acceptance.py",
    "init_env.py",
    "broker.py",
    "poller.py",
    "reply_gate.py",
    "config.py",
    "policy.py",
    "statefile.py",
    "telegram.py",
    "fleetlock.py",
    "liveness.py",
    "inbox_batch.py",
)

#: 子进程超时时使用的退出码（沿用 coreutils timeout 的约定）。
TIMEOUT_EXIT_CODE = 124

#: 治理角色/阶段的静态说明，内容对应 L5-fleet/README.md 的“角色与权限”。
ROLE_STAGES: tuple[dict[str, str], ...] = (
    {
        "id": "owner",
        "role": "Owner",
        "zh": "主人",
        "stage": "定目标与边界",
        "summary": "定目标、定规矩、拍板钱与风险；不参与日常调度，不逐个审批。",
    },
    {
        "id": "manager",
        "role": "Manager",
        "zh": "管理号",
        "stage": "分活与验收",
        "summary": (
            "收活、分活、验收、裁决冲突、盯异常、向主人汇报；"
            "不下场干成员的活，不替成员发言确认。"
        ),
    },
    {
        "id": "member",
        "role": "Member",
        "zh": "成员",
        "stage": "领活与执行",
        "summary": (
            "领活、干活、汇报进度、维护自己的记忆与备份；"
            "不直接找主人请示（经管理号），不自己改规矩。"
        ),
    },
)

#: 协同治理与入口文档的静态目录（相对仓库根；只检查存在性，不读内容）。
ROLE_DOCS: tuple[dict[str, str], ...] = (
    {
        "key": "governance",
        "title": "多智能体治理（L5 军团协作层）",
        "relative": "L5-fleet/README.md",
    },
    {
        "key": "telegram-bridge",
        "title": "Telegram 指挥桥（L2）",
        "relative": "L2-channel/telegram-bridge.md",
    },
    {
        "key": "automation",
        "title": "自动化（L3）",
        "relative": "L3-automation/README.md",
    },
    {
        "key": "quickstart",
        "title": "快速开始",
        "relative": "quickstart/README.md",
    },
)


def _root_path(root: Path | str) -> Path:
    return Path(root).expanduser().resolve()


def bridge_dir(root: Path | str = REPO_ROOT) -> Path:
    """返回 ``<root>/L2-channel/bridge`` 的绝对路径（不要求它存在）。"""
    return _root_path(root) / BRIDGE_RELATIVE


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _list_children(path: Path) -> list[Path]:
    if not _is_dir(path):
        return []
    try:
        return list(path.iterdir())
    except OSError:
        return []


def _count_token_files(bridge: Path) -> int:
    """只统计 ``.token`` 与 ``.token.*`` 的普通文件数，绝不打开文件。"""
    count = 0
    for entry in _list_children(bridge):
        name = entry.name
        if name == ".token" or name.startswith(".token."):
            if _is_file(entry):
                count += 1
    return count


def _count_direct_files(path: Path) -> int:
    return sum(1 for entry in _list_children(path) if _is_file(entry))


def bridge_status(root: Path | str = REPO_ROOT) -> dict[str, Any]:
    """纯只读地检查 Telegram 指挥桥，返回结构化 dict。

    不读取任何配置/凭据文件的内容，不运行脚本、不联网、不创建目录或文件，
    因此 ``status`` 可以安全地展示给别人看：里面只有路径、布尔和计数。
    """
    root_path = _root_path(root)
    bridge = root_path / BRIDGE_RELATIVE
    bridge_exists = _is_dir(bridge)
    scripts = {
        name: _is_file(bridge / name) for name in REQUIRED_SCRIPTS
    }
    missing = [name for name, present in scripts.items() if not present]
    tests_dir = bridge / "tests"
    return {
        "root": str(root_path),
        "bridge_dir": str(bridge),
        "bridge_dir_exists": bridge_exists,
        "scripts": scripts,
        "scripts_complete": not missing,
        "missing_scripts": missing,
        "config_env_exists": _is_file(bridge / "config.env"),
        "token_file_count": _count_token_files(bridge),
        "deploy_dir_exists": _is_dir(bridge / "deploy"),
        "cell_dir_exists": _is_dir(bridge / "cell"),
        "tests_dir_exists": _is_dir(tests_dir),
        "tests_file_count": _count_direct_files(tests_dir),
    }


def role_catalog(root: Path | str = REPO_ROOT) -> dict[str, Any]:
    """只读返回协同角色/阶段静态说明与真实存在的关键文档路径。

    不打开文档，只检查文件是否存在。``docs`` 只包含存在（``is_file``）的文档，
    因此列出的每个 ``path`` 在调用时都真实存在；不存在的只出现在 ``missing``
    （相对仓库根的路径字符串，仅供提示）。
    """
    root_path = _root_path(root)
    docs: list[dict[str, str]] = []
    missing: list[str] = []
    for doc in ROLE_DOCS:
        path = root_path / doc["relative"]
        if _is_file(path):
            docs.append(
                {
                    "key": doc["key"],
                    "title": doc["title"],
                    "relative": doc["relative"],
                    "path": str(path),
                }
            )
        else:
            missing.append(doc["relative"])
    return {
        "root": str(root_path),
        "roles": [dict(role) for role in ROLE_STAGES],
        "docs": docs,
        "missing": missing,
    }


def run_bridge_command(
    name: str,
    extra_args: list[str],
    *,
    root: Path | str = REPO_ROOT,
    timeout: float | None = None,
    capture: bool = False,
    runner: Callable[..., Any] = subprocess.run,
    bridge_dir_override: Path | str | None = None,
) -> int | subprocess.CompletedProcess:
    """用当前 Python 解释器运行白名单内的 bridge 脚本。

    - ``name`` 必须是 :data:`BRIDGE_COMMANDS` 的键；未知命令抛 ``ValueError``，
      不会调用 ``runner``。
    - ``extra_args`` 原样追加在脚本路径之后；不做 shell 解析，也不读取/改写
      环境变量。
    - 默认继承 stdio（``capture_output=False``），返回子进程退出码（int）。
    - ``capture=True`` 时返回 ``subprocess.CompletedProcess``（stdout/stderr
      为 bytes，与 ``subprocess.run(capture_output=True)`` 一致）。
    - 超时不抛异常：统一折算成退出码 :data:`TIMEOUT_EXIT_CODE`（124）；
      ``capture=True`` 时返回同样 returncode 的 ``CompletedProcess``，其
      stderr 只有“哪个命令超时”的提示，不带任何环境变量或透传参数内容。
    - ``bridge_dir_override`` 用于 CLI 的 ``--bridge-dir DIR``，覆盖由
      ``root`` 推导的默认目录。
    """
    script_name = BRIDGE_COMMANDS.get(name)
    if script_name is None:
        allowed = "、".join(BRIDGE_COMMANDS)
        raise ValueError(f"未知的 bridge 命令 {name!r}；只允许白名单命令：{allowed}")

    if isinstance(extra_args, (str, bytes)) or not hasattr(extra_args, "__iter__"):
        raise TypeError("extra_args 必须是参数列表（例如 ['--verbose']），不能是字符串")
    args = list(extra_args)
    if not all(isinstance(arg, str) for arg in args):
        raise TypeError("extra_args 的每一项都必须是 str")

    if bridge_dir_override is not None:
        target = Path(bridge_dir_override).expanduser().resolve()
    else:
        target = bridge_dir(root)
    command = [sys.executable, str(target / script_name), *args]
    try:
        result = runner(
            command,
            cwd=str(target),
            capture_output=capture,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        message = f"[fleet collab] 子进程超时（{timeout} 秒）：{name} -> {script_name}\n"
        if capture:
            return subprocess.CompletedProcess(
                command,
                TIMEOUT_EXIT_CODE,
                stdout=b"",
                stderr=message.encode("utf-8"),
            )
        print(message, end="", file=sys.stderr)
        return TIMEOUT_EXIT_CODE

    if isinstance(result, int):
        if capture:
            return subprocess.CompletedProcess(command, result)
        return result
    returncode = int(getattr(result, "returncode", 0))
    if capture:
        return result
    return returncode
