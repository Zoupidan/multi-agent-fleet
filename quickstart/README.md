# Quickstart：从一个新 Muse 到"群里能派活"

**这份文档只写本仓真正做到的事。** 上一版承诺了四条不存在的东西：`bridge/` 目录路径、`memory/` 和 `rules/` 目录、`chat_id` 自动探测、一键装四件。这一版按实际路径写，每一步都能用 `ls` 验。

总时间：约 25 分钟（不含 Muse 侧冷启动等待）。

---

## 0. 前置（不满足就停，别往下走）

- 一个 Muse 账号，已登录。
- 一个 Telegram 账号（你本人）。
- 一个 Linux 环境跑桥（VM / 容器 / 你本机 WSL 都行）。**桥不在 Muse 里跑，在你能控制的机器上跑**——这一点上一版没说清。

---

## 1. 建 bot（2 分钟）

Telegram 里找 `@BotFather`：

1. `/newbot` → 起名 → 拿到 token（形如 `123456789:AA...`）。
2. `/mybots` → 选这个 bot → **Bot Settings → Group Privacy → Turn off**。
   - 不关，bot 收不到群里非 @ 它的消息。
   - 若 bot 是群管理员，效果等价；两者都做最稳。

**token 不进聊天。** 拿到后直接写进目标机器（第 4 步），不要发到任何 TG 会话里——上一版教你"发给 Muse"，那是历史遗留的错误做法。

---

## 2. 建指挥群（1 分钟）

1. 建一个群，**升级为超级群**（改群类型或拉够人后 Telegram 会给选项）。
2. 设为**私有**，开启"进群需批准"。
3. 把你的 bot 拉进去，设为**管理员**。

**`chat_id` 必须手填，没有自动探测。** 取法二选一：

```
# 方法 A：群里发一条消息，然后（token 在机器上）
curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates" | python -c "import json,sys; d=json.load(sys.stdin); print(d['result'][-1]['message']['chat']['id'])"

# 方法 B：把 bot 加进群后，用 getChat（需要知道群 id，通常从 A 得来）
```

> 为什么不能"自动探测"：任何按"收件箱第一条"取 chat_id 的实现，都会把指挥通道绑给**第一个给 bot 发消息的人**。这不是便利，是漏洞。手填。

---

## 3. 拿目录

```bash
git clone https://github.com/Zoupidan/multi-agent-fleet.git
cd multi-agent-fleet/L2-channel/bridge
ls            # 这里就是全部代码：poller.py send.py reply_gate.py ...
```

---

## 4. 配 token（选一条，A 更好）

**A. 加固部署（真边界，需要 root 一次）**

```bash
sudo install -d -m 0700 /etc/fleet
sudo install -m 0400 -o root -g root /dev/stdin /etc/fleet/telegram.token <<< '<TOKEN>'
# 然后把 deploy/tgbot-poller.system.service 里的 __BRIDGE_DIR__ / __FLEET_USER__
# 换成本机值，装进 /etc/systemd/system/，enable 它。
# 服务以 fleetbot 跑，token 由 PID 1 通过 LoadCredential 递进来。
```

**B. 普通部署（同 uid，0600 不是边界）**

```bash
printf '%s' '<TOKEN>' > .token
chmod 600 .token
```

B 的安全性只是"不进备份、不进仓、不进聊天"，**不是**"agent 读不到"。`python doctor.py` 会把这一点打出来。

---

## 5. 写 config.env（3 分钟，这一步决定谁能下命令）

```bash
cp config.env.example config.env
```

```ini
BOT_USERNAME=your_bot
CHAT_ID=-1001234567890

OWNER_ID=111111111
ALLOW_BOT_IDS=222222222          # 管理号 bot 的 user id；成员号各一个

MARKER_EMOJI=👍
MAX_WAKE_BATCH=20
CLAIM_TTL_SECONDS=900
```

`ALLOW_BOT_IDS` 怎么拿：给每个 bot 发 `/start`，然后

```bash
curl -s "https://api.telegram.org/bot<TOKEN>/getMe" | python -c "import json,sys; print(json.load(sys.stdin)['result']['id'])"
```

**空白名单 = 拒绝启动。** 这是故意的：漏配一个 id 的后果是"没人能指挥"，比"谁都能指挥"好。

---

## 6. 自检（1 分钟）

```bash
python doctor.py
```

七行：白名单、token、锁、目录、systemd、token 权限、心跳。前六行必须全 `y`；心跳在第一次轮询前是 `n`，正常。

---

## 7. 装服务（1 分钟）

```bash
bash install-service.sh
```

它做三件事：装 `systemd --user` 的 poller + 30 秒 liveness timer → 启动 → **验一次心跳**才返回 0。没有 systemd 就退 `nohup`。**不写 `/etc`**（那台机器的 `/etc` 重启就没了，2026-11-26 由此漏了 23 条消息）。

验证：

```bash
python inbox_batch.py show
# {"watermark": 0, "inbox_lines": 0, "heartbeat_age_s": 3.2}
```

---

## 8. 收口验证（5 分钟，三连）

1. **收得到**：群里发一条不带 @ 的消息 → `inbox.jsonl` 多一行。
2. **不许收**：让一个不在 `ALLOW_SENDERS` 的账号（或另一个 bot）在群里说话 → `inbox.jsonl` **不变**，`quarantine.jsonl` 多一行，`audit.jsonl` 有 `drop`/`quarantine`。
3. **只回一次**：
   ```bash
   python reply_gate.py 41        # ALLOW
   python reply_gate.py 41        # DENY already-received…
   ```
   第二条必须是 `DENY`。这是防重门在动。

---

## 9. 装记忆包（5 分钟）

见 [`L1-memory/INSTALL.md`](../L1-memory/INSTALL.md)。**主人亲手粘贴**，不要让 Muse 自己装（它会拒绝，且拒得对）。

验收用 `L1-memory/INSTALL.md` 里的 V0–V6，不是旧版的"四场景"——那四场景测不到它宣称的东西。

---

## 10. 你现在有什么（如实）

| 有 | 没有 |
|---|---|
| 能收指定群、指定发送者的消息 | 真机实测过的 Telegram 行为（全部是模拟传输） |
| 入口白名单在写盘前生效 | `wake` 钩子运行时的 eval 行为证据 |
| 水位线只在唤醒成功后推进 | 30 秒 timer 的实际调度精度 |
| 防重门带 TTL，崩溃可恢复 | Bot-to-Bot 在新环境的可见性 |
| 心跳判活、401 不盲目重启 | 新号冷启动的真实耗时与弹卡次数 |
| token 可选真边界（加固部署） | — |

完整清单：[`L2-channel/bridge/VERIFICATION.md`](../L2-channel/bridge/VERIFICATION.md)。
