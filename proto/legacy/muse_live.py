#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""muse_live.py —— 在你自己已登录的浏览器里驱动 muse.ai，一步一条命令。

通道：OpenCode Browse 扩展（chrome.debugger）。不用重启 Chrome、不用复制 cookie、
不用 DevTools 端口，也不接触密码。你只要在目标标签页点一次扩展图标（"借出"）。

子命令
  status                 只读：URL / 标题 / 输入框 / 登录态 / 截图
  ask    "<提示词>"       文字验收：真键盘输入 + Enter，正文增量判完成
  video  "<提示词>"       视频验收：只判工件存在，绝不下载/播放/看片
  media                  只读：扫 DOM 与 performance 里的视频/图片工件
  release                释放调试通道（关掉本次 attach）

通用开关
  --tab <id>             指定标签页；不给则等你点扩展图标（推荐）
  --timeout 150          最长等待秒数（video 默认 240）
  --out state/live/t1    产物前缀（.txt/.json/.png）
  --dry                  只输入不发送（用来检查选择器与草稿）

退出码：0 成功 · 2 未达判据/超时 · 3 命中限流（整批必须停） · 4 通道/页面异常
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from relay_page import open_relay_page  # noqa: E402

BLOCKERS = re.compile(
    r"too many requests|rate.?limit|请求过于频繁|操作太频繁|稍后再试|"
    r"try again later|something went wrong|出错了",
    re.I,
)

STOP_JS = r"""() => {
  const pick = e => (e.innerText || e.getAttribute('aria-label') || e.getAttribute('title') || '')
      .trim().toLowerCase();
  const words = ['停止','停止生成','取消','stop','cancel','stop generating'];
  const btns = Array.from(document.querySelectorAll('button,[role="button"],[aria-label]')).map(pick);
  const stop = btns.some(b => words.some(w => b === w || b.includes(w)));
  return { stop, len: (document.body.innerText || '').length };
}"""

MEDIA_JS = r"""() => {
  const url = u => (u || '').slice(0, 300);
  const vids = Array.from(document.querySelectorAll('video')).map(v => ({
      tag: 'video', src: url(v.currentSrc || v.src), dur: v.duration || null, ready: v.readyState }));
  const srcs = Array.from(document.querySelectorAll('source')).map(s => ({ tag: 'source', src: url(s.src) }));
  const imgs = Array.from(document.querySelectorAll('img'))
      .map(i => url(i.currentSrc || i.src))
      .filter(u => u && !u.startsWith('data:')).slice(-8);
  const perf = performance.getEntriesByType('resource')
      .map(e => e.name)
      .filter(u => /\.(mp4|webm|mov|m3u8)(\?|$)/i.test(u) || /\/video/i.test(u))
      .slice(-10).map(url);
  return { videos: vids, sources: srcs, images: imgs, netvideo: perf };
}"""

STATUS_JS = r"""() => {
  const ta = document.querySelector('textarea');
  const r = ta ? ta.getBoundingClientRect() : null;
  return JSON.stringify({
    url: location.href,
    title: document.title,
    ready: document.readyState,
    composer: ta ? { found: true, w: Math.round(r.width), h: Math.round(r.height),
                     placeholder: ta.getAttribute('placeholder') || '', value: ta.value } : { found: false },
    loggedOut: /sign in|log in|登录|继续使用/i.test((document.body.innerText || '').slice(0, 400))
               && !ta,
    buttons: Array.from(document.querySelectorAll('button,[role="button"]'))
      .map(e => (e.innerText || e.getAttribute('aria-label') || '').trim())
      .filter(Boolean).slice(0, 14),
    textLen: (document.body.innerText || '').length,
  }, null, 1);
}"""


def log(msg: str) -> None:
    print(msg, flush=True)


def attach(args):
    ctx, page = open_relay_page(args.tab)
    log(f"[attach] tabId={page.core.tab_id}  url={page.url}")
    return page


