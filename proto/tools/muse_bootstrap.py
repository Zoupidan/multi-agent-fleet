#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 muse.ai SSR 页面抽取 gateway 引导数据（cookie 登录态）。

产出 state/auth/gateway.json：
  {gatewayUrl, vmName, authToken(JWT), viewerId, accessToken(ABRA), sessionBindingId}
"""

from __future__ import annotations

import gzip
import json
import re
import urllib.request
from pathlib import Path

BASE = "https://muse.ai"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
STATE = Path(__file__).resolve().parent.parent.parent / "state"   # 仓库根 state/
COOKIE_FILE = STATE / "auth/muse.cookies.json"
OUT = STATE / "auth/gateway.json"


def cookie_header() -> str:
    data = json.loads(COOKIE_FILE.read_text(encoding="utf-8"))
    return "; ".join(f"{c['name']}={c['value']}" for c in data["cookies"])


def fetch_home() -> str:
    req = urllib.request.Request(BASE + "/", headers={
        "User-Agent": UA, "Cookie": cookie_header(),
        "Accept": "text/html,application/xhtml+xml", "Accept-Encoding": "gzip",
        "Referer": BASE + "/", "Upgrade-Insecure-Requests": "1",
    })
    with urllib.request.urlopen(req, timeout=40) as r:
        data = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
        return data.decode("utf-8", "replace")


def balanced_json(text: str, start: int) -> str:
    """从 text[start] == '{' 起取平衡括号片段，跳过反斜杠转义。"""
    depth, i, in_str, esc = 0, start, False, False
    while i < len(text):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]
        i += 1
    raise ValueError("unbalanced")


def unescape(s: str) -> str:
    # RSC 里是 \" 转义；直接替换即可（值内无引号嵌套需求）
    return s.replace('\\"', '"').replace("\\\\", "\\")


def grab(html: str) -> dict:
    out: dict = {}
    m = re.search(r"__HATCH_GATEWAY_INIT__=", html)
    if not m:
        raise RuntimeError("__HATCH_GATEWAY_INIT__ not found (cookie 失效?)")
    tail = html[m.end():]
    line = tail.split("\n", 1)[0]
    line = line.replace('\\"', '"')
    start = line.index("{")
    obj, _ = json.JSONDecoder().raw_decode(line[start:])
    out.update(obj)
    for key in ("viewerId", "accessToken", "sessionBindingId"):
        mm = re.search(r'\\?"' + key + r'\\?"\s*:\s*\\?"([^"\\]+)', html)
        if mm:
            out[key] = mm.group(1)
    return out


def main() -> int:
    html = fetch_home()
    print(f"[+] home {len(html)} bytes")
    data = grab(html)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[+] gatewayUrl {data.get('gatewayUrl')}")
    print(f"[+] vmName     {data.get('vmName')}")
    tok = data.get("authToken", "")
    print(f"[+] authToken  {len(tok)} chars, prefix={tok[:32]}")
    print(f"[+] viewerId   {data.get('viewerId')}")
    print(f"[+] accessToken {len(data.get('accessToken',''))} chars")
    print(f"    -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
