#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键拿登录态：起一个专用浏览器窗口 → 你在里面登录 → 脚本自己把 cookie 抽出来。

不读你日常浏览器的数据，也不要求你关任何程序：

  1. 用独立的 user-data-dir 启动 Chrome/Edge（相当于一个干净的新浏览器）
  2. 打开 https://muse.ai/
  3. 你登录（邮箱验证码 / 已有会话）
  4. 脚本轮询 cookie 库，出现 `hatch_sess` 就复制、解密、写 state/auth/muse.cookies.json

用法：
  python tools/capture.py                       # 自动找 Chrome，默认目录 state/browser-profile
  python tools/capture.py --browser edge
  python tools/capture.py --dir D:\\tmp\\muse-profile --timeout 600
  python tools/capture.py --no-launch --dir <已登录的 profile>   # 只抽不启
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import locked_read as lr  # noqa: E402
import muse_cookies as mc  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "state/auth/muse.cookies.json"

BROWSERS = {
    "chrome": [
        r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
        r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
    ],
    "edge": [
        r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
        r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
    ],
    "brave": [
        r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
    ],
}


def find_browser(name: str) -> Path | None:
    for raw in BROWSERS.get(name, []):
        p = Path(os.path.expandvars(raw))
        if p.exists():
            return p
    return None


def cookie_db(profile: Path) -> Path | None:
    for rel in ("Default/Network/Cookies", "Network/Cookies"):
        p = profile / rel
        if p.exists():
            return p
    return None


def copy_db(db: Path, dest: Path) -> None:
    """浏览器开着也能拿：先试普通复制，失败走句柄复制。"""
    try:
        shutil.copy2(db, dest)
        return
    except PermissionError:
        pass
    hits = lr.find_handles(db)
    if not hits:
        raise RuntimeError(f"cookie 库被占用且找不到句柄: {db}")
    lr.copy_via_handle(*hits[0], dest)


def has_session(db_copy: Path) -> tuple[bool, int]:
    con = sqlite3.connect(f"file:{db_copy}?mode=ro", uri=True)
    try:
        names = [r[0] for r in con.execute(
            "select name from cookies where host_key like '%muse.ai'").fetchall()]
    finally:
        con.close()
    return ("hatch_sess" in names), len(names)


def extract(profile: Path, db: Path, host: str, out: Path) -> int:
    key = mc.local_state_key(profile)
    got, skipped = mc.extract(db, key, host)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"host_filter": host, "cookies": got, "skipped": skipped},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    for c in got:
        print(f"  {c['domain']:<18} {c['name']:<28} {len(c['value']):>4} chars")
    print(f"[+] {len(got)} cookies -> {out}")
    return len(got)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser", default="chrome", choices=sorted(BROWSERS))
    ap.add_argument("--dir", help="user-data-dir（默认 state/browser-profile）")
    ap.add_argument("--url", default="https://muse.ai/")
    ap.add_argument("--host", default="muse")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--no-launch", action="store_true")
    ap.add_argument("--db", help="直接指定 cookie 库（分区 profile 用这个）")
    ap.add_argument("--headless", action="store_true", help="仅调试用，登录仍需可见窗口")
    args = ap.parse_args(argv)

    profile = Path(args.dir).expanduser().resolve() if args.dir else \
        (ROOT / "state/browser-profile").resolve()
    profile.mkdir(parents=True, exist_ok=True)

    proc = None
    if not args.no_launch:
        exe = find_browser(args.browser)
        if not exe:
            print(f"[!] 找不到 {args.browser}，用 --browser 换一个，或 --dir 指向已登录 profile",
                  file=sys.stderr)
            return 2
        cmd = [str(exe), f"--user-data-dir={profile}", "--no-first-run",
               "--no-default-browser-check", args.url]
        if args.headless:
            cmd.insert(1, "--headless=new")
        print(f"[+] 启动 {exe.name}，profile={profile}")
        print("    在窗口里登录 muse.ai；登录完成后不要关窗口，脚本会自己取。")
        proc = subprocess.Popen(cmd)

    deadline = time.time() + args.timeout
    last_n = -1
    tmp = Path(tempfile.gettempdir()) / "muse_capture_cookies.db"
    try:
        while time.time() < deadline:
            db = Path(args.db) if args.db else cookie_db(profile)
            if db and db.exists():
                try:
                    copy_db(db, tmp)
                    ok, n = has_session(tmp)
                    if n != last_n:
                        print(f"[…] 看到 {n} 个 muse.ai cookie（还在等 hatch_sess）")
                        last_n = n
                    if ok:
                        print("[+] 检测到 hatch_sess，开始解密")
                        count = extract(profile, tmp, args.host, Path(args.out))
                        return 0 if count else 1
                except Exception as exc:  # noqa: BLE001
                    print(f"[…] 读取中: {type(exc).__name__}: {str(exc)[:80]}")
            time.sleep(2)
        print("[!] 超时，没等到 hatch_sess。确认已登录后可用 --no-launch 重试", file=sys.stderr)
        return 1
    finally:
        if proc and proc.poll() is None:
            print("    浏览器保持打开；关掉它不影响已导出的 cookie。")


if __name__ == "__main__":
    raise SystemExit(main())
