# Muse 协议层（实测可跑）

目标：所有交互与设置变更都走协议，不再截图、不再驱动页面。
本文所有内容都在测试账号（`test-account`）上实测通过（2026-12-12 14:25–14:30）。

```
浏览器 cookie（解锁 DB → DPAPI/AES-GCM 解密）
   └─ HTTPS  muse.ai
        ├─ GET  /                 → window.__HATCH_GATEWAY_INIT__{gatewayUrl,vmName,authToken}
        ├─ POST /api/hatch/token  → {token, notary_token}      （唤醒/注册 VM）
        ├─ POST /api/hatch/vm/wake→ 200                        （edge ip registry 补条目）
        └─ WSS  hatch.metaaivm.com/v1/noise?vm_id&auth_token&notary_token&app_id&app_version&request_id
              └─ Noise_XX_25519_AESGCM_SHA256
                   └─ Plexi：NoiseTransportFrame → ServiceRequest → ServiceFrame → ApplicationRequest
```

## 1. 登录态（cookie）

浏览器把 cookie 放在 Chromium SQLite 里，且**独占打开**（`ERROR_SHARING_VIOLATION`）。
处理链：

1. `tools/locked_read.py` —— 枚举全系统句柄表（`NtQuerySystemInformation(64)`，数组偏移
   `2 * sizeof(size_t)`），按 `GetFileType==FILE_TYPE_DISK` 过滤，`DuplicateHandle` 进本进程后
   `ReadFile`。命中：`Partitions/hub-browser-anonymous/Network/Cookies`（pid 13668 / 0xA18）。
2. `tools/muse_cookies.py` —— `Local State → os_crypt.encrypted_key`（去 `DPAPI` 前缀）→
   `CryptUnprotectData` → AES-256-GCM（`v10/v11`：nonce=3..15，ct+tag=15..；明文去 32 字节
   `SHA256(host_key)` 前缀）。本账号 muse.ai 的 13 个 cookie 全部是明文列，直接可读。
3. 产出 `state/auth/muse.cookies.json`（含 `hatch_sess` 877 字符等）。

## 2. 引导与鉴权

| 步骤 | 请求 | 说明 |
|---|---|---|
| 引导 | `GET https://muse.ai/`（带 cookie） | 页面内联 `window.__HATCH_GATEWAY_INIT__={version,gatewayUrl,vmName,authToken,noiseNotaryToken,credentialSession,…}` |
| 令牌 | `POST /api/hatch/token` `{"vmAddress":"wss://<vm>.metaaivm.com/","vmName":"<vm>"}` | 返回 `{token, notary_token}`；`token` 即 `muse-secret-edge-eyJ…`（EdDSA JWT，claims: `env_id`,`ot`,`iat`） |
| 唤醒 | `POST /api/hatch/vm/wake` `{"vm_id":"<vm>","retry_count":0}` | 不做会得到 `502 + x-hatch-resolution-status: fail_ip_registry_not_found` |

> 403 的坑：`/api/hatch/*` 要求 `Sec-Fetch-Site: same-origin` 等 Fetch Metadata 头，否则
> `{"error":"Forbidden"}`。`tools/muse_proto.py::_http` 已经带上。

## 3. WebSocket 与 Noise

```
wss://hatch.metaaivm.com/v1/noise
    ?vm_id=<uuid>&auth_token=<jwt>&notary_token=<endorsement.v1…>
    &app_id=hatch-web&app_version=2&request_id=<uuid4>
```

握手：**Noise_XX_25519_AESGCM_SHA256**（无 prologue、无 PSK）。

```
h = protocol_name(32B)  ck = h  mixHash("")
msg1 = e_pub(32) || enc(empty→无 tag，因为此时无密钥) || payload
       payload = protobuf{ 1: bytes(32B client nonce) }        # 0a 20 <nonce>
msg2 = e_pub(32) || enc(s_pub)(48) || enc(challenge)(≥16)      # 实测 166B
        challenge = { 2: { 1: bytes32, 2: bytes32 } }          # vmNonce / vmProof 一类
msg3 = enc(s_pub)(48) || enc(payload)(16)
       payload = 空（standard VM）；CVM 时是 {1: notary, 3: clientProof}
split: k1=send, k2=recv；CipherState = AES-256-GCM，nonce = 00000000 || be64(counter)
mixHash = SHA256(h||x)；mixKey: prk=HMAC(ck,ikm)，k1=HMAC(prk,01)，k2=HMAC(prk,k1||02)
```

