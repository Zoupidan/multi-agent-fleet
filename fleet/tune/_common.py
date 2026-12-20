"""tune 域内部通用工具：时间、路径安全、原子写与异常分类。

这些函数不依赖真实网络/协议，可被 audit、distill、apply、snapshot 等模块单独导入。
"""
from __future__ import annotations

import os
import re
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from ..config import normalize_account, state_dir as fleet_state_dir

__all__ = [
    "ApplyError",
    "utc_now",
    "utc_stamp",
    "iso_utc",
    "resolve_today",
    "is_not_found",
    "safe_relpath",
    "safe_local_path",
    "atomic_write_bytes",
    "atomic_write_text",
    "unique_dir",
    "resolve_state",
    "account_dir",
]


class ApplyError(Exception):
    """回写被护栏拒绝或失败。``code`` 供机器判断，``str(exc)`` 是中文说明。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# --------------------------------------------------------------------------- 时间

def utc_now(now: datetime | str | None = None) -> datetime:
    """返回带 UTC 时区的 datetime。naive datetime 视为 UTC。"""
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, str):
        value = now.strip()
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        now = datetime.fromisoformat(value)
    if not isinstance(now, datetime):
        raise TypeError(f"now 必须是 datetime/str/None，收到 {type(now).__name__}")
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def utc_stamp(moment: datetime) -> str:
    """UTC 紧凑时间戳，例如 ``20261220T080000Z``。"""
    return moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def iso_utc(moment: datetime) -> str:
    """ISO-8601 UTC 时间，例如 ``2026-12-20T08:00:00Z``。"""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_today(now: datetime | date | str | None = None) -> date:
    """把 now 规整成用于“多少天前”的日期。"""
    if isinstance(now, datetime):
        return utc_now(now).date()
    if isinstance(now, date):
        return now
    if isinstance(now, str):
        # 允许纯日期，也允许完整时间戳
        try:
            return date.fromisoformat(now.strip()[:10])
        except ValueError:
            return utc_now(now).date()
    return utc_now(None).date()


# --------------------------------------------------------------------------- 异常

def is_not_found(exc: BaseException) -> bool:
    """Fail-closed 识别“远端文件/目录不存在”。

    只认 work 层新增的专用 ``RemoteNotFound``（明确携带 status=404/410 才抛出）：

    - 能 import 到 ``fleet.work.RemoteNotFound`` 时，只接受它的实例；
    - 无法 import（例如 work 模块尚未加载/单元测试注入 fake）时，只接受
      类名恰为 ``RemoteNotFound`` 且 ``status`` 属于 {404, 410} 的异常。

    绝不解析异常消息文本，也不凭 errno/FileNotFoundError/status_code 猜测：
    HTTP 500 正文里恰好含 "404" 或 "not found" 必须按未知错误向上抛。
    """
    status = getattr(exc, "status", None)
    try:
        from fleet.work import RemoteNotFound  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - work 模块不存在/尚未导出时使用严格 duck-type
        RemoteNotFound = None  # type: ignore[assignment]
    if RemoteNotFound is not None and isinstance(exc, RemoteNotFound):
        return True
    return type(exc).__name__ == "RemoteNotFound" and status in (404, 410)


# --------------------------------------------------------------------------- 路径安全

_BAD_SEGMENT_CHARS = re.compile(r'[\x00-\x1f<>:"|?*\\]')
_RESERVED_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def safe_relpath(rel: str, *, max_segments: int = 12, max_length: int = 512) -> str:
    """校验并返回受控的 POSIX 相对路径。

    拒绝绝对路径、盘符、``..``/``.``/空段、控制字符、Windows 非法字符与保留设备名。
    允许中文等 Unicode 字符；用于远端相对路径、快照/备份的本地相对路径。
    """
    if not isinstance(rel, str) or not rel:
        raise ValueError("路径必须是非空字符串")
    if "\x00" in rel or len(rel) > max_length:
        raise ValueError(f"非法路径: {rel!r}")
    normalized = rel.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ValueError(f"不允许绝对路径: {rel!r}")
    parts = normalized.split("/")
    if len(parts) > max_segments:
        raise ValueError(f"路径层级过深: {rel!r}")
    out: list[str] = []
    for part in parts:
        if part in ("", ".", ".."):
            raise ValueError(f"非法路径段: {rel!r}")
        if _BAD_SEGMENT_CHARS.search(part):
            raise ValueError(f"路径含非法字符: {rel!r}")
        if part.endswith(".") or part.endswith(" "):
            raise ValueError(f"路径段不能以点或空格结尾: {rel!r}")
        if part.split(".")[0].lower() in _RESERVED_NAMES:
            raise ValueError(f"路径段是系统保留名: {rel!r}")
        if len(part) > 200:
            raise ValueError(f"路径段过长: {rel!r}")
        out.append(part)
    return "/".join(out)


def safe_local_path(root: Path | str, rel: str) -> Path:
    """把受控相对路径解析到 root 内；任何逃逸/非法路径都抛 ValueError。"""
    base = Path(root).resolve()
    normalized = safe_relpath(rel)
    target = (base / Path(*normalized.split("/"))).resolve()
    if target != base and base not in target.parents:
        raise ValueError(f"路径逃出根目录: {rel!r}")
    return target


# --------------------------------------------------------------------------- 本地 IO

def atomic_write_bytes(path: Path | str, data: bytes) -> Path:
    """同目录临时文件 + os.replace 原子写（必要时创建父目录）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:  # pragma: no cover
            pass
        raise
    return target


def atomic_write_text(path: Path | str, text: str, encoding: str = "utf-8") -> Path:
    """UTF-8 文本原子写。"""
    return atomic_write_bytes(path, text.encode(encoding))


def unique_dir(path: Path | str) -> Path:
    """如果目录已存在，追加 -2、-3… 避免覆盖旧备份/旧快照。"""
    base = Path(path)
    if not base.exists():
        return base
    for index in range(2, 10000):
        candidate = base.with_name(f"{base.name}-{index}")
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"无法为 {base} 找到未占用的目录名")  # pragma: no cover


# --------------------------------------------------------------------------- 配置定位

def resolve_state(state: Path | str | None = None) -> Path:
    """状态根：显式注入优先，否则走 fleet.config.state_dir()（环境变量优先）。"""
    return Path(state).expanduser().resolve() if state is not None else fleet_state_dir()


def account_dir(account: str | None = "main", state: Path | str | None = None) -> Path:
    """``state/memory/<account>``，账号名经过 fleet.config.normalize_account 校验。"""
    name = normalize_account(account)
    return resolve_state(state) / "memory" / name


def json_safe(value: Any) -> Any:
    """把 Path 等转为字符串，保证返回 JSON 可序列化（只处理常见容器）。"""
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return value
