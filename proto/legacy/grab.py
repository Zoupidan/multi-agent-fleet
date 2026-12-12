#!/usr/bin/env python3
"""Fetch a URL, save raw HTML, and emit readable text (stdlib only)."""
import sys, os, re, html, urllib.request, gzip, io, json

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

def fetch(url, timeout=45):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
        "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
        "Accept-Encoding": "gzip, deflate",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
        code = r.status
        enc = r.headers.get("Content-Encoding", "")
        ctype = r.headers.get("Content-Type", "")
    if enc == "gzip":
        try: data = gzip.decompress(data)
        except Exception: pass
    return code, ctype, data

def to_text(raw, ctype):
    if "json" in ctype:
        try: return json.dumps(json.loads(raw.decode("utf-8", "replace")), indent=2, ensure_ascii=False)
        except Exception: pass
    try:
        s = raw.decode("utf-8")
    except UnicodeDecodeError:
        s = raw.decode("gb18030", "replace")
    s = re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?is)<!--.*?-->", " ", s)
    s = re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = re.sub(r"(?i)</(p|div|li|tr|h[1-6]|section|article|blockquote|pre|table|ul|ol|figure|figcaption)>", "\n", s)
    s = re.sub(r"(?i)<(h[1-6])[^>]*>", lambda m: "\n" + "#" * int(m.group(1)[1]) + " ", s)
    s = re.sub(r"(?i)<li[^>]*>", "\n- ", s)
    s = re.sub(r"(?i)</t[dh]>", " | ", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    s = s.replace("\u00a0", " ")
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\n\s*\n\s*\n+", "\n\n", s)
    lines = [ln.strip() for ln in s.split("\n")]
    return "\n".join(ln for ln in lines if ln)

def main():
    url, outbasename = sys.argv[1], sys.argv[2]
    rawdir = sys.argv[3] if len(sys.argv) > 3 else os.path.join(os.getcwd(), "raw_html")
    os.makedirs(rawdir, exist_ok=True)
    try:
        code, ctype, data = fetch(url)
    except Exception as e:
        print(json.dumps({"url": url, "status": "ERR", "error": f"{type(e).__name__}: {e}"}))
        return 1
    with open(os.path.join(rawdir, outbasename + ".html"), "wb") as f:
        f.write(data)
    txt = to_text(data, ctype)
    with open(os.path.join(rawdir, outbasename + ".txt"), "w", encoding="utf-8") as f:
        f.write(txt)
    print(json.dumps({"url": url, "status": code, "ctype": ctype, "raw_len": len(data),
                      "text_len": len(txt), "txt": os.path.join(rawdir, outbasename + ".txt")}))
    return 0

if __name__ == "__main__":
    sys.exit(main())