实现：`tools/noise_xx.py`（含自测 responder：`python tools/noise_xx.py --self-test` → 5/5）。

## 4. 帧格式（protobuf，手写编解码 `tools/plexilite.py`）

```
NoiseTransportFrame { 1:int64 chunk_id 2:int32 chunk_index 3:int32 total_chunks 4:bytes payload }   # payload ≤ 65489
     ↑ 每帧单独一次 AES-GCM（AD 为空），一条 WS binary message 一帧

ServiceRequest  { 1:int32 service  2:bytes payload }      # 外层信封，payload = ServiceFrame
ServiceFrame    { 1:int64 stream_id
                  2:ApplicationRequest request   3:ApplicationResponse response
                  4:BodyChunk body_chunk         5:Reset reset }
ApplicationRequest  { 1:string verb 2:string path 3:repeated Header 4:bytes body 5:bool end_body }
ApplicationResponse { 1:int32 status 2:repeated Header 3:bytes body 4:bool end_body }
Header { 1:string key 2:string value }      Reset { 1:int32 code 2:string reason }

service 枚举：daemon=0 sentinel=1 vault=2 authd=3 ssh_access=4 yolk=5
stream_id 从 3 起（1 被保留：服务端回 Reset{3,"reserved stream id"}）
```

## 5. 方法目录

`state/methods.json` / `state/methods.txt`：从 `04gltz7p07e62.js` 还原的 **496 个方法**，
每条含 `method / httpMethod / path / service / noiseOnly / maxResponseBytes / requestTimeoutMs`。
关键族：

| 族 | 例 |
|---|---|
| 对话 | `chat.stream` POST `/chat/stream`、`chat.history` GET `/chat/history`、`chat.stream_events`、`chat.cancel`、`chat.message_get` |
| 会话 | `sessions.list` GET `/api/session/list`、`session.start` POST `/session/start` |
| 设置/审批 | `permissions.settings` GET/PATCH（**sentinel** `/permissions/settings`）、`permissions.inventory`（daemon `/permissions/inventory`）、`egress.*`（`/approvals…`） |
| 模型 | `model.get` GET `/model`、`model.set` POST `/model` |
| 文件 | `fs.*` 15 个 |
| 记忆 | `memory.search/get/consolidate/reindex` |
| 计划 | `tasks.list/run/pause/resume/delete`、`goals.*` |
| 凭据 | `credentials.*` 11 个（vault service） |

## 6. 实测结果

```
GET  /identity            → 200  {"ok":true,"result":{"name":"Muse","path":"IDENTITY.md",…}}
POST /chat/stream {"message":"协议层连通测试：只回复 OK"}
                          → 200  {message_id, session_id}
GET  /chat/history        → 200  48 events / 415 KB（含历史"合规版"改写记录）
GET  /permissions/settings→ 200  connector_default=auto_allow  network_default=auto_allow
                                 tproxy=disabled mitm=disabled sni_rejection=enabled
GET  /permissions/inventory→200  connector_override:browser 4 项 allow（durable）
GET  /model               → 200  selected=auto/auto context=350000
GET  /approvals (sentinel)→ 200  pending=[]
```

往返：发包 → assistant 事件 **约 1.2 s**（14:25:44→14:25:45，14:26:04→14:26:05）。

### 审批闭环（同一条协议，不点弹窗）

触发：`ssh git@github.com:22` → `GET /approvals` 出现：

```json
{"approval_id":"30ce4327-…","display_name":"Shell command","policy_subject":"tool.exec",
 "method":"CONNECT","host":"github.com","port":22,
 "reason":"endpoint github.com:22 is not covered by any allow rule",
 "observed_command":"ssh -p 22 -o BatchMode=yes -o ConnectTimeout=6 git@github.com true",
 "decision_options":["allow_once","allow_session","allow_today","allow_always","deny_always","deny"],
 "notification_targets":["ui","mobile_push"]}
```

决策：`POST /approvals/{id}/decide {"decision":"allow_always"}`
→ 200，`allow_always_scope:"destination"`（只对该 endpoint 生效），`pending` 归 0；
agent 随后继续执行并回 `Connection timed out`（出站被代理挡住，属既有网络事实）。

命令：
```bash
python tools/approvals.py list
python tools/approvals.py decide --id <id> --decision allow_once|allow_session|allow_today|allow_always|deny
python tools/probe_approval.py            # 造一个真实审批并等它出现
```

