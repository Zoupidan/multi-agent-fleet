#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""审批协议：列 / 决策（不再点弹窗）。

  python tools/approvals.py list
  python tools/approvals.py decide --id <approval_id> --decision allow_session
  python tools/approvals.py decide --id <approval_id> --decision deny

decision_options（实测）：allow_once | allow_session | allow_today | allow_always |
                          deny_always | deny
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from muse_proto import Gateway, MuseAuth  # noqa: E402


async def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["list", "decide"])
    ap.add_argument("--id")
    ap.add_argument("--decision", default="allow_session")
    ap.add_argument("--note", default="")
    args = ap.parse_args(argv)

    g = Gateway(MuseAuth())
    await g.connect()
    try:
        if args.cmd == "list":
            r = await g.request("sentinel", "GET", "/approvals", timeout=30)
            data = json.loads(r["body"]).get("result", {})
            pend = data.get("pending") or data.get("pending_approvals") or []
            print(f"pending={len(pend)}")
            for a in pend:
                print(json.dumps({k: a.get(k) for k in
                                  ("approval_id", "display_name", "policy_subject", "reason",
                                   "method", "host", "port", "observed_command",
                                   "decision_options")}, ensure_ascii=False))
            return 0

        body = json.dumps({"decision": args.decision,
                           **({"note": args.note} if args.note else {})}).encode()
        r = await g.request("sentinel", "POST", f"/approvals/{args.id}/decide",
                            body=body, timeout=60)
        print("decide:", r.get("status"), r.get("body", b"")[:400].decode("utf-8", "replace"))
        r2 = await g.request("sentinel", "GET", "/approvals", timeout=30)
        d2 = json.loads(r2["body"]).get("result", {})
        print("pending now:",
              len(d2.get("pending") or d2.get("pending_approvals") or []))
        return 0
    finally:
        await g.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