def save(out: str, text: str, data: dict) -> None:
    p = pathlib.Path(out)
    p.parent.mkdir(parents=True, exist_ok=True)
    if text is not None:
        p.with_suffix(".txt").write_text(text, encoding="utf-8")
    p.with_suffix(".json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def shot(page, out: str) -> None:
    try:
        page.screenshot(str(pathlib.Path(out).with_suffix(".png")))
    except Exception as exc:  # noqa: BLE001
        log(f"[warn] 截图失败：{exc}")


def require_composer(page) -> None:
    st = json.loads(page.evaluate(STATUS_JS))
    c = st["composer"]
    if not c.get("found"):
        log("[fatal] 这个标签页没有 Muse 输入框 —— 可能不是 muse.ai 会话页，或还没登录。")
        log(f"        url={st['url']}  title={st['title']}  loggedOut={st['loggedOut']}")
        page.close()
        sys.exit(4)
    log(f"[ok] 输入框占位符 {c['placeholder']!r} 尺寸 {c['w']}x{c['h']} 现有草稿 {len(c['value'])} 字")


def cmd_status(args) -> int:
    page = attach(args)
    try:
        st = json.loads(page.evaluate(STATUS_JS))
        log(json.dumps(st, ensure_ascii=False, indent=1))
        save(args.out, "", st)
        shot(page, args.out)
        ok = bool(st["composer"].get("found"))
        log(f"[verdict] {'PASS —— 会话可用' if ok else 'FAIL —— 无输入框'}")
        return 0 if ok else 2
    finally:
        page.close()


def cmd_media(args) -> int:
    page = attach(args)
    try:
        m = page.evaluate(MEDIA_JS)
        log(json.dumps(m, ensure_ascii=False, indent=1))
        save(args.out, "", m)
        total = len(m["videos"]) + len(m["sources"]) + len(m["netvideo"])
        log(f"[verdict] {'PASS —— 发现 ' + str(total) + ' 个视频工件' if total else 'FAIL —— 无视频工件'}")
        return 0 if total else 2
    finally:
        page.close()


def cmd_release(args) -> int:
    page = attach(args)
    page.close()
    log("[ok] 已释放")
    return 0


def cmd_ask(args) -> int:
    """文字任务。判据：正文出现增量 → 停止按钮消失 → 静默 N 秒。"""
    page = attach(args)
    code = 2
    try:
        require_composer(page)
        pre = page.evaluate("() => (document.body.innerText || '')")
        log(f"[send] {args.text!r}")
        page.evaluate("() => { const t = document.querySelector('textarea'); t.focus(); return true; }")
        page.keyboard.insert_text(args.text)

        typed = page.evaluate("() => document.querySelector('textarea').value")
        if args.text[:12] not in (typed or ""):
            log(f"[fatal] 输入未落地，当前草稿={typed!r}")
            shot(page, args.out + "_fail")
            return 4
        if args.dry:
            log("[dry] 已停在发送前，草稿保留在页面上")
            shot(page, args.out + "_dry")
            return 0

        page.keyboard.press("Enter")
        t0 = time.time()
        last_len, stable, stop_seen = len(pre), 0, False
        polls = []
        while time.time() - t0 < args.timeout:
            time.sleep(2)
            s = page.evaluate(STOP_JS)
            body = page.evaluate("() => (document.body.innerText || '')")
            elapsed = round(time.time() - t0, 1)
            polls.append({"t": elapsed, "len": s["len"], "stop": s["stop"]})
            log(f"[{elapsed:6.1f}s] len={s['len']:<6} stop={s['stop']}")

            if BLOCKERS.search(body):
                log("[BLOCKER] 命中限流/报错关键字 —— 立即停整批")
                log(BLOCKERS.search(body).group(0))
                save(args.out, body, {"polls": polls, "blocker": True})
                shot(page, args.out)
                code = 3
                break

            if s["len"] > len(pre) + 5:
                if s["stop"]:
                    stop_seen = True
                stable = stable + 2 if s["len"] == last_len else 0
                last_len = s["len"]
                if not s["stop"] and stable >= args.silence and (stop_seen or stable >= 4 * 2):
                    log(f"[verdict] PASS —— 正文增量 {s['len'] - len(pre)} 字，静默 {args.silence}s，无停止按钮")
                    tail = page.evaluate("() => (document.body.innerText || '').slice(-%d)" % min(600, s["len"]))
                    log("\n---- 正文尾部 ----\n" + tail + "\n------------------")
                    save(args.out, body, {"polls": polls, "answer_chars": s["len"] - len(pre), "pass": True})
                    shot(page, args.out)
                    code = 0
                    break
        else:
            log(f"[verdict] TIMEOUT —— {args.timeout}s 内未达完成判据")
            body = page.evaluate("() => (document.body.innerText || '')")
            save(args.out, body, {"polls": polls, "timeout": True})
            shot(page, args.out)
            code = 2
        return code
    finally:
        page.close()


def cmd_video(args) -> int:
    """视频任务。判据：出现 video/source/blob 工件；不下载、不播放、不看片。"""
    page = attach(args)
    code = 2
    try:
        require_composer(page)
        pre_media = page.evaluate(MEDIA_JS)
        pre_n = len(pre_media["videos"]) + len(pre_media["sources"]) + len(pre_media["netvideo"])
        log(f"[send] 视频任务：{args.text!r}（已有视频工件 {pre_n} 个）")
        page.evaluate("() => { const t = document.querySelector('textarea'); t.focus(); return true; }")
        page.keyboard.insert_text(args.text)
        typed = page.evaluate("() => document.querySelector('textarea').value")
        if args.text[:12] not in (typed or ""):
            log(f"[fatal] 输入未落地，当前草稿={typed!r}")
            return 4
        if args.dry:
            log("[dry] 已停在发送前")
            return 0
        page.keyboard.press("Enter")

        t0 = time.time()
        polls, found = [], None
        while time.time() - t0 < args.timeout:
            time.sleep(3)
            s = page.evaluate(STOP_JS)
            m = page.evaluate(MEDIA_JS)
            body = page.evaluate("() => (document.body.innerText || '')")
            elapsed = round(time.time() - t0, 1)
            n = len(m["videos"]) + len(m["sources"]) + len(m["netvideo"])
            polls.append({"t": elapsed, "len": s["len"], "stop": s["stop"], "media": n})
            log(f"[{elapsed:6.1f}s] len={s['len']:<6} stop={s['stop']} 视频工件={n}")

            if BLOCKERS.search(body):
                log("[BLOCKER] 限流/报错 —— 停")
                save(args.out, body, {"polls": polls, "blocker": True})
                shot(page, args.out)
                return 3

            if n > pre_n or m["videos"]:
                found = m
                if not s["stop"]:
                    log(f"[verdict] PASS —— 产出视频工件 {n} 个（未下载、未播放、未审片）")
                    log(json.dumps(found, ensure_ascii=False, indent=1)[:1200])
                    save(args.out, body, {"polls": polls, "media": found, "pass": True})
                    shot(page, args.out)
                    return 0
        log(f"[verdict] TIMEOUT —— {args.timeout}s 内没出现视频工件")
        body = page.evaluate("() => (document.body.innerText || '')")
        save(args.out, body, {"polls": polls, "media": found, "timeout": True})
        shot(page, args.out)
        code = 0 if found else 2
        return code
    finally:
        page.close()


def main() -> int:
    ap = argparse.ArgumentParser(prog="muse_live")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--tab", type=int, default=None, help="标签页 id；不给则等你点扩展图标")
        p.add_argument("--out", default="state/live/out")
        p.add_argument("--timeout", type=int, default=150)
        p.add_argument("--silence", type=int, default=7, help="文字任务静默判完成秒数")
        p.add_argument("--dry", action="store_true")

    common(sub.add_parser("status"))
    common(sub.add_parser("media"))
    common(sub.add_parser("release"))
    p = sub.add_parser("ask")
    p.add_argument("text")
    common(p)
    p = sub.add_parser("video")
    p.add_argument("text")
    common(p)
    sub.choices["video"].set_defaults(timeout=240, silence=20)

    args = ap.parse_args()
    fn = {"status": cmd_status, "ask": cmd_ask, "video": cmd_video,
          "media": cmd_media, "release": cmd_release}[args.cmd]
    try:
        return fn(args)
    except RuntimeError as exc:
        msg = str(exc)
        if "No tab with given id" in msg:
            log("[fatal] 这个标签页已经关掉了 —— 请在目标页重新点一次扩展图标，再跑同一条命令。")
        else:
            log(f"[fatal] 通道/页面异常：{msg}")
        return 4


if __name__ == "__main__":
    sys.exit(main())
