# multi-agent-fleet 模块地图

仓库已经收口为一个 monorepo。**新功能和日常入口统一走 `python -m fleet`**；`proto/`、`onboard/`、`L1-memory/` 等旧目录继续作为实现细节、资产与兼容层保留，不再新增并列的脚本入口。

## 四个业务域

按一个 Muse 账号/成员的生命周期拆分：

```mermaid
flowchart LR
    I["初始化 init<br/>登录态 · 环境 · 连通性"] --> W["工作 work<br/>对话 · 文件 · 图片/视频 · 下载"]
    W --> T["调教 tune<br/>人格块 · 沉淀记忆整理 · 防腐烂"]
    T --> C["协同 collab<br/>Telegram 指挥桥 · 角色治理"]
    C --> W
```

| 域 | 解决的问题 | 统一入口 | 底层资产（保留） | 详细文档 |
|---|---|---|---|---|
| **初始化 `init`** | 这台机器能不能跑？登录态有没有？协议通不通？ | `python -m fleet init ...` | `onboard/tools/` | [init.md](init.md) |
| **调教 `tune`** | 站立文件是否膨胀/重复/过期？每日笔记里哪些该沉淀进长期记忆？怎么写回才不丢数据？ | `python -m fleet tune ...` | `L1-memory/` | [tune.md](tune.md) · [memory-curation.md](memory-curation.md) |
| **工作 `work`** | 通过协议对话、读写 VM 文件、生成/编辑媒体、上传下载、看统计。 | `python -m fleet work ...` | 原 `proto/tools` 的协议实现（新代码在 `fleet/work/`） | [work.md](work.md) |
| **协同 `collab`** | 多成员/经理/主人的 Telegram 指挥桥如何自检、验收、部署与分工？ | `python -m fleet collab ...` | `L2-channel/`、`L3-automation/`、`L5-fleet/` | [collab.md](collab.md) |

> 约定：**新增能力写进 `fleet/<域>/` + `tests/test_<域>_*.py`**，不要再往 `proto/tools/` 或 `onboard/tools/` 添一次性脚本。`proto/tools` 旧脚本保留可用，但不再是主入口。

## 目录结构（新增部分）

```text
multi-agent-fleet/
├── fleet/                      # 统一 Python 包与 CLI
│   ├── __main__.py / cli.py    # python -m fleet 分发；各域自己 register()
│   ├── config.py               # state/账号/缓存路径的唯一来源
│   ├── init/                   # service.py · commands.py
│   ├── tune/                   # memory_policy/audit/distill/apply · snapshot · blocks
│   ├── work/                   # transport.py · client.py · commands.py
│   └── collab/                 # service.py · commands.py
├── tests/                      # 新统一包的离线回归（不连网、不需要真实 cookie）
├── docs/modules/               # 本目录：四个域 + 记忆整理的说明
└── （保留）onboard/ proto/ L1-memory/ L2-channel/ L3-automation/ L5-fleet/
```

## 命令速查

```bash
# 初始化（离线；加 --live 才做只读 /identity）
python -m fleet init status
python -m fleet init doctor --live
python -m fleet init login            # 交互 OTP 登录，委托 onboard/tools/login.py
python -m fleet init check            # 校验现有 cookie，委托 onboard/tools/verify.py

# 调教：沉淀记忆整理流水线（snapshot/audit/distill 只读；apply 才写远端）
python -m fleet tune blocks
python -m fleet tune memory snapshot --account main
python -m fleet tune memory audit --live
python -m fleet tune memory distill --live --since-days 3
python -m fleet tune memory apply --proposal <proposal.json> --dry-run

# 工作（需要有效登录态）
python -m fleet work status
python -m fleet work identity
python -m fleet work fs-read MEMORY.md --out state/MEMORY.snapshot.md
python -m fleet work say "把这句话发给达奇"
python -m fleet work stats

# 协同
python -m fleet collab status
python -m fleet collab roles
python -m fleet collab doctor
python -m fleet collab accept
```

每个子命令都支持 `--help`；`--account` 默认 `main`。

## 状态与账号（单一来源：`fleet/config.py`）

- 运行时状态全部落在仓库根目录的 `state/`（已在 `.gitignore` 中），可用环境变量 `FLEET_STATE_DIR` 或旧名 `MUSE_HOME` 覆盖到别的目录。
- 账号文件：`main` → `state/auth/muse.cookies.json`；其他合法账号名（字母数字 `_.-`）→ `state/auth/<account>.cookies.json`。账号名会校验，拒绝 `../` 之类路径。
- gateway 缓存按账号隔离：`main` → `state/auth/gateway.json`，其他 → `state/auth/gateway-<account>.json`；缓存带账号与 cookie 指纹，指纹不匹配或 token 超过 10 分钟会重新引导，避免并行账号串用 token。
- 凭据只落 `state/auth/`，不打印原值、不提交。完整安全边界见 [SECURITY.md](../../SECURITY.md)。

## 验证

离线（不需要任何真实账号/cookie，CI 也跑）：

```bash
python -m pytest tests -q                              # 统一包：270 项（含 core 5 项）
cd L2-channel/bridge && python -m pytest tests -q && python acceptance.py
python proto/tools/noise_xx.py --self-test
python proto/tools/test_autogrant_policy.py
python proto/tools/bench.py --transport mock --accounts main --tag ci
```

实机只读验证（需要自己的有效 cookie，可选）：`fleet init doctor --live`、`fleet work identity`、`fleet tune memory audit --live`。写操作（`work fs-write/upload/say/...`、`tune memory apply`）会真实改动账号或消耗额度，默认不在测试里执行。
