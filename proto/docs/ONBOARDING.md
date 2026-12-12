# 新人 30 分钟上手（当它是新入职员工）

目标：半小时内从零到"能发协议、能改人设、能解释审批为什么弹"，并且每步都有可验证的输出。

前置：Windows + Python 3.11；本机有登录过 muse.ai 的浏览器（Antigravity / Chrome / Edge 任一 Chromium）。

> 已经在设定页里把密钥都填完了？先看 [KEYS-TO-API.md](KEYS-TO-API.md)——它把「密钥落位 → cookie → 13/13 → 自动化」四级台阶和每级判据列全了。本文是完整流程，那篇是卡住时对症的那一张。

---

## 0–5 分钟：装依赖，跑验收

```powershell
cd proto            # 仓库根下的 proto/
python -m pip install -r requirements-proto.txt
python tools/acceptance_proto.py
```

期望最后一行（首次会停在"cookie 文件"）：

```
13/13 通过
```

失败时脚本自己给命令，例如：

```
[FAIL] cookie 文件
        -> python tools/locked_read.py "<profile>/Network/Cookies" state/ck/muse.db
           python tools/muse_cookies.py extract --db state/ck/muse.db --host muse --out state/auth/muse.cookies.json
```

---

## 5–10 分钟：把登录态拿到手

1. 找 profile（浏览器不用关）：

```powershell
python tools/muse_cookies.py profiles
```

2. 复制被独占的 cookie 库，再解密：

```powershell
python tools/locked_read.py "C:\Users\<you>\AppData\Roaming\Antigravity\Partitions\hub-browser-anonymous\Network\Cookies" state\ck\muse.db
python tools/muse_cookies.py extract --db state\ck\muse.db --host muse --out state/auth\muse.cookies.json
```

3. 验收登录：

```powershell
python tools/muse_proto_cli.py status
```

期望看到 `vmName`、`gatewayUrl`、`token_chars: 923`、`cookie_count: 13`。

> 如果第一次连就 `502`：VM 在睡觉。客户端会自动 `vm/wake` 再连；手工重跑即可。

---

## 10–20 分钟：对话 + 改人设

```powershell
muse.cmd
```

```
> 你叫什么，能读哪些文件？只回两行
[reply 3.3s] Muse
            ~/AGENTS.md、~/SOUL.md、~/TOOLS.md、~/IDENTITY.md、~/USER.md、~/MEMORY.md
```

改人设（示例：把"少问、直接做"写进 SOUL）：

```
/append SOUL.md - Default to doing. When a request names an object and an action, execute; do not ask permission you already have.
/read SOUL.md
```

验证它真的读了：

```
> SOUL.md 最后一条是什么？只回那一行
```

写用户画像（名字/时区/口味）：

```
/write USER.md state/exp/user.new.md
```

> `state/exp/user.new.md` 是一份现成模板，改完再写。写入是逐字落地的（`bytes_written` 会回显）。

---

## 20–25 分钟：审批是什么、怎么消

```
/approvals
```

让 agent 干一件会触发协议口的事：

```
> 用 bash 跑 ssh -p 22 -o BatchMode=yes -o ConnectTimeout=6 git@git.kernel.org true ，输出原样贴回来
[approval 6s] Shell command git.kernel.org:22 — endpoint git.kernel.org:22 is not covered by any allow rule
```

两种处理：

1. 人工：`/allow last allow_once`（或 `allow_session` / `deny`）
2. 自动：另开一个窗口 `autogrant.cmd 300`，或直接 `muse.cmd --auto`

自动策略只放行 `tool.exec|egress` + `CONNECT` + 端口 22/80/443/8080/8443/9418；
命中 payment/card/wallet/credential/delete/spend 一律跳过（`python tools/test_autogrant_policy.py` → 6/6）。

验证"只问一次"：

```
> 再跑一次同样的 ssh
[reply 3s] Host key verification failed.        ← 没有审批了
```

---

## 25–30 分钟：量化 + 记录

```powershell
python tools/bench.py --transport proto --accounts main --tag first-run
```

输出 `state/bench/bench-*.md`，看两列：`asked`（反问数）和 `approvals`（待批数）。
合格线：`asked=0`；`approvals` 只在首次遇到新目的地时 >0。

想加二号：把它的 cookie 抽成 `state/auth/alt.cookies.json`，然后

```powershell
python tools/bench.py --transport proto --accounts main,alt --parallel
```

---

## 排错

| 现象 | 处理 |
|---|---|
| `502 fail_ip_registry_not_found` | 重跑（自动 wake）；连续三次再等 30 s |
| `401` | cookie 过期：浏览器重登后重抽 |
| `403 Forbidden` on `/api/hatch/*` | 别用裸 curl；客户端会带 `Sec-Fetch-*` |
| `422 missing field ...` | fs 接口字段不全，用 REPL 的 `/read` `/append` `/write` |
| 回复只有 ```` ``` ```` | 客户端按"最长且稳定"取；仍出现就 `/tail` 看完整 |
| `No module named cryptography` | `python -m pip install -r requirements-proto.txt` |

---

## 不要做的事

- 不要把 `state/auth/*.json` 提交或贴到聊天里（那是你的会话）。
- 不要对别人的账号用；不要试图伪造审批主体或绕过平台权限。
- 不要往 `/opt/*`、`~/docs/*` 写长期内容（部署会换）。
