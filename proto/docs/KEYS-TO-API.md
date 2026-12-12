# 从「设定页填完密钥」到「真的在用 API」

> 一句话：**设定页只是把凭据交给运行时保管；协议层是拿登录态自己开口说话。**
> 两者之间差三步：cookie 抽出来 → Noise 握手打通 → 目的地预授权一次。密钥填得再全，这三步没做，你还是只能点页面。

本文给两类人看：

- 刚在 Muse 设定里填完一堆密钥、不知道下一步干什么的新手；
- 要带新手的人（管理号 / 老成员），需要一套「问三句就知道他卡在哪」的判据。

---

## 1. 先认清：哪些是密钥，哪些只是配置

设定页里的东西不是一个东西。分清楚，才不会把 token 贴进 `config.env`，也不会把 cookie 提交进仓。

| 设定页里填的 | 运行时落到哪 | 谁读它 | 能不能进仓 | 怎么验 |
|---|---|---|---|---|
| 账号登录态（浏览器 cookie） | `state/auth/*.cookies.json`（DPAPI + AES-GCM 解出来的） | `tools/muse_proto.py`、`onboard/tools/login.py` | **不能**，`*.cookies.json` 已忽略 | `python tools/muse_proto_cli.py status` → `cookie_count: 13` |
| 网关 token / notary | `state/auth/gateway.json`、`notary.json`（运行时写） | 同上 | **不能**，运行时产物 | 同上，`token_chars: ~923` |
| Telegram bot token | Secure Vault `custom.telegram-bot`（首选）/ `CREDENTIALS_DIRECTORY` / `TG_TOKEN` / `./.token` 0600 | **只有 broker** | **不能**，`config.env` 里出现即 blocker | `python doctor.py` 的 `token` + `token.not_in_config` 两行 |
| 群 `chat_id`、`OWNER_ID`、`ALLOW_BOT_IDS` | `config.env` | `policy.py` | 能（不是密钥，但填错会静默失败） | `python doctor.py` 的 `config.allowed_senders` |
| GitHub PAT（备份用） | 成员本机 `.git-credentials` / `gh` keyring，最小权限 | `git push` | **不能** | `git ls-remote origin` 能通即可 |
| 第三方 / 模型 API key | Secure Vault 或进程环境变量 | 你自己的脚本 | **不能** | `curl -sS -o /dev/null -w '%{http_code}' <endpoint>` → 2xx |

三条硬规则（写进记忆，别只写在文档里）：

1. **token 不进 `config.env`。** `init_env.py` 会拒绝写，`doctor.py` 见到就判 blocker 并要求轮换。
2. **cookie 不进仓、不进聊天。** 它是完整会话，等于账号密码。
3. **能 HTTPS 直连的就别走连接器。** 连接器动作才弹卡；本地脚本 `curl` 不弹（`LIMITS.md` 第 4 条）。

---

## 2. 四级台阶：每级都有命令和判据

别跳级。每一级的失败都长得不一样，跳过去会把 A 级的错当成 D 级的错来修。

### L0 · 密钥归位（5 分钟，不碰网络）

```powershell
cd proto
python -m pip install -r requirements-proto.txt
python tools/doctor.py
```

判据：`cryptography` / `websockets` 两行 PASS，`cookie 文件` 行此时允许 FAIL（下一步才抽）。

顺手做一次泄露扫描（新手最容易在这翻车）：

```powershell
cd ..
git grep -n -E '[0-9]{8,10}:[A-Za-z0-9_-]{35}|ghp_[A-Za-z0-9]{36}|BEGIN (RSA|OPENSSH|EC) PRIVATE KEY' -- .
git check-ignore -v state/auth/muse.cookies.json config.env .token
# 上面三行都应命中 .gitignore；git 说 “not ignored” 就是漏配
```

第一条**必须没有输出**；第二条应该能看到 `state/` 被忽略。

### L1 · 把登录态拿到手（5 分钟）

```powershell
cd proto
python tools/muse_cookies.py profiles
python tools/locked_read.py "<profile>/Network/Cookies" state\ck\muse.db
python tools/muse_cookies.py extract --db state\ck\muse.db --host muse --out state\auth\muse.cookies.json
python tools/muse_proto_cli.py status
```

判据：`vmName`、`gatewayUrl`、`token_chars: ~923`、`cookie_count: 13`。

