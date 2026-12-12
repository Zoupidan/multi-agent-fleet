#!/usr/bin/env python3
"""递归抓取 Next/Turbopack chunk，直到没有新文件。"""
import gzip, re, urllib.request
from pathlib import Path

BASE = "https://muse.ai"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36"
OUT = Path("state/bundles")
CHUNK_RE = re.compile(r"static/immutable/chunks/[A-Za-z0-9_.\-]+\.js")

def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=40) as r:
        d = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            d = gzip.decompress(d)
        return d

have = {p.name for p in OUT.glob("*.js")}
queue = set()
for p in OUT.glob("*.js"):
    queue |= set(CHUNK_RE.findall(p.read_text(encoding="utf-8", errors="replace")))
print("known refs", len(queue), "have", len(have))

new = 0
for url in sorted(queue):
    name = url.rsplit("/", 1)[-1]
    if name in have:
        continue
    try:
        blob = get(BASE + "/_next/" + url)
    except Exception as e:
        print("ERR", url, e)
        continue
    (OUT / name).write_bytes(blob)
    have.add(name)
    new += 1
print("downloaded", new, "total", len(have))
