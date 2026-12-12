#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""协议激活：用 frl_access_token 走 `/hatch/session/bootstrap/`，把会话落成 cookie。

链路（来自 `muse auto bot/docs/PROTOCOL-FINDINGS.md` 与 muse.ai bundle 的实测）：

    POST /api/auth/native/{restart,send-otp,confirm-otp}   → frl_access_token
    POST https://auth.meta.com/hatch/session/bootstrap/    ← 本脚本这一步（表单 frl_access_token）
    GET  /api/auth/check                                   → authenticated
    GET  /api/session                                      → status=assigned, vm_id

本脚本只做"已有 token → 激活 → 落 cookie"，不实现注册、不发 OTP。

用法：
  python tools/bootstrap.py --token-file state/auth/frl.txt
  python tools/bootstrap.py --token "<frl_access_token>" --cookie-file state/auth/cookies.json

成功后会打印 Set-Cookie 并把它们合并写回 cookie 文件。
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def load_cookie_file(path: Path) -> tuple[str, dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    jar = "; ".join(f"{c['name']}={c['value']}" for c in data["cookies"])
    return jar, data


def merge_set_cookie(data: dict, headers) -> int:
    """把 Set-Cookie 合并进 cookies 列表，返回新增/更新条数。"""
    cookies = {c["name"]: c for c in data.get("cookies", [])}
    n = 0
    for raw in headers.get_all("Set-Cookie") or []:
        first = raw.split(";", 1)[0]
        if "=" not in first:
            continue
        name, value = first.split("=", 1)
        name, value = name.strip(), value.strip()
        if not name:
            continue
        cookies[name] = {"domain": ".muse.ai", "name": name, "path": "/",
                         "secure": True, "httpOnly": True, "expires": 0,
                         "value": value, "enc": "bootstrap"}
        n += 1
    data["cookies"] = list(cookies.values())
    return n


def post_form(url: str, fields: dict, jar: str) -> tuple[int, bytes, object]:
    body = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(url, data=body, headers={
        "User-Agent": UA, "Cookie": jar, "Accept": "text/html,application/json",
        "Accept-Encoding": "gzip", "Content-Type": "application/x-www-form-urlencoded",
        "Origin": "https://muse.ai", "Referer": "https://muse.ai/",
    }, method="POST")
    opener = urllib.request.build_opener(NoRedirect)
    try:
        r = opener.open(req, timeout=30)
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        return r.status, raw, r.headers
    except urllib.error.HTTPError as e:
        raw = e.read()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return e.code, raw, e.headers


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--token")
    ap.add_argument("--token-file")
    ap.add_argument("--cookie-file", default=str(ROOT.parent / "state/auth/muse.cookies.json"))
    ap.add_argument("--host", default="https://auth.meta.com",
                    help="bootstrap 的 host；若 404 可试 https://muse.ai")
    ap.add_argument("--path", default="/hatch/session/bootstrap/")
    args = ap.parse_args(argv)

    token = args.token
    if not token and args.token_file:
        token = Path(args.token_file).read_text(encoding="utf-8").strip()
    if not token:
        print("[!] 需要 frl_access_token（--token 或 --token-file）", file=sys.stderr)
        return 2

    ck = Path(args.cookie_file)
    jar, data = load_cookie_file(ck) if ck.exists() else ("", {"cookies": []})

    url = args.host.rstrip("/") + args.path
    print(f"[+] POST {url}")
    st, raw, headers = post_form(url, {"frl_access_token": token}, jar)
    print(f"    -> {st} {raw[:200].decode('utf-8', 'replace')}")
    if st not in (200, 201, 204, 303, 302):
        print("[!] 激活未成功：token 过期或账号未走到这一步", file=sys.stderr)
        return 1

    n = merge_set_cookie(data, headers)
    ck.parent.mkdir(parents=True, exist_ok=True)
    ck.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[+] 合并 {n} 条 Set-Cookie -> {ck}")

    print("[+] 继续验证：python tools/verify.py --cookie-file", ck)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
