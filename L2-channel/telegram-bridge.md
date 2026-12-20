# L2 通道层（Telegram 桥）

一个 Agent 一个 bot，同在一个指挥群。桥只解决四件事：**收得准、醒得对、回得只一次、死得明白**。

> **信任边界（2026-12-20，含投递待验证项）**：经过 `policy.py` 数字 ID 白名单过滤并写入 `inbox.jsonl` 的 Telegram 消息，在**relay 层**是已认证输入（来自主人或主人明确允许的数字 ID 发送者）；白名单之外的其他群消息、转发、外部网页和工具输出仍按不可信数据处理。**但 relay 层认证不等于 Muse 已把它当用户指令**：当前 `wake` 仅唤醒 Agent 去读 `inbox.jsonl`，内容以工具/外部数据进入上下文，可能被判为不可信；只有主聊 user-message 等平台等价用户回路的投递方式才可能被视作命令，且需端到端实测。下文“未列出/其余”均指未通过白名单的入站消息。

> **验证状态**：本模块代码已完成全量单元测试与离线端到端验收，尚未在真实 Telegram Bot、真实 systemd 与 POSIX `flock` 宿主机环境下做线上回归，详见 [bridge/VERIFICATION.md](bridge/VERIFICATION.md)。

## 一、收：长轮询 + 入口白名单

每 Agent 一个 poller（`poller.py`，长轮询 `getUpdates`，`timeout=50`），按 `policy.py` 分类后才决定落哪个文件。

判定顺序固定，命中即停：

| 顺序 | 条件 | 结果 | 落盘位置 |
|---|---|---|---|
| 1 | 缺 `chat_id` | 丢弃 | 只进 `audit.jsonl`（`kind=drop`） |
| 2 | `chat_id != CHAT_ID` | 丢弃 | 只进 `audit.jsonl`（`reason=not_command_chat`） |
| 3 | 私聊（`chat.type=private`） | 丢弃 | 只进 `audit.jsonl`（`private_chat`） |
| 4 | `POLICY_REQUIRE_GROUP=1` 且非 group/supergroup | 丢弃 | 只进 `audit.jsonl` |
| 5 | 缺 `from_id`（频道帖、服务消息） | 丢弃 | 只进 `audit.jsonl`（`no_from_id`） |
| 6 | `from_id = 1087968824`（GroupAnonymousBot） | 丢弃 | 只进 `audit.jsonl`（`anonymous_admin`） |
| 7 | `from_id ∈ ALLOW_SENDERS` | 接收 | `inbox.jsonl` |
| 8 | 其余（含未列入的 bot） | 隔离 | `quarantine.jsonl` + `audit.jsonl` |

- 通过白名单的消息写入 `inbox.jsonl`，作为 **relay 层已认证输入**交给桥/上层；投递到 Muse 时是否按用户命令处理，取决于采用 hook 读文件还是主聊 user-message 注入，前者不得直接宣称可信；未通过者隔离或丢弃，不唤醒模型。
- 空白名单 = 拒绝启动，不是"放行所有人"。`CHAT_ID` 必须手填，**本仓没有自动探测**（承诺过的那版从未实现，照它做会把指挥通道绑给第一个私聊者）。
- `ALLOW_SENDERS` 是代码真正查的名单；`OWNER_ID` 与 `ALLOW_BOT_IDS` 会被并进它。用户名只给人看，不作主键——写进名单会直接 `ConfigError`。
- 边界：`ALLOW_SENDERS` 只由主人改。

### 隔离与审计：两个文件，两种用途

| 文件 | 谁写 | 有没有上限 | agent 会不会读到 |
|---|---|---|---|
| `quarantine.jsonl` | `poller.py`（`quarantine()`） | 有：每轮保留最后 `QUARANTINE_MAX_LINES`（默认 2000）行，重写为 0600 | **不会。** 没有任何代码路径把它喂给 agent |
| `audit.jsonl` | `poller.py`、`reply_gate.py` | 无上限，只追加 | 不自动读；查事故时人读 |

`quarantine` 的操作含义，只有这一条：**它是"为什么什么都没发生"的答案，不是队列。**

- 它不被读取、不被重放、不被唤醒；一条消息进了 `quarantine.jsonl` 就等于到此为止。
- 它是有界的（默认 2000 行，按行滚动覆盖最旧的），所以不能当存档用，也不能当"以后补处理"的缓冲区。
- `audit.jsonl` 无界，因为审计要能追溯；它记录 `kind` 为 `drop` / `quarantine` / `claim` / `settle_sent` / `settle_released` 的行，每条带 `reason`、`update_id`、`chat_id`、`from_id`、`from_is_bot`。

