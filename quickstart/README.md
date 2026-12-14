# Quickstart：从克隆到"群里能派活"

**只写本仓真正做到的事。** 每一步都能用 `ls` 或 `--help` 验；没验过的地方标"未验证"。

总时间约 25 分钟（不含 Muse 侧等待与 Telegram 建 bot）。

---

## 0. 前置

- 一个 Muse 账号，已登录。
- 一个 Telegram 账号（你本人）。
- 一台你能控制的 Linux 机器跑桥（VM / 容器 / 本机 WSL）。本指南面向**独立宿主机/外部 Linux 容器**的常驻桥部署；若要在 Muse Cell 内部无 `systemd`/无 `cron` 运行，见 [`L2-channel/bridge/cell/README.md`](../L2-channel/bridge/cell/README.md)。
- 机器上有 `python3`。没有的话装脚本会直接报"找不到 python3"，不会假装成功。

---

## 1. 拿目录

```bash
git clone https://github.com/Zoupidan/multi-agent-fleet.git
cd multi-agent-fleet/L2-channel/bridge
ls
```

你应该看到：`poller.py send.py reply_gate.py inbox_batch.py policy.py liveness.py broker.py init_env.py doctor.py acceptance.py install-service.sh`。

---

## 2. 建 bot（2 分钟）

`@BotFather`：

1. `/newbot` → 起名 → 拿到 token（形如 `123456789:AA...`）。
2. `/mybots` → 选这个 bot → **Bot Settings → Group Privacy → Turn off**。

**token 不进聊天。** 可以直接写进目标机器上的临时文件，下一步 `init_env.py --token-file` 读它。

---

## 3. 建指挥群（1 分钟）

1. 建群 → **升级为超级群** → 设为**私有** → 开启"进群需批准"。
2. 把 bot 拉进群，设为**管理员**（管理员按钮比隐私开关更可靠）。

**`chat_id` 必须手填，本仓没有自动探测。** 取法：

```bash
curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates" \
  | python3 -c "import json,sys; print(json.load(sys.stdin)['result'][-1]['message']['chat']['id'])"
```

> 为什么不能自动探测：任何"取收件箱第一条"的实现，都把指挥通道绑给**第一个给 bot 发消息的人**。那是漏洞，不是便利。

---

## 4. 生成配置（3 分钟，这一步决定谁能下命令）

**交互式：**

```bash
python3 init_env.py
```

它按顺序问：token（用 `getMe` 验一次，只打印 `@用户名` 和 `id`，不回显 token）→ `chat_id` → 你的 user id → 允许指挥的 bot id 列表。然后打印将要写入的 `config.env`，默认**不写**。

**非交互式（CI / 脚本）：**

```bash
printf '%s' '<TOKEN>' > /tmp/tg.token
python3 init_env.py \
  --token-file /tmp/tg.token \
  --chat-id -1001234567890 \
  --owner-id 111111111 \
  --allow-bot-ids 222222222,333333333 \
  --write
rm -f /tmp/tg.token
```

它拒绝三件事，且拒绝时**不写任何文件**：

- 正数 `CHAT_ID`（那是用户 id，不是群）；
- 空白名单（`policy.py` 也不会启动，宁可"没人能指挥"，不要"谁都能指挥"）；
- 非数字 id（用户名不作身份，改个名就变）。

**token 落在哪：**

| 方式 | 结果 | 边界 |
|---|---|---|
| 默认 | 写 `./.token`（0600） | **不是边界**：同 uid 的 agent 能读。只保证不进备份、不进仓、不进聊天 |
| `--token-credential` | 不写 token，打印 `LoadCredential=` 与 `User=fleetbot` 的系统 unit 行 | 真边界：服务以低权用户跑，token 源 `root:root 0400` |

要真边界就选第二种，然后按 `deploy/tgbot-poller.system.service` 手工装（需要 root 一次）。

---

## 5. 自检（1 分钟）

```bash
python3 doctor.py
```

十二行，每行都是这台机器上的事实：

