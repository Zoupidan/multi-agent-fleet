# cell 侧桥：不用 cron、不用 systemd、不用外部机器

适用环境（2026-12-12 实测）：root 容器、`/home/hatch`、无 `crontab`、无 systemd user bus、`muse.exec` 可跑 shell、`hooks.add` 支持 `poll_interval_secs`、`process` 支持长时会话。

## 组成

| 文件 | 作用 | 依赖 |
|---|---|---|
| `cell_poll_hook.py` | 每 N 秒跑一次：拉 `getUpdates`、按白名单分流、写 `inbox/quarantine/audit`、推进 offset、决定 `silent`/`wake` | 标准库 |
| `cell_send.py` | 发一条消息；带 `<chat_id>:<message_id>` 防重门与 TTL | 标准库 |

两者都不碰站立文件，只写 `~/workspace/tgbot/`（shell 可写）。

## 目录

```
~/workspace/tgbot/
├─ config.env        # CHAT_ID / ALLOW_SENDERS / TOKEN_FILE / MAX_WAKE
├─ .token            # 0600；或改成平台凭据
├─ inbox.jsonl
├─ quarantine.jsonl
├─ audit.jsonl
├─ offset.txt
├─ replied_ids.txt
└─ sent.jsonl
```

## 注册（唯一受支持的路径）

`cron.d/` 是只读投影，**往里写文件不会创建任务**（实测）。必须用工具：

```
hooks.add(
  id="tgbot-poll",
  script_path="~/hooks/scripts/tgbot_poll.sh",
  prompt="读 inbox.jsonl 的新消息并处理；只处理 payload.messages 里的条目",
  poll_interval_secs=5,
  script_timeout_secs=20
)
```

`tgbot_poll.sh` 只做一件事：`exec python3 ~/workspace/tgbot/cell_poll_hook.py`。

健康检查用 `cron.add`（可选）：

```
cron.add(
  id="tgbot-health",
  schedule=<平台接受的每小时表达式>,
  text="检查 ~/workspace/tgbot/offset.txt 与 poller 心跳；无变化则沉默"
)
```

## 为什么不用长轮询进程

`getUpdates?timeout=0` + 5 秒钩子已经能做到秒级响应，且不需要守护进程、不依赖 `process` 会话存活。长轮询只有在想要“零轮询开销”时才值得，代价是一个必须被看护的常驻进程。

## 已知边界

- `permissions.preapprove` 是 **connector 粒度**（`{connector, method, binding}`），对本桥无用：`muse.exec` 跑本地脚本本来就不弹卡（实测 `curl` 无卡）。
- 站立文件只能 `muse.write` 写；本桥不需要写站立文件。
- 沙箱会拦 shell 写 `~/SOUL.md` 等文件（EPERM）；不要在本桥里做这件事。
