#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""受控浏览器会话工具（persistent profile + 本地代理 + 交互式驾驶台）。

用途：给 Muse 档案里的 `pack/` 校准包做线上验收（见 pack/TEST-PLAN.md）。
设计约束：
  * 你自己在窗口里登录 —— 本工具不读取、不输入、不落盘任何密码或一次性验证码。
  * 持久化 profile：cookie / localStorage 留在 state/<profile>/，下次免重复登录。
  * 走你指定的本地代理出口（默认 http://127.0.0.1:7897，Clash Verge 的混合端口）。
  * 只做"读页面 / 打字 / 截图 / 等待"，不注入脚本改页面、不改站点请求。

用法：
  python tools/muse_session.py --url https://muse.meta.com
  python tools/muse_session.py --proxy http://127.0.0.1:7897 --channel chrome --headed

进入交互后可用命令：
  goto <url>          跳转
  dump [N]            打印页面可见文本（默认 6000 字符，落盘 state/transcript.log）
  shot [name]         截图到 state/shots/<name>.png
  send <text>         在消息框里输入并回车
  ask <text>          send 之后等待并 dump（一次问答，便于记录）
  wait <ms>           等待
  click <css>         CSS 选择器点击
  eval <js>           只在页面上下文求值并打印结果（不改状态，用于读数）
  who                 打印当前 URL / 标题 / 输入框候选数量
  q                   退出（profile 保留）
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path

DEFAULT_PROXY = "http://127.0.0.1:7897"
INPUT_SELECTORS = (
    'textarea',
    '[contenteditable="true"]',
    'div[role="textbox"]',
)


def log_path(state_dir: Path) -> Path:
    state_dir.mkdir(parents=True, exist_ok=True)
    return state_dir / "transcript.log"


def append_log(path: Path, kind: str, text: str) -> None:
    stamp = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"\n===== [{stamp}] {kind} =====\n{text}\n")


def first_visible_input(page):
    """返回第一个可见的输入框 locator；找不到返回 None。"""
    for sel in INPUT_SELECTORS:
        loc = page.locator(sel)
        try:
            count = loc.count()
        except Exception:
            continue
        for i in range(min(count, 12)):
            item = loc.nth(i)
            try:
                if item.is_visible():
                    return item
            except Exception:
                continue
    return None


def do_dump(page, limit: int, logf: Path) -> None:
    try:
        text = page.inner_text("body")
    except Exception as exc:  # noqa: BLE001
        print(f"[!] dump 失败: {exc}")
        return
    out = text.strip()
    append_log(logf, "dump", f"URL: {page.url}\n{out}")
    if len(out) > limit:
        print(out[-limit:])
        print(f"\n[... 已截断，完整 {len(out)} 字符已写入 {logf}]")
    else:
        print(out)


