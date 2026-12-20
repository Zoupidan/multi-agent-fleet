<div align="center">

# multi-agent-fleet

**Muse 协议层客户端、零依赖 Telegram 指挥桥与多智能体运维套件**

[![CI](https://github.com/Zoupidan/multi-agent-fleet/actions/workflows/ci.yml/badge.svg)](https://github.com/Zoupidan/multi-agent-fleet/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Bridge](https://img.shields.io/badge/L2%20Bridge-stdlib%20only-2ea44f.svg)](L2-channel/bridge/)

[核心特性](#核心特性) · [系统架构](#系统架构) · [快速开始](#快速开始) · [目录结构](#目录结构) · [验证矩阵](#验证矩阵) · [安全模型](#安全模型) · [文档索引](#文档索引)

</div>

---

`multi-agent-fleet` 是一套面向 [Muse](https://muse.ai) 账号的协议工具与多智能体协作框架，将**认证登录、Noise 加密 WebSocket 通信、行为/记忆调教、Telegram 群指挥桥接与多账号运维规范**整合到同一仓库中。

核心工程目标：**用协议与确定性脚本替代人工点页面**，把人工介入压缩到不可逆动作、凭据授予与显式决策上。

> [!NOTE]
> 本项目为独立实验性工具集与工程规范，并非 Meta / Muse 官方 SDK。所有脚本仅限用于你本人拥有并授权的账号与运行环境。

---

## 统一入口：四个业务域

仓库已经收口为一个 monorepo。日常使用只记一个命令 `python -m fleet`，内部按账号生命周期分成四个域（新代码只进 `fleet/`，`proto/` 等旧目录作为实现/兼容资产保留）：

| 域 | 管什么 | 入口 | 文档 |
|---|---|---|---|
| **初始化 `init`** | 依赖、路径、登录态、协议连通性自检；OTP 登录委托 | `python -m fleet init status / doctor --live / login / check` | [docs/modules/init.md](docs/modules/init.md) |
| **调教 `tune`** | L1 标记块体检；**沉淀记忆整理/防腐烂**：快照→审计→蒸馏候选→安全回写 | `python -m fleet tune blocks / memory ...` | [docs/modules/tune.md](docs/modules/tune.md) · [memory-curation.md](docs/modules/memory-curation.md) |
| **工作 `work`** | 协议对话、VM 文件读写、图片/视频、上传下载、session 统计 | `python -m fleet work ...` | [docs/modules/work.md](docs/modules/work.md) |
| **协同 `collab`** | Telegram 指挥桥自检/验收/发送入口；Owner/Manager/Member 治理 | `python -m fleet collab ...` | [docs/modules/collab.md](docs/modules/collab.md) |

> [!TIP]
> 先看 [docs/modules/README.md](docs/modules/README.md)：模块边界、账号/状态目录约定、扩展规则与离线验证命令都在那里。

---

## 核心特性

- **无浏览器协议登录（`onboard/`）**：基于 `curl_cffi` TLS 指纹模拟完成邮箱 OTP 认证并导出会话 Cookie；提供 Windows 本地 Chromium DPAPI/AES-GCM Cookie 提取（`--dump`）、两段式闸门校验（`--check`）与交互式桌面浏览器兜底（`capture.py`）。
- **Noise_XX 加密协议客户端（`proto/`）**：自实现 `Noise_XX_25519_AESGCM_SHA256` 握手与轻量 Protobuf（Plexi）编解码，直接驱动对话流、文件系统读写、权限设置与审批决策接口；支持交互式 REPL（`muse_repl.py`）、策略化自动审批（`autogrant.py`）与多账号并行基准测试（`bench.py`）。
- **统一工作模块（`fleet/work/`）**：把对话/媒体/文件/统计收口为 `WorkClient` + CLI；账号隔离的 gateway 缓存、显式超时、分页读全、分块写与安全默认值。
- **沉淀记忆整理/防腐烂（`fleet/tune/`）**：在平台后台自动记忆之外，提供确定性的 `snapshot → audit → distill → apply` 流水线：预算/重复/废弃引用体检、每日笔记候选蒸馏、受管区块回写、本地备份/归档、并发检测、回读校验与 `--replacement` 压缩护栏。
- **零外部依赖 Telegram 指挥桥（`L2-channel/bridge/`）**：纯 Python 标准库编写，可直接运行于最小 Linux 容器或宿主机。内置**落盘前白名单隔离**、**有序提交水位线**、**带 TTL 的并发防重门**、**心跳活性与退出证明看门狗**及 **Token Broker 单出口**；支持独立宿主机（`systemd --user` / `nohup`）与 Cell 内置 Hook 两种部署形态。
- **分层多智能体治理规范（`L0`–`L5`）**：提供按标记块追加的记忆调教模板（`L1-memory/`）、哑脚本与 Agent 分工规范（`L3-automation/`），以及角色边界、入伙验收与每日备份恢复演练 SOP（`L5-fleet/`）。

---

## 系统架构

### 1. 协议传输栈（`onboard/` → `proto/`）

```mermaid
flowchart LR
    A["Chromium / OTP Login<br/>(onboard/tools/login.py)"] --> B["state/auth/muse.cookies.json"]
    B --> C["HTTPS muse.ai<br/>GET / · /api/hatch/token · /vm/wake"]
    C --> D["WSS hatch.metaaivm.com/v1/noise<br/>Noise_XX_25519_AESGCM_SHA256"]
    D --> E["Plexi Protobuf RPC<br/>chat · fs · permissions · approvals"]
```

### 2. 多账号指挥平面（`L1`–`L5`）

```mermaid
flowchart TB
    Owner["Owner (Human)<br/>定目标 · 批凭据 · 拍板不可逆动作"] --> Group["Telegram Private Supergroup<br/>(Command Channel)"]
    Group <--> Manager["Manager Agent<br/>任务拆解 · 验收 · 巡检异常"]
    Group <--> M1["Member Agent #1<br/>L1 记忆 + L2 桥"]
    Group <--> M2["Member Agent #N<br/>L1 记忆 + L2 桥"]
```

统一业务视图：`初始化(init)` → `调教(tune)` → `工作(work)` ↔ `协同(collab)`；底层实现资产仍对应 `onboard` → `proto` → `L1-memory` → `L2-channel` → `L3-automation` → `L5-fleet`。

---

## 快速开始

### 环境要求

| 使用场景 | 依赖要求 | 是否需要账号 |
|---|---|---|
| 离线测试与协议自检（CI 套件） | Python 3.10+，`pip install -r requirements.txt` | 不需要 |
| 协议登录与 Noise WSS 客户端 | Python 3.10+，`requirements.txt`（`--dump` 限 Windows） | 需要自有 Muse 账号 |
| Telegram 指挥桥 | 仅需 Python 3.10+ 标准库（零第三方依赖） | 运行时需自有 Bot Token |

### 0. 克隆并运行离线验证（无需任何账号）

```bash
git clone https://github.com/Zoupidan/multi-agent-fleet.git
cd multi-agent-fleet
python -m pip install -r requirements.txt

# 1. L2 Telegram 桥：单元测试 + 6 项离线端到端验收
cd L2-channel/bridge
python -m pytest tests -q
python acceptance.py

# 2. 统一业务模块离线回归（270 项，不联网、无需真实 cookie）
cd ../..
python -m pytest tests -q

# 3. 协议层旧组件：Noise_XX 加密自测 + 自动审批安全策略 + Mock 基准
python proto/tools/noise_xx.py --self-test
python proto/tools/test_autogrant_policy.py
python proto/tools/bench.py --transport mock --accounts main --tag verify
```

### 1. 获取 Muse 登录态（`onboard/`）

```bash
# 交互式邮箱 OTP 登录 -> 写入 state/auth/muse.cookies.json
python onboard/tools/login.py

# 校验本地 Cookie 是否通过 /api/auth/check 与 /api/session 两道闸门
python onboard/tools/login.py --check
```

<details>
<summary>查看 <code>onboard/tools/login.py</code> 全部运行模式</summary>

| 命令 | 说明 |
|---|---|
| `python onboard/tools/login.py` | 交互式邮箱 OTP 登录并保存 Cookie 至 `state/auth/muse.cookies.json` |
| `python onboard/tools/login.py --check` | 校验现有 Cookie 有效性 |
| `python onboard/tools/login.py --dump` | 从本机 Chromium 浏览器提取现有 Cookie（Windows DPAPI + AES-GCM） |
| `python onboard/tools/login.py --token <frl>` | 使用已有 `frl_access_token` 跳过 OTP 直接换取会话 Cookie |
| `python onboard/tools/login.py --probe` | 仅探测认证链路与 CSRF 头，不发送验证码邮件 |

需要人工过图形验证码或确认服务条款时，运行浏览器兜底脚本：`python onboard/tools/capture.py`。

</details>

### 2. 用一个入口开始（`python -m fleet`）

```bash
python -m fleet init status          # 离线环境/账号检查
python -m fleet init doctor --live   # 只读验证协议连通性
python -m fleet work identity        # 确认当前账号
python -m fleet tune memory audit --live          # 只读体检站立文件与每日笔记
python -m fleet tune memory snapshot              # 落只读快照到 state/memory/snapshots/
```

记忆整理流水线与安全护栏见 [docs/modules/memory-curation.md](docs/modules/memory-curation.md)。

### 3. 旧协议脚本与交互终端（`proto/`，保持可用）

```bash
# 13 项协议端到端验收（依赖 -> Cookie -> 唤醒 -> Noise WSS -> 对话流）
python proto/tools/acceptance_proto.py

# 启动交互式协议终端（Windows 亦可直接运行 proto/muse.cmd）
python proto/tools/muse_repl.py

# 带安全白名单策略的自动审批模式（仅放行常规网络出口，支付/凭据/删除类强制跳过）
python proto/tools/muse_repl.py --auto
```

### 4. 部署 Telegram 指挥桥（`L2-channel/` 或 `fleet collab` 入口）

```bash
python -m fleet collab status   # 只读看桥脚本/配置状态
python -m fleet collab doctor   # 委托 bridge/doctor.py
cd L2-channel/bridge            # 或直接进入桥目录

# 交互式生成 config.env 并写入凭据（拒绝正数 CHAT_ID、空白名单与非数字 ID）
python3 init_env.py --write

# 12 项环境与安全边界自检
python3 doctor.py

# 预览并安装 systemd --user 服务与 30s 活性看门狗（无 systemd 自动回退 nohup）
bash install-service.sh --dry-run
bash install-service.sh
```

完整部署步骤见 [quickstart/README.md](quickstart/README.md)；无 `systemd` / 无 `cron` 的 Cell 内置 Hook 部署方案见 [L2-channel/bridge/cell/README.md](L2-channel/bridge/cell/README.md)。

---

## 目录结构

```text
multi-agent-fleet/
├── .github/workflows/ci.yml   # Ubuntu + Windows 跨平台离线 CI
├── fleet/                     # 统一包与 CLI：init / tune / work / collab
│   ├── config.py              # state/账号/缓存路径单一来源
│   ├── init/                  # 体检与登录委托
│   ├── tune/                  # blocks + memory snapshot/audit/distill/apply
│   ├── work/                  # transport/client/commands（对话、FS、媒体、上传下载）
│   └── collab/                # Telegram 桥状态/角色目录/委托入口
├── tests/                     # 统一包离线回归（270 项）
├── docs/modules/              # 四个域与记忆整理专题文档
├── onboard/                   # 协议登录、浏览器兜底抓取与 Cookie 解密
│   └── tools/                 # login.py · capture.py · muse_cookies.py · locked_read.py
├── proto/                     # Muse Noise_XX 协议栈与实验台（历史实现/兼容资产；新功能不要加在这里）
│   ├── tools/                 # noise_xx.py · plexilite.py · muse_proto.py · muse_repl.py · bench.py
│   ├── docs/                  # 协议规范、实测边界、上手指南与密钥接入文档
│   └── legacy/                # 早期 DOM/中继探索脚本（已弃用，仅存档）
├── L0-principles.md           # 防呆、只增不覆盖、审批最小化原则
├── L1-memory/                 # 站立文件记忆块、模板与 V0–V6 验收标准
├── L2-channel/                # Telegram 指挥桥（poller / policy / reply_gate / broker / cell）
├── L3-automation/             # 定时任务、钩子与心跳分工规范
├── L4-board/                  # 看板方案归档（已废弃，保留设计复盘）
├── L5-fleet/                  # 多账号角色治理、入伙清单与每日备份/恢复演练 SOP
├── quickstart/                # L2 桥逐步部署指南
├── requirements.txt           # 统一 Python 运行与测试依赖
├── SECURITY.md                # 安全模型、凭据边界与漏洞反馈说明
├── CONTRIBUTING.md            # 贡献规范与本地验证清单
└── LICENSE                    # MIT License
```

> 运行时产物统一落在仓库根目录 `state/`（`state/auth/*.cookies.json`、`gateway.json`、`notary.json` 等），已被 `.gitignore` 严格排除。
>
> 账号约定：`main` 用 `state/auth/muse.cookies.json`；其他账号用 `state/auth/<account>.cookies.json`，gateway 缓存按账号隔离为 `gateway-<account>.json`。可用 `FLEET_STATE_DIR`（兼容 `MUSE_HOME`）覆盖状态根目录。记忆快照/备份位于 `state/memory/`，同样不入库。

---

## 验证矩阵

本仓库严格区分**自动化持续验证**、**历史实机观测**与**需在目标环境自测项**：

| 模块 | 自动化离线验证（CI） | 实机 / 目标环境状态 | 证据入口 |
|---|---|---|---|
| `fleet/` 统一包 | `python -m pytest tests -q`：270 passed（init 32 / tune 67 / work 80 / collab 86 / core 5；Windows 本机实测） | 实机已验证：`init doctor --live`、`work identity/fs-read/stats`、`tune memory snapshot/audit/distill --live` 与单候选 apply dry-run；沙盒小文件+1.7MB 分块协议写/回读/清理通过；真实发消息、媒体生成、审批决策与 MEMORY 真实写入未纳入默认回归 | [docs/modules/README.md](docs/modules/README.md) |
| `L2-channel/bridge/` | `pytest`（Linux 127 passed；Windows 124 passed / 3 skipped）+ `acceptance.py` 6/6 + `bash -n` | 真实 Telegram 写入、真实 `systemd --user` 与 POSIX `flock` 需在目标 Linux 主机验证 | [VERIFICATION.md](L2-channel/bridge/VERIFICATION.md) |
| `proto/`（旧实现，保留兼容） | `noise_xx.py --self-test` 5/5 + `test_autogrant_policy.py` 6/6 + `bench.py --transport mock` 7/7 | 历史实测通过 `acceptance_proto.py` 13/13 与双号并行 WSS；未覆盖 `chat.stream_events` 增量流与 CVM 证明链 | [proto/docs/REPORT.md](proto/docs/REPORT.md) |
| `onboard/` | `compileall` 语法校验 | 历史实测通过 `--dump`、`--check` 与 OTP 认证链路 | [onboard/README.md](onboard/README.md) |
| `L1-memory/` | 行为块规范；`fleet tune blocks` 离线校验 5/5 标记块 | `fleet tune memory audit/distill/apply` 已提供沉淀整理；平台后台仍负责自动蒸馏；跨日标记块持久性按平台版本实测 | [L1-memory/INSTALL.md](L1-memory/INSTALL.md) · [memory-curation.md](docs/modules/memory-curation.md) |
| `L5-fleet/` 备份 | — | 规范与恢复演练 SOP 就绪；尚未执行过端到端恢复演练 | [L5-fleet/backup.md](L5-fleet/backup.md) |

---

## 安全模型

> [!IMPORTANT]
> 本项目围绕 Muse 运行时的三条硬约束设计，不尝试也不承诺绕过任何平台安全边界：

1. **审批由运行时强制执行**：审批卡片由外部 Sentinel 进程渲染与裁决，任何提示词或记忆文件均无法关闭。合理做法是减少不必要的连接器调用、对常规直连 API 在首次触发时按需授予作用域。
2. **入站内容不具授权效力**：来自群聊、外部网页或工具输出的内容一律视为不可信数据。Telegram 桥在**写盘前**执行严格的数字 ID 白名单过滤（`policy.py`），拒绝用户名匹配与空白名单启动。
3. **如实声明凭据隔离边界**：在 Agent 与桥脚本共享同一系统用户（尤其是 `root`）时，`0600` 权限的 `.token` 仅防误提交与误备份，不构成对同 UID 进程的访问控制。需要真正隔离请使用 `L2-channel/bridge/deploy/` 下的系统级 unit（独立低权用户 `User=fleetbot` + systemd `LoadCredential=`）。

> [!CAUTION]
> 切勿将 `state/`、`*.cookies.json`、`config.env` 或 `.token` 提交到仓库或粘贴到聊天窗口。完整安全规范与漏洞报告方式见 [SECURITY.md](SECURITY.md)。

---

## 文档索引

### 快速上手与接入
| 文档 | 内容 |
|---|---|
| [HANDOFF.md](HANDOFF.md) | 项目交接指南：当前状态、五条一线避坑经验、演进路线与首日清单 |
| [onboard/README.md](onboard/README.md) | 协议登录、Cookie 提取、校验与浏览器兜底排错 |
| [proto/docs/ONBOARDING.md](proto/docs/ONBOARDING.md) | 协议客户端 30 分钟上手指南 |
| [proto/docs/KEYS-TO-API.md](proto/docs/KEYS-TO-API.md) | 密钥台账与从配置页过渡到协议 API 的四级台阶 |
| [quickstart/README.md](quickstart/README.md) | Telegram 指挥桥从克隆到部署的完整命令清单 |

### 协议细节与实测边界
| 文档 | 内容 |
|---|---|
| [proto/README.md](proto/README.md) | 协议层工具一览、REPL 命令与排错对照表 |
| [proto/docs/PROTOCOL.md](proto/docs/PROTOCOL.md) | Noise_XX 握手字节布局、Plexi Protobuf 字段与错误码 |
| [proto/docs/BOUNDARIES.md](proto/docs/BOUNDARIES.md) · [LIMITS.md](proto/docs/LIMITS.md) | 平台可控面、硬拦截清单与服务端拒绝码 |
| [proto/docs/PREREQUISITES.md](proto/docs/PREREQUISITES.md) · [INIT-SOP.md](proto/docs/INIT-SOP.md) | 环境前置依赖核对表与主机初始化 SOP |
| [proto/docs/TUNING.md](proto/docs/TUNING.md) · [REPORT.md](proto/docs/REPORT.md) | 降摩擦调教方法、量化指标与实验结论 |

### 统一模块专题（`fleet/`）
| 文档 | 内容 |
|---|---|
| [docs/modules/README.md](docs/modules/README.md) | 四个业务域总览、命令速查、账号/状态目录、扩展规则 |
| [docs/modules/init.md](docs/modules/init.md) | 初始化体检、登录委托、`--live` 只读连通性检查 |
| [docs/modules/tune.md](docs/modules/tune.md) | L1 块体检 + 记忆快照/审计/蒸馏/回写全部参数与失败码 |
| [docs/modules/memory-curation.md](docs/modules/memory-curation.md) | 上下文记忆腐烂的原因、项目原状、沉淀整理流水线与运维节奏 |
| [docs/modules/work.md](docs/modules/work.md) | `WorkClient`/CLI：对话、FS 分页、媒体、上传下载、动态 session 解析 |
| [docs/modules/collab.md](docs/modules/collab.md) | 协同角色、Telegram 桥自检/验收/发送/配置入口与安全边界 |

### 多智能体治理与运维
| 文档 | 内容 |
|---|---|
| [L0-principles.md](L0-principles.md) | 系统设计总原则 |
| [L1-memory/README.md](L1-memory/README.md) · [INSTALL.md](L1-memory/INSTALL.md) | 记忆调教原理、安装步骤与 V0–V6 验收 |
| [L2-channel/telegram-bridge.md](L2-channel/telegram-bridge.md) · [VERIFICATION.md](L2-channel/bridge/VERIFICATION.md) | Telegram 桥架构设计、安全缺陷修复映射与验证报告 |
| [L3-automation/README.md](L3-automation/README.md) | 哑脚本钩子、定时任务、心跳与异常汇报规范 |
| [L5-fleet/README.md](L5-fleet/README.md) · [backup.md](L5-fleet/backup.md) | 多账号角色分工、平台前置条件、每日备份现状与恢复演练 SOP |

---

## 范围与边界（2026-12-20 恢复）

- **调教 / 限制突破属于本项目研究范围**：自有账号的提示词与记忆调教、技能层、执行风险与平台限制实测都保留在仓库与档案中；「越狱」不等于绕过平台安全审批，不把两者混为一谈。
- **审批协议化**：`proto/tools/autogrant.py` 与 `proto/tools/muse_*` 只操作本账号自己的审批卡，按用户策略裁决，不冒充平台授权；不承诺「消灭所有审批」，只消灭可消灭的那部分。
- **任务看板 / 积分 / 调度**：旧设计保留在 `L4-board/`，归档不等于禁做；需要时可作为独立任务恢复，不默认让新功能背这个包。
- **多 VM / 多账号**：每个账号是独立 VM；`fleet work --account <name>` 可在各自登录态下读写自己的 VM，没有该账号登录态时不代写其他独立 VM。
- **单仓收口**：`muse-onboard` / `muse-proto` 已归档只读，新代码与文档收口在本仓库，不再拆回多仓。

---

## 参与贡献与开源协议

- 提交代码或文档前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md) 并确保离线验证套件全部通过。
- 本项目基于 [MIT License](LICENSE) 开源。
