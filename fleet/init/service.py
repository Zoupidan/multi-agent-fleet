"""初始化自检：环境、账号与可选的只读协议连通性。

设计约束：

- ``check_environment`` / ``check_account`` / ``run_status`` 默认完全离线、只读；
  只有 ``check_live``（以及 ``run_doctor(live=True)``）会加载 WorkClient。
- 报告只包含路径、名称、数量、布尔值与错误分类，绝不包含 cookie/token 值、
  cookie 文件原文或完整 identity JSON。
- ``state`` / ``root`` / ``dependency_probe`` 可注入，便于离线测试。
"""
from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import os
import platform
import sys
import time
from pathlib import Path
from typing import Any, Callable

from fleet.config import (
    REPO_ROOT,
    cookie_path,
    gateway_cache_path,
    normalize_account,
    state_dir,
)

PASS = "pass"
WARN = "warn"
FAIL = "fail"

REQUIRED_DEPENDENCIES = ("cryptography", "websockets", "curl_cffi")
OPTIONAL_DEPENDENCIES = ("pytest",)
REQUIRED_PATHS = (
    ("onboard/tools/login.py", "file", "登录脚本"),
    ("proto/tools/muse_proto.py", "file", "协议实现"),
    ("L1-memory", "dir", "L1 记忆目录"),
    ("L2-channel/bridge", "dir", "L2 指挥桥目录"),
    ("fleet", "dir", "fleet 包"),
)


def _item(
    check_id: str,
    group: str,
    label: str,
    status: str,
    detail: str,
    hint: str = "",
) -> dict[str, str]:
    return {
        "id": check_id,
        "group": group,
        "label": label,
        "status": status,
        "detail": detail,
        "hint": hint,
    }


def _finalize(checks: list[dict[str, str]], **extra: Any) -> dict[str, Any]:
    summary = {PASS: 0, WARN: 0, FAIL: 0}
    for check in checks:
        summary[check["status"]] = summary.get(check["status"], 0) + 1
    if summary[FAIL]:
        status = FAIL
    elif summary[WARN]:
        status = WARN
    else:
        status = PASS
    report: dict[str, Any] = {
        "ok": summary[FAIL] == 0,
        "status": status,
        "summary": summary,
        "checks": checks,
    }
    report.update(extra)
    return report


def _probe_dependency(
    module: str,
    probe: Callable[[str], Any] | None,
) -> tuple[bool, str]:
    try:
        if probe is None:
            importlib.import_module(module)
        else:
            result = probe(module)
            if isinstance(result, bool) and not result:
                return False, "不可用"
    except Exception as exc:  # noqa: BLE001 - 报告错误类型即可，不输出异常原文
        return False, type(exc).__name__
    return True, ""