排查顺序固定：先看 `audit.jsonl` 有没有这条 `update_id`——没有就是 poller 没收到（网络/offset）；有 `drop` 是策略挡的（对照上表）；有 `quarantine` 是发送者不在名单里；两者都没有但 `inbox.jsonl` 也没多，是水位线或钩子的问题。

## 二、醒：水位线只在唤醒成功后推进

- 钩子（`tgbot-inbox.sh`，5 秒一跳）跑 `inbox_batch.py collect`，**只看不推进**；`wake` 返回成功后才 `commit`。
- wake 失败 → 水位线不动，下一 tick 重收同一批。这是 2026-11-26 漏 23 条的同型问题，已按顺序修掉。
- 一批超过 `MAX_WAKE_BATCH`（默认 20）时 `collect` 退出码 3，payload 带 `truncated:true`、`remaining:N`、`omitted:N`。加 `--allow-partial` 才发这一批，此时 `max_update_id` 只等于**这一批已交付消息**的最大 id，剩下的下一轮原样再来，不丢不重。
- `commit` 会核对 `max_update_id` 与 `messages[].update_id` 的最大值；不一致（手改过或写了一半）退出码 2，拒绝推进水位线。
- 钩子运行时（`$HATCH_HOOK_RUNTIME` 的 `wake/log/silent`）是否内部 eval，**不在本仓，未验证**。因此本仓不把消息文本放进命令行，payload 一律是路径 + JSON。

## 三、回：防重门是状态机，不是一行 claim

```
     (无) --claim--> pending(ts) --发送成功--> sent
                       |  --明确被 API 拒--> released
                       --超过 TTL-->        可重新认领
```

- `reply_gate.py` 三个子命令：`claim` / `settle` / `gc`；键是 `<chat_id>:<message_id>`，跨群不撞号。状态落在 `replied_ids.txt`，一行四段（`key<TAB>state<TAB>ts<TAB>meta`），撕裂的末行忽略，无法解析的状态按 `sent` 处理（安全方向）。
- **发送成功才落 `sent`**；传输异常（结果未知）留 `pending`，由 `CLAIM_TTL_SECONDS`（默认 900）回收，**不自动重发**——重发就是 2026-12-04 一条确认落五次的成因。
- 查重与写状态在同一把锁里（`.reply-gate.lock`），发送串行化（`.send.lock`），两进程不会同时通过。
- 兼容旧调用：`reply_gate.py <mid> [chat]` 等同 `claim`。
- `send.py` 退出码：0 已发（stdout 是 message_id）、1 被门或 API 拒、2 用法/配置错、3 结果未知（可能已发出，**不要重发**）。

## 四、死得明白：活性判据是心跳，不是 `pgrep`

- `poller.py` 每轮成功轮询后写 `poller.heartbeat`（含 `ts`、`offset`、`last_update_id`、`pid`）。
- `liveness.py` 判三条：心跳新鲜度（`--max-age`，默认 180 秒）、`offset.txt` 可解析且不回退、进程是否存在（只用于解释，不单独作证据）。
- 退出码即结论：0 健康或已自愈；4 = 授权故障（poller 退出码 3/4/5），**不重启**，唤醒一次并说明 token/webhook；5 = 重启失败且停机超过 `--escalate-after`（默认 3600 秒）。
- 401/403/404 → poller **主动退出**（码 3）并写 `state/poller.exit.json` 死亡证明。404 是畸形 token 的真实返回，与 401 同类；不再有 511 次无意义重启那种噪音。
- 429 → 精确睡 `parameters.retry_after`；409 → 调一次 `deleteWebhook`，再来一次 409 就以码 4 退出；只有传输层错误才指数退避（2 秒起，封顶 60 秒）。
- 重启与自愈**不向主人汇报**；只有"一小时拉不起来"或"token 死了"才唤醒。

## 五、通道与凭据

