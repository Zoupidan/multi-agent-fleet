"""Muse 协议传输层：cookie 登录态 → gateway 引导 → Noise_XX → Plexi RPC。

本模块把原先 ``proto/tools`` 里的协议实现收口到 ``fleet.work``：

- :class:`MuseAuth` 负责按账号隔离的 cookie / gateway 引导缓存；
- :class:`Gateway` 负责 WSS + Noise 握手、分片重组与 RPC；
- 纯密码学/线格式模块 ``noise_xx`` 与 ``plexilite`` 仍从 ``proto/tools``
  动态加载，不复制、不修改 ``proto/``。

安全约定：cookie、JWT、notary token 只在内存里使用；日志与异常文本都经过
:func:`redact_text` 脱敏，不打印完整凭据。

用法::

    from fleet.work.transport import MuseAuth, Gateway

    auth = MuseAuth(account="main")
    async with Gateway(auth) as gw:
        r = await gw.request("daemon", "GET", "/identity")
        data = json.loads(r["body"])["result"]

单独使用 :class:`Gateway` 时记得 ``try/finally: await gw.close()``；更推荐
使用 ``async with`` 或上层 ``fleet.work.WorkClient``。
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import importlib
import importlib.util
import inspect
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from fleet import config

logger = logging.getLogger("fleet.work.transport")

BASE = "https://muse.ai"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
JWT_MAX_AGE = 600  # gateway authToken 的 iat 超过 10 分钟必须重新 bootstrap
FRAME_CHUNK_SIZE = 65489  # Noise 帧 payload 分片大小（与 proto/tools/muse_proto.py 一致）
DEFAULT_HTTP_TIMEOUT = 40.0
_WS_MAX_SIZE = 64 * 1024 * 1024
_WS_CLOSE_TIMEOUT = 2.0
_BUFFERED_MAX_STREAMS = 32
_BUFFERED_MAX_FRAMES = 256
_CLOSED_SID_MAX = 256


# ---------------------------------------------------------------- 异常


class WorkError(RuntimeError):
    """fleet.work 的异常基类。"""


class AuthError(WorkError):
    """登录态 / gateway 引导 / token 获取失败。"""


class ProtocolError(WorkError):
    """协议层校验失败（非 200、分片错误、响应缺字段等）。"""


class GatewayError(WorkError):
    """Gateway 连接状态或收发失败。"""


class GatewayConnectError(GatewayError, ConnectionError):
    """WSS/Noise 握手重试耗尽。"""


class RemoteNotFound(ProtocolError):
    """远端路径/资源明确不存在。

    只由结构化状态判定：HTTP 404 / 410，或 JSON ``error.code == "not_found"``；
    不从异常文本子串猜测。属性：

    - ``status``: HTTP/应用状态码（JSON error.code 判定时可能为 200 或 ``None``）
    - ``path``: 远端路径或接口路径
    - ``code``: 规范化错误码（通常为 ``"not_found"``，可能为 ``None``）
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        path: str | None = None,
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.path = path
        self.code = code


class RpcTimeout(WorkError, TimeoutError):
    """RPC 在 ``timeout`` 秒内没有收到完整响应。

    ``partial`` 携带已收到的部分响应（``status`` 可能为 ``None``）并带有
    ``timeout: True``，调用方可以据此与正常响应区分。
    """

    def __init__(
        self,
        service: str,
        verb: str,
        path: str,
        timeout: float,
        partial: dict[str, Any] | None = None,
    ) -> None:
        self.service = service
        self.verb = verb
        self.path = path
        self.timeout = timeout
        self.partial: dict[str, Any] = dict(
            partial
            or {"status": None, "headers": [], "body": b"", "timeout": True}
        )
        self.partial.setdefault("timeout", True)
        super().__init__(f"RPC 超时: {service} {verb} {path} ({timeout:g}s)")


# ---------------------------------------------------------------- 脱敏


_COOKIE_HEADER_RE = re.compile(r"(?i)\bcookie\s*:\s*[^\r\n]+")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_KV_SECRET_RE = re.compile(
    r"(?i)\b(auth_token|notary_token|notarytoken|access_token|refresh_token|id_token|"
    r"hatch_sess|session_token|token|authorization|password)\s*([=:])\s*([^&\s\"',;]+)"
)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{2,}\b")


def redact_text(text: Any, secrets: Iterable[str] = ()) -> str:
    """把文本里的 cookie/token 等秘密替换成 ``***``。

    ``secrets`` 是调用方已知的精确秘密（cookie 值、jar、token 等）；同时用
    正则兜底 ``auth_token=...``、``Bearer ...``、``Cookie: ...`` 与 JWT 形态。
    """

    out = str(text)
    for secret in sorted({str(s) for s in secrets if s and len(str(s)) >= 4}, key=len, reverse=True):
        out = out.replace(secret, "***")
    out = _BEARER_RE.sub("Bearer ***", out)
    out = _COOKIE_HEADER_RE.sub("Cookie: ***", out)
    out = _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}***", out)
    out = _JWT_RE.sub("***", out)
    return out


# ---------------------------------------------------------------- 纯密码学模块加载