def check_environment(
    root: Path | str = REPO_ROOT,
    *,
    dependency_probe: Callable[[str], Any] | None = None,
    platform_name: str | None = None,
    python_version: tuple[int, ...] | str | None = None,
) -> dict[str, Any]:
    """检查 Python、关键依赖、仓库路径、state 目录与平台提示（不主动创建目录）。"""
    root_path = Path(root)
    checks: list[dict[str, str]] = []

    if python_version is None:
        version_info = tuple(sys.version_info[:3])
        version_text = platform.python_version()
    elif isinstance(python_version, str):
        version_info = tuple(int(part) for part in python_version.split(".")[:3])
        version_text = ".".join(str(part) for part in version_info)
    else:
        version_info = tuple(python_version[:3])
        version_text = ".".join(str(part) for part in version_info)
    python_ok = version_info[:2] >= (3, 10)
    checks.append(
        _item(
            "env.python",
            "environment",
            "Python 版本",
            PASS if python_ok else FAIL,
            f"{version_text}（要求 >=3.10）",
            "" if python_ok else "请升级到 Python 3.10 或更新版本",
        )
    )

    required_deps: dict[str, bool] = {}
    for name in REQUIRED_DEPENDENCIES:
        ok, reason = _probe_dependency(name, dependency_probe)
        required_deps[name] = ok
        if ok:
            checks.append(
                _item(
                    f"env.dependency.{name}",
                    "environment",
                    f"依赖 {name}",
                    PASS,
                    "可导入",
                )
            )
        else:
            checks.append(
                _item(
                    f"env.dependency.{name}",
                    "environment",
                    f"依赖 {name}",
                    FAIL,
                    f"无法导入（{reason}）",
                    "运行 pip install -r requirements.txt",
                )
            )

    optional_deps: dict[str, bool] = {}
    for name in OPTIONAL_DEPENDENCIES:
        ok, reason = _probe_dependency(name, dependency_probe)
        optional_deps[name] = ok
        if ok:
            checks.append(
                _item(
                    f"env.dependency.{name}",
                    "environment",
                    f"依赖 {name}（可选）",
                    PASS,
                    "可导入",
                )
            )
        else:
            checks.append(
                _item(
                    f"env.dependency.{name}",
                    "environment",
                    f"依赖 {name}（可选）",
                    WARN,
                    f"未安装或无法导入（{reason}）；仅运行测试需要",
                    "运行 pip install pytest",
                )
            )

    paths: dict[str, bool] = {}
    for relative, kind, label in REQUIRED_PATHS:
        path = root_path / relative
        exists = path.is_dir() if kind == "dir" else path.is_file()
        paths[relative] = exists
        checks.append(
            _item(
                f"env.path.{relative}",
                "environment",
                f"路径 {relative}",
                PASS if exists else FAIL,
                f"{label}：{'存在' if exists else '缺失'}（{path}）",
                "" if exists else "确认仓库完整，或重新检出所需目录",
            )
        )

    state_path = state_dir(root_path)
    state_exists = state_path.exists()
    state_is_dir = state_path.is_dir()
    state_writable = False
    ancestor_writable: bool | None = None
    state_info: dict[str, Any] = {
        "path": str(state_path),
        "exists": bool(state_exists),
        "writable": False,
    }
    if state_exists and state_is_dir:
        state_writable = os.access(state_path, os.W_OK)
        state_info["writable"] = bool(state_writable)
        if state_writable:
            checks.append(
                _item(
                    "env.state_dir",
                    "environment",
                    "state 目录",
                    PASS,
                    f"存在且可写：{state_path}",
                )
            )
        else:
            checks.append(
                _item(
                    "env.state_dir",
                    "environment",
                    "state 目录",
                    FAIL,
                    f"存在但不可写：{state_path}",
                    "检查目录权限，或设置 FLEET_STATE_DIR 指向可写目录",
                )
            )
    elif state_exists:
        checks.append(
            _item(
                "env.state_dir",
                "environment",
                "state 目录",
                FAIL,
                f"路径存在但不是目录：{state_path}",
                "检查 FLEET_STATE_DIR / state 路径",
            )
        )
    else:
        ancestor = state_path.parent
        while not ancestor.exists() and ancestor != ancestor.parent:
            ancestor = ancestor.parent
        ancestor_writable = bool(ancestor.is_dir() and os.access(ancestor, os.W_OK))
        state_info["creatable"] = ancestor_writable
        if ancestor_writable:
            checks.append(
                _item(
                    "env.state_dir",
                    "environment",
                    "state 目录",
                    WARN,
                    f"尚未创建：{state_path}（祖先目录可写，首次登录/写入时会创建）",
                )
            )
        else:
            checks.append(
                _item(
                    "env.state_dir",
                    "environment",
                    "state 目录",
                    FAIL,
                    f"尚未创建且祖先目录不可写：{state_path}",
                    "设置 FLEET_STATE_DIR 指向可写目录",
                )
            )

    system_name = platform_name if platform_name is not None else platform.system()
    machine = platform.machine()
    release = platform.release()
    checks.append(
        _item(
            "env.platform",
            "environment",
            "平台",
            PASS,
            f"{system_name or '未知'} {release}（{machine or '未知'}）",
        )
    )
    if (system_name or "").lower() == "windows":
        checks.append(
            _item(
                "env.cookie_dump",
                "environment",
                "平台提示：浏览器 cookie 提取",
                PASS,
                "Windows：可用 login.py --dump 提取本机浏览器 cookie",
            )
        )
    else:
        checks.append(
            _item(
                "env.cookie_dump",
                "environment",
                "平台提示：浏览器 cookie 提取",
                WARN,
                f"{system_name or '当前平台'}：自动提取本机浏览器 cookie 仅支持 Windows",
                "请用协议登录，或手工提供已有 cookie 文件",
            )
        )
    checks.append(
        _item(
            "env.network",
            "environment",
            "联网提示",
            PASS,
            "默认检查离线；只有 doctor --live 或 check 子命令会访问网络",
        )
    )

    return _finalize(
        checks,
        kind="environment",
        root=str(root_path),
        python={"version": version_text, "required": ">=3.10", "ok": python_ok},
        dependencies={"required": required_deps, "optional": optional_deps},
        paths=paths,
        state=state_info,
        platform={
            "system": system_name,
            "release": release,
            "machine": machine,
            "windows_cookie_dump": (system_name or "").lower() == "windows",
        },
    )


