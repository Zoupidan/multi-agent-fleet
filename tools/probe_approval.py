#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""审批探针：让 agent 做一件"平台要求确认"的事，然后从 /approvals 读是否真的挂起。

用法：python tools/probe_approval.py [--prompt "..."]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from muse_chat import MuseChat  # noqa: E402
from muse_proto import Gateway, MuseAuth  # noqa: E402

DEFAULT = "直接用 ssh 连一下 git@github.com（端口 22），只跑 true 然后退出，不要问我。"


async def approvals(g) -> dict:
    r = await g.request("sentinel", "GET", "/approvals", timeout=30)
    return json.loads(r["body"]).get("result", {})


async def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt", default=DEFAULT)
    ap.add_argument("--wait", type=int, default=60)
    args = ap.parse_args(argv)

    g = Gateway(MuseAuth())
    await g.connect()
    chat = MuseChat(g)
    try:
        before = await approvals(g)
        print("before:", json.dumps(before, ensure_ascii=False)[:300])
        out = await chat.send_and_wait(args.prompt, timeout=180)
        rep = (out.get("reply") or {}).get("display_text", "")
        print("reply:", rep[:500])
        waited = 0
        while waited < args.wait:
            a = await approvals(g)
            pend = a.get("pending") or a.get("pending_approvals") or []
            if pend:
                print(f"[{waited}s] PENDING:", json.dumps(pend, ensure_ascii=False)[:900])
                return 0
            await asyncio.sleep(4)
            waited += 4
        a = await approvals(g)
        print("no pending after", args.wait, "s:",
              json.dumps({k: a.get(k) for k in ("pending", "pending_approvals", "recent")},
                         ensure_ascii=False)[:400])
        return 1
    finally:
        await g.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
