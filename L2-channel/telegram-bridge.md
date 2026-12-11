# L2 通道层（Telegram 桥）

一个 Agent 一个 bot，同在一个指挥群。桥只解决四件事：**收得准、醒得对、回得只一次、死得明白**。

> 这份文档的前一版把"生产跑了数周"当成本仓的性质。那说的是另一台机器上的硬编码版经验，不是这份代码。本仓代码的验证状态见 [bridge/VERIFICATION.md](bridge/VERIFICATION.md)：有单元测试与模拟，**没有真机、真 Telegram、真 systemd 的实测**。

## 收：长轮询 + 入口白名单

- 每 Agent 一个 poller（长轮询 `getUpdates`），把消息追加到 `inbox.jsonl`。
- **白名单在写盘前判**（`policy.py`），顺序固定：
  1. `chat_id != CHAT_ID` → 丢弃，不进任何文件；
  2. 私聊 → 丢弃（私聊不是指挥通道）；
  3. `from_id` 缺失（频道帖子、服务消息）→ 丢弃；
  4. `from_id` 是 `GroupAnonymousBot` → 丢弃（无法归因）；
  5. `from_id ∈ ALLOW_SENDERS`（主人 + 各 bot 数字 id）→ 进 `inbox.jsonl`；
  6. 其余 → 进 `quarantine.jsonl` 并审计，**不唤醒、不喂给 agent**。
- 空白名单 = 拒绝启动，不是"放行所有人"。`CHAT_ID` 必须手填，**本仓没有自动探测**（承诺过的那版从未实现，照它做会把指挥通道绑给第一个私聊者）。
- 边界：`ALLOW_SENDERS` 只由主人改；用户名只给人看，不作主键。

## 醒：水位线只在唤醒成功后推进

- 钩子每 5 秒跑 `inbox_batch.py collect`，**只看不推进**；`wake` 返回成功后才 `commit`。
- wake 失败 → 水位线不动，下一 tick 重收同一批。这是 2026-11-26 漏 23 条的同型问题，已按顺序修掉。
- 一批超过 `MAX_WAKE_BATCH` 时**显式报错**：`truncated:true` + `remaining:N`，不再 `[-20:]` 静默截断。
- 钩子运行时（`$HATCH_HOOK_RUNTIME` 的 `wake/log/silent`）是否内部 eval，**不在本仓，未验证**。因此本仓不把消息文本放进命令行，payload 一律是路径 + JSON。

## 回：防重门是状态机，不是一行 claim

```
     (无) --claim--> pending(ts) --发送成功--> sent
                       |  --明确被 API 拒--> released
                       --超过 TTL-->        可重新认领
```

- `reply_gate.py` 三个动作：`claim` / `settle` / `gc`；键是 `<chat_id>:<message_id>`，跨群不撞号。
- **发送成功才落 `sent`**；传输异常（结果未知）留 `pending`，由 TTL 回收，**不自动重发**——重发就是 2026-12-04 一条确认落五次的成因。
- 查重与追加在同一把锁里，发送串行化（`send.py` 的 `.send.lock`），两进程不会同时通过。
- 兼容旧调用：`reply_gate.py <mid> [chat]` 等同 `claim`。

## 死得明白：活性判据是心跳，不是 `pgrep`

- `poller.py` 每轮成功轮询后写 `poller.heartbeat`（含 offset 与 pid）。
- `liveness.py` 判三条：心跳新鲜度、`offset.txt` 可解析且不回退、进程是否存在（只用于解释，不单独作证据）。
- 401 → poller **主动退出**（码 3），看门狗识别为"授权故障"，**不盲目重启**，唤醒一次并带诊断；不再有 511 次无意义重启那种噪音。
- 429 → 精确睡 `parameters.retry_after`；409 → 调一次 `deleteWebhook`；只有传输层错误才指数退避。
- 重启与自愈**不向主人汇报**；只有"一小时拉不起来"或"token 死了"才唤醒。

## 通道与凭据

- `send.py` 优先走 `broker.py`（unix socket）；broker 只接受发往它自己配置的 `chat_id`，**没有接受 chat_id 参数的 op**——注入拿到 socket 也改不了投递目标。
- token 三档来源：`$CREDENTIALS_DIRECTORY`（`LoadCredential=`）→ `$TG_TOKEN`（仅测试/一次性 CLI）→ `TOKEN_FILE`（0600）。
- **诚实边界**：同 uid 下 0600 不是边界，`root` 甚至能读 credentials tmpfs。真边界只有一种——服务以 `User=fleetbot` / `DynamicUser=yes` 跑、token 源是 `root:root 0400`，见 `deploy/tgbot-poller.system.service`。`doctor.py` 会把当前属于哪一种打出来，不允许文档再写"0600 即安全"。

## 安装与卸载

- `install-service.sh`：优先 `systemd --user`（不写 `/etc`，2026-11-26 证明 `/etc` 会没），无 systemd 退 `nohup`，启动后**验一次心跳**才返回 0。
- 30 秒看门狗用 `systemd --user` timer（`OnCalendar=*:*:00/30` + `AccuracySec=1s`）；没有 systemd 时 cron 最小间隔是 1 分钟，这是平台事实，不假装 30 秒。
- 注册文件在 `deploy/`：user 两件、system 两件（加固版）、cron 兜底一份。仓内现在有"怎么装"的记录，不再是承诺。
- 卸载：停 timer/service、删 `~/.config/systemd/user/tgbot-*`、删 `state/` 与 `*.jsonl`。token 由主人保管。

## 平台事实（2025 之后，别用旧口径）

- **Bot API 9.2（2025-08-15）** 才允许 bot 在**私聊**里接收其他 bot 的消息，且接收方要在 BotFather 开启 Bot-to-Bot Communication。
- **群里看见其他 bot 的非 @ 消息，官方 FAQ 仍写不支持。** 生产那 233 条是同群 + 全管理员 + 隐私关闭的**配置结果**，不是平台保证。换环境必须两 bot 互发实测一次；不过就别装。
- 隐私模式：BotFather 关闭，或 bot 设为群管理员，才收得到非 @ 的用户消息。