def _load_proto_tools() -> tuple[Any, Any]:
    """动态加载 ``proto/tools/{plexilite,noise_xx}.py``，不复制源码。

    优先作为 ``proto.tools`` 命名空间包导入；若仓库根不在 ``sys.path`` 或存在
    同名包冲突，则用 ``importlib.util.spec_from_file_location`` 按文件加载。
    """

    root = str(config.REPO_ROOT)
    tools_dir = config.REPO_ROOT / "proto" / "tools"
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        pb_mod = importlib.import_module("proto.tools.plexilite")
        noise_mod = importlib.import_module("proto.tools.noise_xx")
        return pb_mod, noise_mod
    except Exception:  # noqa: BLE001 - 包冲突/路径不同都回退到按文件加载
        pass

    def _load_by_path(name: str, path: Path) -> Any:
        if not path.is_file():
            raise ImportError(f"找不到协议模块: {path}")
        spec = importlib.util.spec_from_file_location(name, str(path))
        if spec is None or spec.loader is None:
            raise ImportError(f"无法加载协议模块: {path}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod

    try:
        pb_mod = _load_by_path("fleet._proto_plexilite", tools_dir / "plexilite.py")
        noise_mod = _load_by_path("fleet._proto_noise_xx", tools_dir / "noise_xx.py")
        return pb_mod, noise_mod
    except Exception as exc:  # noqa: BLE001
        raise ImportError(
            "无法加载 proto.tools 下的 plexilite/noise_xx；请确认仓库完整（fleet 依赖 proto/tools）"
        ) from exc


_proto_loaded = False


def _ensure_proto() -> tuple[Any, Any]:
    """按需加载 proto.tools 的 plexilite/noise_xx（导入本模块时不触发 crypto）。

    加载后把 ``pb`` / ``noise_xx`` / ``NoiseXXInitiator`` 放回模块全局，保持旧
    调用方与测试 monkeypatch 的兼容；若调用方在首次加载前已显式设置自定义
    ``NoiseXXInitiator``，用 ``setdefault`` 保留其覆盖值。
    """

    global _proto_loaded
    if _proto_loaded:
        return globals().get("pb"), globals().get("noise_xx")
    pb_mod, noise_mod = _load_proto_tools()
    globals().setdefault("pb", pb_mod)
    globals().setdefault("noise_xx", noise_mod)
    globals().setdefault("NoiseXXInitiator", noise_mod.NoiseXXInitiator)
    _proto_loaded = True
    return globals().get("pb"), globals().get("noise_xx")


def __getattr__(name: str) -> Any:
    if name in ("pb", "noise_xx", "NoiseXXInitiator"):
        _ensure_proto()
        if name in globals():
            return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# ---------------------------------------------------------------- HTTP / cookie 工具


def _http(
    method: str,
    path: str,
    jar: str,
    body: dict | None = None,
    extra: dict | None = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
) -> tuple[int, bytes, dict]:
    """发一个 muse.ai HTTPS 请求，返回 ``(status, body_bytes, headers)``。

    与旧 ``proto/tools/muse_proto._http`` 等价；测试可 monkeypatch 本函数或给
    :class:`MuseAuth` 注入 ``http=`` 可调用对象。
    """

    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "User-Agent": UA,
        "Cookie": jar,
        "Accept": "*/*",
        "Accept-Encoding": "gzip",
        "Origin": BASE,
        "Referer": BASE + "/",
        "Accept-Language": "en-US,en;q=0.9",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    headers.update(extra or {})
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding", "").lower() == "gzip" or raw[:2] == b"\x1f\x8b":
                try:
                    raw = gzip.decompress(raw)
                except OSError:
                    pass
            return r.status, raw, dict(r.headers)
    except urllib.error.HTTPError as e:
        raw = e.read()
        if raw[:2] == b"\x1f\x8b":
            try:
                raw = gzip.decompress(raw)
            except OSError:
                pass
        return e.code, raw, dict(e.headers)


def jwt_iat(token: Any) -> int:
    """从 JWT 的 payload 里取 ``iat``；解析失败返回 0。"""

    try:
        parts = str(token).split(".")
        if len(parts) < 2:
            return 0
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
        if not isinstance(data, dict):
            return 0
        return int(data.get("iat") or 0)
    except Exception:  # noqa: BLE001
        return 0


# 兼容旧代码里的私有名字
_jwt_iat = jwt_iat


def _extract_gateway_init(html: str) -> dict:
    """从 SSR 页面里抽出 ``__HATCH_GATEWAY_INIT__`` JSON。"""

    marker = "__HATCH_GATEWAY_INIT__="
    i = html.find(marker)
    if i < 0:
        raise AuthError("gateway init 未找到（cookie 可能失效，请重新登录 muse.ai 后再提取 cookie）")
    line = html[i + len(marker):].split("\n", 1)[0].replace('\\"', '"')
    try:
        start = line.index("{")
        obj, _ = json.JSONDecoder().raw_decode(line[start:])
    except Exception:  # noqa: BLE001
        raise AuthError("gateway init 解析失败（cookie 可能失效或页面结构变化）") from None
    if not isinstance(obj, dict):
        raise AuthError("gateway init 不是对象（cookie 可能失效或页面结构变化）")
    return obj


def cookie_fingerprint(pairs: Sequence[tuple[str, str]]) -> str:
    """对 cookie 的 name/value 序列做 SHA-256 指纹（不落盘明文）。"""

    canonical = json.dumps([[str(n), str(v)] for n, v in pairs], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


_cookie_fingerprint = cookie_fingerprint


def _parse_cookie_pairs(data: Any) -> list[tuple[str, str]]:
    if not isinstance(data, dict):
        return []
    cookies = data.get("cookies")
    pairs: list[tuple[str, str]] = []
    if isinstance(cookies, list):
        for c in cookies:
            if isinstance(c, dict) and isinstance(c.get("name"), str) and isinstance(c.get("value"), str):
                pairs.append((c["name"], c["value"]))
    elif isinstance(cookies, dict):
        for k, v in cookies.items():
            if isinstance(k, str) and isinstance(v, str):
                pairs.append((k, v))
    return pairs


def describe_local_state(
    account: str | None = "main",
    state_dir: Path | str | None = None,
    cookie_file: Path | str | None = None,
) -> dict[str, Any]:
    """读取本地登录态元信息（不联网、不返回任何 cookie/token 值）。

    用于 ``fleet work status`` 与离线体检；只包含路径、是否存在、数量、
    缓存是否有效等布尔/计数信息。
    """

    name = config.normalize_account(account)
    base = Path(state_dir) if state_dir is not None else config.state_dir()
    cpath = Path(cookie_file) if cookie_file is not None else config.cookie_path(name, base)
    gpath = config.gateway_cache_path(name, base)
    info: dict[str, Any] = {
        "account": name,
        "state_dir": str(base),
        "cookie_file": str(cpath),
        "cookie_exists": cpath.is_file(),
        "cookie_count": 0,
        "has_hatch_sess": False,
        "gateway_cache_file": str(gpath),
        "gateway_cache_exists": gpath.is_file(),
        "gateway_cache_valid": False,
        "gateway_cache_reason": None,
        "gateway_token_age_s": None,
    }
    pairs: list[tuple[str, str]] = []
    if info["cookie_exists"]:
        try:
            pairs = _parse_cookie_pairs(json.loads(cpath.read_text(encoding="utf-8")))
            info["cookie_count"] = len(pairs)
            info["has_hatch_sess"] = any(n == "hatch_sess" for n, _ in pairs)
            if not pairs:
                info["cookie_error"] = "no_cookies"
        except Exception as exc:  # noqa: BLE001
            info["cookie_error"] = type(exc).__name__

    if not info["gateway_cache_exists"]:
        info["gateway_cache_reason"] = "missing"
        return info
    try:
        cache = json.loads(gpath.read_text(encoding="utf-8"))
        if not isinstance(cache, dict):
            info["gateway_cache_reason"] = "invalid_json"
            return info
        meta = cache.get("_fleet")
        if isinstance(meta, dict):
            cache_account = cache.get("account", meta.get("account"))
            cache_fp = cache.get("cookie_fingerprint", meta.get("cookie_fingerprint"))
        else:
            cache_account = cache.get("account")
            cache_fp = cache.get("cookie_fingerprint")
        token = cache.get("authToken")
        iat = jwt_iat(token) if isinstance(token, str) else 0
        age = int(time.time() - iat) if iat else None
        info["gateway_token_age_s"] = age
        reason: str | None = None
        if cache_account is None or cache_fp is None:
            reason = "legacy_or_missing_metadata"
        elif cache_account != name:
            reason = "account_mismatch"
        elif not pairs or cache_fp != cookie_fingerprint(pairs):
            reason = "cookie_fingerprint_mismatch"
        elif age is None or age >= JWT_MAX_AGE:
            reason = "token_expired_or_invalid"
        info["gateway_cache_valid"] = reason is None
        info["gateway_cache_reason"] = reason
    except Exception as exc:  # noqa: BLE001
        info["gateway_cache_reason"] = f"unreadable:{type(exc).__name__}"
    return info


# ---------------------------------------------------------------- MuseAuth


class MuseAuth:
    """按账号读取 cookie 并管理 gateway 引导缓存。

    参数：
        account: 账号名（``main`` 或其它合法名字，见 :func:`fleet.config.normalize_account`）。
        cookie_file: 可选显式 cookie 文件；默认来自 :func:`fleet.config.cookie_path`。
        state_dir: 可选状态根目录；默认 :func:`fleet.config.state_dir`。
        http: 可选 HTTP 注入点，签名同 :func:`_http`（测试用）。

    缓存文件里会写入 ``_fleet: {account, cookie_fingerprint, saved_at}``；
    账号或 cookie 指纹不匹配、JWT ``iat`` 超过 600 秒、或旧格式缺少元数据时，
    都会重新引导，绝不复用别的账号缓存。
    """

    def __init__(
        self,
        account: str | None = "main",
        cookie_file: Path | str | None = None,
        state_dir: Path | str | None = None,
        *,
        http: Callable[..., tuple[int, bytes, dict]] | None = None,
    ) -> None:
        self.account = config.normalize_account(account)
        self.state_dir = Path(state_dir) if state_dir is not None else config.state_dir()
        self.cookie_file = (
            Path(cookie_file) if cookie_file is not None else config.cookie_path(self.account, self.state_dir)
        )
        self.gateway_file = config.gateway_cache_path(self.account, self.state_dir)
        self._http_fn = http
        self._gw: dict | None = None
        self._load_cookie()

    def __repr__(self) -> str:  # 不暴露 cookie/token
        return f"MuseAuth(account={self.account!r}, cookie_file={str(self.cookie_file)!r})"

    def _load_cookie(self) -> None:
        path = self.cookie_file
        if not path.is_file():
            raise AuthError(
                f"cookie 文件不存在: {path}（请先登录并提取 cookie，可参考 python -m fleet init --help）"
            )
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise AuthError(f"cookie 文件无法解析: {path} ({type(exc).__name__})") from None
        pairs = _parse_cookie_pairs(data)
        if not pairs:
            raise AuthError(f"cookie 文件中没有可用的 cookies: {path}")
        self._cookie_pairs: list[tuple[str, str]] = pairs
        self.cookie_names: list[str] = [n for n, _ in pairs]
        # jar 只在内存中使用；不要把本属性写进日志/异常。
        self.jar = "; ".join(f"{n}={v}" for n, v in pairs)
        self.cookie_fingerprint = cookie_fingerprint(pairs)

    def secret_values(self) -> list[str]:
        """返回用于日志脱敏的精确秘密（cookie 值/jar）。"""

        values = [v for _, v in self._cookie_pairs if v and len(v) >= 4]
        if self.jar and len(self.jar) >= 4:
            values.append(self.jar)
        return values

    def _http_call(self, method: str, path: str, body: dict | None = None) -> tuple[int, bytes, dict]:
        fn = self._http_fn or _http
        return fn(method, path, self.jar, body=body)

    # ---------- gateway 缓存

    def _read_gateway_cache(self) -> dict | None:
        path = self.gateway_file
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(data, dict):
            return None
        meta = data.get("_fleet") if isinstance(data.get("_fleet"), dict) else {}
        cache_account = data.get("account", meta.get("account"))
        cache_fp = data.get("cookie_fingerprint", meta.get("cookie_fingerprint"))
        if cache_account is None or cache_fp is None:
            return None
        if cache_account != self.account:
            return None
        if cache_fp != self.cookie_fingerprint:
            return None
        token = data.get("authToken")
        if not isinstance(token, str) or not token:
            return None
        iat = jwt_iat(token)
        if not iat or time.time() - iat >= JWT_MAX_AGE:
            return None
        if not data.get("vmName"):
            return None
        return {
            k: v
            for k, v in data.items()
            if k not in ("_fleet", "account", "cookie_fingerprint", "cached_at")
        }

    def _write_gateway_cache(self, gw: dict) -> None:
        payload = dict(gw)
        meta = {
            "account": self.account,
            "cookie_fingerprint": self.cookie_fingerprint,
            "saved_at": int(time.time()),
        }
        payload["_fleet"] = meta
        # 同时在顶层写入元数据别名，方便外部只读检查/离线测试；读取时两者都校验。
        payload["account"] = meta["account"]
        payload["cookie_fingerprint"] = meta["cookie_fingerprint"]
        payload["cached_at"] = meta["saved_at"]
        path = self.gateway_file
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    def bootstrap(self, force: bool = False) -> dict:
        """返回 gateway 引导数据；缓存无效/过期时重新 ``GET /`` 抽取。"""

        if not force:
            cached = self._read_gateway_cache()
            if cached is not None:
                self._gw = cached
                return cached
        try:
            status, raw, _ = self._http_call("GET", "/")
        except Exception as exc:  # noqa: BLE001
            raise AuthError(f"bootstrap GET / 请求失败: {type(exc).__name__}") from None
        if status != 200:
            raise AuthError(f"bootstrap GET / 返回 HTTP {status}（cookie 可能失效，请重新登录）")
        html = raw.decode("utf-8", "replace")
        gw = _extract_gateway_init(html)
        if not gw.get("vmName"):
            raise AuthError("gateway init 缺少 vmName（cookie 可能失效或页面结构变化）")
        self._write_gateway_cache(gw)
        self._gw = gw
        return gw

    # ---------- 其它 HTTPS 接口

    def wake(self, vm_id: str, retry: int = 0) -> int:
        """唤醒/注册 VM（edge 的 ip registry 靠它补条目），返回 HTTP 状态码。"""

        status, _raw, _ = self._http_call(
            "POST",
            "/api/hatch/vm/wake",
            {"vm_id": vm_id, "retry_count": retry, "wake_trigger": "protocol-client"},
        )
        return status

    def token_pair(self, gw: dict) -> tuple[str, str]:
        """换取 WSS 的 ``(token, notary_token)``；失败信息不包含响应正文。"""

        status, raw, _ = self._http_call(
            "POST",
            "/api/hatch/token",
            {"vmAddress": gw.get("gatewayUrl", ""), "vmName": gw.get("vmName")},
        )
        if status != 200:
            raise AuthError(f"/api/hatch/token 返回 HTTP {status}（登录态或 gateway 引导可能失效）")
        try:
            data = json.loads(raw)
        except Exception:  # noqa: BLE001
            raise AuthError("/api/hatch/token 响应不是合法 JSON") from None
        token = data.get("token") if isinstance(data, dict) else None
        notary = data.get("notary_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token or not isinstance(notary, str) or not notary:
            raise AuthError("/api/hatch/token 响应缺少 token/notary_token")
        return token, notary

    def notary(self, vm_name: str) -> str:
        """单独获取 notary token（不落共享文件，避免跨账号混用）。"""

        status, raw, _ = self._http_call("POST", "/api/hatch/noise-notary-token", {"vmName": vm_name})
        if status != 200:
            raise AuthError(f"/api/hatch/noise-notary-token 返回 HTTP {status}")
        try:
            data = json.loads(raw)
            token = data.get("notaryToken") if isinstance(data, dict) else None
        except Exception:  # noqa: BLE001
            token = None
        if not isinstance(token, str) or not token:
            raise AuthError("/api/hatch/noise-notary-token 响应缺少 notaryToken")
        return token


# ---------------------------------------------------------------- Gateway


class Gateway:
    """Noise_XX over WSS 的 Plexi RPC 客户端。

    ``Gateway(auth)`` 在构造时同步调用 ``auth.bootstrap()``（读缓存或一次
    HTTPS GET）；网络握手在 ``await connect()``。请求默认串行（内部一把锁），
    超时抛 :class:`RpcTimeout`，分片错误抛 :class:`ProtocolError`。
    """

    def __init__(
        self,
        auth: MuseAuth | Any,
        app_id: str = "hatch-web",
        app_version: str = "2",
        *,
        sleep: Callable[[float], Any] | None = None,
        max_attempts: int = 5,
    ) -> None:
        self.auth = auth
        self.gw = auth.bootstrap()
        self.app_id = app_id
        self.app_version = app_version
        self.ws: Any | None = None
        self.noise: Any | None = None
        self._stream = 3
        self._lock = asyncio.Lock()
        self._asm: dict[int, dict[str, Any]] = {}
        # 实测服务端未分片消息会反复使用 chunk_id=0，因此只记录非 0 的已完成 id。
        self._done_chunks: deque[int] = deque(maxlen=256)
        self._buffered: dict[Any, list[dict]] = {}
        self._closed_sids: deque[int] = deque(maxlen=_CLOSED_SID_MAX)
        self.recv_buf: deque[dict] = deque(maxlen=64)
        self._sleep = sleep
        self._max_attempts = max(1, int(max_attempts))

    # ---------- 连接

    @property
    def _abandoned(self) -> set[int]:
        """兼容旧内部名字：当前已关闭/放弃的 stream_id 集合（有界）。"""

        return set(self._closed_sids)

    @staticmethod
    def _ws_is_open(ws: Any) -> bool:
        """尽量确认 WSS 仍处于 OPEN；未知状态按可用处理（兼容简单 fake）。"""

        if ws is None:
            return False
        state = getattr(ws, "state", None)
        if state is not None:
            name = getattr(state, "name", None)
            if isinstance(name, str):
                return name.upper() == "OPEN"
            if isinstance(state, str):
                return state.strip().upper() in ("OPEN", "STATE.OPEN")
            value = getattr(state, "value", state)
            if isinstance(value, int) and not isinstance(value, bool):
                # websockets.protocol.State: CONNECTING=0, OPEN=1, CLOSING=2, CLOSED=3
                return value == 1
            if isinstance(value, str):
                return value.strip().upper() in ("OPEN", "STATE.OPEN")
            text = str(state).strip().upper()
            if text in ("0", "1", "2", "3"):
                return text == "1"
            if "CLOS" in text:
                return text.endswith("OPEN")
        opened = getattr(ws, "open", None)
        if isinstance(opened, bool):
            return opened
        closed = getattr(ws, "closed", None)
        if isinstance(closed, bool):
            return not closed
        return True

    def _mark_sid_closed(self, sid: int) -> None:
        if sid not in self._closed_sids:
            self._closed_sids.append(sid)
        self._buffered.pop(sid, None)

    async def _discard_connection(self, timeout: float | None = None) -> None:
        """丢弃当前 WSS/Noise 状态并尽力关闭旧 socket（坏连接也不久挂）。"""

        if timeout is None:
            timeout = _WS_CLOSE_TIMEOUT
        ws = self.ws
        self.ws = None
        self.noise = None
        self._asm.clear()
        self._buffered.clear()
        self._done_chunks.clear()
        if ws is not None:
            await _close_ws_quiet(ws, timeout=timeout)

    def url(self, token: str, notary: str) -> str:
        vm = self.gw["vmName"]
        q = (
            f"vm_id={urllib.parse.quote(vm)}"
            f"&auth_token={urllib.parse.quote(token)}"
            f"&notary_token={urllib.parse.quote(notary)}"
            f"&app_id={urllib.parse.quote(self.app_id)}"
            f"&app_version={self.app_version}"
            f"&request_id={uuid.uuid4()}"
        )
        return f"wss://hatch.metaaivm.com/v1/noise?{q}"

    async def _idle(self, seconds: float) -> None:
        if self._sleep is not None:
            res = self._sleep(seconds)
            if inspect.isawaitable(res):
                await res
        else:
            await asyncio.sleep(seconds)

    async def connect(self, timeout: float = 25.0) -> "Gateway":
        """建立 WSS 并完成 Noise_XX 握手（失败重试并唤醒 VM）。"""

        if self._ws_is_open(self.ws) and self.noise is not None:
            return self
        if self.ws is not None or self.noise is not None:
            # 残留的关闭/坏连接不能复用，先彻底丢弃。
            await self._discard_connection()
        vm = self.gw.get("vmName")
        if not vm:
            raise AuthError("gateway 引导数据缺少 vmName（cookie 可能失效，请重新登录）")
        _ensure_proto()  # crypto/proto 只在真正要握手时加载
        headers = {"Origin": BASE, "User-Agent": UA}
        last_error: Exception | None = None
        secrets_base = list(self.auth.secret_values()) if hasattr(self.auth, "secret_values") else []
        last_secrets: list[str] = list(secrets_base)
        for attempt in range(1, self._max_attempts + 1):
            if attempt > 1:
                try:
                    st = self.auth.wake(vm, retry=attempt - 1)
                    logger.info("[gateway] wake -> %s", st)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[gateway] wake failed: %s %s",
                        type(exc).__name__,
                        redact_text(str(exc), secrets_base)[:160],
                    )
                await self._idle(2.0 * (attempt - 1))
            token: str | None = None
            notary: str | None = None
            ws: Any | None = None
            try:
                token, notary = self.auth.token_pair(self.gw)
                uri = self.url(token, notary)
                ws = await _ws_connect(uri, headers, timeout)
                self.ws = ws
                self.noise = NoiseXXInitiator()
                nonce = os.urandom(32)
                # 客户端 nonce：protobuf 字段1 bytes（tag 0x0A, len 0x20）
                await ws.send(self.noise.message1(b"\x0a\x20" + nonce))
                m2 = await asyncio.wait_for(ws.recv(), timeout=timeout)
                if isinstance(m2, str):
                    raise ProtocolError("server sent text during handshake")
                self.noise.read_message2(m2)
                await ws.send(self.noise.message3())
                self.noise.split()
                logger.info("[gateway] connected (attempt %d)", attempt)
                return self
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if ws is not None:
                    await _close_ws_quiet(ws)
                self.ws = None
                self.noise = None
                secret_values = secrets_base + [token or "", notary or ""]
                last_secrets = secret_values
                status_code = getattr(exc, "status_code", None)
                if status_code is None:
                    status_code = getattr(getattr(exc, "response", None), "status_code", None)
                logger.warning(
                    "[gateway] connect attempt %d/%d failed: %s status=%s detail=%s",
                    attempt,
                    self._max_attempts,
                    type(exc).__name__,
                    status_code,
                    redact_text(str(exc), secret_values)[:160],
                )
        detail = redact_text(str(last_error), last_secrets)[:200]
        raise GatewayConnectError(
            f"无法连接 Muse gateway（{self._max_attempts} 次尝试均失败，"
            f"最后错误 {type(last_error).__name__}: {detail}）"
        ) from None

    # ---------- 分片

    def _pack(self, payload: bytes, chunk_id: int | None = None) -> list[bytes]:
        _ensure_proto()
        cid = chunk_id if chunk_id is not None else int.from_bytes(
            uuid.uuid4().bytes[:8], "big", signed=True
        )
        total = max(1, (len(payload) + FRAME_CHUNK_SIZE - 1) // FRAME_CHUNK_SIZE)
        frames: list[bytes] = []
        for idx in range(total):
            part = payload[idx * FRAME_CHUNK_SIZE:(idx + 1) * FRAME_CHUNK_SIZE] if payload else b""
            raw = pb.noise_frame(cid, idx, total, part)
            frames.append(self.noise.encrypt(raw))
        return frames

    def _unpack(self, frame: bytes) -> list[bytes]:
        """解密一帧并重组 Noise chunk。

        校验：分片总数/序号合法、同一 ``chunk_id`` 总数一致、同一重组过程中
        的重复分片、非 0 且已重组完成的 ``chunk_id`` 再次出现，以及缺片（由
        :meth:`_fail_incomplete` 在超时/断连时统一检查）都会抛
        :class:`ProtocolError`。注意实测服务端未分片消息会反复使用
        ``chunk_id=0``，所以只对非 0 的已完成 id 做跨消息重复检查。
        """

        _ensure_proto()
        if self.noise is None:
            raise ProtocolError("gateway 尚未完成 Noise 握手")
        try:
            raw = self.noise.decrypt(frame)
        except Exception as exc:  # noqa: BLE001
            raise ProtocolError("Noise 帧解密失败") from exc
        try:
            nf = pb.parse_noise_frame(raw)
            cid = int(nf["chunk_id"])
            idx = int(nf["chunk_index"])
            total = int(nf["total_chunks"])
            payload = nf["payload"]
        except Exception as exc:  # noqa: BLE001
            raise ProtocolError("Noise 帧解析失败") from exc
        if total < 1:
            raise ProtocolError(f"非法分片总数 total_chunks={total} (chunk_id={cid})")
        if idx < 0 or idx >= total:
            raise ProtocolError(f"非法分片序号 chunk_index={idx} total={total} (chunk_id={cid})")
        if cid != 0 and cid in self._done_chunks:
            raise ProtocolError(f"重复分片: 已完成的 chunk_id={cid} 再次出现")
        st = self._asm.get(cid)
        if st is None:
            st = {"total": total, "parts": {}}
            self._asm[cid] = st
        else:
            if st["total"] != total:
                raise ProtocolError(
                    f"分片总数不一致 chunk_id={cid}: 之前 {st['total']} 现在 {total}"
                )
            if idx in st["parts"]:
                raise ProtocolError(f"重复分片: chunk_id={cid} chunk_index={idx}")
        st["parts"][idx] = payload
        if len(st["parts"]) < st["total"]:
            return []
        missing = [i for i in range(st["total"]) if i not in st["parts"]]
        if missing:
            raise ProtocolError(f"分片缺失 chunk_id={cid}: missing={missing}")
        del self._asm[cid]
        if cid != 0:
            self._done_chunks.append(cid)
        return [b"".join(st["parts"][i] for i in range(st["total"]))]

    def missing_chunks(self) -> dict[int, list[int]]:
        """返回尚未收齐的 ``chunk_id -> 缺失序号列表``（调试/测试用）。"""

        out: dict[int, list[int]] = {}
        for cid, st in self._asm.items():
            missing = [i for i in range(st["total"]) if i not in st["parts"]]
            if missing:
                out[cid] = missing
        return out

    def _incomplete_message(self, context: str) -> str | None:
        missing = self.missing_chunks()
        if not missing:
            return None
        detail = "; ".join(
            f"chunk_id={cid} missing={idx}" for cid, idx in missing.items()
        )
        return f"{context}: 分片缺失（{detail}）"

    def _fail_incomplete(self, context: str) -> None:
        """若有未收齐的分片，清空并抛 :class:`ProtocolError`。"""

        message = self._incomplete_message(context)
        self._asm.clear()
        if message is not None:
            raise ProtocolError(message)

    # ---------- 响应帧

    @staticmethod
    def _finish_response(acc: dict[str, Any]) -> dict:
        return {
            "status": acc["status"],
            "headers": list(acc["headers"]),
            "body": b"".join(acc["chunks"]),
        }

    def _feed_response(self, acc: dict[str, Any], d: dict) -> dict | None:
        _ensure_proto()
        kind = d.get("kind")
        if kind == "response":
            try:
                r = pb.parse_application_response(d.get("payload", b""))
            except Exception as exc:  # noqa: BLE001
                raise ProtocolError("应用响应解析失败") from exc
            acc["status"] = r.get("status")
            acc["headers"] = list(r.get("headers") or [])
            if r.get("body"):
                acc["chunks"].append(r["body"])
            if r.get("end_body"):
                return self._finish_response(acc)
            return None
        if kind == "body_chunk":
            if acc["status"] is None:
                raise ProtocolError("收到 body_chunk 但还没有 response 帧")
            if d.get("data"):
                acc["chunks"].append(d["data"])
            if d.get("end_body"):
                return self._finish_response(acc)
            return None
        if kind == "reset":
            return {
                "status": -1,
                "headers": list(acc["headers"]),
                "body": b"".join(acc["chunks"]),
                "reset": d,
            }
        raise ProtocolError(f"未知 ServiceFrame kind: {kind!r}")

    def _route_stray(self, stream_id: Any, d: dict) -> None:
        """缓存非当前 stream 的响应，后续同 stream 请求会先消费；不静默丢弃。"""

        if stream_id in self._closed_sids:
            logger.debug("drop late response for closed/abandoned stream %s", stream_id)
            return
        if stream_id not in self._buffered and len(self._buffered) >= _BUFFERED_MAX_STREAMS:
            # 缓冲的 stream 键也有界：淘汰最早进入的未知 stream，避免被异常服务端撑爆。
            oldest = next(iter(self._buffered))
            self._buffered.pop(oldest, None)
        buf = self._buffered.setdefault(stream_id, [])
        if len(buf) < _BUFFERED_MAX_FRAMES:
            buf.append(d)
        self.recv_buf.append(d)
        logger.debug("buffered response for stream %s (kind=%s)", stream_id, d.get("kind"))

    # ---------- RPC

    async def request(
        self,
        service: str,
        verb: str,
        path: str,
        headers: list[tuple[str, str]] | None = None,
        body: bytes = b"",
        timeout: float = 60.0,
    ) -> dict:
        """发一个 Plexi RPC，返回 ``{status, headers, body}``。

        - ``timeout``（秒）内未收到完整响应：清掉未收齐的分片后抛出
          :class:`RpcTimeout`（其 ``partial["timeout"] is True``）；超时意味着
          连接状态不可信，会丢弃当前 ws/noise，下次需重新 ``await connect()``；
        - 分片错误/响应解析失败：抛 :class:`ProtocolError`；
        - 连接异常/任务取消：标记该 stream 放弃并丢弃坏连接（取消会原样
          re-raise ``asyncio.CancelledError``）；
        - 服务端 reset：返回 ``status=-1`` 且带 ``reset`` 字段（不是成功）。
        """

        if not self._ws_is_open(self.ws) or self.noise is None:
            if self.ws is not None or self.noise is not None:
                await self._discard_connection()
            raise GatewayError("gateway 未连接或连接已断开：请先 await connect() 重建")
        _ensure_proto()
        if isinstance(body, str):
            body = body.encode("utf-8")
        service_id = pb.SERVICE.get(service)
        if service_id is None:
            raise ValueError(f"未知 service: {service!r}")
        async with self._lock:
            if not self._ws_is_open(self.ws) or self.noise is None:
                raise GatewayError("gateway 已断开：请重新 await connect()")
            sid = self._stream
            self._stream += 1
            hdrs = [("content-type", "application/json")] + [
                (str(k), str(v)) for k, v in (headers or [])
            ]
            app = pb.application_request(verb, path, hdrs, body or b"", True)
            frame = pb.wrap_request(service_id, sid, app)
            try:
                for frag in self._pack(frame):
                    await self.ws.send(frag)
            except asyncio.CancelledError:
                self._mark_sid_closed(sid)
                self._asm.clear()
                await self._discard_connection()
                raise
            except Exception as exc:  # noqa: BLE001
                self._mark_sid_closed(sid)
                self._asm.clear()
                await self._discard_connection()
                raise GatewayError(f"发送请求失败: {type(exc).__name__}") from None
            acc: dict[str, Any] = {"status": None, "headers": [], "chunks": []}
            pending = self._buffered.pop(sid, [])
            loop = asyncio.get_running_loop()
            deadline = loop.time() + float(timeout)
            try:
                while True:
                    while pending:
                        result = self._feed_response(acc, pending.pop(0))
                        if result is not None:
                            self._mark_sid_closed(sid)
                            return result
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        raise asyncio.TimeoutError
                    ws = self.ws
                    if ws is None or not self._ws_is_open(ws):
                        raise ConnectionError("gateway websocket is not open")
                    msg = await asyncio.wait_for(ws.recv(), timeout=remaining)
                    if isinstance(msg, str):
                        continue
                    for payload in self._unpack(msg):
                        try:
                            d = pb.parse_service_response(payload)
                        except Exception as exc:  # noqa: BLE001
                            raise ProtocolError("ServiceResponse 解析失败") from exc
                        dsid = d.get("stream_id")
                        if dsid != sid:
                            self._route_stray(dsid, d)
                            continue
                        result = self._feed_response(acc, d)
                        if result is not None:
                            self._mark_sid_closed(sid)
                            return result
            except asyncio.CancelledError:
                self._mark_sid_closed(sid)
                self._asm.clear()
                await self._discard_connection()
                raise
            except asyncio.TimeoutError:
                partial = {
                    "status": acc["status"],
                    "headers": list(acc["headers"]),
                    "body": b"".join(acc["chunks"]),
                    "timeout": True,
                }
                incomplete = self._incomplete_message(
                    f"RPC 超时且分片不完整: {service} {verb} {path}"
                )
                self._mark_sid_closed(sid)
                self._asm.clear()
                await self._discard_connection()
                if incomplete is not None:
                    raise ProtocolError(incomplete) from None
                raise RpcTimeout(service, verb, path, timeout, partial=partial) from None
            except ProtocolError:
                self._mark_sid_closed(sid)
                self._asm.clear()
                raise
            except Exception as exc:  # noqa: BLE001 - websockets.ConnectionClosed 等
                partial = {
                    "status": acc["status"],
                    "headers": list(acc["headers"]),
                    "body": b"".join(acc["chunks"]),
                    "timeout": False,
                }
                incomplete = self._incomplete_message(
                    f"连接异常且分片缺失: {service} {verb} {path}"
                )
                self._mark_sid_closed(sid)
                self._asm.clear()
                await self._discard_connection()
                if incomplete is not None:
                    raise ProtocolError(incomplete) from None
                if isinstance(exc, WorkError):
                    raise
                raise GatewayError(
                    f"RPC 失败 {service} {verb} {path}: {type(exc).__name__}: "
                    f"{redact_text(str(exc))[:200]}"
                ) from None

    async def close(self) -> None:
        """关闭 WSS；幂等、有超时上限且不抛关闭异常（坏连接不会无限挂）。"""

        ws = self.ws
        self.ws = None
        self.noise = None
        self._asm.clear()
        self._done_chunks.clear()
        self._buffered.clear()
        self._closed_sids.clear()
        if ws is not None:
            await _close_ws_quiet(ws)

    async def __aenter__(self) -> "Gateway":
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        await self.close()
        return False


async def _close_ws_quiet(ws: Any, timeout: float | None = None) -> None:
    """尽力关闭 ws，最多等 ``timeout`` 秒；坏连接/关闭超时都不向外抛。"""

    if ws is None:
        return
    if timeout is None:
        timeout = _WS_CLOSE_TIMEOUT
    try:
        await asyncio.wait_for(ws.close(), timeout=timeout)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        logger.debug("gateway ws close failed or timed out", exc_info=False)


async def _ws_connect(uri: str, headers: dict[str, str], timeout: float) -> Any:
    """建立 WSS 连接；兼容 websockets 新旧的 header 参数名。"""

    import websockets

    kwargs: dict[str, Any] = {
        "open_timeout": timeout,
        "close_timeout": 5,
        "max_size": _WS_MAX_SIZE,
    }
    try:
        params = inspect.signature(websockets.connect).parameters
    except (TypeError, ValueError):
        params = {}
    if "additional_headers" in params or not params:
        return await websockets.connect(uri, additional_headers=headers, **kwargs)
    return await websockets.connect(uri, extra_headers=headers, **kwargs)


__all__ = [
    "AuthError",
    "Gateway",
    "GatewayConnectError",
    "GatewayError",
    "MuseAuth",
    "ProtocolError",
    "RemoteNotFound",
    "RpcTimeout",
    "WorkError",
    "cookie_fingerprint",
    "describe_local_state",
    "jwt_iat",
    "pb",
    "redact_text",
    "NoiseXXInitiator",
]