失败对照：

| 现象 | 原因 | 处理 |
|---|---|---|
| `cookie 文件` FAIL | 还没抽 | 回到本步第 2 行 |
| `401` | cookie 过期 | 浏览器重登后重抽，别复用旧文件 |
| `502 fail_ip_registry_not_found` | VM 在睡 | 重跑（客户端自动 `vm/wake`），连续三次再等 30 s |
| `403` on `/api/hatch/*` | 裸 curl | 用工具，客户端会带 `Sec-Fetch-*` |

### L2 · 协议验收（10 分钟，真网络真对话）

```powershell
python tools\acceptance_proto.py
```

判据：最后一行 `13/13 通过`，其中第 4 组要有 `chat.stream 发送` + `收到回复`。

这一关过了，才叫「你在用 API」，不是「你有一个能跑的脚本」。

### L3 · 把它变成日常（10 分钟）

```powershell
muse.cmd                                             # 对话框，直接打字
python tools\bench.py --transport proto --accounts main --tag first-run
python tools\bench.py --transport proto --accounts main,alt --parallel
```

判据：`asked=0`；`approvals` 只在首次遇到新目的地时大于 0；两号并行时两条 WSS 各自独立。

到这里，你已经不需要为了「改一句人设」「看一眼审批」去点页面了。

---

## 3. 为什么值得换（用数字，不用形容词）

| 事 | 点页面 | 协议 |
|---|---|---|
| 一轮对话 | 截图 → 找输入框 → 等渲染 → 抄回复 | `POST /chat/stream`，往返 **~1.2 s** |
| 改权限 | 进设置页 → 逐项点 | `sentinel PATCH /permissions/settings`，回读 200 |
| 处理审批 | 等卡片出现 → 点 | `GET /approvals` → `POST /approvals/{id}/decide`，pending 归 0 |
| 量化「有没有变好」 | 靠感觉 | `bench.py` 出 `asked` / `approvals` / 往返毫秒 |
| 第二个号 | 整套重来 | `--accounts main,alt --parallel`，两条 socket |

这就是整套东西存在的理由：**把你被打扰的次数降下来**。点页面每一次都要你出现；协议里大多数事不需要。

---

## 4. 新手最常犯的五个错

| # | 错法 | 后果 | 正确做法 |
|---|---|---|---|
| 1 | 把 bot token 写进 `config.env` | 备份、日志、截图全带走；`doctor.py` 直接判 blocker | token 走 Vault / `CREDENTIALS_DIRECTORY` / 0600 文件 |
| 2 | 把 `state/auth/*.json` 提交或贴群里 | 等于交出整段会话 | 只在本机；要换机就重新走 L1 |
| 3 | 用连接器做 HTTPS 能做的事 | 每次动作都可能弹卡 | 直连官方 API，目的地规则一次给足 |
| 4 | 跳过 `acceptance_proto.py`，直接上自动化 | 把 L1 的 401 当成 L3 的策略问题查一天 | 四级台阶按顺序过 |
| 5 | 认为「填完密钥 = 有 API」 | 卡在 cookie 那一步，反复怀疑密钥填错 | 密钥是门票，cookie 才是钥匙 |

---

## 5. 一张命令卡（照抄即可）

```powershell
# 0 归位
cd proto
python -m pip install -r requirements-proto.txt
python tools/doctor.py

# 1 登录态
python tools/muse_cookies.py profiles
python tools/locked_read.py "<profile>/Network/Cookies" state\ck\muse.db
python tools/muse_cookies.py extract --db state\ck\muse.db --host muse --out state\auth\muse.cookies.json
python tools/muse_proto_cli.py status

# 2 验收
python tools/acceptance_proto.py          # 期望 13/13

# 3 日常
muse.cmd
python tools/bench.py --transport proto --accounts main --tag first-run
```

带新人的判据只有一句：**他能不看你操作，自己把 `13/13` 跑出来。** 跑不出来，就按上面四级台阶定位，不要从头讲原理。

---

相关：[ONBOARDING.md](ONBOARDING.md)（30 分钟全流程）、[PROTOCOL.md](PROTOCOL.md)（握手与字段）、[LIMITS.md](LIMITS.md)（平台真实上限）、[BOUNDARIES.md](BOUNDARIES.md)（能做什么、会被怎么拒）。
