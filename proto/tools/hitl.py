#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读取 / 修改 HITL（人审）等级：审批总量的总闸。

  python tools/hitl.py                 # 读 /permissions/active 与 hitl 相关字段
  python tools/hitl.py --mode disabled # 关掉逐次人审（可逆）
  python tools/hitl.py --mode full     # 恢复

命中依据：muse.ai bundle `02bn9zkcofsfp.js`：hitlMode ∈ {full, disabled}，
`/permissions` 里字段名 `hitl_mode`；PATCH 路由 `/permissions/hitl`（sentinel）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from muse_proto import Gateway, MuseAuth  # noqa: E402

FIELDS = ("hitl_mode", "hitl_debug_tools_enabled", "connectors_enabled", "network_enabled",
          "connector_default", "network_default", "snoozed_until_ms", "tproxy_mode",
          "mitm_always_mode", "sni_rejection_mode")


async def read(g) -> dict:
    r = await g.request("sentinel", "GET", "/permissions/active", timeout=60)
    if r.get("status") != 200:
        r = await g.request("sentinel", "GET", "/permissions", timeout=120)
    body = json.loads(r["body"]).get("result", {})
    return {k: body.get(k) for k in FIELDS if k in body}


async def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["full", "disabled"])
    args = ap.parse_args(argv)

    g = Gateway(MuseAuth())
    await g.connect()
    try:
        print("before:", json.dumps(await read(g), ensure_ascii=False))
        if args.mode:
            body = json.dumps({"mode": args.mode}).encode()
            r = await g.request("sentinel", "PATCH", "/permissions/hitl", body=body, timeout=60)
            print("patch:", r.get("status"), r.get("body", b"")[:300].decode("utf-8", "replace"))
            print("after:", json.dumps(await read(g), ensure_ascii=False))
    finally:
        await g.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
