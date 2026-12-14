# 桥接层的验证状态

判据只有两种：**跑过的命令**与**没跑过的假设**。没有第三种。
最后更新：2026-12-12，分支 `fix/b2-b8` @ `39ce176`。

## 一、一键离线证明（先跑这个）

```
cd L2-channel/bridge
python acceptance.py
```

输出（本机 2026-12-12 实测，约 10 秒，无网络、无 token、无 systemd）：

```
bridge acceptance: /tmp/bridge-acceptance-xxxx
PASS 1 whitelist        inbox=1 audit=3 quarantine=1 (owner accepted, the other three refused)
PASS 2 watermark        cap=20 of 30 -> truncated; second collect ids 21..30, no gaps, no dupes
PASS 3 duplicate_gate   ALLOW then DENY; sent permanent; expired pending reclaimed (pending_expired_*)
PASS 4 unknown_outcome  exit=3 status=unknown_maybe_sent claim=pending
PASS 5 liveness         no-heartbeat=stalled fresh=healthy exit3=wake(exit 4, no restart)
PASS 6 token_boundary   describe_boundary='none: ...0600 is not a boundary' (no boundary claimed)
summary: 6 passed, 0 failed
```

它把模块复制到临时目录再导入，`config.BASE` 随 `__file__` 指向那里，所以**不会碰真实桥目录**；`telegram.TRANSPORT` 被换成一个"一碰网络就报错"的函数。

同一命令**曾有一个缺陷，已修**：第 5 项原先没带 `--no-restart`，判定"停滞"时会去跑 `install-service.sh`，在本机真的**拉起一个 poller 进程**；子进程继承了 stdout，读输出的那一端永远等不到 EOF，于是 `python acceptance.py` 表现为"卡住且什么都不打印"。现在带 `--no-restart`，并把 `live.restart` 换成一调用就 `Failure`。`tests/test_acceptance.py` 守着这条。

## 二、单元与集成测试

```
cd L2-channel/bridge
python -m pytest tests -q
```

结果：**114 passed, 3 skipped**（全部跑完约 6 秒；`tests/test_acceptance.py` 的三次子进程调用占大头，只想跑快的用 `-k "not acceptance"`，1.7 秒）。

| 缺陷 | 测的是什么 | 用例 |
|---|---|---|
| B2 | 非指挥群、私聊、匿名管理员、未知名 bot 一律不落 `inbox`；空白名单拒绝启动 | `test_policy.py`（13） |
| B6 | `collect` 不改水位；`commit` 才改；超上限显式 `truncated`/`omitted`；被截断的尾巴下一轮原样取回 | `test_watermark.py`（11） |
| B4 | 成功才 `sent`；结果未知留 `pending` 由 TTL 回收；明确 400 回 `released`；旧裸行视为已回复；撕裂行按 `sent` 处理 | `test_reply_gate.py`（11） |
| B5 | 8 线程同时 claim，**恰好一个 ALLOW** | `test_reply_gate.py::test_concurrent_claims_only_one_wins` |
| B7 | 进程活着但心跳过期 = 停滞；offset 回退 = 停滞；401/403/404 = 唤醒而非重启；只在窗口外升级；退出码可从死亡证明读到 | `test_liveness.py`、`test_certificate.py` |
| B1 | 凭据目录优先、`TG_TOKEN` 次之、0600 文件最后；同 uid 下 `describe_boundary()` 如实返回 `none`；broker 拒绝 chat_id | `test_token.py`、`test_broker.py` |
| B8 | `bash -n` 通过；`--dry-run` 不写任何文件；`uninstall` 保留 token；`ExecStart` 两个参数都加引号（本仓路径带空格） | `test_install_script.py`（6） |
| 首跑 | `init_env.py` 拒绝正数 CHAT_ID、空白名单、非数字 id；token 不落 config.env；注释保留；幂等 | `test_init_env.py`（11） |
| 自检 | 缺 config 是 blocker；用户名混进白名单是 blocker；token 出现在 config.env 是 blocker + 要求轮换；陈旧死亡证明不压倒新心跳 | `test_doctor.py`（6） || 传输 | 429 带 `retry_after`、401、404（畸形 token）、409、传输异常各自成类；token 不进 payload | `test_broker.py`（9） |
| 活性探测 | 探测 pid 不得变成 kill：在自己身上跑一次 `proc_alive()`，跑完本进程必须还在 | `test_liveness.py`（2） |

3 个 skip 是**平台事实**，不是待办：

- Windows 版 Python 没有 `AF_UNIX` → broker 的 socket 往返只能在 POSIX 验；
- Windows 不执行 `chmod 0600` → 权限位检查在 Windows 无意义；
- 没有 POSIX bash 的机器上，`install-service.sh` 的 6 个用例会跳过。

