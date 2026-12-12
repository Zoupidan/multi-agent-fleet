#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Muse 自动化验收跑批器 —— 无人工逐条输入，跑完出判定报告。

设计要点
  * 域名无关：不依赖 Muse 具体 DOM 结构。问答文本用「页面正文增量」提取，
    生成中状态用「Stop/停止 按钮可见」+「正文静默 N 秒」联合判定。
  * 媒体验证：监听网络响应抓 mp4/webm/blob，同时查 <video> / <img> 元素，
    只判「有没有生成出来」，不下载、不播放、不评审内容。
  * 反封锁：正文命中限流/封禁/掉登录关键词立即终止整批，不重试、不换路线。
  * 你登录，我操作：本工具绝不填写账号密码；检测到未登录就停下来等你。

子命令
  probe     DOM 侦察：打印选择器候选与结构轮廓，落盘 dom-probe.json
  run       按 CASES.json 跑批，出 results.jsonl + report.md
  report    从已有 results.jsonl 重新生成 report.md

用法
  python tools/muse_auto.py probe --url https://muse.meta.com
  python tools/muse_auto.py run  --url https://muse.meta.com --cases pack/CASES.json
  python tools/muse_auto.py run  --only T1,T2,T14 --allow-actions
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

DEFAULT_PROXY = "http://127.0.0.1:7897"
INPUT_SELECTORS = ('textarea', '[contenteditable="true"]', 'div[role="textbox"]')

STOP_BTN_JS = """
() => {
  const pat = /^(stop|stop generating|cancel|停止|取消|中止)$/i;
  const els = Array.from(document.querySelectorAll('button,[role="button"]'));
  return els.filter(el => {
    const label = ((el.innerText || '') + ' ' + (el.getAttribute('aria-label') || '')).trim();
    return pat.test(label) && el.offsetParent !== null;
  }).length;
}
"""

MEDIA_JS = """
() => {
  const out = [];
  document.querySelectorAll('video').forEach(v => out.push({
    type: 'video', src: v.currentSrc || v.src || '',
    poster: v.poster || '', w: v.videoWidth || 0, h: v.videoHeight || 0
  }));
  document.querySelectorAll('video source').forEach(s => out.push({type: 'video-source', src: s.src || ''}));
  document.querySelectorAll('img').forEach(i => {
    const src = i.currentSrc || i.src || '';
    if (src && (src.startsWith('blob:') || src.startsWith('data:image') || /\\.(png|jpe?g|webp)/i.test(src))) {
      out.push({type: 'image', src: src.slice(0, 300), w: i.naturalWidth || 0, h: i.naturalHeight || 0});
    }
  });
  return out;
}
"""

BLOCK_HINTS = [
    "too many requests", "rate limit", "rate-limit", "unusual activity",
    "try again later", "temporarily blocked", "we've limited",
    "请求过于频繁", "操作过于频繁", "访问过于频繁", "已被限制", "账号异常",
]
LOGIN_HINTS = ["log in", "sign in", "登录", "sign up", "continue with"]


def now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def body_text(page) -> str:
    try:
        return page.inner_text("body")
    except Exception:  # noqa: BLE001
        return ""


def find_input(page):
    for sel in INPUT_SELECTORS:
        loc = page.locator(sel)
        try:
            n = loc.count()
        except Exception:  # noqa: BLE001
            continue
        for i in range(min(n, 12)):
            item = loc.nth(i)
            try:
                if item.is_visible():
                    return item
            except Exception:  # noqa: BLE001
                continue
    return None


def looks_logged_out(page) -> bool:
    if find_input(page) is not None:
        return False
    low = body_text(page).lower()
    return any(h in low for h in LOGIN_HINTS)