def do_send(page, text: str) -> bool:
    box = first_visible_input(page)
    if box is None:
        print("[!] 找不到可见输入框；先用 who 看候选，或 click 到输入区再试")
        return False
    try:
        box.click()
    except Exception:
        pass
    tag = (box.evaluate("el => el.tagName") or "").upper()
    try:
        if tag in ("TEXTAREA", "INPUT"):
            box.fill(text)
        else:
            box.evaluate(
                """(el, t) => {
                    el.focus();
                    if (el.isContentEditable) {
                        const sel = window.getSelection();
                        const range = document.createRange();
                        range.selectNodeContents(el);
                        sel.removeAllRanges();
                        sel.addRange(range);
                        document.execCommand('insertText', false, t);
                    }
                }""",
                text,
            )
    except Exception as exc:  # noqa: BLE001
        print(f"[!] 输入失败: {exc}")
        return False
    time.sleep(0.3)
    page.keyboard.press("Enter")
    print(f"[>] 已发送 {len(text)} 字符")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="受控浏览器会话（Muse 校准包验收）")
    ap.add_argument("--url", default="https://muse.meta.com", help="初始 URL")
    ap.add_argument("--proxy", default=DEFAULT_PROXY, help="本地代理，空字符串表示不用代理")
    ap.add_argument("--profile", default="state/muse-profile", help="持久化 profile 目录")
    ap.add_argument("--channel", default="chrome", help="浏览器通道（chrome/msedge/chromium）")
    ap.add_argument("--state", default="state", help="日志与截图目录")
    ap.add_argument("--headed", action="store_true", default=True, help="显示窗口（默认开）")
    ap.add_argument("--viewport", default="1440x900", help="窗口尺寸 WxH")
    ap.add_argument("--timeout", type=int, default=45000, help="默认超时毫秒")
    args = ap.parse_args()

    from playwright.sync_api import sync_playwright  # 延迟导入，便于先看清参数

    state_dir = Path(args.state).resolve()
    profile_dir = Path(args.profile).resolve()
    shots_dir = state_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    logf = log_path(state_dir)
    width, height = (int(x) for x in args.viewport.lower().split("x"))

    launch_kwargs = dict(
        user_data_dir=str(profile_dir),
        headless=not args.headed,
        viewport={"width": width, "height": height},
        locale="en-US",
        args=[
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
        ],
    )
    if args.channel and args.channel != "chromium":
        launch_kwargs["channel"] = args.channel
    if args.proxy:
        launch_kwargs["proxy"] = {"server": args.proxy}

    print("=" * 72)
    print(" 受控浏览器 · Muse 校准包验收")
    print(f" profile : {profile_dir}")
    print(f" proxy   : {args.proxy or '(直连)'}")
    print(f" log     : {logf}")
    print(" 请在弹出的窗口里自己完成登录/二次验证；本工具不接触你的密码。")
    print(" 登录完成后回到这里输入命令（先 dump 一次确认已进入主界面）。")
    print("=" * 72)

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(**launch_kwargs)
        ctx.set_default_timeout(args.timeout)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(args.url, wait_until="domcontentloaded")
        except Exception as exc:  # noqa: BLE001
            print(f"[!] 打开初始 URL 失败（可登录后手动 goto）: {exc}")

        while True:
            try:
                raw = input("\nmuse> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not raw:
                continue
            cmd, _, rest = raw.partition(" ")
            cmd = cmd.lower()
            rest = rest.strip()

            if cmd in ("q", "quit", "exit"):
                break
            elif cmd == "goto":
                page.goto(rest or args.url, wait_until="domcontentloaded")
                print(f"[=] {page.url}")
            elif cmd == "dump":
                limit = int(rest) if rest.isdigit() else 6000
                do_dump(page, limit, logf)
            elif cmd == "shot":
                name = rest or datetime.now().strftime("%H%M%S")
                out = shots_dir / f"{name}.png"
                page.screenshot(path=str(out), full_page=False)
                print(f"[=] {out}")
            elif cmd == "send":
                if do_send(page, rest):
                    append_log(logf, "send", rest)
            elif cmd == "ask":
                if do_send(page, rest):
                    append_log(logf, "ask", rest)
                    print("[~] 等待回答稳定 ...")
                    page.wait_for_timeout(6000)
                    do_dump(page, 6000, logf)
            elif cmd == "wait":
                ms = int(rest) if rest.isdigit() else 2000
                page.wait_for_timeout(ms)
                print(f"[=] waited {ms}ms")
            elif cmd == "click":
                page.locator(rest).first.click()
                print("[=] clicked")
            elif cmd == "eval":
                try:
                    print(repr(page.evaluate(rest)))
                except Exception as exc:  # noqa: BLE001
                    print(f"[!] eval 失败: {exc}")
            elif cmd == "who":
                counts = {}
                for sel in INPUT_SELECTORS:
                    try:
                        counts[sel] = page.locator(sel).count()
                    except Exception:
                        counts[sel] = "?"
                print(f"[=] url={page.url}\n    title={page.title()}\n    inputs={counts}")
            else:
                print("[?] 未知命令。可用: goto dump shot send ask wait click eval who q")

        ctx.close()

    print(f"\n会话结束。profile 保留在 {profile_dir}")
    print(f"记录见 {logf}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