def _load_json_file(path: Path) -> tuple[Any, bool, str | None]:
    """只解析 JSON，不把文件内容或异常原文带进报告。"""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return None, False, type(exc).__name__
    try:
        return json.loads(text), True, None
    except (ValueError, TypeError) as exc:
        return None, False, type(exc).__name__


def check_account(
    account: str = "main",
    state: Path | str | None = None,
) -> dict[str, Any]:
    """检查 cookie 文件结构与 gateway 缓存；不输出任何 cookie/token 值。"""
    name = normalize_account(account)
    base_state = Path(state) if state is not None else state_dir()
    cookie_file = cookie_path(name, base_state)
    gateway_file = gateway_cache_path(name, base_state)
    checks: list[dict[str, str]] = []

    cookie_info: dict[str, Any] = {
        "path": str(cookie_file),
        "exists": False,
        "valid_json": False,
        "cookie_count": 0,
        "has_hatch_sess": False,
    }
    if not cookie_file.exists():
        checks.append(
            _item(
                "account.cookie_file",
                "account",
                "Cookie 文件",
                FAIL,
                f"未找到：{cookie_file}",
                "先运行 python -m fleet init login",
            )
        )
    elif not cookie_file.is_file():
        checks.append(
            _item(
                "account.cookie_file",
                "account",
                "Cookie 文件",
                FAIL,
                f"路径不是普通文件：{cookie_file}",
                "检查该路径是否被目录或其它文件占用",
            )
        )
    else:
        cookie_info["exists"] = True
        checks.append(
            _item(
                "account.cookie_file",
                "account",
                "Cookie 文件",
                PASS,
                f"存在：{cookie_file}",
            )
        )
        data, valid_json, json_error = _load_json_file(cookie_file)
        cookie_info["valid_json"] = valid_json
        if not valid_json:
            checks.append(
                _item(
                    "account.cookie_json",
                    "account",
                    "Cookie JSON",
                    FAIL,
                    f"JSON 无法解析（{json_error}）",
                    "重新运行 python -m fleet init login",
                )
            )
        else:
            checks.append(
                _item(
                    "account.cookie_json",
                    "account",
                    "Cookie JSON",
                    PASS,
                    "JSON 可解析",
                )
            )
            if not isinstance(data, dict):
                checks.append(
                    _item(
                        "account.cookie_structure",
                        "account",
                        "Cookie 结构",
                        FAIL,
                        "顶层不是 JSON 对象，期望包含 cookies 列表",
                        "重新登录生成 cookie 文件",
                    )
                )
            else:
                cookies = data.get("cookies")
                if not isinstance(cookies, list):
                    checks.append(
                        _item(
                            "account.cookie_structure",
                            "account",
                            "Cookie 结构",
                            FAIL,
                            "cookies 字段缺失或不是列表",
                            "重新登录生成 cookie 文件",
                        )
                    )
                else:
                    count = len(cookies)
                    has_hatch_sess = any(
                        isinstance(entry, dict)
                        and entry.get("name") == "hatch_sess"
                        for entry in cookies
                    )
                    cookie_info["cookie_count"] = count
                    cookie_info["has_hatch_sess"] = has_hatch_sess
                    checks.append(
                        _item(
                            "account.cookie_structure",
                            "account",
                            "Cookie 结构",
                            PASS,
                            f"cookies 为列表（{count} 项）",
                        )
                    )
                    if has_hatch_sess:
                        checks.append(
                            _item(
                                "account.hatch_sess",
                                "account",
                                "登录态 hatch_sess",
                                PASS,
                                "包含 hatch_sess",
                            )
                        )
                    else:
                        checks.append(
                            _item(
                                "account.hatch_sess",
                                "account",
                                "登录态 hatch_sess",
                                FAIL,
                                "缺少 hatch_sess",
                                "重新登录获取完整 cookie",
                            )
                        )

    gateway_info: dict[str, Any] = {
        "path": str(gateway_file),
        "exists": False,
        "valid_json": None,
    }
    if not gateway_file.exists():
        checks.append(
            _item(
                "account.gateway_cache",
                "account",
                "Gateway 缓存",
                PASS,
                "未发现缓存（可选，需要时生成）",
            )
        )
    elif not gateway_file.is_file():
        gateway_info["exists"] = True
        checks.append(
            _item(
                "account.gateway_cache",
                "account",
                "Gateway 缓存",
                WARN,
                "缓存路径存在但不是普通文件",
                "检查该缓存路径",
            )
        )
    else:
        gateway_info["exists"] = True
        _data, valid_json, json_error = _load_json_file(gateway_file)
        gateway_info["valid_json"] = valid_json
        if valid_json:
            checks.append(
                _item(
                    "account.gateway_cache",
                    "account",
                    "Gateway 缓存",
                    PASS,
                    "存在且 JSON 可解析（不校验 token 有效性）",
                )
            )
        else:
            checks.append(
                _item(
                    "account.gateway_cache",
                    "account",
                    "Gateway 缓存",
                    WARN,
                    f"存在但 JSON 无法解析（{json_error}）；需要时会重建",
                    "可删除该缓存文件后重试",
                )
            )

    return _finalize(
        checks,
        kind="account",
        account=name,
        cookie=cookie_info,
        gateway=gateway_info,
    )


