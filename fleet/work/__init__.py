"""fleet.work：Muse 协议工作模块（文件 / 对话 / 媒体 / 上传下载 / 统计）。

典型用法::

    import asyncio
    from fleet.work import WorkClient

    async def main() -> None:
        async with WorkClient(account="main") as client:
            info = await client.identity()
            data = await client.read_bytes("AGENTS.md")
            reply = await client.say("只回复 OK", timeout=60)
            if reply["timed_out"]:
                raise RuntimeError("timeout")
            print(reply["text"])

    asyncio.run(main())

低层可直接用 :class:`Gateway` + :class:`MuseAuth`（见 ``transport.py``）。
命令行使用 ``python -m fleet work --help``。

导入本包本身不加载 client/transport/cryptography/proto.tools；以下导出按需
延迟解析（PEP 562 ``__getattr__``），因此 ``python -m fleet work status`` 在
缺少 cryptography 的环境里也能注册/运行本地状态命令。
"""

from __future__ import annotations

import importlib
from typing import Any

_CLIENT_EXPORTS = {
    "FS_READ_CHUNK_SIZE",
    "FS_WRITE_CHUNK_SIZE",
    "WorkClient",
    "WriteError",
    "expand_media",
    "item_text",
    "media_events",
    "parse_session_items",
    "session_rel_path",
}
_TRANSPORT_EXPORTS = {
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
    "redact_text",
}

__all__ = [
    "AuthError",
    "FS_READ_CHUNK_SIZE",
    "FS_WRITE_CHUNK_SIZE",
    "Gateway",
    "GatewayConnectError",
    "GatewayError",
    "MuseAuth",
    "ProtocolError",
    "RemoteNotFound",
    "RpcTimeout",
    "WorkClient",
    "WorkError",
    "WriteError",
    "cookie_fingerprint",
    "describe_local_state",
    "expand_media",
    "item_text",
    "jwt_iat",
    "media_events",
    "parse_session_items",
    "redact_text",
    "session_rel_path",
]


def __getattr__(name: str) -> Any:
    if name in _CLIENT_EXPORTS:
        module = importlib.import_module(".client", __name__)
    elif name in _TRANSPORT_EXPORTS:
        module = importlib.import_module(".transport", __name__)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(module, name)
    globals()[name] = value
    return value