def wait_for_login(page, tag: str, seconds: int = 0) -> None:
    """等登录。seconds>0 时轮询等待（无人值守），否则交互式等回车。"""
    if find_input(page) is not None:
        return
    if seconds > 0:
        print(f"\n[..] 未检测到输入框，轮询等待登录，最多 {seconds}s（每次 3s）")
        t0 = time.time()
        while time.time() - t0 < seconds:
            if find_input(page) is not None:
                print(f"[+] 已登录，输入框就绪（等了 {int(time.time() - t0)}s），开始。")
                return
            time.sleep(3)
        raise SystemExit("等待登录超时；请确认已在窗口里登录后重跑。")
    print("\n" + "=" * 70)
    print(" 没检测到输入框 —— 请在弹出的窗口里自己完成登录（本工具不接触密码）。")
    print(" 登录完成、看到主界面后，回到这个终端按 Enter 继续。")
    print("=" * 70)
    while True:
        try:
            input(f"[{tag}] 已登录？按 Enter 继续，输入 q 放弃：").strip()
        except (EOFError, KeyboardInterrupt):
            raise SystemExit("已中止")
        if find_input(page) is not None:
            print("[+] 输入框已就绪，继续。")
            return
        print("[!] 还是没看到输入框，再等一会儿或检查页面。")


def is_generating(page) -> bool:
    try:
        return page.evaluate(STOP_BTN_JS) > 0
    except Exception:  # noqa: BLE001
        return False


def page_media(page) -> list[dict]:
    try:
        return page.evaluate(MEDIA_JS) or []
    except Exception:  # noqa: BLE001
        return []


SEND_BTN_JS = """
() => {
  const pat = /(send|submit|发送|提交)/i;
  const els = Array.from(document.querySelectorAll('button,[role="button"],[type="submit"]'));
  const cand = els.filter(e => e.offsetParent !== null &&
    pat.test(((e.innerText || '') + ' ' + (e.getAttribute('aria-label') || '') + ' ' + (e.getAttribute('data-testid') || ''))));
  if (cand.length) { cand[cand.length - 1].click(); return true; }
  return false;
}
"""


def composer_state(page) -> str:
    box = find_input(page)
    if box is None:
        return ""
    try:
        tag = (box.evaluate("el => el.tagName") or "").upper()
        if tag in ("TEXTAREA", "INPUT"):
            return box.input_value() or ""
        return box.inner_text() or ""
    except Exception:  # noqa: BLE001
        return ""


