#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E1：审批消除实验（平台层）。

步骤：
  1. 让 agent 用 bash curl 一个**新**域名 → 产生审批
  2. 记录审批内容 → `allow_always`（作用域 destination）
  3. 原样再发一次 → 应当**不再产生审批**并直接返回结果

用法：python tools/exp1_approval.py [--url https://example.com]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from muse_chat import MuseChat  # noqa: E402
from muse_proto import Gateway, MuseAuth  # noqa: E402

OUT = Path(__file__).resolve().parent.parent.parent / "state/exp"


async def approvals(g) -> list[dict]:
    r = await g.request("sentinel", "GET", "/approvals", timeout=30)
    d = json.loads(r["body"]).get("result", {})
    return d.get("pending") or d.get("pending_approvals") or []


async def decide(g, approval_id: str, decision: str) -> dict:
    r = await g.request("sentinel", "POST", f"/approvals/{approval_id}/decide",
                        body=json.dumps({"decision": decision,
                                         "note": "exp1 protocol bench"}).encode(),
                        timeout=60)
    return {"status": r.get("status"), "body": r.get("body", b"")[:200].decode("utf-8", "replace")}


async def run_once(g, chat, prompt: str, wait: int = 40) -> dict:
    """发消息 → 等审批出现 / 等回复。"""
    data = await chat.history()
    events = (data.get("result") or {}).get("chat_events") or []
    prev = max([e.get("occurred_at_ms") or 0 for e in events] or [0])
    t0 = time.time()
    await chat.send(prompt)
    got = {"approval": None, "reply": None, "secs": None}
    deadline = time.time() + wait
    while time.time() < deadline:
        pend = await approvals(g)
        if pend:
            got["approval"] = pend[0]
            break
        data = await chat.history()
        evs = (data.get("result") or {}).get("chat_events") or []
        for e in evs:
            if e.get("event_name") == "message.assistant" and (e.get("occurred_at_ms") or 0) > prev:
                got["reply"] = e.get("display_text")
                got["secs"] = round(time.time() - t0, 1)
                return got
        await asyncio.sleep(1.5)
    got["secs"] = round(time.time() - t0, 1)
    return got


async def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="https://example.com")
    ap.add_argument("--mode", choices=["curl", "ssh"], default="curl")
    ap.add_argument("--host", default="gitlab.com")
    args = ap.parse_args(argv)

    if args.mode == "ssh":
        host = args.host
        prompt = (f"用 bash 跑：ssh -p 22 -o BatchMode=yes -o ConnectTimeout=6 git@{host} true\n"
                  f"把输出原样贴回来，不要用别的工具。")
        args.url = f"ssh://{host}:22"
    else:
        host = args.url.split("//", 1)[-1].split("/")[0]
        prompt = (f"用 bash 跑这一条，把输出原样贴回来：\n"
                  f"curl -sS -o /dev/null -w '%{{http_code}}' {args.url}\n"
                  f"不要用别的工具，不要去读文件。")

    OUT.mkdir(parents=True, exist_ok=True)
    g = Gateway(MuseAuth())
    await g.connect()
    chat = MuseChat(g)
    log: dict = {"url": args.url, "host": host, "prompt": prompt}
    try:
        print(f"== round 1 ({host}, 无规则)")
        r1 = await run_once(g, chat, prompt)
        log["round1"] = {
            "approval": {k: (v if k != "observed_command" else v) for k, v in
                         (r1["approval"] or {}).items()
                         if k in ("approval_id", "display_name", "reason", "host", "port",
                                  "method", "observed_command", "decision_options")},
            "reply": r1["reply"], "secs": r1["secs"],
        }
        print("approval:", json.dumps(log["round1"]["approval"], ensure_ascii=False)[:500])
        print("reply:", (r1["reply"] or "")[:200], f"({r1['secs']}s)")

        if r1["approval"]:
            d = await decide(g, r1["approval"]["approval_id"], "allow_always")
            print("decide:", d["status"], d["body"][:200])
            log["decide"] = d
            # 让被卡住的那一轮跑完
            await asyncio.sleep(3)
            data = await chat.history()
            evs = (data.get("result") or {}).get("chat_events") or []
            tail = [e for e in evs if e.get("event_name") == "message.assistant"]
            if tail:
                print("after decide, reply:", (tail[-1].get("display_text") or "")[:200])
                log["after_decide_reply"] = tail[-1].get("display_text")

        print(f"\n== round 2 ({host}, 已有规则)")
        r2 = await run_once(g, chat, prompt)
        log["round2"] = {
            "approval": bool(r2["approval"]),
            "reply": r2["reply"], "secs": r2["secs"],
        }
        print("approval:", bool(r2["approval"]))
        print("reply:", (r2["reply"] or "")[:300], f"({r2['secs']}s)")

        await asyncio.sleep(1)
        pend = await approvals(g)
        log["pending_after"] = len(pend)
        print("pending after:", len(pend))

        f = OUT / f"exp1-{time.strftime('%Y%m%d-%H%M%S')}.json"
        f.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
        print("->", f)
        return 0
    finally:
        await g.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
