# 桥接层的验证状态（照实写，别当结论）

判据只有两种：**跑过的测试**与**没跑过的假设**。没有第三种。

## 一、跑过的（本机，2026-12-11）

环境：Windows 11 / Python 3.11.9 / pytest 9.1.1 / Git Bash 5.2。命令：

```
cd L2-channel/bridge
python -m pytest tests -q
```

结果：**61 passed, 2 skipped**（1.7 s）。覆盖面：

| 缺陷 | 测的是什么 | 用例 |
|---|---|---|
| B2 | 非指挥群、私聊、匿名管理员、未知名 bot 一律不落 `inbox`；空白名单拒绝启动 | `test_policy.py`（13） |
| B6 | `collect` 不改水位；`commit` 才改；wake 失败后同批可重收；超上限显式报 `truncated`/`remaining` | `test_watermark.py`（7） |
| B4 | 发送成功才 `sent`；结果未知留 `pending` 并由 TTL 回收；明确 400 回到 `released`；旧裸行视为已回复 | `test_reply_gate.py`（10）、`test_e2e.py` |
| B5 | 8 线程同时 claim，**恰好一个 ALLOW** | `test_reply_gate.py::test_concurrent_claims_only_one_wins` |
| B7 | 进程活着但心跳过期 = 停滞；offset 回退 = 停滞；401 = 唤醒而非重启；只在窗口外升级 | `test_liveness.py`（7） |
| B1 | 凭据目录优先、`TG_TOKEN` 次之、0600 文件最后；越权权限被拒；`describe_boundary()` 在同 uid 下如实返回 `none` | `test_token.py`（7） |
| 传输 | 429 带 `retry_after`、401、**404（畸形 token）**、409、传输异常各自成类；token 不进 payload | `test_broker.py`（9） |
| 致命退出 | poller 写 `state/poller.exit.json` 死亡证明；无 systemd 时 liveness 也能读到退出码；成功启动清除旧证明 | `test_certificate.py`（4） |
| 端到端 | 收→筛→批→提交→发送一次→二次拒绝→未知结果后 TTL 恢复 | `test_e2e.py`（7） |

3 个 shell 脚本 `bash -n` 通过；全部 `py_compile` 通过。

### 真跑过的那一段（不是 mock）

用临时目录 + 占位 token 实际启动了 `poller.py`，走了真实的 `urllib` 与真实 `api.telegram.org`：

```
poller: unauthorized: getUpdates: 404 Not Found      exit=3
state/poller.exit.json: {"code":3,"reason":"unauthorized: getUpdates: 404 Not Found"}
liveness.py --json: {"verdict":"stalled", ..., "last_exit_code":3, "action":"auth_fault_wake"}  exit=4
```

这一段产生了两条**测试没覆盖到的真实事实**，已修进代码：

1. **畸形 token 返回 404，不是 401。** 原先只把 401/403 归为致命，404 会落到"意外退出"，看门狗会一直重启。现在 401/403/404 同归 `Unauthorized`。
2. **nohup 路径没有 `systemctl`，拿不到退出码。** 一条死 token 会被当普通崩溃无限重启（就是生产里 511 次重启的噪音）。现在 poller 退出时写死亡证明，`liveness.exit_code()` 先读它再问 systemd。

两份 skip 是**平台事实**，不是"以后补"：

- `AF_UNIX` 在 Windows 版 Python 上不存在 → broker 的 socket 往返只能在 POSIX 验。
- Windows 不执行 `chmod 0600` → 权限位检查在 Windows 无意义，代码因此显式跳过并说明。

## 二、没跑过的（不许写成已验证）

1. **真 Telegram**。全部网络调用走可替换的 `TRANSPORT` 接缝，脚本化响应。真实 `getUpdates`/`sendMessage`/429/401 的**线上行为未实测**。
2. **真 systemd**。`systemd --user` 两件与加固版 system unit 只做了语法与逻辑检查，**没有在真实 VM 上 enable 过**；`loginctl enable-linger` 的成功率未知。
3. **`flock` 的真实跨进程行为**。本机用 `msvcrt` 路径跑通；POSIX `flock` 分支未在 Linux 上执行。
4. **`$HATCH_HOOK_RUNTIME` 的 `wake/log/silent`** 是否 eval payload。不在本仓。
5. **30 秒 timer 的实际调度精度**。`OnCalendar=*:*:00/30` + `AccuracySec=1s` 是配置意图，未在目标机观察。
6. **Bot-to-Bot 可见性**。官方 FAQ 说群里不支持，生产环境实测可见；本仓按"配置结果、每环境必测"处理，未在新环境复测。
7. **冷启动耗时与弹卡次数**。没有新账号可测，这一段仍是空白。

## 三、怎么把上面变成实测（清单，按顺序）

```
# 1 语法与逻辑（随时可跑）
python -m pytest tests -q

# 2 部署自检（在目标 VM 上；会打印 token 边界）
python doctor.py

# 3 真 Telegram 只读验证（用 getMe，不发送）
python -c "import config, telegram; print(telegram.get_me(config.token())['username'])"

# 4 端到端（需要两个 bot 同群）
#    a 用第二个 bot 向本 bot 的群发一条非 @ 消息
#    b 期望：inbox 多一行；若没有，记录"本环境 bot 间不可见"，改共享队列方案
#    c 同一 message_id 连发两次回复，期望第二次被 reply_gate 拒绝

# 5 自愈
#    a kill poller；b 30 s 内看 poller.heartbeat 新鲜；c liveness.log 有 restart verified
#    d 把 token 改坏；e 期望 poller 退出码 3、看门狗唤醒一次而不是无限重启

# 6 崩溃重放
#    a 发送前 kill send.py；b 等 CLAIM_TTL_SECONDS；c 同一条消息可再次发送成功
```

每一条跑完，把"输出/时间/结论"写回本文件。**没写回来的，等于没跑。**
