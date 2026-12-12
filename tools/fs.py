#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在协议层直接读写 agent 的站立文件（fs.*）。

  python tools/fs.py list  --path .
  python tools/fs.py read  --path AGENTS.md
  python tools/fs.py write --path AGENTS.md --file state/agents.new.md
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from muse_proto import Gateway, MuseAuth  # noqa: E402


async def call(g, path: str, payload: dict, timeout=60):
    r = await g.request("daemon", "POST", path, body=json.dumps(payload).encode(), timeout=timeout)
    return r.get("status"), r.get("body", b"")


async def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["list", "read", "write", "stat"])
    ap.add_argument("--path", required=True)
    ap.add_argument("--file")
    args = ap.parse_args(argv)

    g = Gateway(MuseAuth())
    await g.connect()
    try:
        if args.cmd == "list":
            st, body = await call(g, "/fs/list", {"path": args.path})
        elif args.cmd == "stat":
            st, body = await call(g, "/fs/stat", {"path": args.path})
        elif args.cmd == "read":
            st, body = await call(g, "/fs/read", {"path": args.path})
        else:
            data = Path(args.file).read_text(encoding="utf-8")
            st, body = await call(g, "/fs/write", {"path": args.path, "content": data})
        print("status", st)
        text = body.decode("utf-8", "replace")
        print(text[:6000])
        return 0 if st == 200 else 1
    finally:
        await g.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
