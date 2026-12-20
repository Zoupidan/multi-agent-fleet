"""fleet.work 高层客户端：文件、对话、媒体、上传下载与统计。

所有网络操作都经 :class:`fleet.work.transport.Gateway`；本模块只负责组包、
响应归一化与对话轮询。推荐用异步上下文管理器::

    from fleet.work import WorkClient

    async with WorkClient(account="main") as client:
        info = await client.identity()
        data = await client.read_bytes("AGENTS.md")

测试注入：``WorkClient(gateway=fake_gateway)`` 可绕过真实 WSS；``poll_interval``
/ ``stable_observations`` / ``clock`` / ``sleep`` 用于让对话轮询在离线测试里
确定性收敛。默认使用 2 秒轮询、连续 2 次观测一致才判定收敛。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from fleet import config
from .transport import (
    AuthError,
    Gateway,
    GatewayError,
    MuseAuth,
    ProtocolError,
    RemoteNotFound,
    RpcTimeout,
    WorkError,
    redact_text,
)

logger = logging.getLogger("fleet.work.client")

FS_READ_CHUNK_SIZE = 2 * 1024 * 1024  # /fs/read 单页请求上限（循环翻页直到 eof）
# /fs/write 单块原始字节的安全默认值。请求里 data_base64 会把原始字节膨胀到 4/3，
# 再加 JSON/protobuf 封装；真机实测 1_572_864 原始字节（base64 后约 2 MiB）首块即
# HTTP 413 "Failed to buffer the request body: length limit exceeded"。
# 512 KiB（base64 后约 683 KiB）为服务端约 2 MiB 的请求体上限留出充足余量。
FS_WRITE_CHUNK_SIZE = 512 * 1024
SAFE_AGENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class WriteError(ProtocolError):
    """``write_bytes`` 某一块写入失败；远端可能留下不完整文件。

    属性（全部为本次调用的已确认状态）：

    - ``path``: 远端路径
    - ``bytes_written`` / ``written_bytes``: 失败前已成功写入的本次数据字节数
    - ``bytes_total`` / ``total_bytes``: 本次计划写入的总字节数
    - ``chunks_written``: 已成功写入的块数
    - ``chunks_total`` / ``total_chunks``: 本次计划的总块数
    - ``failed_chunk``: 失败块序号（从 1 开始）
    - ``status``: 失败块的 HTTP/应用状态码；RPC 超时/连接异常时为 ``None``
    - ``detail``: 失败响应摘要或异常描述（已脱敏）
    - ``mode``: ``overwrite`` / ``append`` / ``write``
    - ``remote_may_be_partial``: 恒为 ``True``——不能假定远端文件完整

    多块写入不做自动回滚（旧内容未知/可能很大）；调用方若需要恢复，请用事先
    保留的旧内容再次调用 :meth:`WorkClient.write_bytes` 或从备份恢复。
    """

    def __init__(
        self,
        message: str,
        *,
        path: str,
        bytes_written: int,
        chunks_written: int,
        bytes_total: int,
        chunks_total: int,
        failed_chunk: int,
        status: int | None = None,
        detail: str = "",
        mode: str = "overwrite",
    ) -> None:
        super().__init__(message)
        self.path = path
        self.bytes_written = bytes_written
        self.written_bytes = bytes_written
        self.bytes_total = bytes_total
        self.total_bytes = bytes_total
        self.chunks_written = chunks_written
        self.chunks_total = chunks_total
        self.total_chunks = chunks_total
        self.failed_chunk = failed_chunk
        self.status = status
        self.detail = detail
        self.mode = mode
        self.remote_may_be_partial = True


# ---------------------------------------------------------------- 纯函数 / 归一化


def _snippet(body: Any, limit: int = 240) -> str:
    if isinstance(body, (bytes, bytearray, memoryview)):
        text = bytes(body)[:limit].decode("utf-8", "replace")
    else:
        text = str(body)[:limit]
    return redact_text(text)


def _json_not_found_code(obj: Any) -> str | None:
    """只从结构化字段判定 not_found：``error.code`` / ``code``（含 result 内层）。"""

    if not isinstance(obj, dict):
        return None
    err = obj.get("error")
    if isinstance(err, dict) and err.get("code") == "not_found":
        return "not_found"
    if obj.get("code") == "not_found":
        return "not_found"
    inner = obj.get("result")
    if isinstance(inner, dict):
        ierr = inner.get("error")
        if isinstance(ierr, dict) and ierr.get("code") == "not_found":
            return "not_found"
    return None


def _error_detail(obj: dict, limit: int = 220) -> str:
    err = obj.get("error")
    if isinstance(err, dict):
        detail = err.get("message") or err.get("code") or ""
    else:
        detail = err or obj.get("message") or obj.get("code") or ""
    return _snippet(detail, limit)


def _normalize_user_text(text: str) -> str:
    """用户消息归属比较用的全文规范化（仅统一换行/Unicode NFC/首尾空白）。"""

    import unicodedata

    normalized = unicodedata.normalize("NFC", str(text))
    return normalized.replace("\r\n", "\n").replace("\r", "\n").strip()


def _has_message_id_field(entry: Any, item: Any) -> bool:
    return (isinstance(entry, dict) and "message_id" in entry) or (
        isinstance(item, dict) and "message_id" in item
    )


def _item_message_id(entry: Any, item: Any) -> str | None:
    for holder in (entry, item):
        if isinstance(holder, dict) and "message_id" in holder:
            value = holder.get("message_id")
            if value is not None:
                return str(value)
    return None


def _tool_call_key(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _seq(entry: Any) -> int:
    if not isinstance(entry, dict):
        return 0
    value = entry.get("seq")
    return int(value) if isinstance(value, (int, float)) else 0


def parse_session_items(raw: bytes | str) -> list[dict]:
    """解析 session jsonl，只保留 ``{"type": "item", ...}`` 行；坏行跳过。"""

    text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray, memoryview)) else str(raw)
    items: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(obj, dict) and obj.get("type") == "item" and isinstance(obj.get("item"), dict):
            items.append(obj)
    return items


def item_text(item: Any) -> str:
    """从 session item 取可见文本，兼容 ``message.text`` 与 ``message_parts.parts``。"""

    if not isinstance(item, dict):
        return ""
    text = item.get("text")
    if isinstance(text, str) and text:
        return text
    parts = item.get("parts")
    if isinstance(parts, list):
        pieces: list[str] = []
        for part in parts:
            if isinstance(part, str):
                pieces.append(part)
            elif isinstance(part, dict):
                value = part.get("text")
                if isinstance(value, str):
                    pieces.append(value)
                elif isinstance(part.get("content"), str) and str(part.get("type", "")).endswith("text"):
                    pieces.append(part["content"])
        if pieces:
            return "".join(pieces)
    content = item.get("content")
    if isinstance(content, str):
        return content
    return ""


def _assistant_text(item: dict) -> str:
    # 只取真正的可见文本；仅有 file_ref/image 等非文本 parts 视为空文本，不能算成功。
    return item_text(item)


def media_events(items: list[dict], min_seq: int = 0) -> list[dict]:
    """提取 ``media.*`` 函数调用及其输出，返回人类可读事件字典列表。"""

    calls: dict[Any, tuple[int, str, Any]] = {}
    out: list[dict] = []
    for entry in sorted(items, key=_seq):
        item = entry.get("item") if isinstance(entry, dict) else None
        if not isinstance(item, dict):
            continue
        seq = _seq(entry)
        if seq < min_seq:
            continue
        typ = item.get("type")
        if typ == "function_call" and str(item.get("name", "")).startswith("media."):
            calls[item.get("call_id")] = (seq, str(item.get("name")), item.get("arguments"))
        elif typ == "function_call_output" and item.get("call_id") in calls:
            call_seq, name, arguments = calls[item["call_id"]]
            out.append(
                {
                    "seq": call_seq,
                    "call_id": item.get("call_id"),
                    "name": name,
                    "arguments": arguments,
                    "success": item.get("success"),
                    "output": item.get("output"),
                }
            )
    return out


def expand_media(kind: str, target: str, instruction: str | None = None) -> str:
    """生成与旧 ``muse_ops.expand_media`` 等价的媒体中文指令。

    ``kind`` 支持 ``img``/``image``、``edit``、``video``。
    """

    if kind in ("img", "image"):
        desc = target.strip()
        return f"用 media.image_gen 生成一张图，不用问我确认：{desc}。生成完只告诉我成功还是失败和文件路径。"
    if kind == "edit":
        if instruction is None:
            raise ValueError("edit 需要 instruction")
        return (
            f"用 media.image_gen 编辑这张图：{target} 。只改这些：{instruction.strip()} 。其余全部保持不变。"
            "直接生成，不用问我确认。生成完只告诉我成功还是失败和文件路径。"
        )
    if kind == "video":
        desc = target.strip()
        return f"用 media.generate_video 生成一段视频，不用问我确认：{desc}。生成完只告诉我成功还是失败和文件路径。"
    raise ValueError(f"未知媒体类型: {kind!r}")


def session_rel_path(agent_id: str) -> str:
    """由主聊天 agent id 构造 session jsonl 相对路径（校验防路径穿越）。"""

    aid = str(agent_id).strip()
    if not aid or aid in (".", "..") or not SAFE_AGENT_ID_RE.match(aid):
        raise ProtocolError(f"非法主聊天 agent id: {agent_id!r}")
    return f"agents/agent-{aid}/sessions/{aid}.jsonl"


# ---------------------------------------------------------------- WorkClient


class WorkClient:
    """Muse VM 工作接口（文件 / 对话 / 媒体 / 上传下载 / 统计）。

    参数：
        account: 账号名，默认 ``main``。
        state_dir: 状态根目录；默认由 :func:`fleet.config.state_dir` 解析。
        cookie_file: 显式 cookie 文件；默认按账号由 config 解析。
        gateway: 已构造的 gateway（测试注入）；提供 ``async connect/close/request``。
        gateway_factory: 可选延迟构造 gateway 的工厂；优先级低于 ``gateway``。
        auth: 可选已构造的 :class:`MuseAuth`。
        poll_interval: ``say`` 轮询 session 的间隔秒数（默认 2.0）。
        stable_observations: 连续多少次观测签名完全一致才判定回复收敛（默认 2）。
        clock: 单调时钟函数（默认 ``time.monotonic``），测试可注入。
        sleep: 异步 sleep 函数（默认 ``asyncio.sleep``），测试可注入。
    """

    def __init__(
        self,
        account: str | None = "main",
        state_dir: Path | str | None = None,
        cookie_file: Path | str | None = None,
        *,
        gateway: Any | None = None,
        gateway_factory: Callable[[], Any] | None = None,
        auth: MuseAuth | None = None,
        poll_interval: float = 2.0,
        stable_observations: int = 2,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[Any]] | None = None,
    ) -> None:
        self.account = config.normalize_account(account)
        self.state_dir = Path(state_dir) if state_dir is not None else None
        self.cookie_file = Path(cookie_file) if cookie_file is not None else None
        self._gateway: Any | None = gateway
        self._owns_gateway = gateway is None
        self._gateway_factory = gateway_factory
        self._auth = auth
        self._poll_interval = max(0.0, float(poll_interval))
        self._stable_observations = max(1, int(stable_observations))
        self._clock: Callable[[], float] = clock or time.monotonic
        self._sleep: Callable[[float], Awaitable[Any]] = sleep or asyncio.sleep

    # ---------- 生命周期

    def _build_gateway(self) -> Any:
        if self._gateway_factory is not None:
            return self._gateway_factory()
        auth = self._auth
        if auth is None:
            auth = MuseAuth(self.account, cookie_file=self.cookie_file, state_dir=self.state_dir)
        return Gateway(auth)

    async def connect(self) -> "WorkClient":
        """连接 gateway（必要时先构造并 bootstrap）。失败不留下已打开 socket。"""

        if self._gateway is None:
            self._gateway = self._build_gateway()
        try:
            await self._gateway.connect()
        except Exception:
            if self._owns_gateway:
                try:
                    await self._gateway.close()
                except Exception:  # noqa: BLE001
                    pass
                self._gateway = None
            raise
        return self

    async def close(self) -> None:
        """关闭 gateway；幂等且不向上抛关闭异常。"""

        gw = self._gateway
        try:
            if gw is not None:
                await gw.close()
        except Exception:  # noqa: BLE001
            logger.debug("WorkClient close failed", exc_info=False)
        finally:
            if self._owns_gateway:
                self._gateway = None

    async def __aenter__(self) -> "WorkClient":
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        await self.close()
        return False

    # ---------- 底层 RPC 辅助

    async def _rpc(
        self,
        service: str,
        verb: str,
        path: str,
        *,
        payload: dict | None = None,
        body: bytes | None = None,
        timeout: float = 60.0,
    ) -> dict:
        gw = self._gateway
        if gw is None:
            raise GatewayError(
                "WorkClient 未连接：先 await client.connect()，或使用 async with WorkClient(...) as client"
            )
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            result = await gw.request(service, verb, path, headers=None, body=body or b"", timeout=timeout)
        except RpcTimeout:
            raise
        if not isinstance(result, dict):
            raise ProtocolError(f"{verb} {path}: gateway 返回了非字典结果")
        if result.get("timeout"):
            raise RpcTimeout(service, verb, path, timeout, partial=result)
        return result

    @staticmethod
    def _require_ok(result: dict, what: str, *, path: str | None = None) -> None:
        status = result.get("status")
        if status == 200:
            return
        body = result.get("body") or b""
        snippet = _snippet(body)
        code: str | None = None
        detail = snippet
        try:
            raw = body.encode("utf-8") if isinstance(body, str) else bytes(body)
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict):
                code = _json_not_found_code(parsed)
                detail = _error_detail(parsed) or snippet
        except Exception:  # noqa: BLE001 - 错误体不是 JSON 时保留文本摘要
            pass
        if status in (404, 410):
            raise RemoteNotFound(
                f"{what}: HTTP {status}: {detail}",
                status=status,
                path=path,
                code=code or "not_found",
            )
        if code == "not_found":
            raise RemoteNotFound(
                f"{what}: HTTP {status} error.code=not_found: {detail}",
                status=status,
                path=path,
                code=code,
            )
        raise ProtocolError(f"{what}: HTTP {status}: {snippet}")

    def _parse_json(self, result: dict, what: str, *, path: str | None = None) -> dict:
        body = result.get("body") or b""
        if isinstance(body, str):
            raw = body.encode("utf-8")
        elif isinstance(body, (bytes, bytearray, memoryview)):
            raw = bytes(body)
        else:
            raise ProtocolError(f"{what}: 响应体类型非法: {type(body).__name__}")
        if not raw:
            raise ProtocolError(f"{what}: 空响应体")
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            raise ProtocolError(f"{what}: 响应不是合法 JSON: {_snippet(raw, 120)}") from None
        if not isinstance(obj, dict):
            raise ProtocolError(f"{what}: 响应 JSON 不是对象")
        code = _json_not_found_code(obj)
        if code == "not_found":
            detail = _error_detail(obj)
            raise RemoteNotFound(
                f"{what}: error.code=not_found: {detail}",
                status=result.get("status"),
                path=path,
                code=code,
            )
        if obj.get("ok") is False:
            detail = _error_detail(obj)
            raise ProtocolError(f"{what}: ok=false {detail}")
        return obj

    @staticmethod
    def _extract_result(obj: dict, what: str) -> dict:
        result = obj.get("result")
        if isinstance(result, dict):
            return result
        raise ProtocolError(f"{what}: 响应缺少 result 对象（keys={sorted(obj.keys())[:8]}）")

    # ---------- FS

    async def read_bytes(self, path: str) -> bytes:
        """按 offset 循环分页读取完整文件；校验每页 offset/len/eof，绝不静默截断。"""

        parts: list[bytes] = []
        offset = 0
        while True:
            result = await self._rpc(
                "daemon",
                "POST",
                "/fs/read",
                payload={"path": path, "offset": offset, "len": FS_READ_CHUNK_SIZE},
                timeout=90.0,
            )
            what = f"fs.read {path} @{offset}"
            self._require_ok(result, what, path=path)
            obj = self._parse_json(result, what, path=path)
            res = self._extract_result(obj, what)
            if "len" not in res:
                raise ProtocolError(f"{what}: 响应缺少 len 字段")
            if "offset" not in res:
                raise ProtocolError(f"{what}: 响应缺少 offset 字段")
            raw_b64 = res.get("data_base64") or ""
            if not isinstance(raw_b64, str):
                raise ProtocolError(f"{what}: data_base64 不是字符串")
            try:
                chunk = base64.b64decode(raw_b64, validate=True) if raw_b64 else b""
            except Exception as exc:  # noqa: BLE001
                raise ProtocolError(f"{what}: data_base64 解码失败") from exc
            try:
                declared_len = int(res["len"])
            except Exception:  # noqa: BLE001
                raise ProtocolError(f"{what}: len 字段非法: {res.get('len')!r}") from None
            if declared_len != len(chunk):
                raise ProtocolError(
                    f"{what}: len 字段={declared_len} 与实际解码字节数 {len(chunk)} 不一致"
                )
            try:
                declared_offset = int(res["offset"])
            except Exception:  # noqa: BLE001
                raise ProtocolError(f"{what}: offset 字段非法: {res.get('offset')!r}") from None
            if declared_offset != offset:
                raise ProtocolError(
                    f"{what}: 响应 offset={declared_offset} 与请求 offset={offset} 不一致"
                )
            if not isinstance(res.get("eof"), bool):
                raise ProtocolError(f"{what}: 响应缺少布尔 eof 字段")
            eof = res["eof"]
            if not chunk:
                if eof:
                    break
                raise ProtocolError(f"{what}: 返回空数据但 eof=false（无法继续分页）")
            parts.append(chunk)
            offset += len(chunk)
            if eof:
                break
        return b"".join(parts)

    async def read_text(self, path: str) -> str:
        """读取 UTF-8 文本文件（完整分页）。"""

        return (await self.read_bytes(path)).decode("utf-8")

    async def stat(self, path: str) -> dict:
        """返回 ``/fs/stat`` 的 result 字段（兼容包装/顶层两种形状）。"""

        result = await self._rpc("daemon", "POST", "/fs/stat", payload={"path": path}, timeout=60.0)
        what = f"fs.stat {path}"
        self._require_ok(result, what, path=path)
        obj = self._parse_json(result, what, path=path)
        inner = obj.get("result")
        if isinstance(inner, dict):
            return inner
        if inner is None and "result" in obj:
            raise ProtocolError(f"{what}: 响应 result 为空（不是结构化的 not_found 状态）")
        if isinstance(obj, list):
            raise ProtocolError(f"{what}: result 不是对象")
        # 少数实现直接把 stat 字段放顶层；去掉通用的 ok/result 包装。
        fallback = {k: v for k, v in obj.items() if k not in ("ok", "result")}
        if fallback:
            return fallback
        raise ProtocolError(f"{what}: 响应缺少 result 对象")

    async def list_dir(self, path: str) -> list[dict]:
        """返回 ``/fs/list`` 的 entries（实测为顶层 ``{path, entries}``）。"""

        result = await self._rpc("daemon", "POST", "/fs/list", payload={"path": path}, timeout=60.0)
        what = f"fs.list {path}"
        self._require_ok(result, what, path=path)
        obj = self._parse_json(result, what, path=path)
        entries: Any = obj.get("entries")
        if entries is None and isinstance(obj.get("result"), dict):
            entries = obj["result"].get("entries")
        if entries is None and isinstance(obj.get("result"), list):
            entries = obj["result"]
        if not isinstance(entries, list):
            raise ProtocolError(f"{what}: 响应缺少 entries 列表")
        return [e for e in entries if isinstance(e, dict)]

    async def exists(self, path: str) -> bool:
        """路径是否存在：捕获 :class:`RemoteNotFound` 返回 False，其它错误照抛。"""

        try:
            info = await self.stat(path)
        except RemoteNotFound:
            return False
        if isinstance(info, dict):
            if info.get("exists") is False:
                return False
            kind = str(info.get("kind") or info.get("type") or "").strip().lower()
            if kind in ("missing", "not_found"):
                return False
        return True

    async def write_bytes(
        self,
        path: str,
        data: bytes,
        *,
        overwrite: bool = True,
        append: bool = False,
        create_parent: bool = True,
        chunk_size: int = FS_WRITE_CHUNK_SIZE,
    ) -> dict:
        """分块写入 VM 文件。

        - 默认 ``overwrite=True``：首块 ``overwrite=True, append=False, offset=0``，
          其余块 ``overwrite=False, append=True``，offset 逐块累进；
        - ``append=True``：所有块直接 ``overwrite=False, append=True``；
        - 空文件也会写一次（``data_base64=""``）；
        - 返回最后响应摘要 + 本次写入总字节数/块数（只有全部块成功才返回）；
        - 任何块失败抛 :class:`WriteError`（``ProtocolError`` 子类），不会把
          半截写入报告为成功。

        块大小：``/fs/write`` 的 JSON 请求体里 ``data_base64`` 会把原始字节膨胀为
        4/3。真机实测原始 ``1_572_864`` 字节（base64 后约 2 MiB，再加 JSON/protobuf
        封装）首块即 HTTP 413 ``Failed to buffer the request body: length limit
        exceeded``。默认 :data:`FS_WRITE_CHUNK_SIZE` = 512 KiB（base64 后约
        683 KiB）是服务端请求体上限的保守值；调用方不要传入接近 1.5 MiB 的
        ``chunk_size``，除非确认目标服务端上限允许。

        失败后的远端状态（不做自动回滚）：

        - ``overwrite`` 模式：首块 ``overwrite=True`` 一旦成功，旧文件被覆盖的
          前缀就已丢失；第 N 块失败时远端可能留下“前 N-1 块”的不完整文件，
          或包含失败块的部分残留。旧内容未知且可能很大，本函数不自动备份/
          回滚；请用完整数据重试覆盖，或用事先保留的旧内容调用
          ``write_bytes(path, old_bytes)`` 回写恢复。
        - ``append`` 模式：已成功追加的块不会被撤销，远端可能变成“原文件 +
          部分追加数据”；请从备份恢复或按完整内容重写。
        - 首块即失败（``chunks_written == 0``）：若服务端在应用写入前拒绝
          （如网关 413），远端可能完全未改动；但也可能已被部分写入/截断，
          客户端无法保证，请回读核对后再重试。

        失败异常会携带 ``path``、``bytes_written``（已确认写入字节）、
        ``chunks_written``、``bytes_total``、``chunks_total``、``failed_chunk``、
        ``status`` 与 ``remote_may_be_partial=True``，消息中也明确写出“远端可能
        留下不完整文件”及恢复建议。
        """

        if isinstance(data, str):
            raise TypeError("write_bytes 需要 bytes，不是 str")
        try:
            raw = bytes(data)
        except Exception as exc:  # noqa: BLE001
            raise TypeError("write_bytes 需要 bytes-like 对象") from exc
        try:
            size = int(chunk_size)
        except Exception:  # noqa: BLE001
            raise ValueError("chunk_size 必须是正整数") from None
        if size <= 0:
            raise ValueError("chunk_size 必须是正整数")

        if append:
            mode = "append"
            first_overwrite, first_append, rest_append = False, True, True
        elif overwrite:
            mode = "overwrite"
            first_overwrite, first_append, rest_append = True, False, True
        else:
            mode = "write"
            first_overwrite, first_append, rest_append = False, False, False

        total = len(raw)
        chunk_count = max(1, (total + size - 1) // size)
        last_result: dict | None = None
        last_obj: dict | None = None
        chunks_written = 0
        bytes_confirmed = 0

        def fail(status: int | None, detail: str, cause: BaseException | None = None) -> None:
            failed_chunk = index + 1
            status_text = f"HTTP {status}" if status is not None else "无 HTTP 状态（超时/连接异常）"
            head = (
                f"fs.write 写入失败: path={path}; 第 {failed_chunk}/{chunk_count} 块失败"
                f"（{status_text}）"
            )
            if detail:
                head += f": {detail}"
            state = (
                f"已成功写入 {chunks_written}/{chunk_count} 块"
                f"（本次确认 {bytes_confirmed}/{total} 字节）"
            )
            if chunks_written == 0:
                advice = (
                    "失败发生在首块确认前：远端可能完全未改动，也可能已被首块部分写入/截断，"
                    "不能假定原文件仍完整；请先回读/核对 path，再决定用完整数据重试或从备份恢复。"
                )
            elif mode == "overwrite":
                advice = (
                    "覆盖模式首块 overwrite=True 已执行，旧文件被覆盖的前缀已不可恢复；"
                    "请用完整数据重新调用 write_bytes(path, data) 整体覆盖，"
                    "若旧内容重要请用事先保留的旧内容 write_bytes(path, old_bytes) 回写恢复。"
                )
            elif mode == "append":
                advice = (
                    "追加模式已成功追加的数据不会自动撤销；远端可能留下原文件加上已追加字节"
                    "（以及失败块可能的残留），需要从备份恢复或按完整内容重写。"
                )
            else:
                advice = (
                    "远端可能留下不完整文件；请用完整数据重试，若旧内容重要请用事先保留的"
                    "旧内容 write_bytes(path, old_bytes) 回写恢复。"
                )
            message = (
                f"{head}；{state}；远端可能留下不完整文件"
                f"（remote_may_be_partial=True，path={path}，"
                f"已写块={chunks_written}/{chunk_count}，"
                f"已写字节={bytes_confirmed}/{total}）。{advice}"
            )
            raise WriteError(
                message,
                path=path,
                bytes_written=bytes_confirmed,
                chunks_written=chunks_written,
                bytes_total=total,
                chunks_total=chunk_count,
                failed_chunk=failed_chunk,
                status=status,
                detail=detail,
                mode=mode,
            ) from cause

        for index in range(chunk_count):
            start = index * size
            part = raw[start:start + size] if total else b""
            if index == 0:
                chunk_overwrite, chunk_append = first_overwrite, first_append
            else:
                chunk_overwrite, chunk_append = False, rest_append
            payload = {
                "path": path,
                "offset": start,
                "overwrite": chunk_overwrite,
                "append": chunk_append,
                "create_parent": bool(create_parent),
                "data_base64": base64.b64encode(part).decode("ascii"),
            }
            try:
                result = await self._rpc("daemon", "POST", "/fs/write", payload=payload, timeout=120.0)
            except Exception as exc:  # noqa: BLE001 - RpcTimeout/GatewayError 等统一带状态抛出
                detail = redact_text(f"{type(exc).__name__}: {exc}")[:200]
                fail(getattr(exc, "status", None), detail, cause=exc)
            status = result.get("status")
            if status != 200:
                fail(status, _snippet(result.get("body", b""), 220))
            body_obj: dict | None = None
            raw_body = result.get("body") or b""
            if raw_body:
                try:
                    parsed = json.loads(
                        raw_body.decode("utf-8") if isinstance(raw_body, (bytes, bytearray, memoryview)) else str(raw_body)
                    )
                    if isinstance(parsed, dict):
                        if parsed.get("ok") is False:
                            fail(status, f"ok=false {_snippet(parsed.get('error') or '', 160)}")
                        body_obj = parsed
                except WriteError:
                    raise
                except Exception:  # noqa: BLE001
                    body_obj = None
            # 只有走完上面的校验才把这一块计入“已确认写入”。
            chunks_written += 1
            bytes_confirmed += len(part)
            last_obj = body_obj
            if isinstance(body_obj, dict):
                inner = body_obj.get("result")
                last_result = inner if isinstance(inner, dict) else body_obj
            else:
                last_result = None
        return {
            "ok": True,
            "path": path,
            "bytes_written": total,
            "chunks": chunk_count,
            "chunks_written": chunks_written,
            "mode": mode,
            "status": result.get("status"),
            "headers": result.get("headers", []),
            "result": last_result,
            "response": last_obj,
        }

    # ---------- 身份 / 审批

    async def identity(self) -> dict:
        """GET /identity，返回 result 字典。"""

        result = await self._rpc("daemon", "GET", "/identity", timeout=30.0)
        what = "identity"
        self._require_ok(result, what, path="/identity")
        obj = self._parse_json(result, what, path="/identity")
        inner = obj.get("result")
        if isinstance(inner, dict):
            return inner
        fallback = {k: v for k, v in obj.items() if k != "ok"}
        if fallback:
            return fallback
        raise ProtocolError("identity: 响应缺少 result 对象")

    async def pending_approvals(self) -> list[dict]:
        """GET /approvals（sentinel），返回 pending 列表。"""

        result = await self._rpc("sentinel", "GET", "/approvals", timeout=30.0)
        what = "approvals"
        self._require_ok(result, what, path="/approvals")
        obj = self._parse_json(result, what, path="/approvals")
        inner = obj.get("result")
        if isinstance(inner, list):
            return [a for a in inner if isinstance(a, dict)]
        if not isinstance(inner, dict):
            raise ProtocolError("approvals: 响应缺少 result 对象")
        pending = inner.get("pending")
        if not pending:
            pending = inner.get("pending_approvals")
        if pending is None:
            return []
        if not isinstance(pending, list):
            raise ProtocolError("approvals: pending 不是列表")
        return [a for a in pending if isinstance(a, dict)]

    # ---------- 对话

    async def resolve_main_agent(self) -> str:
        """从 ``/chat/history`` 最近 assistant 事件解析主聊天 agent id。

        优先 ``parent_agent_id``，其次事件里的 ``agent_id``；解析失败抛可操作的
        :class:`ProtocolError`，绝不回退到写死的账号 UUID。
        """

        result = await self._rpc("daemon", "GET", "/chat/history", timeout=60.0)
        what = "chat.history"
        self._require_ok(result, what, path="/chat/history")
        obj = self._parse_json(result, what, path="/chat/history")
        inner = obj.get("result")
        if not isinstance(inner, dict) or not isinstance(inner.get("chat_events"), list):
            raise ProtocolError(
                "无法动态解析主聊天 agent id：/chat/history 响应缺少 result.chat_events（请检查登录态或接口变化）"
            )
        events = [e for e in inner["chat_events"] if isinstance(e, dict)]
        assistant_events = [
            e for e in events
            if e.get("event_name") == "message.assistant"
            or (e.get("role") == "assistant" and str(e.get("event_name", "")).startswith("message."))
        ]
        if not assistant_events:
            assistant_events = [e for e in events if e.get("role") == "assistant"]
        indexed = list(enumerate(assistant_events))

        def sort_key(pair: tuple[int, dict]) -> tuple[Any, Any, int]:
            idx, ev = pair
            seq = ev.get("seq")
            occurred = ev.get("occurred_at_ms") or 0
            return (
                seq if isinstance(seq, (int, float)) else -1,
                occurred if isinstance(occurred, (int, float)) else 0,
                idx,
            )

        for _idx, ev in sorted(indexed, key=sort_key, reverse=True):
            for field in ("parent_agent_id", "agent_id"):
                value = ev.get(field)
                if not isinstance(value, str):
                    continue
                aid = value.strip()
                if aid and aid not in (".", "..") and SAFE_AGENT_ID_RE.match(aid):
                    return aid
        raise ProtocolError(
            "无法动态解析主聊天 agent id：/chat/history 的 chat_events 中没有带合法 "
            "parent_agent_id/agent_id 的 assistant 事件。请确认登录账号正确、先产生过对话，"
            "或检查 /chat/history 返回是否变化（不会回退到写死的账号 UUID）。"
        )

    async def fetch_session_items(self, agent_id: str) -> list[dict]:
        """读取并解析指定主聊天 agent 的 session jsonl items。"""

        path = session_rel_path(agent_id)
        try:
            raw = await self.read_bytes(path)
        except RemoteNotFound:
            raise
        except ProtocolError as exc:
            raise ProtocolError(
                f"读取主聊天会话失败 {path}: {exc}（请确认 /chat/history 解析出的 agent id 与账号匹配）"
            ) from None
        return parse_session_items(raw)

    async def chat_send(self, text: str) -> dict:
        """POST /chat/stream 发送一条消息，返回归一化后的发送响应。"""

        if not isinstance(text, str) or not text.strip():
            raise ValueError("say/send 文本不能为空")
        body = json.dumps({"message": text}, ensure_ascii=False).encode("utf-8")
        result = await self._rpc("daemon", "POST", "/chat/stream", body=body, timeout=90.0)
        what = "chat.stream"
        self._require_ok(result, what, path="/chat/stream")
        obj = self._parse_json(result, what, path="/chat/stream")
        sent: dict = dict(obj)
        inner = obj.get("result")
        if isinstance(inner, dict):
            sent = {**obj, **inner}
        msg_id = sent.get("message_id")
        if not msg_id and isinstance(inner, dict):
            msg_id = inner.get("message_id")
        if msg_id and not sent.get("message_id"):
            sent["message_id"] = msg_id
        sent.setdefault("sent_at_ms", int(time.time() * 1000))
        return sent

    @staticmethod
    def _matches_user(
        entry: dict,
        item: dict,
        text: str,
        message_id: str | None,
        session_uses_message_id: bool,
    ) -> bool:
        """判定 user item 是否属于本次发送。

        会话使用 ``message_id`` 字段时只认精确 ID；不使用该字段时才比较全文
        规范化后的完整相等（不做前缀/子串匹配）。
        """

        if session_uses_message_id:
            if message_id is None:
                return False
            return _item_message_id(entry, item) == str(message_id)
        return _normalize_user_text(item_text(item)) == _normalize_user_text(text)

    def _say_result(
        self,
        *,
        ok: bool,
        timed_out: bool,
        text: str | None,
        sent: dict | None,
        message_id: str | None,
        agent_id: str,
        session_path: str,
        user_seq: int | None,
        assistant_items: list[dict],
        items: list[dict],
        pending_tool_calls: Any = None,
        has_partial_text: bool = False,
        error: str | None = None,
    ) -> dict:
        result: dict[str, Any] = {
            "ok": bool(ok),
            "timed_out": bool(timed_out),
            "text": text,
            "sent": sent,
            "message_id": message_id,
            "agent_id": agent_id,
            "session_path": session_path,
            "user_seq": user_seq,
            "assistant_seqs": [_seq(o) for o in assistant_items],
            "assistant_items": assistant_items,
            "items": items,
            "media": media_events(items, (user_seq + 1) if user_seq is not None else 0),
            "pending_tool_calls": sorted(str(c) for c in (pending_tool_calls or [])),
            "has_partial_text": bool(has_partial_text),
        }
        if error:
            result["error"] = error
        return result

    async def send_and_collect(self, text: str, timeout: float = 300.0) -> dict:
        """发送消息并轮询主聊天 session jsonl，等待本条消息后的 assistant 回复收敛。

        返回字典字段：``ok``、``timed_out``、``text``、``sent``、``message_id``、
        ``agent_id``、``session_path``、``user_seq``、``assistant_seqs``、
        ``assistant_items``、``items``、``media``、``pending_tool_calls``。
        超时时 ``ok=False`` 且 ``timed_out=True``（可能带已收到的部分 ``text``），
        不会伪装成功。

        收敛条件（缺一不可）：

        - 找到本次 user 消息：若 ``chat_send`` 返回 ``message_id`` 且 session
          item 使用 ``message_id`` 字段，只认精确 ID（不回退文本）；否则只接受
          ``seq > 发送前最大 seq`` 且文本规范化后**完整相等**的 user item。
          多个相同消息无法区分时选最新的一个。
        - 当前回合只到下一个独立 user item 之前；其后的 assistant/tool item
          不并入。
        - 回合内有非空 assistant 文本（空白文本不算成功）。
        - 回合内所有 ``function_call`` 的 call_id 都已由 ``function_call_output``
          闭合；存在未闭合工具调用时不会收敛，即使等待跨过多个轮询周期。
        - 只接受该回合**最后一个工具活动（function_call 或
          function_call_output）之后**出现的非空 assistant 文本；工具事件会让
          之前的 assistant 文本作废（清空候选并重置稳定计数）。thinking /
          developer 等非工具项不影响候选与稳定性。若只有被作废的中间文本，
          超时返回 ``ok=False, timed_out=True, text=None, has_partial_text=True``，
          不会把中间文本伪装成最终答案。
        - 连续 ``stable_observations`` 次观测到完全相同的回合状态。
        """

        if not isinstance(text, str) or not text.strip():
            raise ValueError("say 文本不能为空")
        timeout = float(timeout)
        agent_id = await self.resolve_main_agent()
        session_path = session_rel_path(agent_id)
        before = await self.fetch_session_items(agent_id)
        last_seq = max((_seq(o) for o in before), default=0)
        sent = await self.chat_send(text)
        message_id = sent.get("message_id") if isinstance(sent, dict) else None
        if message_id is not None:
            message_id = str(message_id)
        deadline = self._clock() + max(0.0, timeout)
        last_sig: Any = None
        stable = 0
        last_text: str | None = None
        user_seq: int | None = None
        last_items: list[dict] = []
        last_asst: list[dict] = []
        last_has_text = False
        pending_calls: set[str] = set()

        while True:
            items = await self.fetch_session_items(agent_id)
            new_items = [o for o in items if _seq(o) > last_seq]
            if user_seq is None:
                user_candidates = [
                    entry for entry in new_items
                    if isinstance(entry.get("item"), dict)
                    and entry["item"].get("type") in ("message", "message_parts")
                    and entry["item"].get("role") == "user"
                ]
                if user_candidates:
                    session_uses_message_id = message_id is not None and any(
                        _has_message_id_field(entry, entry.get("item") or {})
                        for entry in new_items
                    )
                    matches = [
                        entry for entry in user_candidates
                        if self._matches_user(
                            entry,
                            entry["item"],
                            text,
                            message_id,
                            session_uses_message_id,
                        )
                    ]
                    if matches:
                        # 多个相同文本/相同 ID 的消息无法区分时取最新的一条。
                        user_seq = max(_seq(entry) for entry in matches)
                if user_seq is None:
                    last_items = new_items
            if user_seq is not None:
                later_user_seqs = [
                    _seq(entry) for entry in new_items
                    if _seq(entry) > user_seq
                    and isinstance(entry.get("item"), dict)
                    and entry["item"].get("type") in ("message", "message_parts")
                    and entry["item"].get("role") == "user"
                ]
                boundary = min(later_user_seqs) if later_user_seqs else None
                # 当前回合范围：user_seq 之后、下一个独立 user item 之前。
                turn_items = [
                    entry for entry in new_items
                    if _seq(entry) > user_seq and (boundary is None or _seq(entry) < boundary)
                ]
                asst_items = [
                    o for o in turn_items
                    if isinstance(o.get("item"), dict)
                    and o["item"].get("type") in ("message", "message_parts")
                    and o["item"].get("role") == "assistant"
                ]
                call_ids: set[str] = set()
                output_ids: set[str] = set()
                last_tool_seq: int | None = None
                for entry in turn_items:
                    item = entry.get("item")
                    if not isinstance(item, dict):
                        continue
                    typ = item.get("type")
                    is_tool_event = typ in (
                        "function_call",
                        "function_call_output",
                        "tool_call",
                        "tool_result",
                    ) or (isinstance(typ, str) and typ.startswith("tool_"))
                    if is_tool_event:
                        seq = _seq(entry)
                        last_tool_seq = seq if last_tool_seq is None else max(last_tool_seq, seq)
                    cid_raw = item.get("call_id")
                    if cid_raw is None and isinstance(entry, dict):
                        cid_raw = entry.get("call_id")
                    cid = _tool_call_key(cid_raw)
                    if typ == "function_call" and cid is not None:
                        call_ids.add(cid)
                    elif typ == "function_call_output" and cid is not None:
                        output_ids.add(cid)
                pending_calls = call_ids - output_ids
                last_items = turn_items
                last_asst = asst_items
                texts = [_assistant_text(o["item"]) for o in asst_items]
                nonempty_texts = [t for t in texts if t.strip()]
                last_has_text = bool(nonempty_texts)
                # 只保留最后一个工具活动之后出现的非空 assistant 文本；之前的
                # 中间文本全部作废（思考/developer 等非工具项不会刷新此位置）。
                valid_entries = [
                    (o, _assistant_text(o["item"]))
                    for o in asst_items
                    if (last_tool_seq is None or _seq(o) > last_tool_seq)
                    and _assistant_text(o["item"]).strip()
                ]
                valid_texts = [t for _o, t in valid_entries]
                last_text = "\n".join(valid_texts) if valid_texts else None
                if valid_texts and not pending_calls:
                    # 签名只包含会改变“最终答案”语义的状态；thinking/developer
                    # 等非工具项的到达不重置稳定性，也不影响已有有效候选。
                    sig = (
                        user_seq,
                        boundary,
                        last_tool_seq,
                        tuple((_seq(o), t) for o, t in valid_entries),
                    )
                    if sig == last_sig:
                        stable += 1
                    else:
                        last_sig = sig
                        stable = 1
                    if stable >= self._stable_observations:
                        return self._say_result(
                            ok=True,
                            timed_out=False,
                            text=last_text,
                            sent=sent,
                            message_id=message_id,
                            agent_id=agent_id,
                            session_path=session_path,
                            user_seq=user_seq,
                            assistant_items=asst_items,
                            items=turn_items,
                            pending_tool_calls=[],
                            has_partial_text=bool(nonempty_texts) and len(valid_texts) < len(nonempty_texts),
                        )
                else:
                    # 空 assistant 文本或存在未闭合工具调用：不能稳定成功。
                    last_sig = None
                    stable = 0
            now = self._clock()
            if now >= deadline:
                break
            sleep_for = min(self._poll_interval, max(0.0, deadline - now))
            await self._sleep(sleep_for)
        return self._say_result(
            ok=False,
            timed_out=True,
            text=last_text,
            sent=sent,
            message_id=message_id,
            agent_id=agent_id,
            session_path=session_path,
            user_seq=user_seq,
            assistant_items=last_asst,
            items=last_items,
            pending_tool_calls=pending_calls,
            has_partial_text=last_has_text,
            error=(
                "等待 assistant 回复收敛超时"
                + (
                    f"（存在未闭合工具调用: {', '.join(sorted(pending_calls))}）"
                    if pending_calls
                    else ""
                )
            ),
        )

    async def say(self, text: str, timeout: float = 300.0) -> dict:
        """``send_and_collect`` 的别名：发一条消息并等待最终回复。"""

        return await self.send_and_collect(text, timeout=timeout)

    # ---------- 媒体

    async def image(self, prompt: str, timeout: float = 300.0) -> dict:
        """让 VM 用 ``media.image_gen`` 生成图片（经 say 发送中文指令）。"""

        return await self.say(expand_media("image", prompt), timeout=timeout)

    async def edit_image(self, vm_path: str, instruction: str, timeout: float = 300.0) -> dict:
        """让 VM 用 ``media.image_gen`` 编辑指定图片。"""

        return await self.say(expand_media("edit", vm_path, instruction), timeout=timeout)

    async def video(self, prompt: str, timeout: float = 300.0) -> dict:
        """让 VM 用 ``media.generate_video`` 生成视频。"""

        return await self.say(expand_media("video", prompt), timeout=timeout)

    # ---------- 上传 / 下载 / 统计

    async def upload(self, local_path: str | Path, vm_path: str) -> dict:
        """读取本地文件并写入 VM（默认用安全的 :data:`FS_WRITE_CHUNK_SIZE` 分块）。

        本地源文件只读，不会被修改或截断；写入失败时抛 :class:`WriteError`
        （携带远端已写块数/字节数），此时远端可能残留不完整文件，但本地源
        文件保持原样。
        """

        raw = Path(local_path).read_bytes()
        result = await self.write_bytes(vm_path, raw)
        out = dict(result)
        out["local_path"] = str(local_path)
        out["vm_path"] = vm_path
        return out

    async def download(self, vm_path: str, local_path: str | Path) -> dict:
        """从 VM 完整读取文件并原子写入本地路径（先写临时文件再 replace）。

        读取或本地写入失败时清理临时文件，目标路径不会留下半截内容（旧文件
        保持原样，或目标不存在）。
        """

        raw = await self.read_bytes(vm_path)
        target = Path(local_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=str(target.parent), prefix=f".{target.name}.", suffix=".part", delete=False
            ) as fh:
                tmp_name = fh.name
                fh.write(raw)
            os.replace(tmp_name, target)
            tmp_name = None
        finally:
            if tmp_name is not None:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
        return {"vm_path": vm_path, "local_path": str(target), "bytes_written": len(raw)}

    async def stats(self) -> dict:
        """统计主聊天 session jsonl 的 items / 角色 / 工具 / 媒体调用。"""

        from collections import Counter

        agent_id = await self.resolve_main_agent()
        session_path = session_rel_path(agent_id)
        items = await self.fetch_session_items(agent_id)
        tools: Counter = Counter()
        outs: Counter = Counter()
        call_name: dict[Any, Any] = {}
        roles: Counter = Counter()
        for entry in items:
            item = entry.get("item") or {}
            typ = item.get("type")
            if typ in ("message", "message_parts"):
                roles[item.get("role")] += 1
            elif typ == "function_call":
                tools[item.get("name")] += 1
                call_name[item.get("call_id")] = item.get("name")
            elif typ == "function_call_output":
                outs[call_name.get(item.get("call_id"), "?")] += 1
        media = {k: v for k, v in tools.items() if str(k).startswith("media.")}
        return {
            "items": len(items),
            "max_seq": max((_seq(o) for o in items), default=0),
            "messages": dict(roles),
            "tool_calls_total": sum(tools.values()),
            "media_calls": media,
            "media_total": sum(media.values()),
            "top_tools": tools.most_common(12),
            "agent_id": agent_id,
            "session_path": session_path,
        }


__all__ = [
    "AuthError",
    "FS_READ_CHUNK_SIZE",
    "FS_WRITE_CHUNK_SIZE",
    "GatewayError",
    "ProtocolError",
    "RemoteNotFound",
    "RpcTimeout",
    "WorkClient",
    "WorkError",
    "WriteError",
    "expand_media",
    "item_text",
    "media_events",
    "parse_session_items",
    "session_rel_path",
]
