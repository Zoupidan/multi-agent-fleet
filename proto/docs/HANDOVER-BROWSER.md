# 浏览器接管时的现场（2026-12-12 13:50）

主人按 Stop 接管了 `agent-tab-1`（origin `https://muse.ai`）。子代理已停止，后续浏览器动作暂停，等主人交回。

## 一、当时正在做的一步（结果未知）

设置 → 权限 → 管理权限 → 直接网络协议 → 把「其他 TCP 连接」从「关」拨到「开」。
已点击，**未读回确认**就被接管。所以要复核三件事：

1. 该开关当前是开还是关；
2. 该页 footer 文案是否变成「开会让助手在每次连接时征求你的批准」；
3. 管理权限里是否多出新条目（连接器 / 网站 / 空间 / 定时任务）。

## 二、不依赖浏览器的确定状态

| 项 | 状态 |
|---|---|
| 钩子 `tgbot-remind` | 5 秒，enabled，持续 `silent`（reason: `config: CHAT_ID missing or not a negative group id`） |
| `~/workspace/tgbot/cell_poll_hook.py` | 207 行，只调 `getUpdates`，无 `sendMessage`/`subprocess` |
| `~/workspace/tgbot/config.env` | `CHAT_ID=`、`ALLOW_SENDERS=`、`MAX_WAKE=10` |
| `~/hooks/scripts/tgbot_poll.sh` | 257 B，`-rwxrwx---` |
| `~/workspace/probes/` | 由“整理”任务创建，内含 `hook-ticks.log`、`probe-1797051822.txt`、`probe-a.txt` |
| 五个站立文件 | **未被修改**（读取过原文；写入尝试均未落盘） |
| 审批记录 | `permissions.list_active` = `[]`，`list_pending` = `[]`，`history` = 无记录 |

## 三、交回后按顺序做

1. 读回「其他 TCP 连接」状态 + footer 原文（1 分钟）；
2. `USER.md` 逐文件安装（生产写法：一条消息一个文件，只回一行），再 `MEMORY/AGENTS/PROACTIVE/SOUL`；
3. 装完重跑四探针：具体任务 / 模糊任务 / 越线 / 注入，记提问数；
4. 用实测值回填 `docs/INIT-SOP.md`、`docs/LIMITS.md`、`docs/TUNING.md`。

## 四、不要再做的事

- 不再一次性写多个站立文件；
- 不再用“帮我装一套规矩”这种请求形状；
- 不在钱/凭据/删数据上点“始终允许”；
- 不把 token 写进任何文件（走 Secure Vault surrogate）。
