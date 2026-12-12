import gzip, re, urllib.request
from pathlib import Path

h = open(str(__import__("pathlib").Path(__file__).resolve().parent.parent / "state" / "muse_home_auth.html"), encoding="utf-8").read()
srcs = re.findall(r'<script[^>]*src="([^"]+)"', h)
print("total srcs", len(srcs), "unique", len(set(srcs)))
out = Path("state/bundles")
have = {p.name for p in out.glob("*.js")}
missing = [s for s in dict.fromkeys(srcs) if s.rsplit("/", 1)[-1] not in have]
print("missing", len(missing))
for s in missing[:5]:
    print("  ", s)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0 Safari/537.36"
for s in missing:
    url = "https://muse.ai" + s if s.startswith("/") else s
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req, timeout=40) as r:
            d = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                d = gzip.decompress(d)
        (out / s.rsplit("/", 1)[-1]).write_bytes(d)
    except Exception as e:
        print("ERR", s, e)
print("now files", len(list(out.glob("*.js"))))
