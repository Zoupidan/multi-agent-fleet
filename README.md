# multi-agent-fleet

一套把 N 个 Muse 账号收口到一个管理号的通道与规矩包。你只和管理号说话、或在指挥群里说话。

衡量标准只有一条：你被打扰的次数有没有下降（审批弹窗、请示、重复提问、已结案重提）。任何设计只要让你多点一次，就是错的。

## 成熟度（照实写）

| 层 | 状态 | 证据 |
|---|---|---|
| L0 原则 | 文档 | 无代码 |
| L1 记忆调教 | 可装，主人亲手粘贴 | 三块 + [INSTALL.md](L1-memory/INSTALL.md)；卸载与"标记块过夜还在"未验证 |
| L2 通道 | 代码齐，离线证明通过，未上真机 | `acceptance.py` 六项离线全过 + `pytest` 114 passed / 3 skipped；真 Telegram 写入、真 systemd、POSIX `flock` 无证据，见 [VERIFICATION.md](L2-channel/bridge/VERIFICATION.md) |
| L3 自动化 | 文档 | 无代码 |
| L4 看板 | 已砍 | 只留事故复盘 |
| L5 军团 | 文档 | 入伙按"每号主人装一次"改写 |

一句话：**这份代码在离线环境下被证明过，没有被线上环境证明过。** 上一版 README 写"已经在真实生产环境跑了数周"，那说的是另一台机器上的硬编码版经验，不是本仓代码；本仓是脱敏 + 配置化改写，从未在生产跑过。

## 分层

```
L5 军团协作层    多 Agent：经理/成员、入伙、身份预授权、备份
      ↑ 依赖
L4 任务看板层    已砍（只留 fleet-management.md 作事故复盘）
      ↑ 依赖
L3 自动化层      cron / 钩子 / 心跳：哑脚本 vs Agent 分工
      ↑ 依赖
L2 通道层        TG 桥：poller、白名单、水位线、防重门、看门狗、token 代理
      ↑ 依赖
L1 记忆调教层    站立文件、规矩包：让 Agent 不再请示、不再说教
      ↑ 依赖
L0 设计原则      防呆、只增不覆盖、审批最小化
```

- [quickstart/](quickstart/README.md) — 从 clone 到桥跑起来，命令按顺序可复制
- [L1-memory/](L1-memory/README.md) — 记忆调教层
- [L2-channel/](L2-channel/telegram-bridge.md) — 通道层（含 [验证状态](L2-channel/bridge/VERIFICATION.md) 与 [部署模板](L2-channel/bridge/deploy/README.md)）
- [L3-automation/](L3-automation/README.md) — 自动化层
- [L5-fleet/](L5-fleet/README.md) — 军团协作层

## 三条硬约束（决定了整套设计的上限）

1. **审批卡在聊天外渲染**，由 Sentinel 决定，任何文本都关不掉。所以只做"第一次遇到就把 scope 给足"，不做"别弹卡"。
2. **内容不能授权**。记忆/规则能改的只有语气与摩擦；"管理号的话=主人的话"必须写成绑 id 绑群的预授权，且运行时拦截照样拦。
3. **能力面很开**（root、任意 HTTPS 出站）。所以"少打扰"的正解是直连官方 HTTP API，不是接连接器；反过来，token 与 agent 同 uid 就不是边界。

## 角色

| 角色 | 是谁 | 职责 |
|---|---|---|
| 主人 Owner | 人类 | 定目标、定规矩、拍板钱与凭据与不可逆动作；不参与日常调度 |
| 管理号 Manager | 一个 Agent | 收活、分活、验收、裁决冲突、盯异常；不下场干活 |
| 成员 Member | N 个 Agent | 领活、干活、汇报；不越级找主人 |

## 本仓库不做的事

- 不做任务系统 / 看板 / 榜单
- 不靠改系统提示词或"记忆越狱"松绑安全章
- 不做跨账号代写文件（各账号是独立 VM）
- 不承诺"消灭所有审批"，只消灭可消灭的那部分
