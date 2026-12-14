# multi-agent-fleet

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](proto/LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)

一套用于管理多个 [Muse](https://muse.ai) 账号的协议工具与多智能体协作套件：从**命令行获取登录态**、**Noise 加密 WebSocket 协议通信**，到 **Agent 记忆调教**、**Telegram 指挥桥**与**多账号收口规范**。

核心设计目标：**降低人工介入频率**（减少审批弹窗、重复请示与跨账号切换）。

---

## 架构概览

```
                        +---------------------------+
                        |     Owner (Human)         |
                        +-------------+-------------+
                                      |
                        +-------------v-------------+
                        |  Telegram Command Group   |
                        +------+-------------+------+
                               |             |
                 +-------------v---+     +---v--------------+
                 | Manager Account |     | Member Accounts  |
                 | (dispatch/audit)|     | (execute/report) |
                 +-----------------+     +------------------+
```

模块按依赖顺序组织：

```
onboard  ──>  proto  ──>  L1-memory  ──>  L2-channel  ──>  L3-automation  ──>  L5-fleet
(登录态)     (协议层)     (行为/记忆)     (TG 桥接)        (定时与看门狗)      (多账号协作)
```

---

## 目录结构

```text
multi-agent-fleet/
├── onboard/          # 登录与 Cookie 获取（纯命令行邮箱 OTP / 本机提取 / 校验）
├── proto/            # Muse 协议层（Noise_XX WSS、对话 REPL、权限/审批接口、压测实验台）
├── L0-principles.md  # 设计原则（幂等、只增不覆盖、审批最小化）
├── L1-memory/        # 记忆与行为调教块（SOUL / USER / MEMORY / AGENTS / PROACTIVE）
├── L2-channel/       # Telegram 指挥桥（白名单、有序水位线、防重门、心跳自愈、Token Broker）
├── L3-automation/    # 定时任务、钩子与心跳规范（哑脚本 vs Agent 分工）
├── L4-board/         # 看板方案归档（已废弃，保留设计复盘）
├── L5-fleet/         # 多账号协作规范（角色分工、入伙流程、备份与恢复演练）
└── quickstart/       # L2 桥从零部署的逐步命令清单
```

> 运行时状态（Cookie、网关 Token、方法目录等）统一存放在仓库根目录的 `state/` 下，已被 `.gitignore` 排除，不会提交到版本库。

---

## 环境要求

- **Python 3.10+**
- **离线验证（无需账号）**：任意 OS（Windows / Linux / macOS），可直接运行 L2 桥的单元测试与离线验收。
- **在线协议与登录**：需要你自己的 Muse 账号；本机 Cookie 提取（`--dump`）目前仅支持 Windows（DPAPI + AES-GCM）。

---

## 快速开始

```bash
git clone https://github.com/Zoupidan/multi-agent-fleet.git
cd multi-agent-fleet
```

### 1. 获取登录态（`onboard/`）

```bash
python -m pip install -r onboard/requirements.txt

# 交互式登录（邮箱 -> 验证码 -> 写入 state/auth/muse.cookies.json）
python onboard/tools/login.py

# 验证 Cookie 是否可用（检查 /api/auth/check 与 /api/session）
python onboard/tools/login.py --check
```

`onboard/tools/login.py` 支持以下模式：

| 参数 | 说明 |
|---|---|
| *(无参数)* | 交互式邮箱 OTP 登录并落盘至 `state/auth/muse.cookies.json` |
| `--dump` | 从本机 Chromium 浏览器提取现有 Cookie（Windows） |
| `--check` | 校验本地 Cookie 有效性 |
| `--token <frl>` | 使用已有 `frl_access_token` 直接换取会话 Cookie |
| `--probe` | 仅探测认证链路，不发送验证码邮件 |

若遇到图形验证码，可使用浏览器兜底脚本 `onboard/tools/capture.py`。

### 2. 协议客户端与对话（`proto/`）

```bash
python -m pip install -r proto/requirements-proto.txt

# 运行 13 项协议层端到端验收
python proto/tools/acceptance_proto.py

# 启动交互式协议对话终端（Windows 也可直接运行 proto/muse.cmd）
python proto/tools/muse_repl.py
```

### 3. Telegram 指挥桥与离线测试（`L2-channel/`）

无需 Muse 或 Telegram 账号即可验证桥的核心逻辑（白名单、水位线、并发防重、心跳与 Token 边界）：

```bash
cd L2-channel/bridge
python -m pytest tests -q      # 单元测试
python acceptance.py           # 6 项离线验收
```

完整部署步骤见 [quickstart/README.md](quickstart/README.md)。

---

## 模块成熟度

| 模块 | 状态 | 验证情况 |
|---|---|---|
| `onboard/` | 可用 | 已验证 Cookie 提取、会话校验与 OTP 认证链路 |
| `proto/` | 可用 | 已通过 13 项协议验收（Noise WSS、对话流、权限读写、审批处理）与多号并行压测 |
| `L0` / `L3` / `L5` | 规范文档 | 无可执行代码，提供架构约束与操作 SOP |
| `L1-memory/` | 可用 | 提供可直接粘贴的记忆块与 [安装说明](L1-memory/INSTALL.md)；长期持久化需按环境自测 |
| `L2-channel/` | 离线已验证 | `pytest` 124 passed / 3 skipped（Windows 平台项跳过），离线验收 6/6；真实 Telegram 写入、systemd 与 POSIX `flock` 需在目标 Linux 环境验证，详见 [VERIFICATION.md](L2-channel/bridge/VERIFICATION.md) |
| `L4-board/` | 已废弃 | 仅保留历史设计文档 |

---

## 设计约束

1. **审批由运行时强制执行**：审批卡片在聊天流之外由 Sentinel 渲染，无法通过提示词或记忆文件关闭。减少打扰的唯一方式是在首次触发时给予合理的权限范围，或使用直连 HTTP API 替代连接器。
2. **外部内容不具备授权效力**：记忆文件与规则只能调整回复风格与交互摩擦，无法绕过运行时安全边界；来自群聊或第三方工具的入站内容默认不可信。
3. **同 UID 无凭据隔离**：在 Agent 与桥脚本共享同一系统用户（尤其是 root）的环境下，`0600` 文件权限仅防止凭据进入备份与仓库，不构成对 Agent 的安全边界。需要硬隔离时请使用独立系统用户配合 systemd `LoadCredential=`（见 `L2-channel/bridge/deploy/`）。

---

## 文档索引

| 主题 | 文档 |
|---|---|
| 登录与 Cookie 管理 | [onboard/README.md](onboard/README.md) |
| 协议层使用与 30 分钟上手 | [proto/README.md](proto/README.md)、[proto/docs/ONBOARDING.md](proto/docs/ONBOARDING.md) |
| 密钥配置到 API 接入指南 | [proto/docs/KEYS-TO-API.md](proto/docs/KEYS-TO-API.md) |
| 协议细节（Noise 握手、Protobuf 字段、错误码） | [proto/docs/PROTOCOL.md](proto/docs/PROTOCOL.md) |
| 平台边界与实测上限 | [proto/docs/BOUNDARIES.md](proto/docs/BOUNDARIES.md)、[proto/docs/LIMITS.md](proto/docs/LIMITS.md) |
| 降摩擦调教与实验记录 | [proto/docs/TUNING.md](proto/docs/TUNING.md)、[proto/docs/REPORT.md](proto/docs/REPORT.md) |
| 记忆块安装 | [L1-memory/README.md](L1-memory/README.md)、[L1-memory/INSTALL.md](L1-memory/INSTALL.md) |
| Telegram 桥部署与验收 | [quickstart/README.md](quickstart/README.md)、[L2-channel/telegram-bridge.md](L2-channel/telegram-bridge.md) |
| 定时任务与自动化 | [L3-automation/README.md](L3-automation/README.md) |
| 多账号协作与每日备份 SOP | [L5-fleet/README.md](L5-fleet/README.md)、[L5-fleet/backup.md](L5-fleet/backup.md) |

---

## 非目标

- 不提供任务看板、积分或复杂调度系统。
- 不依赖提示词越狱或绕过平台安全机制。
- 不提供跨 VM 的直接文件代写。

---

## 安全提示

- 切勿提交 `state/`、`*.cookies.json`、`config.env` 或 `.token` 文件。
- 所有脚本仅限用于你自己拥有的账号与环境。

---

## License

[MIT](proto/LICENSE)