## 三、真跑过的那一段（不是 mock）

用占位 token 实际启动 `poller.py`，走真实 `urllib` 打真实 `api.telegram.org`：

```
poller: unauthorized: getUpdates: 404 Not Found          exit 3
state/poller.exit.json  {"code":3,"reason":"unauthorized: getUpdates: 404 Not Found"}
liveness --json: last_exit_code=3, action=auth_fault_wake  exit 4
```

这一段产生了两条 mock 测不到的事实，已修进代码：

1. **畸形 token 返回 404，不是 401。** 原先只把 401/403 归为致命，404 落到"意外退出"，看门狗会一直重启。现在 401/403/404 同归 `Unauthorized`。
2. **nohup 路径没有 `systemctl`，拿不到退出码。** 死 token 会被当普通崩溃无限重启（生产里 511 次重启的噪音）。现在 poller 退出写死亡证明，`liveness.exit_code()` 先读它再问 systemd。
3. **Windows 上 `os.kill(pid, 0)` 不是探测，是 `TerminateProcess`。** `liveness.proc_alive()` 用它判断"心跳里的 pid 还活着吗"，在 Windows 上等于把那个进程**杀掉**（退出码 0、无 traceback）。`acceptance.py` 的心跳记的是自己的 pid，于是它在 PASS 4 之后无声退出、连 `summary` 都不打——看起来像"脚本卡住"。现在 Windows 走 `OpenProcess + GetExitCodeProcess`，POSIX 仍用 `os.kill(pid, 0)`；两条测试护着：探测自己后本进程必须还在。

## 四、没跑过的（不许写成已验证）

1. **真 Telegram 的写入路径**：`sendMessage`、`setMessageReaction` 的真实响应只经过脚本化响应，未用真 bot 发过一条消息。
2. **真 systemd**：`systemd --user` 两件与加固版 system unit 只做了语法与逻辑检查，**没有在真 VM 上 enable 过**；`loginctl enable-linger` 成功率未知。
3. **POSIX `flock`**：本机走的是 `msvcrt` 分支；Linux 上的 `flock` 未执行。
4. ~~`$HATCH_HOOK_RUNTIME` 是否 eval payload~~ **已定案（2026-12-12）**：不 eval。全文用 `jq -cn --arg/--argjson` 拼 JSON，然后打印 `HATCH_HOOK_RESULT:`。
5. ~~30 秒 timer 的调度精度~~ **已改口径（2026-12-12）**：本环境没有 systemd；`hooks.add(poll_interval_secs=5)` 实测 7 次、间隔严格 5 秒；`cron.add` 最小 1 分钟。
6. **Bot-to-Bot 可见性**：官方 FAQ 说群里不支持，生产环境实测可见；按"配置结果、每环境必测"处理，未在新环境复测。
7. **新号冷启动耗时与弹卡次数**：当前缺少新账号实测数据，需由部署者在自有新号上实测记录。

> 2026-12-12 在真实 cell 上新增的三条记录见 [`proto/docs/LIVE-EXPERIMENT-20261212.md`](../../proto/docs/LIVE-EXPERIMENT-20261212.md)：
> `muse.exec` 跑本地脚本不弹卡；钩子 `silent` 不花额度、`wake` 会产生一次 agent 回合；token 已改为 Secure Vault surrogate，但**钩子内能否换入未验证**。

## 五、把上面变成实测（按顺序）

```
# 1 离线：不需要任何账号
python acceptance.py
python -m pytest tests -q

# 2 部署自检（目标 VM；会打印 token 边界）
python doctor.py

# 3 首次配置
python init_env.py --write
bash install-service.sh --dry-run     # 先看它要写什么
bash install-service.sh

# 4 真 Telegram 只读
python -c "import config, telegram; print(telegram.get_me(config.token())['username'])"

# 5 端到端（需要两个 bot 同群）
#   a 第二个 bot 向本 bot 所在群发一条非 @ 消息
#   b 期望 inbox 多一行；没有则记录"本环境 bot 间不可见"，改共享队列方案
#   c 同一 message_id 连发两次回复，第二次必须被 reply_gate 拒绝

# 6 自愈
#   a kill poller；b 30 秒内 poller.heartbeat 变新；c liveness.log 有 restart verified
#   d 把 token 改坏；e 期望 poller 退出码 3、看门狗唤醒一次而不是无限重启

# 7 崩溃重放
#   a 发送前 kill send.py；b 等 CLAIM_TTL_SECONDS；c 同一条消息可再次发送成功
```

每条跑完，把"输出 / 时间 / 结论"写回本文件。**没写回来的，等于没跑。**
