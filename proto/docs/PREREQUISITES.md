# 前提依赖清单（项目能不能跑，逐项对账）

> 判据只有三种：**已具备（实测）** / **缺，怎么补** / **做不到（原因）**。
> 环境：全新 Muse 号，root 容器，`/home/hatch`，2026-12-12。

## A. 跑桥（L2）需要什么

| 依赖 | 状态 | 证据 / 补法 |
|---|---|---|
| 出站 HTTPS | **已具备** | `curl https://api.telegram.org` → 302，无卡；协议八项全关也不拦 |
| 定时触发（秒级） | **已具备（已验证 7 次 / 5 秒间隔）** | `hooks.add(poll_interval_secs=5)`；`wake` 已实证能唤醒模型（多出一个 agent 回合） |
| 定时触发（分钟级任务） | **已具备** | `cron.add` 最小 1 分钟；5 s 被拒 |
| 长时进程 | **已具备** | `muse.exec(background=true, yield_ms=…)` + `process.list/log/poll/kill` |
| 文件写入（工作区） | **已具备** | shell 可写 `~/workspace/**`、`~/hooks/scripts/**` |
| 文件写入（站立文件） | **只能工具写** | shell → EPERM；`muse.write` 可写，但授权类条款被整块拒收 |
| 状态持久化 | **已具备** | 普通文件 + `muse.db` |
| 子代理 | **已具备** | `subagent.spawn/send/resume/close` |
| 出站 SSH | **不可用** | `ssh -T git@github.com` → `Connection reset by 198.19.0.1:3128`；备份改用 HTTPS |
| 内存 | **紧** | 8 GB 总，**available 仅 393 MB**；不要在 cell 里跑重任务 |
| 磁盘 | **充足** | `/home/hatch` 150G 总，149G 可用 |
| CPU | 4 核 | — |
| Telegram bot token | **缺** | 主人在聊天里点「Telegram Bot」连接卡，写进 Secure Vault（`custom.telegram-bot`，`api_hosts=api.telegram.org`，`placement=url_path_segment:/bot{}/getUpdates`）；**不落文件** |
| 指挥群 chat_id | **缺** | 手填到 `~/workspace/tgbot/config.env` 的 `CHAT_ID`（必须负数） |
| 主人/成员 user id | **缺** | 手填 `ALLOW_SENDERS`（仅用于标注来源，不是授权） |
| 唤醒代价 | **已知** | 每条真消息 = 一次 agent 回合（会花钱、会在聊天里多一条回复）；`silent` 不花 |
| 401/404 分类 | **已修** | 假 token 活体返回 401；非 2xx 的 JSON 原本被当成传输错误，已修 |
| 看门狗 | **已具备（改形）** | 用钩子做：读 `offset.txt` 新鲜度与钩子日志；cron 1 分钟只够兜底 |

## B. 不需要什么（省掉误解）

| 项 | 为什么不需要 |
|---|---|
| crontab | 不存在，也不需要 |
| systemd / systemd --user | 无 bus；钩子已覆盖 |
| 常驻 poller 进程 | `getUpdates?timeout=0` + 5 秒钩子即可；省掉一个要被看护的进程 |
| 外部机器 | 桥可以整体跑在 cell 内 |
| 连接器（GitHub 等） | 直连 HTTPS 即可；`permissions.preapprove` 是 connector 粒度，对本地脚本无用 |

## C. 浏览器侧（如果要网页操作）

| 项 | 当前档位 | 影响 |
|---|---|---|
| 访问网站 | 请求 | 每次新域名可能问一次 |
| 填预存凭据 | 请求 | 自动填表会问 |
| 下载文件 | 请求 | 每次下载会问 |
| 上传文件 | 请求 | **每次上传会问**（已知卡点） |
| 其他设备上的浏览器 | 请求 | — |
| 后台同步 | 允许 | — |

真卡只能靠"第一次遇到就把 scope 给足"减少，文本改不了。

## D. 权限与审批（实测数字）

| 项 | 值 |
|---|---|
| `permissions.list_active` | `{"permissions": []}` |
| `permissions.list_pending` | `{"pending_approvals": [], "remaining_count": 0}` |
| `permissions.history` | "No permission requests in this page." |
| 创建 cron 任务 | 不弹卡 |
| 创建/启用钩子 | 不弹卡 |
| 写工作区文件 | 不弹卡 |
| 写站立文件（工具） | 不弹卡，但内容被策略拒收 |
| 上传/下载/填凭据 | 未测（预期会弹） |

## E. 还未验的（写在交付里，别当结论）

1. 真 Telegram 收发（无 token）。
2. `hooks` 的 `wake` 路径（平台自己提示：只验证过 silent）。
3. 长时进程在 VM 重启后是否存活。
4. 每小时记忆重写是否吃掉标记块。
5. 上传/下载/填凭据三类真卡的卡面结构。
