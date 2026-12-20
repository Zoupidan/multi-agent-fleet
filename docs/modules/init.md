# 初始化 `fleet.init`

负责账号和本机进入可用状态之前的一切：依赖、路径、登录态、协议连通性。真正做登录/校验的代码仍在 `onboard/tools/`，`fleet.init` 只负责统一入口、结构化体检和安全委托，不复制第二套登录实现。

## 命令

| 命令 | 联网 | 作用 |
|---|---|---|
| `python -m fleet init status [--account main] [--json]` | 否 | 环境 + 账号离线体检（Python/依赖/关键路径/cookie 结构/gateway 缓存） |
| `python -m fleet init doctor [--account main] [--live] [--json]` | `--live` 时 | 完整自检；`--live` 额外只读调用 `/identity` 验证端到端连通 |
| `python -m fleet init login [--account main] [--email ... --code ...]` | 是 | 委托 `onboard/tools/login.py` 交互式 OTP 登录或 `--check/--dump/--probe/--token` 等模式 |
| `python -m fleet init check [--account main] [--json]` | 是 | 用 `onboard/tools/verify.py` 检查现有 cookie 两道闸门 |

### `status` / `doctor` 检查什么

- Python ≥ 3.10；`cryptography`、`websockets`、`curl_cffi` 可导入（`pytest` 仅提示）。
- 仓库关键路径存在：`onboard/tools/login.py`、`proto/tools/muse_proto.py`、`L1-memory/`、`L2-channel/bridge/`、`fleet/`。
- `state/` 是否存在、是否可写；非 Windows 时提示本地 Chromium cookie 提取仅限 Windows。
- cookie 文件存在、JSON 可解析、含 `cookies` 列表与 `hatch_sess`；gateway 缓存 JSON 是否可解析。**只报告路径、数量与布尔值，不输出任何 cookie/token 值。**
- `--live`：延迟加载 `fleet.work.client.WorkClient`，连接后只读 `/identity`，只取名称/是否已设置与耗时；异常分类为 `missing_cookie`、`connect_failed`、`timeout`，错误信息脱敏。

退出码：存在 `fail` 时返回 1；只有 `warn` 返回 0。`--json` 输出稳定结构（`ok/status/summary/checks/...`）。

### 登录委托

`fleet init login` 用 `sys.executable` 运行 `onboard/tools/login.py`，工作目录固定为仓库根，继承标准输入输出（验证码交互不能被捕获吞掉），并把 `--account` 解析出的 cookie 路径通过 `login.py --out` 传入；非 `main` 账号不会写错文件。`--check` 与 `fleet init check` 的区别：前者走 `login.py --check`，后者走 `verify.py --cookie-file`。

完整登录协议与图形验证兜底见 [onboard/README.md](../../onboard/README.md)；初始化机器的标准流程见 [proto/docs/INIT-SOP.md](../../proto/docs/INIT-SOP.md)（历史 SOP，命令仍以本页统一入口为准）。

## 首次使用建议顺序

```bash
python -m pip install -r requirements.txt
python -m fleet init status
python -m fleet init login          # 按提示输入邮箱验证码；或 --dump 抽本机已有 cookie
python -m fleet init check
python -m fleet init doctor --live
python -m fleet work identity       # 确认连到的是预期账号
```

## 代码位置

- `fleet/init/service.py`：`check_environment`、`check_account`、`check_live`、`run_status`、`run_doctor`、`format_report`。
- `fleet/init/commands.py`：`register(parser)` 与 4 个子命令 handler。
- 测试：`tests/test_init_service.py`、`tests/test_init_commands.py`（离线，全部注入临时 state/假 WorkClient/假 subprocess）。