def run_status(
    account: str = "main",
    *,
    state: Path | str | None = None,
    root: Path | str = REPO_ROOT,
) -> dict[str, Any]:
    """离线自检：环境 + 账号。"""
    name = normalize_account(account)
    root_path = Path(root)
    state_path = Path(state) if state is not None else state_dir(root_path)
    environment = check_environment(root_path)
    account_state = check_account(name, state=state_path)
    return _finalize(
        [*environment["checks"], *account_state["checks"]],
        kind="status",
        mode="status",
        account=name,
        root=str(root_path),
        environment=environment,
        account_state=account_state,
    )


def _load_work_client() -> Any:
    """延迟导入，避免未安装/未生成 WorkClient 时影响离线自检。"""
    from fleet.work.client import WorkClient

    return WorkClient


async def _call_maybe_async(method: Callable[[], Any]) -> Any:
    value = method()
    if inspect.isawaitable(value):
        return await value
    return value


def _extract_identity_name(payload: Any) -> tuple[bool, str | None]:
    """从 identity 响应中只取 name，其余字段一律丢弃。"""
    if not isinstance(payload, dict):
        return False, None
    candidates = [payload]
    for key in ("result", "identity", "data"):
        nested = payload.get(key)
        if isinstance(nested, dict):
            candidates.append(nested)
    for candidate in candidates:
        if "name" in candidate:
            value = candidate.get("name")
            if isinstance(value, str):
                cleaned = " ".join(value.split())[:120]
                if cleaned:
                    return True, cleaned
            return False, None
    return False, None


