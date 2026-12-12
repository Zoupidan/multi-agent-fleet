#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""扫描本机所有 Chromium/Electron profile 里的 muse.ai cookie，列出可用账号。

独占锁的库直接走 tools/locked_read.py 的句柄复制，不要求浏览器退出。
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import locked_read as lr  # noqa: E402
import muse_cookies as mc  # noqa: E402


def hosts_any(db: Path, limit: int = 200):
    try:
        return mc.hosts(db, limit=limit)
    except BaseException:  # noqa: BLE001
        pass
    hits = lr.find_handles(db)
    if not hits:
        raise RuntimeError("locked and no handle found")
    tmp = Path(tempfile.gettempdir()) / f"scan_{db.parent.name}.db"
    lr.copy_via_handle(*hits[0], tmp)
    con = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
    try:
        return con.execute(
            "select host_key, count(*), max(last_access_utc) from cookies "
            "group by host_key order by 2 desc limit ?", (limit,)).fetchall()
    finally:
        con.close()


def main() -> int:
    plist = mc.profiles()
    print(f"profiles: {len(plist)}")
    found = []
    for r in plist:
        try:
            hosts = hosts_any(Path(r["db"]))
        except BaseException as exc:  # noqa: BLE001
            print(f"  {r['name'][:40]:42} ERR {type(exc).__name__}: {str(exc)[:80]}")
            continue
        n = sum(c for h, c, *_ in hosts if "muse" in h)
        if n:
            print(f"  {r['name'][:40]:42} muse cookies={n}")
            found.append(r["db"])
    print(f"\nusable profiles: {len(found)}")
    for f in found:
        print("  ", f)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
