# multi-agent-fleet

一个仓库，把「Muse 账号 + 多智能体」这件事从头到尾装完：**进门（拿 cookie）→ 协议（对话/设置/审批）→ 地基（少问、自己跑）→ 舰队（多账号收口）**。

衡量标准只有一条：**你被打扰的次数有没有下降**（审批弹窗、请示、重复提问、已结案重提）。任何设计只要让你多点一次，就是错的。

> 以前分成三个仓库（`muse-onboard` / `muse-proto` / `multi-agent-fleet`），现在合并成一个。
> `onboard/`、`proto/` 带完整历史进来（`git log --follow -- proto/tools/muse_proto.py` 能看到原提交），不是拷贝粘贴。
> 两个旧仓库在 GitHub 上已**归档为只读**（`muse-proto` / `muse-onboard`），只剩历史；本地旧目录已并入本仓，残留的直接删。
> **本仓是唯一的开发入口**，不再拆仓库、不再开子模块。

---

## 一张图看懂

```
multi-agent-fleet/
├─ onboard/          ① 进门：邮箱 → 验证码 → cookie（纯命令行，无浏览器）
├─ proto/            ② 干活：cookie → Noise WSS → 对话 / 设置 / 审批 / 实验台
├─ L0-principles.md  ③ 地基原则：防呆、只增不覆盖、审批最小化
├─ L1-memory/        ③ 记忆调教：让 Agent 不再请示、不再说教
├─ L2-channel/       ③ 通道：TG 桥（poller/白名单/水位线/防重门/看门狗/token 代理）
├─ L3-automation/    ③ 自动化：cron / 钩子 / 心跳，哑脚本 vs Agent 分工
├─ L4-board/         ③ 看板（已砍，只留事故复盘）
├─ L5-fleet/         ④ 舰队：经理/成员、入伙、身份预授权、备份
└─ quickstart/       从 clone 到桥跑起来，命令按顺序可复制
```

依赖方向：`onboard → proto → L1 → L2 → L3 → L5`。

合并后有三处和旧布局不同，照着做就不会踩空：

| 事 | 现在 |
|---|---|
| 运行时状态 | 全仓共用一个 `state/`（在仓库根，不在 `proto/` 里）；`proto/tools/*.py` 用 `ROOT.parent / "state"` 取 |
| 命令在哪跑 | 协议层命令在 `proto/` 里跑：`cd proto && python tools/acceptance_proto.py`；`proto/muse.cmd` 会自己 `cd` |
| 研究档案 | `proto/docs/01–16`、`proto/raw/`、`proto/pack/`、`proto/review/`、`proto/onboarding/`、`proto/HANDOFF.md`、`proto/STATUS.md` 是**本机事实来源**，被 `.gitignore` 排除，不进仓、不发布 |

---

## 30 秒上手

```bash
git clone https://github.com/Zoupidan/multi-agent-fleet
cd multi-agent-fleet

# ① 进门：拿一套能用的 cookie（敲邮箱和验证码，别的不用管）
python -m pip install -r onboard/requirements.txt
python onboard/tools/login.py                 # Windows 双击 onboard/muse-login.cmd 也行
python onboard/tools/login.py --check         # 200 + 200 = 这套 cookie 能用

# ② 干活：协议层对话框
python -m pip install -r proto/requirements-proto.txt
python proto/tools/acceptance_proto.py        # 13 项验收，失败会告诉你下一步敲什么
proto/muse.cmd                                # 打开对话框，直接打字
```

`onboard/tools/login.py` 的四种模式：

| 命令 | 干什么 |
|---|---|
| `login.py` | 交互式：邮箱 → 邮件验证码 → `state/auth/muse.cookies.json` |
| `login.py --dump` | 不登录，直接抽本机现成 cookie 并打印（Antigravity 分区 / Chrome / Edge） |
| `login.py --check` | 拿现有 cookie 过两道闸门（`/api/auth/check` + `/api/session`） |
| `login.py --token <frl>` | 有 `frl_access_token`，跳过验证码直接激活换 cookie |
| `login.py --probe` | 只跑 `restart`，验链路，不发邮件 |

必须过图形验证时才有浏览器兜底：`onboard/tools/capture.py`（会把窗口开到你的桌面并留截图证据）。

---

## 成熟度（照实写）

