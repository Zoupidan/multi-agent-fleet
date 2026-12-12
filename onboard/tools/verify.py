#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证登录态：用抽出来的 cookie 打两道闸门。

  python tools/verify.py
  python tools/verify.py --cookie-file state/auth/alt.cookies.json

输出：
  /api/auth/check  200 authenticated     ← 准入门闸
  /api/session     200 status=assigned   ← 会话/VM 分配
退出码 0 = 两道都过。
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def load_jar(path: Path) -> tuple[str, dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    jar = "; ".join(f"{c['name']}={c['value']}" for c in data["cookies"])
    return jar, data


def get(path: str, jar: str, base: str = "https://muse.ai") -> tuple[int, bytes]:
    req = urllib.request.Request(base + path, headers={
        "User-Agent": UA, "Cookie": jar, "Accept": "application/json",
        "Accept-Encoding": "gzip", "Origin": base, "Referer": base + "/",
        "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
    })
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return r.status, raw
    except urllib.error.HTTPError as e:
        raw = e.read()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return e.code, raw


def post(path: str, jar: str, body: bytes = b"{}", base: str = "https://muse.ai") -> tuple[int, bytes]:
    req = urllib.request.Request(base + path, data=body, headers={
        "User-Agent": UA, "Cookie": jar, "Accept": "application/json",
        "Content-Type": "application/json", "Accept-Encoding": "gzip",
        "Origin": base, "Referer": base + "/",
        "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
    }, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return r.status, raw
    except urllib.error.HTTPError as e:
        raw = e.read()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return e.code, raw


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cookie-file", default=str(ROOT.parent / "state/auth/muse.cookies.json"))
    args = ap.parse_args(argv)

    p = Path(args.cookie_file)
    if not p.exists():
        print(f"[!] 没有 cookie 文件：{p}\n    先跑 python tools/capture.py", file=sys.stderr)
        return 2
    jar, data = load_jar(p)
    names = {c["name"] for c in data["cookies"]}
    print(f"[+] {len(names)} cookies，hatch_sess={'hatch_sess' in names}")

    bad = 0
    st, body = post("/api/auth/check", jar)
    try:
        obj = json.loads(body)
        summary = {"ok": obj.get("ok"), "keys": [k for k in obj if k != "access_token"]}
    except Exception:
        summary = body.decode("utf-8", "replace")[:160]
    print(f"== {'/api/auth/check':<18} {st} {summary}")
    if st == 403:
        print("   -> checkpointRequired：账号停在未引导/被拦，需要完成激活（见 bootstrap.py）")
    if st not in (200, 403):
        bad += 1
    for path in ("/api/session",):
        st, body = get(path, jar)
        text = body.decode("utf-8", "replace")
        print(f"== {path:<18} {st} {text[:200]}")
        if st != 200:
            bad += 1
    if bad:
        print(f"\n[!] {bad} 项未通过：cookie 过期就重跑 capture.py；"
              f"401/403 也可能是账号停在未引导状态", file=sys.stderr)
        return 1
    print("\n[+] 两道闸门都过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