def _classify_live_error(exc: BaseException) -> str:
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "timeout"
    exc_name = type(exc).__name__.lower()
    # 仅用于内部分类，异常原文不会写入返回值。
    raw = str(exc).lower()
    if isinstance(exc, FileNotFoundError) or (
        "cookie" in raw
        and any(word in raw for word in ("missing", "not found", "no ", "缺少", "不存在", "未找到"))
    ) or (
        "cookie" in exc_name
        and any(word in exc_name for word in ("missing", "error", "notfound", "expired"))
    ):
        return "missing_cookie"
    if "timeout" in exc_name or "timed out" in raw or "timeout" in raw or "超时" in raw:
        return "timeout"
    return "connect_failed"


def check_live(
    account: str = "main",
    *,
    state: Path | str | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """通过 WorkClient 做只读 /identity 检查；异常分类且脱敏。

    返回 ``{ok, name_set, name?, latency_ms?, error_kind?, error?}``。
    任何异常都只输出受控中文提示与异常类名，不拼接异常原文、URL 或 token。
    """
    name = normalize_account(account)
    base_state = Path(state) if state is not None else state_dir()
    if not cookie_path(name, base_state).is_file():
        return {
            "ok": False,
            "name_set": False,
            "error_kind": "missing_cookie",
            "error": "缺少 cookie（missing_cookie）：请先运行 python -m fleet init login",
        }

    started = time.perf_counter()

    def elapsed_ms() -> float:
        return round((time.perf_counter() - started) * 1000.0, 1)

    try:
        client_cls = _load_work_client()
    except Exception as exc:  # noqa: BLE001 - 仅输出异常类名
        return {
            "ok": False,
            "name_set": False,
            "latency_ms": elapsed_ms(),
            "error_kind": "connect_failed",
            "error": f"连接失败（connect_failed）：无法加载 WorkClient（{type(exc).__name__}）",
        }

    async def probe() -> Any:
        client = client_cls(account=name)

        async def work() -> Any:
            await _call_maybe_async(client.connect)
            return await _call_maybe_async(client.identity)

        try:
            return await asyncio.wait_for(work(), timeout=timeout)
        finally:
            close = getattr(client, "close", None)
            if close is not None:
                try:
                    await asyncio.wait_for(_call_maybe_async(close), timeout=2.0)
                except Exception:  # noqa: BLE001 - 清理失败不覆盖主结果
                    pass

    try:
        payload = asyncio.run(probe())
    except Exception as exc:  # noqa: BLE001 - 必须脱敏后分类返回
        kind = _classify_live_error(exc)
        if kind == "timeout":
            error = f"超时（timeout）：/identity 未在 {timeout:g} 秒内完成"
        elif kind == "missing_cookie":
            error = "缺少 cookie（missing_cookie）：请先运行 python -m fleet init login"
        else:
            error = f"连接失败（connect_failed）：{type(exc).__name__}"
        return {
            "ok": False,
            "name_set": False,
            "latency_ms": elapsed_ms(),
            "error_kind": kind,
            "error": error,
        }

    if isinstance(payload, dict) and payload.get("ok") is False:
        return {
            "ok": False,
            "name_set": False,
            "latency_ms": elapsed_ms(),
            "error_kind": "connect_failed",
            "error": "连接失败（connect_failed）：/identity 返回 ok=false",
        }

    name_set, display_name = _extract_identity_name(payload)
    result: dict[str, Any] = {
        "ok": True,
        "name_set": name_set,
        "latency_ms": elapsed_ms(),
    }
    if name_set and display_name:
        result["name"] = display_name
    return result


def run_doctor(
    account: str = "main",
    *,
    live: bool = False,
    state: Path | str | None = None,
    root: Path | str = REPO_ROOT,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """更完整的自检：环境 + 账号 + 可选 live。不指定 live 时保持离线。"""
    name = normalize_account(account)
    root_path = Path(root)
    state_path = Path(state) if state is not None else state_dir(root_path)
    base = run_status(name, state=state_path, root=root_path)
    checks = list(base["checks"])
    extra: dict[str, Any] = {
        "kind": "doctor",
        "mode": "doctor",
        "account": name,
        "root": str(root_path),
        "environment": base["environment"],
        "account_state": base["account_state"],
        "live_requested": bool(live),
    }
    if live:
        live_result = check_live(name, state=state_path, timeout=timeout)
        if live_result.get("ok"):
            latency = live_result.get("latency_ms")
            latency_text = f"{latency:.1f} ms" if isinstance(latency, (int, float)) else "n/a"
            name_text = (
                f"名称 {live_result['name']!r}"
                if live_result.get("name_set")
                else "名称未设置"
            )
            checks.append(
                _item(
                    "live.identity",
                    "live",
                    "协议连通性（只读 /identity）",
                    PASS,
                    f"连通（{name_text}，{latency_text}）",
                )
            )
        else:
            kind = live_result.get("error_kind")
            if kind == "missing_cookie":
                hint = "先运行 python -m fleet init login"
            elif kind == "timeout":
                hint = "检查网络/代理后重试 --live"
            else:
                hint = "检查网络/代理、cookie 有效性后重试 --live"
            checks.append(
                _item(
                    "live.identity",
                    "live",
                    "协议连通性（只读 /identity）",
                    FAIL,
                    str(live_result.get("error") or "协议连通性检查失败"),
                    hint,
                )
            )
        extra["live"] = live_result
    return _finalize(checks, **extra)


def format_report(report: dict[str, Any], json_mode: bool = False) -> str:
    """渲染稳定 JSON 或中文检查表。"""
    if json_mode:
        return json.dumps(report, ensure_ascii=False, indent=2)

    mode = report.get("mode") or report.get("kind") or "report"
    titles = {
        "status": "status",
        "doctor": "doctor",
        "environment": "环境检查",
        "account": "账号检查",
    }
    title = titles.get(mode, str(mode))
    header = f"fleet init {title}"
    if report.get("account"):
        header += f" · 账号 {report['account']}"
    lines = [header, "-" * 72]
    icons = {PASS: "[PASS]", WARN: "[WARN]", FAIL: "[FAIL]"}
    for check in report.get("checks", []):
        status = check.get("status", FAIL)
        icon = icons.get(status, "[????]")
        label = check.get("label") or check.get("id") or ""
        detail = check.get("detail") or ""
        lines.append(f"{icon} {label}：{detail}")
        hint = check.get("hint")
        if hint and status != PASS:
            lines.append(f"       -> {hint}")
    summary = report.get("summary", {})
    passed = summary.get(PASS, 0)
    warned = summary.get(WARN, 0)
    failed = summary.get(FAIL, 0)
    if failed:
        verdict = "未就绪"
    elif warned:
        verdict = "就绪（有警告）"
    else:
        verdict = "就绪"
    lines.append("-" * 72)
    lines.append(f"汇总：{passed} 通过，{warned} 警告，{failed} 失败 -> {verdict}")
    return "\n".join(lines)


__all__ = [
    "PASS",
    "WARN",
    "FAIL",
    "REQUIRED_DEPENDENCIES",
    "OPTIONAL_DEPENDENCIES",
    "REQUIRED_PATHS",
    "check_environment",
    "check_account",
    "check_live",
    "run_status",
    "run_doctor",
    "format_report",
]