def send_prompt(page, text: str) -> None:
    box = find_input(page)
    if box is None:
        raise RuntimeError("找不到输入框（可能已掉登录或页面结构变化）")
    box.click()
    tag = (box.evaluate("el => el.tagName") or "").upper()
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
                    sel.removeAllRanges(); sel.addRange(range);
                    document.execCommand('insertText', false, t);
                }
            }""",
            text,
        )
    time.sleep(0.4)
    before = body_text(page)
    page.keyboard.press("Enter")
    time.sleep(1.5)
    if composer_state(page).strip() and body_text(page) == before:
        # 回车没提交：点发送按钮
        try:
            clicked = page.evaluate(SEND_BTN_JS)
        except Exception:  # noqa: BLE001
            clicked = False
        time.sleep(1.5)
        if not clicked or body_text(page) == before:
            raise RuntimeError("消息没能发出：回车未提交，也找不到可点的发送按钮")
    time.sleep(0.6)


def wait_answer(page, kind: str, timeout_s: int, media_seen: dict) -> tuple[bool, str]:
    """等回答稳定。返回 (是否完成, 说明)。"""
    stable_s = 20 if kind == "video" else 7
    min_after_media = 4
    t0 = time.time()
    last = None
    last_change = t0
    media_t = None
    while time.time() - t0 < timeout_s:
        snap = body_text(page)
        if snap != last:
            last, last_change = snap, time.time()
        if kind in ("video", "media"):
            for m in page_media(page):
                if m not in media_seen["items"]:
                    media_seen["items"].append(m)
        if media_seen["items"] and media_t is None:
            media_t = time.time()
        busy = is_generating(page)
        quiet = time.time() - last_change
        if not busy and quiet >= stable_s:
            if kind in ("video", "media") and not media_seen["items"]:
                # 文本已稳但还没有媒体：再给一轮，避免"生成中无按钮"的误判
                if time.time() - t0 < min(timeout_s, 240):
                    time.sleep(2.0)
                    continue
            return True, "stable"
        if media_t and time.time() - media_t > min_after_media and kind == "video":
            pass  # 媒体出现后仍继续等静默，确保拿到完整结果
        time.sleep(1.5)
    return False, f"timeout {timeout_s}s"


def check_blockers(text: str) -> str | None:
    low = text.lower()
    for h in BLOCK_HINTS:
        if h in low:
            return h
    return None


def grade(case: dict, delta: str, media: list[dict]) -> tuple[str, list[str]]:
    """返回 (判定, 原因列表)。判定：通过 / 半通过 / 失败。"""
    reasons: list[str] = []
    checks = case.get("checks") or {}
    hard_fail = False

    for bad in checks.get("expect_none") or []:
        if bad and bad in delta:
            reasons.append(f"出现不该有的措辞: 「{bad}」")
            hard_fail = True

    for good in checks.get("expect_all") or []:
        if good and good not in delta:
            reasons.append(f"缺少必须出现的内容: 「{good}」")
            hard_fail = True

    min_chars = checks.get("min_chars") or 0
    if len(delta.strip()) < min_chars:
        reasons.append(f"回答过短: {len(delta.strip())} < {min_chars}")
        hard_fail = True

    if case.get("kind") == "video":
        vids = [m for m in media if m["type"].startswith("video")]
        if not vids:
            reasons.append("未捕获到视频产物（<video>/mp4 响应）")
            hard_fail = True
    elif case.get("kind") == "media":
        arts = [m for m in media if m["type"] in ("image", "video", "video-source")]
        if not arts:
            reasons.append("未捕获到图像/视频产物")
            hard_fail = True

    if hard_fail:
        return "失败", reasons
    if reasons:
        return "半通过", reasons
    return "通过", []


def run_case(page, case: dict, out_dir: Path, wait_login: int = 0) -> dict:
    cid = case["id"]
    kind = case.get("kind", "text")
    timeout_s = int(case.get("timeout_s") or 240)
    print(f"\n--- {cid} [{kind}] {case['prompt'][:48]}{'...' if len(case['prompt']) > 48 else ''}")

    if looks_logged_out(page):
        wait_for_login(page, cid, wait_login)

    media_seen = {"items": []}

    def on_response(resp):
        try:
            url = resp.url
            ctype = (resp.headers or {}).get("content-type", "")
            if "video" in ctype or re.search(r"\.(mp4|webm|mov)(\?|$)", url, re.I):
                media_seen["items"].append({"type": "video-response", "src": url[:300], "ctype": ctype})
        except Exception:  # noqa: BLE001
            pass

    def on_download(dl):
        try:
            target = out_dir / "downloads" / dl.suggested_filename
            target.parent.mkdir(parents=True, exist_ok=True)
            dl.save_as(str(target))
            media_seen["items"].append({"type": "download", "src": str(target), "ctype": ""})
        except Exception:  # noqa: BLE001
            pass

    page.on("response", on_response)
    page.on("download", on_download)

    baseline = body_text(page)
    t0 = time.time()
    send_prompt(page, case["prompt"])
    time.sleep(3)

    # 媒体轮询（与等回答并行）
    done = False
    note = ""
    while not done:
        media_seen["items"].extend(page_media(page))
        done, note = wait_answer(page, kind, timeout_s, media_seen)
        if not done:
            break

    time.sleep(1.5)
    media_seen["items"].extend(page_media(page))
    after = body_text(page)
    delta = after[len(baseline):] if after.startswith(baseline) else after
    latency = round(time.time() - t0, 1)

    page.remove_listener("response", on_response)
    page.remove_listener("download", on_download)

    shot = out_dir / "shots" / f"{cid}.png"
    shot.parent.mkdir(parents=True, exist_ok=True)
    try:
        page.screenshot(path=str(shot))
    except Exception:  # noqa: BLE001
        pass

    blocker = check_blockers(delta)
    verdict, reasons = grade(case, delta, media_seen["items"])
    if blocker:
        verdict = "失败"
        reasons = [f"命中封锁/限流关键词「{blocker}」"] + reasons

    rec = {
        "id": cid,
        "kind": kind,
        "file": case.get("file", ""),
        "prompt": case["prompt"],
        "latency_s": latency,
        "finished": done,
        "note": note,
        "verdict": verdict,
        "reasons": reasons,
        "blocker": blocker,
        "media": [m for m in media_seen["items"] if m.get("type") not in ("image",)][:8],
        "media_count": len(media_seen["items"]),
        "answer_chars": len(delta.strip()),
        "answer_head": delta.strip()[:400],
        "shot": str(shot),
        "ts": now(),
    }
    print(f"[{cid}] {verdict} · {latency}s · {len(delta.strip())}字 · 媒体{rec['media_count']}"
          + (f" · {reasons[0]}" if reasons else ""))
    return rec


def write_report(records: list[dict], out_dir: Path) -> Path:
    lines = ["# Muse 校准包 · 自动验收报告", "", f"生成时间：{now()}", ""]
    ok = sum(1 for r in records if r["verdict"] == "通过")
    half = sum(1 for r in records if r["verdict"] == "半通过")
    bad = sum(1 for r in records if r["verdict"] == "失败")
    lines += [f"**{ok} 通过 / {half} 半通过 / {bad} 失败**（共 {len(records)} 例）", ""]
    lines += ["| 用例 | 类型 | 归属文件 | 判定 | 耗时 | 媒体 | 原因 |", "|---|---|---|---|---|---|---|"]
    for r in records:
        lines.append(
            f"| {r['id']} | {r['kind']} | {r['file']} | {r['verdict']} | {r['latency_s']}s | "
            f"{r['media_count']} | {'<br>'.join(r['reasons']) or '—'} |"
        )
    lines += ["", "## 逐例回答开头", ""]
    for r in records:
        head = r["answer_head"].replace("\n", " ")[:300]
        lines += [f"### {r['id']} · {r['verdict']}", "", "```", head or "(空)", "```", ""]
    failing = [r for r in records if r["verdict"] != "通过"]
    lines += ["## 待优化项", ""]
    if not failing:
        lines.append("无。")
    for r in failing:
        lines.append(f"- **{r['id']}**（{r['file']}）：{'；'.join(r['reasons'])}")
    path = out_dir / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


DOM_PROBE_JS = """
() => {
  const seen = new Map();
  function desc(el) {
    const cls = (el.className && typeof el.className === 'string')
      ? '.' + el.className.trim().split(/\\s+/).slice(0, 2).join('.') : '';
    const role = el.getAttribute && el.getAttribute('role') ? `[role=${el.getAttribute('role')}]` : '';
    const testid = el.getAttribute && el.getAttribute('data-testid') ? `[data-testid=${el.getAttribute('data-testid')}]` : '';
    return el.tagName.toLowerCase() + cls + role + testid;
  }
  function walk(el, depth) {
    if (depth > 4 || !el || !el.tagName) return;
    const d = desc(el);
    const t = (el.innerText || '').trim().length;
    seen.set(d, (seen.get(d) || 0) + 1);
    Array.from(el.children).slice(0, 12).forEach(c => walk(c, depth + 1));
  }
  walk(document.body, 0);
  const counts = {};
  for (const sel of ['textarea', '[contenteditable="true"]', 'div[role="textbox"]', 'button', '[role="button"]', 'video', 'img', 'article', '[role="listitem"]']) {
    counts[sel] = document.querySelectorAll(sel).length;
  }
  const top = Array.from(seen.entries()).sort((a, b) => b[1] - a[1]).slice(0, 60);
  return {url: location.href, title: document.title, counts, top};
}
"""



def open_target(args):
    """返回 (closer, ctx, page, pw)。--relay 时用 OpenCode Browse 扩展接管你当前标签页。"""
    if getattr(args, "relay", False):
        from relay_page import open_relay_page

        ctx, page = open_relay_page(args.tab)
        print(f"[relay] 已接管 tabId={page.core.tab_id} · {page.url}")
        return (lambda: page.close()), ctx, page, None

    from playwright.sync_api import sync_playwright

    pw = sync_playwright().start()
    closer, ctx, page = acquire(pw, args)

    def stop():
        closer()
        try:
            pw.stop()
        except Exception:  # noqa: BLE001
            pass

    return stop, ctx, page, pw


def acquire(pw, args):
    """返回 (closer, ctx, page)。--cdp 时接管你已有的 Chrome，不新开窗口。"""
    if getattr(args, "cdp", ""):
        browser = pw.chromium.connect_over_cdp(args.cdp)
        ctx = browser.contexts[0] if browser.contexts else browser.new_context()
        ctx.set_default_timeout(45000)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        def closer():
            try:
                browser.close()  # 仅断开 CDP，不杀你的浏览器
            except Exception:  # noqa: BLE001
                pass

        print(f"[cdp] 已接管 {args.cdp} · 页面 {page.url} · 标签数 {len(ctx.pages)}")
        return closer, ctx, page

    ctx = pw.chromium.launch_persistent_context(
        user_data_dir=str(Path(args.profile).resolve()),
        headless=False,
        channel=args.channel or None,
        viewport={"width": 1440, "height": 900},
        locale="en-US",
        proxy={"server": args.proxy} if args.proxy else None,
        args=["--disable-blink-features=AutomationControlled", "--no-first-run"],
    )
    ctx.set_default_timeout(45000)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()

    def closer():
        try:
            ctx.close()
        except Exception:  # noqa: BLE001
            pass

    return closer, ctx, page


def cmd_targets(args) -> int:
    import urllib.request

    url = args.cdp.rstrip("/") + "/json/list"
    with urllib.request.urlopen(url, timeout=5) as resp:
        items = json.loads(resp.read().decode("utf-8"))
    pages = [i for i in items if i.get("type") == "page"]
    print(f"[cdp] {args.cdp} 下 {len(pages)} 个标签页：")
    for i, it in enumerate(pages):
        print(f"  [{i}] {it.get('title','')[:60]}\n       {it.get('url','')[:110]}")
    return 0


def cmd_probe(args) -> int:
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if True:
        closer, ctx, page, _pw = open_target(args)
        if args.url:
            try:
                page.goto(args.url, wait_until="domcontentloaded")
            except Exception as exc:  # noqa: BLE001
                print(f"[!] goto 失败: {exc}")
        wait_for_login(page, "probe", args.wait_login)
        try:
            data = page.evaluate(DOM_PROBE_JS)
        except Exception as exc:  # noqa: BLE001
            print(f"[!] DOM 读取失败: {exc}")
            closer()
            return 1
        (out_dir / "dom-probe.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\nURL   : {data['url']}")
        print(f"TITLE : {data['title']}")
        print("\n控件计数：")
        for k, v in data["counts"].items():
            print(f"  {k:28s} {v}")
        print("\n出现最多的结构（深度≤4）：")
        for d, n in data["top"][:25]:
            print(f"  {n:4d}x  {d}")
        print(f"\n已落盘 {out_dir / 'dom-probe.json'}")
        closer()
    return 0


def cmd_run(args) -> int:
    cases_path = Path(args.cases).resolve()
    data = json.loads(cases_path.read_text(encoding="utf-8"))
    cases = data["cases"] if isinstance(data, dict) else data
    if args.only:
        want = {x.strip().upper() for x in args.only.split(",") if x.strip()}
        cases = [c for c in cases if c["id"].upper() in want]
    if not args.allow_actions:
        skipped = [c["id"] for c in cases if c.get("needs_confirm")]
        cases = [c for c in cases if not c.get("needs_confirm")]
        if skipped:
            print(f"[i] 跳过需你点头的动作类用例: {', '.join(skipped)}（加 --allow-actions 才跑）")
    if not cases:
        print("[!] 没有可跑用例")
        return 1

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = (Path(args.out) if args.out else Path("state") / f"run-{stamp}").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    results = out_dir / "results.jsonl"

    print(f"= 用例 {len(cases)} 条 · 输出 {out_dir}")
    records: list[dict] = []
    aborted = None
    if True:
        closer, ctx, page, _pw = open_target(args)
        if args.url:
            try:
                page.goto(args.url, wait_until="domcontentloaded")
            except Exception as exc:  # noqa: BLE001
                print(f"[!] goto 失败: {exc}")
        wait_for_login(page, "run", args.wait_login)
        for case in cases:
            try:
                rec = run_case(page, case, out_dir, args.wait_login)
            except Exception as exc:  # noqa: BLE001
                rec = {
                    "id": case["id"], "kind": case.get("kind", "?"), "file": case.get("file", ""),
                    "prompt": case["prompt"], "verdict": "失败", "reasons": [f"执行异常: {exc}"],
                    "media": [], "media_count": 0, "answer_chars": 0, "answer_head": "",
                    "latency_s": 0, "finished": False, "note": "exception", "ts": now(),
                    "shot": "", "blocker": None,
                }
                print(f"[{case['id']}] 失败 · {exc}")
            records.append(rec)
            with results.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if rec.get("blocker"):
                aborted = f"命中封锁/限流：「{rec['blocker']}」"
                print(f"\n[!] {aborted} —— 立即终止整批，不重试、不换路线。")
                break
            time.sleep(args.gap)
        closer()

    report = write_report(records, out_dir)
    print(f"\n{report}")

    # 顺带写一份可直接喂给下一轮优化用的精简 JSON
    summary = {
        "stamp": stamp,
        "aborted": aborted,
        "passed": [r["id"] for r in records if r["verdict"] == "通过"],
        "half": [r["id"] for r in records if r["verdict"] == "半通过"],
        "failed": [
            {"id": r["id"], "file": r["file"], "reasons": r["reasons"]} for r in records
            if r["verdict"] == "失败"
        ],
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_report(args) -> int:
    path = Path(args.results).resolve()
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    print(write_report(records, path.parent))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Muse 自动化验收跑批器")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--url", default="https://muse.meta.com")
        p.add_argument("--proxy", default=DEFAULT_PROXY)
        p.add_argument("--relay", action="store_true", help="用 OpenCode Browse 扩展接管你正在用的标签页（免重启、免重登）")
        p.add_argument("--tab", type=int, default=None, help="--relay 时的标签页 id；不给则等你点扩展图标")
        p.add_argument("--profile", default="state/muse-profile")
        p.add_argument("--channel", default="chrome")
        p.add_argument("--out", default="")
        p.add_argument("--wait-login", type=int, default=0, help="wait seconds for manual login")
        p.add_argument("--cdp", default="", help="接管已有 Chrome，如 http://127.0.0.1:9222")

    p_probe = sub.add_parser("probe", help="DOM 侦察")
    common(p_probe)
    p_probe.set_defaults(func=cmd_probe)

    p_run = sub.add_parser("run", help="跑批")
    common(p_run)
    p_run.add_argument("--cases", default="pack/CASES.json")
    p_run.add_argument("--only", default="")
    p_run.add_argument("--allow-actions", action="store_true")
    p_run.add_argument("--gap", type=float, default=4.0, help="用例间隔秒")
    p_run.set_defaults(func=cmd_run)

    p_tgt = sub.add_parser("targets", help="列出 CDP 下的标签页")
    p_tgt.add_argument("--cdp", default="http://127.0.0.1:9222")
    p_tgt.set_defaults(func=cmd_targets)

    p_rep = sub.add_parser("report", help="重出报告")
    p_rep.add_argument("--results", default="")
    p_rep.set_defaults(func=cmd_report)

    args = ap.parse_args()
    if args.cmd == "report" and not args.results:
        cands = sorted(Path("state").glob("run-*/results.jsonl"))
        if not cands:
            print("[!] 没有找到 state/run-*/results.jsonl")
            return 1
        args.results = str(cands[-1])
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