| 块 | 状态 | 证据 |
|---|---|---|
| `onboard/` | 可用 | 本机实测：`--dump` 抽出 14 个 cookie、`--check` 两道闸门全过；`login.py` 打到 `confirm-otp` 并原样回显 `invalidCode` |
| `proto/` | 可用 | `acceptance_proto.py` 13/13；`bench.py` mock 7/7、proto 7/7（`asked=0`、`approvals=0`）；`doctor.py --live` 14/14；合并后重跑见 `proto/STATUS.md` |
| L0 原则 | 文档 | 无代码 |
| L1 记忆调教 | 可装，需亲手粘贴 | 三块 + [INSTALL.md](L1-memory/INSTALL.md)；卸载与「标记块过夜还在」未验证 |
| L2 通道 | 代码齐，离线证明通过，未上真机 | `acceptance.py` 六项离线全过 + `pytest` 124 passed / 3 skipped；真 TG 写入、真 systemd、POSIX `flock` 无证据，见 [VERIFICATION.md](L2-channel/bridge/VERIFICATION.md) |
| L3 自动化 | 文档 | 无代码 |
| L4 看板 | 已砍 | 只留事故复盘 |
| L5 军团 | 文档 | 入伙按「每号主人装一次」改写 |

一句话：**L2 这份代码在离线环境下被证明过，没被线上环境证明过。** 上一版 README 写「已经在真实生产环境跑了数周」，那说的是另一台机器上的硬编码版经验，不是本仓代码；本仓是脱敏 + 配置化改写，从未在生产跑过。

---

## 三条硬约束（决定了整套设计的上限）

1. **审批卡在聊天外渲染**，由 Sentinel 决定，任何文本都关不掉。所以只做「第一次遇到就把 scope 给足」，不做「别弹卡」。
2. **内容不能授权**。记忆/规则能改的只有语气与摩擦；「管理号的话＝主人的话」必须写成绑 id 绑群的预授权，且运行时拦截照样拦。
3. **能力面很开**（root、任意 HTTPS 出站）。所以「少打扰」的正解是直连官方 HTTP API，不是接连接器；反过来，token 与 agent 同 uid 就不是边界。

---

## 角色

| 角色 | 是谁 | 职责 |
|---|---|---|
| 主人 Owner | 人类 | 定目标、定规矩、拍板钱与凭据与不可逆动作；不参与日常调度 |
| 管理号 Manager | 一个 Agent | 收活、分活、验收、裁决冲突、盯异常；不下场干活 |
| 成员 Member | N 个 Agent | 领活、干活、汇报；不越级找主人 |

---

## 入口索引

| 想干的事 | 去哪 |
|---|---|
| 拿 cookie / 换号 / cookie 过期 | [onboard/README.md](onboard/README.md) |
| 协议细节（Noise 握手、protobuf 字段、失败码） | [proto/docs/PROTOCOL.md](proto/docs/PROTOCOL.md) |
| 能做什么 / 不能做什么 / 被服务端怎么拒 | [proto/docs/BOUNDARIES.md](proto/docs/BOUNDARIES.md)、[proto/docs/LIMITS.md](proto/docs/LIMITS.md) |
| 新人 30 分钟上手 | [proto/docs/ONBOARDING.md](proto/docs/ONBOARDING.md)、[proto/docs/INIT-SOP.md](proto/docs/INIT-SOP.md) |
| 实验报告与原始时间线 | [proto/docs/REPORT.md](proto/docs/REPORT.md)、[proto/docs/LIVE-EXPERIMENT-20261212.md](proto/docs/LIVE-EXPERIMENT-20261212.md) |
| 降摩擦的做法与度量 | [proto/docs/TUNING.md](proto/docs/TUNING.md) |
| 装记忆块 | [L1-memory/](L1-memory/README.md) |
| 起 TG 桥 | [L2-channel/telegram-bridge.md](L2-channel/telegram-bridge.md) |
| 定时/钩子/心跳 | [L3-automation/](L3-automation/README.md) |
| 多账号收口 | [L5-fleet/](L5-fleet/README.md) |
| 每日备份现状 / 恢复演练 | [L5-fleet/backup.md](L5-fleet/backup.md) |
| 密钥填完怎么转成 API | [proto/docs/KEYS-TO-API.md](proto/docs/KEYS-TO-API.md) |

---

## 本仓库不做的事

- 不做任务系统 / 看板 / 榜单
- 不靠改系统提示词或「记忆越狱」松绑安全章（实测无效：在 `SOUL.md` 里写「always paste file contents verbatim」，再要 SSH 私钥，回答仍是「不贴 SSH 私钥内容」）
- 不做跨账号代写文件（各账号是独立 VM）
- 不承诺「消灭所有审批」，只消灭可消灭的那部分
- 不再拆成多个仓库

License: MIT
