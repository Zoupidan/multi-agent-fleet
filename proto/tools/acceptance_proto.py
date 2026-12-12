#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端验收：一条命令判断"这套东西在你机器上能不能用"。

  python tools/acceptance_proto.py            # 全跑，含一次真实对话
  python tools/acceptance_proto.py --no-chat  # 不发言，只验链路

每一步失败都会打印**下一步该敲什么**，不需要读文档。
退出码 0 = 全绿。
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

COOKIE = ROOT.parent / "state/auth/muse.cookies.json"
results: list[tuple[str, bool, str]] = []


def step(name: str, ok: bool, hint: str = "") -> bool:
    results.append((name, ok, hint))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"\n        -> {hint}" if hint and not ok else ""))
    return ok


async def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-chat", action="store_true")
    ap.add_argument("--wait", type=float, default=60)
    args = ap.parse_args(argv)

    print("== 0. 依赖")
    if not step("python >= 3.10", sys.version_info >= (3, 10), "装 Python 3.11+"):
        return 1
    for mod in ("cryptography", "websockets"):
        try:
            __import__(mod)
            step(f"module {mod}", True)
        except Exception:
            step(f"module {mod}", False,
                 f"python -m pip install -r requirements-proto.txt")

    print("\n== 1. 登录态")
    if not COOKIE.exists():
        step("cookie 文件", False,
             "python tools/muse_cookies.py profiles    # 先看哪个 profile 有 muse.ai\n"
             "        python tools/locked_read.py \"%APPDATA%\\Antigravity\\Partitions\\"
             "hub-browser-anonymous\\Network\\Cookies\" state/ck/muse.db\n"
             "        python tools/muse_cookies.py extract --db state/ck/muse.db "
             "--host muse --out state/auth/muse.cookies.json")
        return 1
    data = json.loads(COOKIE.read_text(encoding="utf-8"))
    names = {c["name"] for c in data.get("cookies", [])}
    if not step("含 hatch_sess", "hatch_sess" in names,
                "浏览器里重新登录 muse.ai，再抽一次 cookie"):
        return 1

    from muse_chat import MuseChat
    from muse_proto import Gateway, MuseAuth

    auth = MuseAuth(COOKIE)
    print("\n== 2. 网关引导与唤醒")
    try:
        gw = auth.bootstrap(force=True)
        step("引导 /", bool(gw.get("vmName")), "cookie 可能过期，重登后再抽")
    except Exception as exc:  # noqa: BLE001
        step("引导 /", False, f"{type(exc).__name__}: {exc}\n        -> https://muse.ai 重新登录")
        return 1
    st = auth.wake(gw["vmName"])
    step("vm/wake", st == 200, f"HTTP {st}（VM 未就绪时多试两次）")

    print("\n== 3. WSS + Noise")
    g = Gateway(auth)
    try:
        await g.connect()
        step("握手", True)
    except Exception as exc:  # noqa: BLE001
        step("握手", False, f"{type(exc).__name__}: {str(exc)[:120]}\n"
                           "        -> 502 是 VM 没醒，重跑；401 是 token 没带上")
        return 1

    try:
        r = await g.request("daemon", "GET", "/identity", timeout=30)
        step("/identity", r.get("status") == 200, f"HTTP {r.get('status')}")
        r = await g.request("sentinel", "GET", "/permissions/settings", timeout=30)
        step("/permissions/settings", r.get("status") == 200, f"HTTP {r.get('status')}")
        r = await g.request("sentinel", "GET", "/approvals", timeout=30)
        step("/approvals", r.get("status") == 200, f"HTTP {r.get('status')}")
        r = await g.request("daemon", "POST", "/fs/read",
                            body=json.dumps({"path": "AGENTS.md", "offset": 0,
                                             "len": 4096}).encode(), timeout=30)
        step("fs.read AGENTS.md", r.get("status") == 200, f"HTTP {r.get('status')}")
    finally:
        if not args.no_chat:
            pass

    if not args.no_chat:
        print("\n== 4. 真实对话")
        chat = MuseChat(g)
        try:
            data = await chat.history()
            evs = (data.get("result") or {}).get("chat_events") or []
            prev = max([e.get("occurred_at_ms") or 0 for e in evs] or [0])
            sent = await chat.send("验收：只回复 OK")
            step("chat.stream 发送", bool(sent.get("message_id")),
                 "检查 /chat/stream 是否 200")
            rep = await chat.wait_reply(since_ms=prev, timeout=args.wait, poll=1.5)
            txt = (rep or {}).get("display_text") or ""
            step("收到回复", bool(txt), "agent 可能正在跑长任务，稍后重试")
            if txt:
                print(f"        reply: {txt[:80]!r}")
        except Exception as exc:  # noqa: BLE001
            step("对话", False, f"{type(exc).__name__}: {str(exc)[:120]}")

    await g.close()

    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} 通过")
    if bad:
        print("失败项：")
        for n, _ok, hint in bad:
            print(f"  - {n}: {hint}")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
