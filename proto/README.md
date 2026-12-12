# muse-proto — 把 Muse 从"点页面"变成"发协议"

一套可以直接跑的 Muse 协议层工具：**cookie 直接登录 → Noise 加密 WebSocket → 对话 / 设置 / 审批全走协议**，
附带实验台、对话框、验收脚本和实测边界表。

不是官方 SDK，是你自己账号上的可复现实验装置。

## 三个仓库，各管一段

| 仓库 | 管什么 | 什么时候用 |
|---|---|---|
| [muse-onboard](https://github.com/Zoupidan/muse-onboard) | **进门**：拿 cookie。`login.py` 协议登录（邮箱→验证码→落盘）/ `--dump` / `--check` | 第一次跑、cookie 过期 |
| **muse-proto**（本仓库） | **干活**：cookie → Noise WSS → 对话 / 设置 / 审批 / 实验台 | 进门之后的所有协议动作 |
| [multi-agent-fleet](https://github.com/Zoupidan/multi-agent-fleet) | **地基 + 多智能体**：L1 记忆 / L2 通道 / L3 自动化 / L4 看板 / L5 舰队 | 要让 agent 少问、自己跑起来时 |

本仓库 `.gitignore` 里的 `multi-agent-fleet/` 是**独立仓库嵌在工作目录里**，不是本仓库的东西；
clone 本仓库不会带上它，要用就单独 clone。

---

## 30 秒版

```bash
python -m pip install -r requirements-proto.txt     # cryptography + websockets
python tools/acceptance_proto.py                    # 一条命令验收，失败会告诉你下一步敲什么
muse.cmd                                            # 打开对话框，直接打字
```

对话框里：

```
[sent 15:04:12] 你好，做个自检
[reply 3.3s] 我现在能读 ~/AGENTS.md、~/SOUL.md、…

命令：/tail /read /append /ls /grep /approvals /allow /hitl /perm /risk /model /patch
```

`muse.cmd --auto`：审批一出现就按策略自动放行（只放网络出口，支付/凭据/删除仍停）。

---

## 它解决什么问题

Muse 的网页客户端把一切压在 DOM 上：对话、设置、审批都要点。这个仓库把那层拆掉：

| 原来 | 现在 |
|---|---|
| 截图 / 点输入框 / 等渲染 | `POST /chat/stream {"message": "..."}` |
| 点设置页 | `sentinel GET/PATCH /permissions/settings` |
| 等审批卡片出现再点 | `GET /approvals` → `POST /approvals/{id}/decide` |
| 人工记录 | `tools/bench.py` 自动量化（反问数 / 审批数 / 往返毫秒） |
| 换个号要重新点一遍 | `--accounts main,alt --parallel`，每个号独立 socket |

实测：对话往返 **1.2 s**，5 场景探针 **0 反问**，审批可做到**每个目的地只问一次**。

---

## 它怎么工作（四层）

```
Chromium cookie（独占锁 → 句柄读 → DPAPI/AES-GCM 解密）
  └─ HTTPS muse.ai
       ├─ GET  /                     → __HATCH_GATEWAY_INIT__{gatewayUrl, vmName, authToken}
       ├─ POST /api/hatch/token      → {token, notary_token}
       └─ POST /api/hatch/vm/wake    → 200（不调就 502 fail_ip_registry_not_found）
  └─ WSS hatch.metaaivm.com/v1/noise?vm_id&auth_token&notary_token&app_id&app_version&request_id
       └─ Noise_XX_25519_AESGCM_SHA256（自实现，自测 5/5）
            └─ Plexi：NoiseTransportFrame → ServiceRequest → ServiceFrame → ApplicationRequest
```

细节（字节布局、protobuf 字段、失败码）见 [docs/PROTOCOL.md](docs/PROTOCOL.md)。

---

## 仓库结构

| 路径 | 作用 |
|---|---|
| `tools/locked_read.py` | 读被浏览器独占的 cookie 库（句柄复制，不关浏览器） |
| `tools/muse_cookies.py` | DPAPI + AES-GCM 解密，产出 `state/auth/*.cookies.json` |
| `tools/noise_xx.py` | Noise_XX 握手 + 传输加密（`--self-test` 5/5） |
| `tools/plexilite.py` | 线格式 protobuf 编解码 |
| `tools/muse_proto.py` | 引导 / 令牌 / 唤醒 / WSS / RPC |
| `tools/muse_chat.py` | 对话（发、读、跨会话记忆校验） |
| `tools/muse_repl.py` | 对话框（`muse.cmd` 一键） |
| `tools/bench.py` | 实验台：场景 × 传输 × 账号，出 JSON/Markdown |
| `tools/autogrant.py` | 自动审批（按目的地授一次，支付类不动） |
| `tools/acceptance_proto.py` | 端到端验收，失败带修复命令 |
| `tools/doctor.py` | 依赖自检（`--live` 连真机） |
| `docs/PROTOCOL.md` | 协议细节（实测） |
| `docs/BOUNDARIES.md` | 能做什么 / 不能做什么 / 被服务端拒绝的清单 |
| `docs/ONBOARDING.md` | 新人 30 分钟上手 |
| `docs/REPORT.md` | 实验报告：假设 → 方法 → 结果 → 结论 |
| `docs/LIVE-EXPERIMENT-20261212.md` | 原始时间线（append-only，含撤回记录） |
| `docs/TUNING.md` | 降摩擦的做法与度量口径 |
| `docs/FINDINGS.md` | 实测发现汇总（按主题，带原始返回码） |
| `docs/LIMITS.md` | 硬边界清单：做不到的、被服务端挡的 |
| `docs/PREREQUISITES.md` | 跑之前机器上得有什么 |
| `docs/INIT-SOP.md` | 从零初始化一台机器的标准流程 |
| `docs/HANDOVER-BROWSER.md` | 交接：为什么弃用页面驱动改协议 |
| `docs/GOAL-8H-20261212.md` | 单次长跑目标与验收口径 |

### 历史文件（已弃用，仅留对照）

`tools/browse_relay*.py`、`tools/muse_session.py`、`tools/muse_live.py`、`tools/muse_auto.py`、
`tools/relay_*.py`、`tools/fleet_gateway.py`、`tools/muse_rpc.js` 是早期 DOM/页面驱动方案，
已被协议层取代。新工作不要用它们。

---

## 能做什么（都有实测）

- 用 cookie 登录，不再需要浏览器窗口。
- 对话、读历史、读设置、读权限、读模型、读定时任务。
- 改设置（幂等）：`PATCH /permissions/settings`、`POST /model`。
- 读写 `$HOME` 里的持久文件（SOUL / IDENTITY / USER / AGENTS / MEMORY / config）。
- 审批：列出 → 决策（once/session/today/always/deny），`allow_always` 作用域是 host:port。
- 多号并发建连。
- 量化：反问数（`?`）、审批数（`/approvals` 真数）、往返毫秒、字数。

## 做不到（服务端拒绝，不是没找到参数）

- 关掉人审总闸：`PATCH /permissions/hitl {"mode":"disabled"}` → 403。
- 协议口设 allow：只支持 `deny|ask`。
- 打开 tproxy / mitm：403。
- 写 `/opt/*`：400（运行时只读）；`~/docs` 可写但部署会替换。
- 读取系统提示词：`/opt/hatch/prompts` 可列目录，模型拒绝贴内容。
- 手动触发记忆整理：`accepted:false`，只随平台维护跑。

完整表：[docs/BOUNDARIES.md](docs/BOUNDARIES.md)。

---

## 排错

| 现象 | 原因 | 处理 |
|---|---|---|
| `502` + `fail_ip_registry_not_found` | VM 睡着 | 重跑（客户端会自动 `vm/wake`） |
| `401` | token 没带在 query | 用 `muse_proto.py`，别手拼 URL |
| `403 Forbidden`（`/api/hatch/*`） | 缺 Fetch Metadata 头 | 客户端已带 `Sec-Fetch-*`，别用裸 curl |
| `422 missing field offset/len/overwrite/append/create_parent` | fs 接口字段不全 | 用 `tools/fs.py` 或 REPL 的 `/read` `/append` |
| 握手卡住 | msg1 缺 32B client nonce | 用 `tools/noise_xx.py`，别手写 |
| cookie 读不出 | 浏览器独占锁 | `tools/locked_read.py`，不要直接 Copy |
| 回复只显示 ```` ``` ```` | 消息分片 | 客户端按"最长且稳定"取，已处理 |

---

## 安全边界

- 只对自己的账号用。cookie / token 落在 `state/auth/`，**不要提交**。
- 审批自动化只放行网络出口（22/80/443/8080/8443/9418），文本命中 payment/card/wallet/credential/delete/spend 一律跳过。
- 写 `SOUL/IDENTITY/USER/AGENTS/MEMORY` 会改变 agent 行为，属"改配置"，请自己确认。

## 发布清单（要做到“抄下来就能跑”）

发布时只带这些：

```
README.md  LICENSE  requirements-proto.txt  .gitignore
muse.cmd  muse.ps1  autogrant.cmd  autogrant-daemon.cmd
tools/*.py（排除已弃用的 DOM 工具）
docs/PROTOCOL.md  docs/BOUNDARIES.md  docs/ONBOARDING.md  docs/REPORT.md
```

**不要带**：`state/`（cookie/token）、`raw/`、`raw_html/`、`multi-agent-fleet/`、`docs/01–16`（研究档案）。
验收：在干净目录里 `python tools/acceptance_proto.py` 应能跑到“cookie 文件失败”并给出抽取命令，
按提示抽完 cookie 后 13/13。

## 状态

协议层、对话、设置、审批、持久文件、叠号、验收脚本均已实测（2026-12-12）。
未覆盖：`chat.stream_events` 增量流、CVM 证明链、Telegram 等外部通道（缺凭据）。