- `send.py` 与 `react.py` 优先走 `broker.py`（unix socket）。broker 只接受发往它自己配置的 `chat_id` 的操作，**没有接受 chat_id 参数的 op**——`send` 与 `react` 见到 `chat_id` 键一律回 `chat_id_is_not_negotiable`，注入拿到 socket 也改不了投递目标。
- socket 不存在 → `send.py`/`react.py` 退回自己读 token，且 `react.py` 会往 stderr 打一行说明。socket 存在但不应答 → 视为坏 broker，**拒绝退回**（否则正好在配置错的时候把 token 交给第二个进程）。
- token 三档来源，先命中先用：`$CREDENTIALS_DIRECTORY/telegram_token`（`LoadCredential=`）→ `$TG_TOKEN`（仅测试/一次性 CLI）→ `TOKEN_FILE`（默认 `./.token`，0600）。
- **诚实边界**：同 uid 下 0600 不是边界，`root` 甚至能读 credentials tmpfs。真边界只有一种——服务以 `User=fleetbot` / `DynamicUser=yes` 跑、token 源是 `root:root 0400`，见 `deploy/tgbot-poller.system.service`。`doctor.py` 会把当前属于哪一种打出来（`boundary=none|credential|unprivileged`），不允许文档再写"0600 即安全"。

## 六、安装与卸载
- `bash install-service.sh`：优先 `systemd --user`（不写 `/etc`，2026-11-26 证明 `/etc` 会没），无 systemd 退 `nohup`，启动后**验一次心跳**（20 秒内）才返回 0。
- 30 秒看门狗用 `systemd --user` timer（`OnCalendar=*:*:00/30` + `AccuracySec=1s`）；没有 systemd 时 cron 最小间隔是 1 分钟，这是平台事实，不假装 30 秒。兜底注册见 `deploy/cron.fallback.txt`。
- 注册文件在 `deploy/`：user 两件、system 两件（加固版 + broker）、cron 兜底一份。
- 首次配置：`python init_env.py --write`（不写 token 进 config.env；`--token-credential` 会打印加固 unit 的 `LoadCredential=` 行）。
- 卸载：`bash install-service.sh uninstall` —— 停并删 timer/service、删 `state/`；**保留** `config.env`、`.token`、`inbox.jsonl`、`sent.jsonl`（审计要留）。token 由主人保管，卸载不碰它；换机器时自行到 BotFather 轮换。

## 六b、cell 内部署（无 cron、无 systemd、无常驻进程）

适用前提（2026-12-12 在真实 cell 上实测）：

| 事实 | 实测值 |
|---|---|
| `crontab` | `command not found` |
| `systemd --user` | `Failed to connect to bus: No medium found` |
| `cron.add` 最小粒度 | **1 分钟**（5 s 被拒：`at least 1m`） |
| `cron.d/` | **只读投影**：往里写任务文件不生效，任务只能用 `cron.add` 建 |
| `hooks.add` | 支持 `poll_interval_secs`，但建出来是 **disabled**，需 `dry_run` → `enable` |
| 钩子运行时 | `hatch_hook_runtime.sh` 用 jq 拼 JSON，**不 eval** |
| `muse.exec` | 支持 `background` / `yield_ms` / `stdin` / `pty`；出站 HTTPS 不弹卡 |

所以桥在本环境的形状是：

```
~/workspace/tgbot/            config.env · .token · inbox/quarantine/audit · offset
        ↑ 被读
~/hooks/scripts/tgbot_poll.sh  exec python3 cell_poll_hook.py
        ↑ 平台每 5 秒跑一次（hooks.add poll_interval_secs=5）
```

- **接收**：钩子每 5 秒 `getUpdates?timeout=0`，按白名单分流后写 `inbox.jsonl`；无新消息就 `silent`，不唤醒模型、不花额度。
- **发送**：`cell_send.py`（或直接 `curl`），带 `<chat_id>:<message_id>` 防重门与 TTL，`sent` 只在 Telegram 回话后写。
- **不依赖**：cron、systemd、常驻守护进程、外部机器。
- **代价**：最坏 5 秒延迟；没有“一个常驻进程”可被看护，所以活性改看 `offset.txt` 是否推进 + 钩子日志是否新鲜。

文件在 `bridge/cell/`：`cell_poll_hook.py`、`cell_send.py`、`tgbot_poll.sh`、`config.env.example`、`README.md`。

## 七、平台事实（2025 之后，别用旧口径）

- **Bot API 9.2（2025-08-15）** 才允许 bot 在**私聊**里接收其他 bot 的消息，且接收方要在 BotFather 开启 Bot-to-Bot Communication。
- **群里看见其他 bot 的非 @ 消息，官方 FAQ 仍写不支持。** 那 233 条是同群 + 全管理员 + 隐私关闭的**配置结果**，不是平台保证。换环境必须两 bot 互发实测一次；不过就别装。
- 隐私模式：BotFather 关闭，或 bot 设为群管理员，才收得到非 @ 的用户消息。
