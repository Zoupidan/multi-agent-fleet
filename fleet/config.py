"""路径与账号解析：所有 module 的唯一配置入口。

运行时状态统一放在仓库根目录 ``state/``；可用 ``FLEET_STATE_DIR``（或兼容旧名
``MUSE_HOME``）覆盖。账号约定沿用旧工具：

- ``main`` → ``state/auth/muse.cookies.json``
- 其他账号 ``alt`` → ``state/auth/alt.cookies.json``

不要在模块里另写路径常量或把账号文件写进仓库跟踪区。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DOMAINS = ("init", "tune", "work", "collab")
ACCOUNT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def normalize_account(account: str | None) -> str:
    """校验账号名，防止路径逃逸/Windows 设备名/尾点别名导致的状态串号。"""
    name = (account or "main").strip()
    if name in ("", "main", "muse"):
        return "main"
    if name == "muse.cookies":
        return "main"
    # 账号名只允许字母数字开头 + 字母数字/_/-，不含点：避免 Windows 尾点别名
    # (alt 与 alt.) 共用目录、保留设备名 (CON/NUL/COM1) 与 ../ 逃逸。
    if not ACCOUNT_RE.match(name) or name.upper() in _WINDOWS_RESERVED:
        raise ValueError(f"非法账号名: {account!r}")
    return name


def state_dir(root: Path | str | None = None) -> Path:
    """返回状态根目录：环境变量优先，其次 ``<repo>/state``。"""
    env = os.environ
    override = env.get("FLEET_STATE_DIR") or env.get("MUSE_HOME")
    base = Path(root) if root is not None else REPO_ROOT
    if override:
        return Path(override).expanduser().resolve()
    return (base / "state").resolve()


def cookie_path(account: str | None = "main", state: Path | str | None = None) -> Path:
    """账号 cookie 文件路径。不读取内容。"""
    name = normalize_account(account)
    base = Path(state) if state is not None else state_dir()
    filename = "muse.cookies.json" if name == "main" else f"{name}.cookies.json"
    return base / "auth" / filename


def gateway_cache_path(account: str | None = "main", state: Path | str | None = None) -> Path:
    """按账号隔离的 gateway 引导缓存，避免并行账号复用同一 token。"""
    name = normalize_account(account)
    base = Path(state) if state is not None else state_dir()
    filename = "gateway.json" if name == "main" else f"gateway-{name}.json"
    return base / "auth" / filename


def account_slug(account: str | None = "main") -> str:
    return normalize_account(account)


def state_subdir(*parts: str, root: Path | str | None = None, create: bool = True) -> Path:
    """在 state 下取一个子目录（如 memory/、snapshots/），默认创建。"""
    path = state_dir(root).joinpath(*parts)
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass(frozen=True)
class FleetContext:
    """CLI 各域共享的轻量上下文。"""

    repo_root: Path = REPO_ROOT
    state: Path = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.state is None:
            object.__setattr__(self, "state", state_dir(self.repo_root))

    @classmethod
    def from_env(cls) -> "FleetContext":
        return cls()

    def cookie(self, account: str | None = "main") -> Path:
        return cookie_path(account, self.state)

    def gateway(self, account: str | None = "main") -> Path:
        return gateway_cache_path(account, self.state)
