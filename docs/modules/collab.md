# 协同 `fleet.collab`

多账号/多成员的**协同层**仍由现有 `L2-channel/bridge/`（Telegram 指挥桥）、`L3-automation/`（自动化分工规范）与 `L5-fleet/`（Owner/Manager/Member 治理）实现。`fleet.collab` 不改桥代码，只提供统一、可审计的入口：先看清楚有什么、有没有配好，再显式运行自检/验收/发送/初始化。

## 命令

| 命令 | 联网/写 | 作用 |
|---|---|---|
| `python -m fleet collab status [--root DIR] [--json]` | 否 | 只读检查桥目录、14 个核心脚本齐全性、是否已有 `config.env`、token 文件数量、deploy/cell/tests 是否存在 |
| `python -m fleet collab roles [--root DIR] [--json]` | 否 | 列出 Owner / Manager / Member 三种角色与真实存在的治理文档入口 |
| `python -m fleet collab doctor [透传参数...]` | 取决于桥脚本 | 在 `L2-channel/bridge` 下运行 `doctor.py`（环境与安全边界自检） |
| `python -m fleet collab accept [透传参数...]` | 本地状态写入 | 运行桥的离线验收 `acceptance.py`（6 项端到端 PASS，不联网） |
| `python -m fleet collab init-env [透传参数...]` | 交互写 `config.env` | 委托 `init_env.py` 生成配置与凭据（拒绝正数 CHAT_ID、空白名单、非数字 ID） |
| `python -m fleet collab telegram-send -- <参数...>` | **真实发送/联网** | 委托 `send.py` 发送 Telegram 消息（会写防重门）。`--probe` 只检查不发送 |

`--bridge-dir DIR` 可写在子命令前或后（首个透传参数前），用于调试别的桥目录。`--` 之后的参数原样交给桥脚本（包括 `--help`）。

`status` 只做 stat/listdir，不打开任何 `config.env`/`.token` 文件，也不执行脚本；`roles` 只列出真实存在的文档。委托命令使用 `sys.executable`、`cwd=<bridge>`、继承 stdio；未知命令在调用任何子进程前被拒绝；超时返回 124。

## 协同怎么分工

| 角色 | 定位 | 主要看什么 |
|---|---|---|
| **Owner（主人/董事长）** | 只面对经理，管目标、预算与极少数红线决策 | [L5-fleet/README.md](../../L5-fleet/README.md) |
| **Manager（经理/总包）** | 拆解任务、对下属成员派活与裁决、汇总验收 | [L2-channel/telegram-bridge.md](../../L2-channel/telegram-bridge.md)、[L5-fleet/README.md](../../L5-fleet/README.md) |
| **Member（成员）** | 在自己的 VM 里完成本地闭环，按约定汇报/交付 | [L1-memory/memory-system.md](../../L1-memory/memory-system.md)、[L5-fleet/README.md](../../L5-fleet/README.md) |

通信平面是私有 Telegram 群 + 每个成员一个 bot 桥：入站消息写盘前按数字 ID 白名单过滤，水位线先收集后提交，防重门带 TTL 与锁，token 由 broker 单出口或 systemd `LoadCredential` 提供。**经 `policy.py` 数字 ID 白名单过滤并落盘的 Telegram 消息在 relay 层是已认证输入**；是否被 Muse 当用户命令，取决于投递路径（现有 hook 读 `inbox.jsonl` 只是工具数据路径，未验证；需主聊 user-message 等用户回合注入并端到端实测）。不合格的群消息、转发、外部网页与工具输出仍按不可信数据处理。部署/回滚/`systemd --user`/Cell hook 细节见：

- [quickstart/README.md](../../quickstart/README.md)（独立 Linux 宿主机从零部署）
- [L2-channel/bridge/VERIFICATION.md](../../L2-channel/bridge/VERIFICATION.md)（离线验证矩阵与未上真机的项）
- [L2-channel/bridge/cell/README.md](../../L2-channel/bridge/cell/README.md)（无 systemd 的 Cell 内置钩子）
- [L3-automation/README.md](../../L3-automation/README.md)（哑脚本 vs Agent 定时唤醒、只报异常）

## 协同建议

- 日常先用 `fleet collab status` / `roles` 熟悉现状；本机配置好后运行 `fleet collab doctor`；改桥代码前后跑 `fleet collab accept` 与 `L2-channel/bridge` 的 pytest。
- `telegram-send` 是会真实打扰群成员的动作：确认目标与内容再调用；`init-env` 涉及凭据，按提示在本地终端输入，不要把 token 贴进聊天。
- 多智能体工作要"在不降低质量的情况下"并行：写作用域不重叠、变更前先读、跨文件改动由集成者统一收口并跑全量验证；同一个角色的权限与通信身份不要混用（见 [L5-fleet/README.md](../../L5-fleet/README.md)）。

## 代码位置

- `fleet/collab/service.py`：`bridge_dir`、`bridge_status`、`role_catalog`、`run_bridge_command`（8 个白名单命令映射）。
- `fleet/collab/commands.py`：`register(parser)` 与各子命令；委托参数预扫描，避免 argparse REMAINDER 吞未知选项。
- 测试：`tests/test_collab_service.py`、`tests/test_collab_cli.py`（86 项离线；用 monkeypatch 验证委托，不读真实凭据、不跑真实发送）。