| 行 | 说明 |
|---|---|
| `config.allowed_senders` | 白名单能否构成一个可用策略 |
| `config.file` | `config.env` 在不在、能不能解析 |
| `config.ids_numeric` | 白名单里有没有混进用户名 |
| `token` | 能不能加载（只显示长度与末 4 位）+ 当前边界类型 |
| `token.not_in_config` | token 有没有漏进 `config.env`（有就是 blocker，且要求轮换） |
| `lock` / `dirs` | 锁原语可用、状态目录可写 |
| `filesystem` | 块大小/空间；`flock` 必须在本地盘 |
| `systemd` | 有没有 `systemctl`（没有就走 nohup） |
| `token_mode` | POSIX 上是否为 0600 |
| `heartbeat` | 第一次轮询前会是 `n`，正常 |
| `exit_certificate` | 有没有"死亡证明"；陈旧的不能压倒新心跳 |

退出码 `0` 全过、`1` 至少一个 blocker。

---

## 6. 离线验收（1 分钟，不需要账号）

```bash
python3 acceptance.py
```

六条事实，每条一行 `PASS`，最后 `summary: 6 passed, 0 failed`，退出码 0。它把模块复制到临时目录再导入，**不碰你的桥目录，不联网，不起进程**。

想看细节：`python3 acceptance.py --verbose`；想留现场：`--keep`。

代码级验收：`python3 -m pytest tests -q`（Linux 下 127 passed，Windows 下 124 passed / 3 skipped；3 个 skip 为 POSIX 平台差异项，见 [VERIFICATION.md](../L2-channel/bridge/VERIFICATION.md)）。

---

## 7. 装服务（1 分钟）

先看它要写什么：

```bash
bash install-service.sh --dry-run
```

确认后：

```bash
bash install-service.sh
```

它做三件事：写 `systemd --user` 的 poller + 30 秒 liveness timer → 启动 → **验一次心跳**才返回 0。没有 systemd 就退 `nohup`。**从不写 `/etc`**（避免无状态容器/VM 重启丢失 `/etc` 下的 unit 定义）。

验证：

```bash
python3 inbox_batch.py show
# {"watermark": 0, "inbox_lines": 0, "heartbeat_age_s": 3.2}
```

卸载（保留 token、`config.env`、`inbox.jsonl`、`sent.jsonl`，删掉 timer/service 与 `state/`）：

```bash
bash install-service.sh uninstall
```

---

## 8. 端到端三连（5 分钟）

| 检查 | 命令 / 动作 | 通过判据 |
|---|---|---|
| 收得到 | 群里发一条**不带 @** 的消息 | `inbox.jsonl` 多一行 |
| 不许收 | 一个不在名单里的账号（或另一个 bot）在群里说话 | `inbox.jsonl` **不变**；`quarantine.jsonl` 多一行；`audit.jsonl` 有 `drop`/`quarantine` |
| 只回一次 | `python3 reply_gate.py 41` 两次 | 第一行 `ALLOW`，第二行 `DENY already_sent`/`pending_*` |

第二条最容易漏测。它证明白名单不是在提示词里，而是在**写盘前**。

---

## 9. 装记忆包（5 分钟）

见 [`L1-memory/INSTALL.md`](../L1-memory/INSTALL.md)。**主人亲手粘贴**，不要让 Muse 自己装（它会拒绝，且拒得对）。验收跑 V0–V6，不是旧版"四场景"。

---

## 10. 你现在有什么（如实）

| 有 | 没有 |
|---|---|
| 收指定群、指定发送者的消息 | 真 bot 的写入路径实测（`sendMessage` 只经过脚本化响应） |
| 白名单在写盘前生效 | 真 systemd 上的 enable 记录 |
| 水位线只在唤醒成功后推进，截断可见 | POSIX `flock` 的实机执行 |
| 防重门带 TTL，崩溃可恢复 | `$HATCH_HOOK_RUNTIME` 是否 eval payload |
| 心跳判活；401/404 不盲目重启 | 30 秒 timer 的实际精度 |
| token 可选真边界（加固部署） | 新号冷启动耗时与弹卡次数 |

完整清单与"怎么把上面变成实测"：[`L2-channel/bridge/VERIFICATION.md`](../L2-channel/bridge/VERIFICATION.md)。
