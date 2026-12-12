#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一次连接读多个站立文件（协议 fs.read），用于实验前后对比。

  python tools/files_dump.py AGENTS.md USER.md MEMORY.md SOUL.md PROACTIVE_PREFERENCES.md
  python tools/files_dump.py --out state/exp/before AGENTS.md MEMORY.md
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
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--out", help="保存目录（每个文件一份）")
    args = ap.parse_args(argv)

    g = Gateway(MuseAuth())
    await g.connect()
    outdir = Path(args.out) if args.out else None
    if outdir:
        outdir.mkdir(parents=True, exist_ok=True)
    try:
        for p in args.paths:
            r = await g.request("daemon", "POST", "/fs/read",
                                body=json.dumps({"path": p, "offset": 0,
                                                  "len": 200000}).encode(), timeout=60)
            body = r.get("body", b"").decode("utf-8", "replace")
            try:
                obj = json.loads(body)
            except Exception:
                obj = {}
            content = obj.get("content") or obj.get("text") or body
            if isinstance(obj.get("result"), dict):
                res = obj["result"]
                if res.get("data_base64"):
                    import base64
                    content = base64.b64decode(res["data_base64"]).decode("utf-8", "replace")
                elif res.get("text"):
                    content = res["text"]
            print(f"\n===== {p} (HTTP {r.get('status')}, {len(content)} chars)")
            print(content[:2500])
            if outdir:
                (outdir / p.replace("/", "_")).write_text(content, encoding="utf-8")
    finally:
        await g.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
