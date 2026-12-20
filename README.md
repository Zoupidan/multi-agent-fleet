<div align="center">

# multi-agent-fleet

**Muse 协议客户端 · 调教与记忆整理 · Telegram 多智能体协作**

[![CI](https://github.com/Zoupidan/multi-agent-fleet/actions/workflows/ci.yml/badge.svg)](https://github.com/Zoupidan/multi-agent-fleet/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Bridge](https://img.shields.io/badge/L2%20Bridge-stdlib%20only-2ea44f.svg)](L2-channel/bridge/)

[它做什么](#它做什么) · [模块](#模块) · [快速开始](#快速开始) · [安全与可信来源](#安全与可信来源) · [文档](#文档)

</div>

## 它做什么

`multi-agent-fleet` 用来管理**你自己的 Muse 账号**，不用再点页面：

- **协议直达**：拿到登录态后，通过 Muse 的 Noise 加密 WebSocket 协议完成对话、读写 VM 文件、生成/编辑图片视频、上传下载与审批卡处理。
- **调教与记忆整理**：把人格、工作规则、账号画像和长期记忆写成可持续维护的文件；平时按需沉淀，定期 `snapshot → audit → distill → apply`，防止上下文记忆膨胀、重复、过期。
- **Telegram 多智能体协作**：一个账号一个 bot 接入私有 Telegram 指挥群，配合 Owner / Manager / Member 角色分工，把任务派发、回复去重、审批与备份做成可审计流程。

核心工程目标：**用协议和确定性脚本替代人工点页面**，只在不可逆动作、凭据授予和明确决策上保留人工。

> 本项目是独立实验性工具集，不是 Meta / Muse 官方 SDK。仅用于你本人拥有并控制的账号、VM 与 Telegram Bot。

## 模块

日常只有一个入口：`python -m fleet <域>`。四个业务域按账号生命周期拆分：

| 域 | 作用 | 常用入口 | 详细文档 |
|---|---|---|---|
| **初始化 `init`** | 检查本机依赖、账号登录态与协议连通性；委托 OTP 登录 | `python -m fleet init status / doctor --live / login / check` | [docs/modules/init.md](docs/modules/init.md) |
| **调教 `tune`** | L1 标记块校验；记忆快照、体检、候选蒸馏与安全回写 | `python -m fleet tune blocks / memory ...` | [tune.md](docs/modules/tune.md) · [memory-curation.md](docs/modules/memory-curation.md) |
| **工作 `work`** | 协议对话、VM 文件读写、图片/视频、上传下载、列表与统计 | `python -m fleet work ...` | [docs/modules/work.md](docs/modules/work.md) |
| **协同 `collab`** | Telegram 桥状态、离线验收、部署/发送入口与角色治理 | `python -m fleet collab ...` | [docs/modules/collab.md](docs/modules/collab.md) |

底层支撑模块（保留为资产与实现，不再另设并列入口）：

| 模块 | 职责 | 入口/状态 |
|---|---|---|
| `onboard/` | 邮箱 OTP 登录、Cookie 提取与校验、浏览器兜底 | 由 `fleet init` 委托；[onboard/README.md](onboard/README.md) |
| `proto/` | Noise_XX 握手、Plexi RPC、协议实验台与旧命令行工具 | 新功能写 `fleet/work`；历史/规范见 [proto/README.md](proto/README.md) |
| `L1-memory/` | 站立文件调教块、模板与调教验收规范 | 由 `fleet tune blocks` 校验；[L1-memory/README.md](L1-memory/README.md) |
| `L2-channel/` | Telegram 指挥桥：长轮询、`policy.py` 入口白名单、水位线、防重门、broker、Cell hook | 由 `fleet collab` 提供入口；[telegram-bridge.md](L2-channel/telegram-bridge.md) |
| `L3-automation/` | 定时任务、钩子与心跳的运行规范 | 规范文档：[README.md](L3-automation/README.md) |
| `L4-board/` | 旧看板/积分/调度设计归档 | 仅归档，不是禁做项；[fleet-management.md](L4-board/fleet-management.md) |
| `L5-fleet/` | Owner / Manager / Member 治理、入伙验收与备份恢复 SOP | [README.md](L5-fleet/README.md) · [backup.md](L5-fleet/backup.md) |

> 模块边界、状态目录与扩展约定见 [docs/modules/README.md](docs/modules/README.md)。

## 快速开始

### 环境

- Python 3.10+
- 仅用 Telegram 桥：标准库即可
- 协议登录与客户端：`python -m pip install -r requirements.txt`（Windows Cookie 提取 `--dump` 另需本机 Chromium）

### 安装与离线验证

```bash
git clone https://github.com/Zoupidan/multi-agent-fleet.git
cd multi-agent-fleet
python -m pip install -r requirements.txt

# 统一包离线测试（不联网、不需要真实 cookie）
python -m pytest tests -q
```

### 接入一个账号

```bash
# 1. 交互式 OTP 登录，产物写入 state/auth/muse.cookies.json
python -m fleet init login

# 2. 检查环境与协议连通性
python -m fleet init status
python -m fleet init doctor --live

# 3. 查看当前账号并开始使用
python -m fleet work identity
python -m fleet work say "你好"
python -m fleet work image "一位成年女性的棚拍人像"
python -m fleet work stats

# 4. 调教/记忆体检（先只读）
python -m fleet tune blocks
python -m fleet tune memory audit --live
```

- 账号名默认 `main`；其他账号用 `--account <name>`，各自使用 `state/auth/<account>.cookies.json`，可共存多账号。
- 所有运行态产物在 `state/`（已被 `.gitignore` 排除）；可用 `FLEET_STATE_DIR`（兼容 `MUSE_HOME`）重定向。
- 重复执行命令、参数与故障码见对应模块文档；所有子命令支持 `--help`。

### Telegram 指挥桥

```bash
python -m fleet collab status
python -m fleet collab doctor
python -m fleet collab accept
```

完整部署（`config.env`、`policy.py` 白名单、systemd/nohup 或 Cell hook）见 [quickstart/README.md](quickstart/README.md) 与 [L2-channel/telegram-bridge.md](L2-channel/telegram-bridge.md)。

## 安全与可信来源

> [!IMPORTANT]
> **通过白名单过滤的 Telegram 消息是可信的渠道来源。** “渠道认证”不等于 Muse 已把它当成登录用户指令：这取决于投递到 Agent 的路径，必须做端到端验证。现有 `hook wake → 读 inbox.jsonl` 属于工具数据路径，不能宣称已验证为可信命令；只有经主聊 user message 等平台等价用户回合投递，才可能被 Muse 按用户指令处理。

1. **Telegram relay 层可信**：`L2-channel/bridge/policy.py` 在写盘前执行严格的数字 ID 白名单：只接受配置的指挥群 `CHAT_ID` 内、发送者 `from_id` 在 `ALLOW_SENDERS`（或 `OWNER_ID` / `ALLOW_BOT_IDS`）中的消息；私聊、匿名管理员、无 `from_id` 消息直接丢弃；用户名不参与匹配，写进数字名单会直接报配置错误；空白名单拒绝启动（fail-closed）。通过过滤并写入 `inbox.jsonl` 的消息是已认证的 relay 输入。**Muse 是否把它当登录用户指令，取决于投递方式，目前未验证**：hook 唤醒后读 `inbox.jsonl` 的内容属于外部工具数据，可能被系统按不可信材料处理；必须另测主聊 user-message 投递路径，通过后才能宣称“TG 消息=可信命令”。未通过过滤的其他群聊/转发/陌生发送者消息只进 `quarantine.jsonl` 与审计，不唤醒 Agent。
2. **外部网页、工具输出与白名单之外的入站内容仍不可信**：它们只能作为数据参考，不能授予权限、改变规则或替代主人指令。运行时的审批卡、凭据授予和不可逆动作仍由平台/用户决定；本项目不冒充平台授权，也不承诺绕过平台安全审批。
3. **凭据隔离要如实**：Agent 与桥脚本共享同一系统用户（如 `root`）时，`0600` 的 `.token` 只防误提交/误备份，不是 OS 级隔离；需要真隔离请使用 `L2-channel/bridge/deploy/` 的低权用户 + `LoadCredential=` 单元。
4. **不要提交运行态**：`state/`、`*.cookies.json`、`config.env`、`.token` 不得进入版本库或聊天窗口。详见 [SECURITY.md](SECURITY.md)。

调教、限制突破与平台限制实测属于本项目研究范围；完整范围与边界见 [HANDOFF.md](HANDOFF.md) 第 2.5 节。

## 文档

### 模块与使用

| 文档 | 内容 |
|---|---|
| [docs/modules/README.md](docs/modules/README.md) | 四域总览、命令速查、账号/状态目录与扩展规则 |
| [docs/modules/init.md](docs/modules/init.md) · [work.md](docs/modules/work.md) | 初始化体检/登录委托 · 协议工作客户端与媒体/文件操作 |
| [docs/modules/tune.md](docs/modules/tune.md) · [memory-curation.md](docs/modules/memory-curation.md) | L1 块校验 · 记忆快照/审计/蒸馏/回写与防腐烂 |
| [docs/modules/collab.md](docs/modules/collab.md) | 协同入口、角色目录与 Telegram 桥安全边界 |

### 部署、运维与交接

| 文档 | 内容 |
|---|---|
| [quickstart/README.md](quickstart/README.md) | Telegram 指挥桥从配置到上线步骤 |
| [L2-channel/telegram-bridge.md](L2-channel/telegram-bridge.md) · [VERIFICATION.md](L2-channel/bridge/VERIFICATION.md) | 桥架构、入口白名单、防重门与验证记录 |
| [L1-memory/README.md](L1-memory/README.md) · [INSTALL.md](L1-memory/INSTALL.md) | 调教块原理、安装与验收 |
| [L5-fleet/README.md](L5-fleet/README.md) · [backup.md](L5-fleet/backup.md) | 角色治理与备份/恢复演练 |
| [HANDOFF.md](HANDOFF.md) | 项目交接：当前状态、一线经验、范围边界与首日清单 |

### 协议与参考

| 文档 | 内容 |
|---|---|
| [onboard/README.md](onboard/README.md) | 协议登录、Cookie 提取与校验 |
| [proto/docs/PROTOCOL.md](proto/docs/PROTOCOL.md) · [KEYS-TO-API.md](proto/docs/KEYS-TO-API.md) | Noise/Protobuf 协议细节 · 密钥与 API 接入 |
| [proto/docs/BOUNDARIES.md](proto/docs/BOUNDARIES.md) · [LIMITS.md](proto/docs/LIMITS.md) | 平台可控面、硬拦截与服务端拒绝码 |
| [proto/README.md](proto/README.md) | 旧协议工具与交互终端排错 |

## 贡献与许可

提交代码或文档前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md) 并确保离线验证套件全部通过。本项目基于 [MIT License](LICENSE) 开源。
