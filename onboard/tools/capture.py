#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""兜底方案：起一个**你看得见的**浏览器窗口 → 人登录 → 脚本自己抽 cookie。

正常情况不需要这个脚本 —— 直接用 `python tools/login.py` 走协议登录（无浏览器）。
只有在「必须过图形验证 / 必须点同意条款 / 协议走不通」时才用它。

为什么以前「脚本说起了浏览器，人却没见过窗口」：
    本机 agent 进程跑在 WinSta0 的私有桌面（`exebox-XXXX`），子进程窗口生在同一个桌面，
    用户屏幕上永远不显示。这里改成用 CreateProcessW + lpDesktop=winsta0\\default，
    窗口直接生在用户桌面，并顺手抓一张 PNG 当证据（state/live-window.png）。

用法：
  python tools/capture.py --check                  # 只看环境
  python tools/capture.py                          # 起浏览器（窗口在你桌面上）
  python tools/capture.py --browser edge --timeout 900
  python tools/capture.py --desktop current        # 老行为：生在 agent 自己的桌面
  python tools/capture.py --no-launch --dir <已登录 profile>
  python tools/capture.py --no-launch --db <Cookies> --dir <含 Local State 的根>
"""

from __future__ import annotations

import argparse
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

import deskwin as dw  # noqa: E402
import locked_read as lr  # noqa: E402
import muse_cookies as mc  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT.parent / "state"        # 整个仓库共用一个 state/
OUT = STATE / "auth/muse.cookies.json"
PROOF = STATE / "live-window.png"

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

ANCHOR = "    浏览器保持打开（pid={pid}）；关掉它不影响已导出的 cookie。"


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


def copy_db(db: Path, dest: Path, cache: dict) -> None:
    """优先直读；被占用就走句柄复制。句柄缓存起来，别每轮全机扫 16 万个句柄。"""
    try:
        shutil.copy2(db, dest)
        cache.pop("hit", None)
        return
    except PermissionError:
        pass
    hit = cache.get("hit")
    if hit:
        try:
            lr.copy_via_handle(*hit, dest)
            return
        except Exception:  # noqa: BLE001  Chrome 重启后句柄会失效
            cache.pop("hit", None)
    hits = lr.find_handles(db, quiet=True)
    if not hits:
        raise RuntimeError(f"cookie 库被占用且找不到句柄: {db}")
    lr.copy_via_handle(*hits[0], dest)
    cache["hit"] = hits[0]


def cookie_names(db_copy: Path) -> set[str]:
    con = sqlite3.connect(f"file:{db_copy}?mode=ro", uri=True)
    try:
        return {r[0] for r in con.execute(
            "select name from cookies where host_key like '%muse.ai'").fetchall()}
    finally:
        con.close()


def check_env(browser: str) -> int:
    print("== 体检")
    ok = True
    exe = find_browser(browser)
    print(f"[{'OK ' if exe else 'FAIL'}] browser {browser}: {exe or '未找到'}")
    ok &= bool(exe)
    try:
        key = None
        for root in (Path(os.path.expandvars(r"%APPDATA%\Antigravity")),
                     Path(os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data")),
                     Path(os.path.expandvars(r"%APPDATA%\Microsoft\Edge\User Data"))):
            if (root / "Local State").exists():
                key = mc.local_state_key(root)
                print(f"[OK ] DPAPI 密钥可解: {root}")
                break
        if key is None:
            print("[FAIL] 没找到任何可用 Local State")
            ok = False
        elif len(key) != 32:
            print(f"[FAIL] 解出的 AES key 长度异常: {len(key)}")
            ok = False
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] DPAPI: {type(exc).__name__}: {exc}")
        ok = False
    print("[OK ] sqlite3 / 句柄读取: 内置")
    cur = dw.current_desktop()
    if cur.lower() == "default":
        print(f"[OK ] 当前桌面: {cur}")
    else:
        print(f"[提示] 当前桌面: {cur}（不是用户桌面，启动时用 lpDesktop 切到 Default）")
    print("\n结论:", "可以开浏览器" if ok else "先修上面 FAIL 再跑")
    return 0 if ok else 1


def extract(profile: Path, db: Path, host: str, out: Path) -> int:
    key = mc.local_state_key(profile)
    got, skipped = mc.extract(db, key, host)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"host_filter": host, "cookies": got, "skipped": skipped},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    for c in got:
        print(f"  {c['domain']:<12} {c['name']:<26} {len(c['value']):>5} chars")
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
    ap.add_argument("--desktop", default=r"winsta0\default",
                    help="默认开到用户桌面；写 current 则跟随本进程桌面")
    ap.add_argument("--check", action="store_true", help="只体检，不开浏览器")
    ap.add_argument("--no-shot", action="store_true", help="不抓窗口截图")
    args = ap.parse_args(argv)

    if args.check:
        return check_env(args.browser)

    profile = Path(args.dir).expanduser().resolve() if args.dir else \
        (STATE / "browser-profile").resolve()
    profile.mkdir(parents=True, exist_ok=True)

    pid = None
    if not args.no_launch:
        exe = find_browser(args.browser)
        if not exe:
            print(f"[!] 找不到 {args.browser}。\n"
                  f"    -> 换一个：python tools/capture.py --browser edge\n"
                  f"    -> 或指向已登录 profile：--dir <dir> --no-launch", file=sys.stderr)
            return 2
        chrome_args = [f"--user-data-dir={profile}", "--no-first-run",
                       "--no-default-browser-check", "--new-window", args.url]
        print(f"[+] 启动 {exe.name}")
        print(f"    profile: {profile}")
        print(f"    desktop: {args.desktop}")
        if args.desktop.lower() == "current":
            pid = subprocess.Popen([str(exe), *chrome_args]).pid
        else:
            pid = dw.spawn_on_desktop(str(exe), chrome_args, args.desktop)

        want = "Default" if args.desktop.lower() != "current" else None
        win = dw.wait_window(pid, seconds=25, desktop=want)
        if win:
            print(f"[+] 窗口: hwnd=0x{win['hwnd']:X} {win['w']}x{win['h']} "
                  f"at({win['rect'][0]},{win['rect'][1]}) "
                  f"onScreen={dw.on_screen(win['rect'])} title={win['title']!r}")
            print(f"    置前: {dw.bring_to_front(win['hwnd'])}")
            if not args.no_shot:
                try:
                    p = dw.shot(win["hwnd"], PROOF, win["rect"])
                    print(f"    截图: {p} ({p.stat().st_size} B)")
                except Exception as exc:  # noqa: BLE001
                    print(f"    截图失败: {type(exc).__name__}: {exc}")
        else:
            print(f"[!] 25 秒内没等到窗口（pid={pid} 还在的话，看任务栏）")
        print("\n    接下来在窗口里做三件事：")
        print("      1. 填邮箱 -> 去邮箱收 6 位验证码 -> 填进来")
        print("      2. 如果要邀请码：同一个窗口里填（脚本不代填）")
        print("      3. 看到聊天界面就行，窗口不用关；脚本自己抽 cookie\n")

    deadline = time.time() + args.timeout
    last_sig = None
    last_notice = None
    cache: dict = {}
    tmp = Path(tempfile.gettempdir()) / "muse_capture_cookies.db"
    try:
        while time.time() < deadline:
            db = Path(args.db) if args.db else cookie_db(profile)
            if db and db.exists():
                st = db.stat()
                sig = (st.st_mtime_ns, st.st_size)
                if sig != last_sig:          # 只有库变了才复制，别每 2 秒扫一遍
                    last_sig = sig
                    try:
                        copy_db(db, tmp, cache)
                        names = cookie_names(tmp)
                    except Exception as exc:  # noqa: BLE001
                        print(f"[…] 读取中: {type(exc).__name__}: {str(exc)[:80]}")
                        names = None
                    if names is not None:
                        n = len(names)
                        if n != last_notice:
                            print(f"[…] muse.ai cookie: {n} 个"
                                  f"{'（已含 hatch_sess）' if 'hatch_sess' in names else '，等登录完成'}")
                            last_notice = n
                        if "hatch_sess" in names:
                            print("[+] 检测到 hatch_sess，开始解密")
                            count = extract(profile, tmp, args.host, Path(args.out))
                            print("\n下一步：python tools/login.py --check")
                            return 0 if count else 1
            time.sleep(1.5)
        print("\n[!] 超时，没等到 hatch_sess。窗口还开着的话，登录完再跑：\n"
              f"    python tools/capture.py --no-launch --dir \"{profile}\"", file=sys.stderr)
        return 1
    finally:
        if pid:
            print(ANCHOR.format(pid=pid))


if __name__ == "__main__":
    raise SystemExit(main())
