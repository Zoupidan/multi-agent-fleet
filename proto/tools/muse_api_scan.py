#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""muse.ai 前端壳与 bundle 抓取，抽取 API 路由候选。

只发 HTTPS 请求，不驱动浏览器。
用法：python tools/muse_api_scan.py [--out state/bundles]
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import urllib.request
from pathlib import Path

BASE = "https://muse.ai"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

ROUTE_RE = re.compile(r"""["'`](/api/[A-Za-z0-9_\-./${}:\*]{2,120})["'`]""")
ABS_RE = re.compile(r"""["'`](https://[a-z0-9.\-]*muse\.ai/[A-Za-z0-9_\-./]{2,120})["'`]""")


def get(url: str, headers=None) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept-Encoding": "gzip",
                                               "Accept": "*/*", **(headers or {})})
    with urllib.request.urlopen(req, timeout=40) as r:
        data = r.read()
        enc = r.headers.get("Content-Encoding", "")
        if enc == "gzip":
            data = gzip.decompress(data)
        return data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="state/bundles")
    ap.add_argument("--limit", type=int, default=25)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    html = get(BASE + "/").decode("utf-8", "replace")
    (out / "_index.html").write_text(html, encoding="utf-8")
    print(f"[+] html {len(html)} bytes")

    scripts = re.findall(r"""<script[^>]+src=["']([^"']+)["']""", html)
    links = re.findall(r"""<link[^>]+href=["']([^"']+\.css[^"']*)["']""", html)
    print(f"[+] scripts={len(scripts)} css={len(links)}")
    for s in scripts:
        print("    script", s)

    routes: set[str] = set()
    abs_routes: set[str] = set()
    for i, s in enumerate(scripts[: args.limit]):
        url = s if s.startswith("http") else BASE + (s if s.startswith("/") else "/" + s)
        try:
            blob = get(url).decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            print(f"[!] {url}: {exc}")
            continue
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", url.split("/")[-1])[:80] or f"bundle{i}.js"
        (out / name).write_text(blob, encoding="utf-8")
        found = set(ROUTE_RE.findall(blob))
        found_abs = set(ABS_RE.findall(blob))
        routes |= found
        abs_routes |= found_abs
        print(f"[+] {url} -> {len(blob)} bytes, {len(found)} routes")

    # 内联 chunk 引用（Next.js flight 数据里常见）
    print("\n=== /api routes ===")
    for r in sorted(routes):
        print(r)
    print("\n=== absolute muse.ai routes ===")
    for r in sorted(abs_routes):
        print(r)
    (out / "_routes.json").write_text(json.dumps(
        {"api": sorted(routes), "abs": sorted(abs_routes),
         "scripts": scripts}, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