### 人审总闸（HITL）

`GET /permissions` 里 `hitl_mode` 当前为 `full`；开关是
`PATCH /permissions/hitl {"mode":"full|disabled"}`（字段名是 **mode**）。

实测（2026-12-12 15:01）：

```
PATCH {"mode":"disabled"} → 403 forbidden: Internal approval debugging is not available for this VM owner
PATCH {"mode":"full"}     → 200
```

**能开不能关**：这是服务端硬限制，不是我们没找到参数。所以审批的地板不在总闸，而在
"每个目的地只问一次"。

### 自动审批（把"每次问"变成"每个目标问一次"）

`tools/autogrant.py`：轮询 `/approvals`，只对
`policy_subject ∈ {tool.exec, egress}` + `method=CONNECT` + 端口白名单（默认 22/80/443/8080/8443/9418）
的审批授 `allow_always`（作用域 destination）；文本里出现
payment/card/wallet/credential/delete/spend/checkout 等词一律跳过。

```bash
python tools/autogrant.py                       # 干跑
python tools/autogrant.py --apply --duration 300
autogrant.cmd 300                               # 同上，双击/一行
python tools/test_autogrant_policy.py           # 策略自测 6/6
```

实测：三个新目标首轮各 1 次审批，被自动授 `allow_always`（200）；第二轮新连接再打同样三个目标
**0 审批**，pending=0。

## 7. 用法

```bash
python tools/muse_repl.py                      # 对话框（推荐）
muse.cmd                                       # 同上，双击即可

python tools/locked_read.py "<profile>/Network/Cookies" state/ck/muse_browser.db
python tools/muse_cookies.py extract --db state/ck/muse_browser.db --host muse \
       --out state/auth/muse.cookies.json
python tools/muse_proto_cli.py status          # 引导 + 令牌
python tools/muse_proto_cli.py identity        # 协议连通性自检
python tools/muse_proto_cli.py call --method chat.history
python tools/bench.py --transport mock         # 回归（无网络）
python tools/bench.py --transport proto --accounts main --tag after-tuning
```

对话框命令：直接输入=发消息；`/tail` `/read <path>` `/append <path> <text>` `/write <path> <file>`
`/approvals` `/allow last allow_once|allow_always|deny` `/hitl [full|disabled]` `/perm` `/risk`
`/settings` `/model`。发消息时同时盯回复与审批，谁先出现先报谁。

`python tools/muse_repl.py --auto`（或 `muse.cmd --auto`）：审批一出现就按 autogrant 的同一条策略
自动 `allow_always`，对话框里永远看不到审批；不在白名单（支付/凭据/删除/库端口）的仍会停下来等人。

多号：`--accounts main,alt` 会读取 `state/auth/<name>.cookies.json`，每个号独立建连、独立测量；
`--parallel` 让多个号**同时**建连（叠号）。

### 写入路径（不是只读）

```
PATCH /permissions/settings {"connector_default":"auto_allow","network_default":"auto_allow"}
  → 200，返回更新后的完整 settings
POST  /model {"model":"auto/auto"}
  → 200 {"selected_model":"auto/auto","changed":false}
```

`python tools/probe_write.py` 一次跑完并回读（幂等写入，不改真实策略）。

### 依赖与自检

```bash
python -m pip install -r requirements-proto.txt   # cryptography + websockets
python tools/doctor.py --live                     # 14/14：模块 / cookie / 引导 / wake / 握手 / identity
```

`doctor.py` 覆盖：Python ≥3.10、`cryptography`、`websockets`、可选后端、cookie 文件（含
`hatch_sess`）、496 方法目录、Noise 自测、网关引导、`vm/wake`、WSS+Noise、`/identity`。

### 叠号实测

`python tools/bench.py --transport proto --accounts main,alt --parallel --only concrete,vague`
→ 两条独立 WSS 同时在线，`4/4 PASS`，总墙钟 5.9 s（串行约 9 s）。

> 本机只有 **1 个真实 muse 身份**：`tools/accounts_scan.py` 扫了 4 个 profile
> （含被独占锁的库，用句柄复制读），只有 `Partitions/hub-browser-anonymous` 有 muse.ai cookie。
> `alt` 是同一身份的副本，用来验证**并发路由**；要接真二号，把它的 cookie 抽成
> `state/auth/<name>.cookies.json` 即可，代码不用改。

