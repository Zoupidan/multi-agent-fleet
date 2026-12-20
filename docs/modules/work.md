# 工作 `fleet.work`

把「通过 Muse 协议干活」收口成一个库 + 一套 CLI：对话、读文件、分块写文件、看图生成、图片编辑、视频、上传/下载、session 统计。

实现从旧 `proto/tools/muse_proto.py`、`muse_chat.py` 与未收口的 `muse_ops.py` 演进而来，新增/修改只发生在 `fleet/work/`；`proto/tools/` 下的旧脚本保持原样可用（CI 仍跑它们的离线自测）。底层 Noise_XX / Plexi 纯密码学与线格式模块由 `fleet.work.transport` 从 `proto/tools/` 动态加载，不复制第二份。

## 命令

```text
python -m fleet work status   [--account main] [--json]
python -m fleet work identity [--account main]
python -m fleet work approvals
python -m fleet work fs-list  <VM 路径>
python -m fleet work fs-read  <VM 路径> [--out 本地文件] [--max-chars N]
python -m fleet work fs-write <VM 路径> --file <本地文件> [--append]
python -m fleet work say     <文本> [--timeout 300] [--verbose]
python -m fleet work image   <图片描述>
python -m fleet work edit    <VM 图片路径> <编辑要求>
python -m fleet work video   <视频描述>
python -m fleet work upload  <本地文件> <VM 路径>
python -m fleet work download <VM 路径> <本地文件>
python -m fleet work stats
```

- `status` 纯本地：只报 cookie/gateway 缓存是否存在/有效、账号名、路径，不输出凭据值。
- `identity` 打印 `/identity` 的 `result`（名称、Vibe、头像信息等），可用于确认连到的是**达奇**还是其他账号。
- `fs-read` 默认截断输出（`--max-chars`，默认 6000），完整内容请 `--out`；底层 `read_bytes` 始终分页读全并严格校验 `offset/len/eof`，绝不静默截断。覆盖/追加前请确认远端内容。
- `say/image/edit/video` 会真实发消息给 VM 里的助手并等待回复，消耗对话/媒体额度；`say` 超时返回 `ok=false, timed_out=true`，CLI 退出码非零，不会拿旧回复兜底当成功。
- `upload` / `download` 走 `write_bytes` / `read_bytes`；大文件分块写入，默认原始块 `512 KiB`（base64 后约 683 KiB），为服务端请求体上限保守留余量；实测 1,700,000 字节分 4 块写入并回读一致。写入中途失败抛 `WriteError`（含 `bytes_written/chunks_written/failed_chunk/status/mode/remote_may_be_partial=True`），且不会自动回滚；`work fs-write/upload` 覆盖前请自行保留旧内容，`tune memory apply` 在调用前已有本地备份/并发检测/回读恢复。

## 库 API（`from fleet.work import WorkClient, ProtocolError, RpcTimeout`）

```python
import asyncio
from fleet.work import WorkClient

async def main():
    async with WorkClient(account="main") as c:
        who = await c.identity()
        print(who["name"])
        raw = await c.read_bytes("MEMORY.md")
        await c.write_bytes("workspace/demo.txt", b"hello\n", overwrite=True)

asyncio.run(main())
```

主要方法：

| 方法 | 说明 |
|---|---|
| `await c.connect() / c.close()`，`async with WorkClient(...)` | 建连/关闭；异常与取消时也关闭 socket |
| `await c.read_bytes(path)` / `read_text(path)` | 分页读全；校验每页 `offset`、`len`、`eof`；非 200/畸形响应抛 `ProtocolError` |
| `await c.stat(path)` / `list_dir(path)` / `exists(path)` | `/fs/stat`、`/fs/list`（响应的 `result` 与顶层包装差异已归一化） |
| `await c.write_bytes(path, data, *, overwrite=True, append=False, create_parent=True, chunk_size=524288)` | 首块 `overwrite=True, append=False`，后续块 `append=True, offset` 累进；`append=True` 则直接追加；空文件也写一次；任一非 200/`ok=false`/超时抛 `WriteError`（带已写进度与远端可能不完整的明示） |
| `await c.say(text, timeout=300)` | `/chat/stream` 发送 → 从 `/chat/history` 最近公共 assistant 事件解析主聊天 agent → 读 `agents/agent-<id>/sessions/<id>.jsonl` → 等待本条 user 之后的 assistant 最终回复稳定 |
| `await c.image(prompt)` / `edit_image(vm_path, instruction)` / `video(prompt)` | 让助手调用 `media.image_gen` / `media.generate_video`，返回与 `say` 同结构 |
| `await c.upload(local_path, vm_path)` / `download(vm_path, local_path)` | 文件往返 |
| `await c.stats()` | 主聊天 session 的消息/工具/媒体调用统计（不读取硬编码 session 路径） |
| `await c.resolve_main_agent()` / `send_and_collect(...)` | 会话发现与发送收集底层接口 |

返回/异常约定：

- `say` 正常返回 `{"ok": True, "timed_out": False, "sent": ..., "text": ..., "items": ..., "agent_id": ..., "session_path": ...}`；超时 `ok=False, timed_out=True`（不抛异常，便于调用方区分）；协议/鉴权/网络错误抛 `ProtocolError` / `AuthError` / `RpcTimeout` 等。
- 传输层 `RpcTimeout` 携带 `partial`（`partial["timeout"] is True`），不再把超时伪装成 `status=200`；远端缺失用结构化 `RemoteNotFound(status/path/code)`，调用方不再靠文本子串判断；连接异常/取消后 `connect()` 可重建连接。
- 分片重组校验缺片/重复/总数/序号；`chunk_id=0` 因实测服务端会对未分片消息复用而放宽（见 `transport.py` 注释）。

## 账号隔离与安全

- `MuseAuth(account=..., state_dir=..., cookie_file=...)`：cookie/gateway 路径来自 `fleet.config`；每个账号独立 gateway 缓存并带 cookie 指纹与账号元数据，指纹/账号不匹配或 JWT iat 超过 600 秒会重新 bootstrap。
- 连接/异常日志经 `redact_text` 处理（`auth_token`、`notary_token`、`Bearer`、cookie header、JWT 形态、已知精确秘密）；不输出完整 token/cookie。
- 真实账号的写/说/审批操作只在你明确调用命令时发生；测试全部离线 fake gateway/session。`approvals` 为只读列表；自动决策仍走旧工具/显式操作，不在本模块默认自动授权。

## 已知边界（实测/历史）

- 媒体工具名随平台版本变化：旧 `media.generate_image` 已下线，现行是 `media.image_gen`；视频目前是 `media.generate_video`（12-16 前后新旧 worker 行为有差异）。`fleet.work` 只是把自然语言指令发给助手，让助手按当前工具命名调用；工具最终成败由平台决定。
- `say/image/edit/video` 依赖平台把主聊天 session 落到 `agents/agent-<id>/sessions/<id>.jsonl`；该布局或字段变化时 `resolve_main_agent` 会报可操作错误，不会退回写死某账号 UUID。
- 传输层仍以单连接串行 RPC 为主（无并行多路复用/请求取消）；不适合同进程高并发调用同一 gateway，需要并发请自行分账号/分连接。
- 真实 `fs/write` 请求体上限：旧 `muse_ops` 的 1.5 MiB 原始块 base64 后约 2.1 MiB 会触发 HTTP 413；现默认 `FS_WRITE_CHUNK_SIZE=512*1024`。真机已验证只读接口、29B 文本与 1,700,000B 分 4 块写入/完整回读/清理；`say`/媒体生成/审批语义不在本模块真机回归范围（离线 fake 覆盖）。
