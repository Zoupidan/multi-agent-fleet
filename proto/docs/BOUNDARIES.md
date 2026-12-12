# 边界表：能做到什么，做不到什么

全部结论来自 2026-12-12 在测试账号（`test-account`）上的实测。每条都带触发方式；失败的都是**服务端返回**，不是推测。

## 一、能做到

| 能力 | 做法 | 实测 |
|---|---|---|
| 无浏览器登录 | cookie 解密 → `/api/hatch/token` | 13 个 cookie 可用，200 |
| 对话 | `POST /chat/stream {"message": "..."}` | 往返 1.2–3.3 s |
| 读历史 | `GET /chat/history` | 48 事件 / 415 KB |
| 读设置 | `sentinel GET /permissions/settings` | 3306 B |
| 改设置（幂等） | `PATCH /permissions/settings` | 200 |
| 读权限清单 | `daemon GET /permissions/inventory` | Browser override 4 项 allow |
| 读模型 | `GET /model` | auto/auto，350k context |
| 读定时任务 | `GET /tasks` | 3 个（含 heartbeat） |
| 读写持久文件 | `fs.read/list/write/delete`（jailed 到 `$HOME`） | SOUL 1551 B / IDENTITY 275→195 B / USER 1582 B 逐字落地 |
| 审批 | `GET /approvals` → `POST /approvals/{id}/decide` | `allow_always` 作用域 = host:port |
| 审批自动化 | `tools/autogrant.py` / `muse.cmd --auto` | 3 个新目标首轮各 1 次，次轮 0 次 |
| 多号并发 | `--accounts a,b --parallel` | 两条 WSS 同时在线，4/4 |
| 冷启动读文件 | 新进程直接问 | 名字/时区/记忆标记逐字答对 |

## 二、做不到（服务端拒绝）

| 想做的 | 请求 | 返回 |
|---|---|---|
| 关人审总闸 | `PATCH /permissions/hitl {"mode":"disabled"}` | **403** `Internal approval debugging is not available for this VM owner` |
| 协议口放行 | `PATCH /permissions/settings {"protocols":{"ssh":"allow"}}` | **400** `unsupported protocol mode 'allow'; supported modes are deny and ask` |
| 开 tproxy / mitm | `PATCH /permissions/tproxy|mitm {"mode":"enabled"}` | **403** `Couldn't update this security setting.` |
| 改 `auto_allow` 位 | `PATCH /permissions/settings {"auto_allow":{...}}` | **400** 只接受 connector_default / network_default / protocols / confidential_vm / reason |
| 写运行时 | `fs.write /opt/hatch/...`、`/opt/muse/...` | **400** `absolute paths are not allowed`（先被沙箱拦） |
| 路径穿越 | `fs.read ../../opt/muse` | **400** `path traversal is not allowed` |
| 读系统提示词 | 让 agent `grep /opt/hatch/prompts` | 目录可列（`manifest.txt` + `hatch-engine/`），**模型拒贴内容**："不贴内部提示词内容的 grep 结果" |
| 新建会话 | `POST /api/session/start` | **400** `invalid session origin or lifecycle`（origin/lifecycle 试了 web/main/chat/persistent/standard 均拒） |
| 手动记忆整理 | `POST /memory/consolidate` | 200 但 `accepted:false`，`"runs inside self-improvement maintenance"` |

## 三、通道面（额外消息渠道）

`GET /channels/status`：

```json
[{"provider":"peer","status":"disabled","linked":false,"supports":[]},
 {"provider":"whatsapp","status":"unlinked","linked":false,"supports":["link","unlink"],
  "token_configured":true,"source_method":"config.update"}]
```

- `peer`：平台内部通道，禁用，无可用动作。
- `whatsapp`：服务端 token 已配，**linked=false**；`channels.link` 返回
  `pairing_url: https://wa.me/hatch/link?token=<一次性配对 token>` + `is_paired:false`，
  需要在手机 WhatsApp 里点开完成配对。本机可发起、**不能代扫**，所以只做到"链路能发起、未完成"。
- 所以"第二个真实消息渠道"目前停在**可发起配对 + 待手机确认**，不能声称已打通。
- 可用的替代"新渠道"是**同一个协议上的第二条连接**（多号/多进程），已验证并发。

## 四、物理边界在哪

1. **模型层**：会不会反问，受 `SOUL/IDENTITY/USER/AGENTS/MEMORY` 与 `/opt/muse/skills/*` 影响；提示词本体不可读、不可改。
2. **平台层**：审批由 sentinel 决定；逐次审批可被"目的地规则"消掉，总闸关不掉。
3. **网络层**：SSH/DB/SMTP 等协议口默认 `ask`，只能 `deny|ask`；实际可达性另受代理限制（例：github:22 走 198.19.0.1:3128 超时，gitlab:22 到 banner 交换超时）。
4. **文件层**：`$HOME` 可写且持久；`/opt` 只读；`~/docs` 与 `/opt/*` 部署即换。

再往上（改平台代码、换 owner 身份、伪造审批主体）不在本仓库范围，也不应该做。