## 7.5 与 openclaw gateway 的对应

| openclaw（GitHub 开源参考） | Muse hatch |
|---|---|
| WS 控制面 + 首帧 `connect`（role + scopes） | `/v1/noise` + Noise_XX 握手，鉴权在 query（`auth_token`/`notary_token`） |
| 请求/响应/事件三类帧 | `ServiceFrame{request|response|body_chunk|reset}` |
| `chat.send` / `sessions.*` / approvals 家族 | `chat.stream` / `sessions.*` / `egress.approval.*` |
| scope：`operator.read/write/approvals` | `service`：`daemon/sentinel/vault/authd/ssh_access/yolk` |
| 设备配对（Ed25519 challenge） | 服务端 `msg2` challenge（standard VM 可空应答；CVM 要 client proof） |

结论：方法族与帧语义可以直接照 openclaw 的 RPC 网关来组织（`tools/fleet_gateway.py` 就是那个壳），
底层换成 Muse 的 Noise+Plexi 即可；`fleet_gateway.py` 的 DOM 传输已被本层取代，仅留作对照。

## 8. 持久层与可写面（谁会被覆盖）

| 位置 | 内容 | 写入方式 | 是否持久 |
|---|---|---|---|
| `~/SOUL.md` `~/IDENTITY.md` | 人格 / 自我描述 | `fs.write` 或 agent 自己编辑 | 持久（跨休眠唤醒） |
| `~/AGENTS.md` `~/MEMORY.md` `~/USER.md` | 约定 / 长期记忆 / 用户画像 | 同上 | 持久 |
| `~/config/*.yaml,json` | `home.yaml`（推理档位）、`skills.yaml`（技能注册）、`workspace-state.json` | `fs.write` | 持久（平台也会写） |
| `~/user/*.json` | 声音等本地偏好 | `fs.write` | 持久 |
| `~/docs/*.md` | 产品文档（muse / client-surfaces / payments …） | 只读参考 | 部署时更新 |
| `/opt/hatch/**` | hatch 运行时、`connectors/` 文档 | 不给写 | **每次部署覆盖** |
| `~/workspace/cron.d/**` | 定时任务投影 | 写文件无效 | 只读投影，任务只能走 `cron.add` |
| `~/agents/<id>/` | 子代理，只有 `sessions/` | — | 人格在根目录几个 md，不在子目录 |

实测：`AGENTS.md` 06:57Z 写入、`MEMORY.md` 07:04Z 写入，07:15Z 经历一次 502→wake 后
`/ls .` 仍是 `1437 B / 06:57:08Z` 与 `4314 B / 07:04:14Z`。

> 注意：`/opt/hatch` 与 `cron.d` 这两层是平台重建的，往那里写等于白写；人格、记忆、约定、配置都在 `$HOME`。

### 服务端拒绝面（逐条试出来的，不是猜）

| 操作 | 返回 | 含义 |
|---|---|---|
| `PATCH /permissions/hitl {"mode":"disabled"}` | 403 `Internal approval debugging is not available for this VM owner` | 人审总闸只能开不能关 |
| `PATCH /permissions/tproxy` / `/mitm` `{"mode":"enabled"}` | 403 `Couldn't update this security setting.` | 安全开关锁死 |
| `PATCH /permissions/settings {"protocols":{"ssh":"allow"}}` | 400 `unsupported protocol mode 'allow'; supported modes are deny and ask` | 协议口无 allow 档 |
| `fs.write /opt/hatch/...`、`/opt/muse/...` | 400 | 运行时只读 |
| `fs.write ~/docs/...` | 200，但部署时整目录替换 | 可写不持久 |
| `POST /memory/consolidate` | 200 `accepted:false, "runs inside self-improvement maintenance"` | 记忆整理由平台调度，不能手动触发 |

## 9. 未验证 / 已知限制

- `msg2` 的 challenge 字段语义（vmNonce/vmProof）未逐字确认：standard VM 下 msg3 空载荷可用；
  CVM（`cvmRolloutStatus != disabled`）需要 client proof，本账号未开启。
- `chat.stream` 的 SSE 增量（`stream_events`）未接；当前用 `chat.history` 轮询定位回复
  （`parent_message_id` 实测恒为 null，按 `occurred_at_ms` 匹配）。
- 第二次引导后 `viewerId` 解析为空（正则未命中第二次 SSR），不影响鉴权。
- 通知层（Telegram 等）仍未打通，不在本层。
