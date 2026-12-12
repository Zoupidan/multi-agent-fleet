#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""relay_page —— 用 OpenCode Browse 扩展当通道，直接操控你**正在用的**那个 Chrome 标签页。

不新开窗口、不重启浏览器、不碰登录态：扩展用 chrome.debugger 授权，我们通过
误认成 OpenCode 桌面端的本地 WS（见 tools/browse_relay.py）下发 CDP 命令。

对外暴露一个「长得像 Playwright Page」的同步对象，于是 muse_auto.py 的整套
DOM 逻辑（body 文本增量、发送按钮、停止键、媒体捕获）一行都不用改：

    from relay_page import open_relay_page
    ctx, page = open_relay_page(tab_id=None, wait_tab=180)
    print(page.url, page.inner_text("body")[:80])
    page.close()

支持的方法：evaluate / goto / inner_text / locator(count,nth,is_visible,click,
fill,input_value,inner_text,evaluate) / keyboard.press / on+remove_listener
(response,download) / screenshot / url。
"""
from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

try:
    from websockets.asyncio.server import serve as ws_serve
except ImportError:  # pragma: no cover
    from websockets.server import serve as ws_serve

from browse_relay import Relay, load_token


class Core(Relay):
    """一条独占连接 + 一个后台事件循环，主线程同步调用。"""

    def __init__(self, port: int, token: str, tab_id: int | None = None, create_url: str | None = None):
        super().__init__(port, token, quiet=True)
        self.tab_id = tab_id
        self.create_url = create_url
        self.on_event = None            # fn(cdp_method, params)
        self.clicked = None             # 用户点扩展图标时报上来的 tabId
        self.loop: asyncio.AbstractEventLoop | None = None
        self.page_ready = threading.Event()
        self.fatal: str | None = None
        self._shutdown = threading.Event()
        self._thread = threading.Thread(target=self._boot, daemon=True)

    # ---- 钩子：扩展推上来的每条非响应帧 ----
    def emit(self, method: str, params: dict) -> None:
        if method == "toolbar.clicked":
            tid = params.get("tabId")
            if isinstance(tid, int):
                self.clicked = tid
                self.tab_ids.add(tid)
                print(f"[relay] 你点了扩展图标 → tabId={tid}", flush=True)
        elif method == "debugger.attached":
            tid = params.get("tabId")
            if isinstance(tid, int):
                self.tab_ids.add(tid)
                if self.tab_id is None and self.clicked is None:
                    # 扩展重连后会把上次借出的标签页自动接回来，不必再点图标
                    self.clicked = tid
                    print(f"[relay] 扩展自动接回上次的标签页 tabId={tid}", flush=True)
        elif method == "debugger.event" and self.on_event:
            try:
                self.on_event(params.get("method") or "", params.get("params") or {})
            except Exception:  # noqa: BLE001
                pass
        elif method in ("debugger.detached", "reattach.error"):
            pass

    # ---- 启动 ----
    def _boot(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception as exc:  # noqa: BLE001
            self.fatal = f"{type(exc).__name__}: {exc}"

    async def _main(self) -> None:
        self.loop = asyncio.get_running_loop()
        try:
            async with ws_serve(self.handle, "127.0.0.1", self.port):
                try:
                    await asyncio.wait_for(self.ready.wait(), timeout=120)
                except asyncio.TimeoutError:
                    self.fatal = "120s 内扩展没连过来（Chrome 里点一下 OpenCode Browse 图标）"
                    return
                if self.tab_id is None and self.create_url is not None:
                    made = await self.request("tabs.create", {"url": self.create_url, "active": False})
                    self.tab_id = (made or {}).get("tabId")
                    print(f"[relay] 自建标签页 tabId={self.tab_id} url={self.create_url}", flush=True)
                if self.tab_id is None:
                    for _ in range(800):         # 最多 240s：留足时间让你点图标
                        if self.clicked:
                            self.tab_id = self.clicked
                            break
                        await asyncio.sleep(0.3)
                if self.tab_id is None and self.tab_ids:
                    self.tab_id = sorted(self.tab_ids)[0]
                    print(f"[relay] 用扩展已挂上的标签页 tabId={self.tab_id}", flush=True)
                if self.tab_id is None and self.create_url is not None:
                    made = await self.request("tabs.create", {"url": self.create_url, "active": False})
                    self.tab_id = (made or {}).get("tabId")
                    print(f"[relay] 自建标签页 tabId={self.tab_id} url={self.create_url}", flush=True)
                if self.tab_id is None:
                    self.fatal = "没拿到 tabId（在目标标签页上点一下扩展图标即可）"
                    return
                try:
                    await asyncio.wait_for(
                        self.request("debugger.attach", {"tabId": self.tab_id}), timeout=20)
                except Exception as exc:  # noqa: BLE001
                    self.fatal = f"attach 失败：{exc}"
                    return
                # 后台/冻结标签页可能不应答 Page.enable；Runtime 仍然可用，
                # 所以这两步降级为尽力而为，只影响截图与网络事件。
                for method, params in (
                    ("Page.enable", None),
                    ("Network.enable", {"maxTotalBufferSize": 0, "maxResourceBufferSize": 0}),
                ):
                    try:
                        await asyncio.wait_for(self.cdp(self.tab_id, method, params), timeout=8)
                    except Exception:  # noqa: BLE001
                        print(f"[relay] {method} 未应答（标签页可能在后台），继续", flush=True)
                self.page_ready.set()
                while not self._shutdown.is_set():
                    await asyncio.sleep(0.25)
        finally:
            self.page_ready.set()

    def start(self, timeout: float = 180.0) -> None:
        self._thread.start()
        if not self.page_ready.wait(timeout):
            raise SystemExit(f"relay 没就绪（{self.fatal or '超时'}）")
        if self.fatal and self.tab_id is None:
            raise SystemExit(f"relay 失败：{self.fatal}")

    def stop(self) -> None:
        self._shutdown.set()
        if self.loop and self.loop.is_running():
            try:
                fut = asyncio.run_coroutine_threadsafe(self.request("debugger.detach", {"tabId": self.tab_id}), self.loop)
                fut.result(timeout=3)
            except Exception:  # noqa: BLE001
                pass

    # ---- 同步 CDP ----
    def call(self, method: str, params: dict | None = None, timeout: float = 60.0) -> dict:
        assert self.loop is not None
        fut = asyncio.run_coroutine_threadsafe(self.cdp(self.tab_id, method, params), self.loop)
        res = fut.result(timeout=timeout)
        if isinstance(res, dict) and "error" in res and "result" not in res:
            raise RuntimeError(f"CDP {method} 失败: {res['error']}")
        return res if isinstance(res, dict) else {}


def _wrap_fn(js: str, arg=None) -> str:
    src = js.strip()
    callable_ = src.startswith(("(", "function", "async")) or "=>" in src.split("\n")[0]
    if not callable_:
        return f"({src})"
    if arg is None:
        return f"({src})()"
    return f"({src})({json.dumps(arg, ensure_ascii=False)})"


class RelayLocator:
    def __init__(self, page: "RelayPage", selector: str, index: int = 0):
        self.page, self.selector, self.index = page, selector, index

    def count(self) -> int:
        return int(self.page.evaluate(f"() => document.querySelectorAll({json.dumps(self.selector)}).length") or 0)

    def nth(self, i: int) -> "RelayLocator":
        return RelayLocator(self.page, self.selector, i)

    def _el(self) -> str:
        return f"document.querySelectorAll({json.dumps(self.selector)})[{self.index}]"

    def _run(self, body: str, arg=None):
        expr = f"() => {{ const el = {self._el()}; if (!el) return null; {body} }}"
        return self.page.evaluate(expr) if arg is None else self.page.evaluate(
            f"(a) => {{ const el = {self._el()}; if (!el) return null; {body} }}", arg
        )

    def is_visible(self) -> bool:
        return bool(self._run(
            "const r = el.getClientRects(); const s = getComputedStyle(el);"
            "return !!(r.length && s.visibility !== 'hidden' && s.display !== 'none');"
        ))

    def click(self) -> None:
        self._run("el.scrollIntoView({block:'center',inline:'center'}); el.click(); return true;")

    def focus(self) -> None:
        self._run("el.focus(); return true;")

    def fill(self, text: str) -> None:
        self.page.evaluate(
            """(a) => {
                const el = document.querySelectorAll(SEL)[IDX];
                if (!el) return false;
                el.focus();
                const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype
                            : el instanceof HTMLInputElement ? HTMLInputElement.prototype : null;
                if (proto) {
                    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, a.text);
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                } else if (el.isContentEditable) {
                    el.textContent = a.text;
                    el.dispatchEvent(new InputEvent('input', {bubbles: true, data: a.text}));
                }
                return true;
            }""".replace("SEL", json.dumps(self.selector)).replace("IDX", str(self.index)),
            {"text": text},
        )

    def input_value(self) -> str:
        return str(self._run("return el.value ?? '';") or "")

    def inner_text(self) -> str:
        return str(self._run("return el.innerText ?? '';") or "")

    def evaluate(self, js: str, arg=None):
        return self._run(f"return ({js})(el{', ' + json.dumps(arg, ensure_ascii=False) if arg is not None else ''});")

    def press(self, key: str) -> None:
        self.page.keyboard.press(key)


class _Keyboard:
    _VK = {"Enter": 13, "Tab": 9, "Escape": 27, "Backspace": 8, "ArrowUp": 38,
           "ArrowDown": 40, "ArrowLeft": 37, "ArrowRight": 39, " ": 32}

    def __init__(self, page: "RelayPage"):
        self.page = page

    def press(self, key: str) -> None:
        code = self._VK.get(key, ord(key[0].upper()) if len(key) == 1 else 0)
        info = {"key": key, "code": key if len(key) > 1 else f"Key{key.upper()}",
                "windowsVirtualKeyCode": code, "nativeVirtualKeyCode": code}
        if len(key) == 1:
            info["text"] = key
        self.page._cdp("Input.dispatchKeyEvent", {"type": "keyDown", **info})
        self.page._cdp("Input.dispatchKeyEvent", {"type": "keyUp", **info})

    def insert_text(self, text: str) -> None:
        self.page._cdp("Input.insertText", {"text": text})


class _Ctx:
    def __init__(self, page: "RelayPage"):
        self._pages = [page]

    @property
    def pages(self):
        return list(self._pages)

    def new_page(self):
        return self._pages[0]

    def set_default_timeout(self, _ms) -> None:
        pass

    def close(self) -> None:
        pass


class RelayPage:
    def __init__(self, core: Core):
        self.core = core
        self.keyboard = _Keyboard(self)
        self._listeners: dict[str, list] = {}
        self._media_hook = None
        core.on_event = self._dispatch_event

    # ---- 事件桥：CDP 事件 → Playwright 风格回调 ----
    def _dispatch_event(self, method: str, params: dict) -> None:
        if method == "Network.responseReceived":
            resp = params.get("response") or {}
            obj = SimpleNamespace(url=resp.get("url", ""), headers=resp.get("headers") or {},
                                  status=resp.get("status"), mime=resp.get("mimeType", ""))
            for cb in list(self._listeners.get("response", [])):
                try:
                    cb(obj)
                except Exception:  # noqa: BLE001
                    pass

    def on(self, event: str, cb) -> None:
        self._listeners.setdefault(event, []).append(cb)

    def remove_listener(self, event: str, cb) -> None:
        try:
            self._listeners.get(event, []).remove(cb)
        except ValueError:
            pass

    # ---- 基础 ----
    def _cdp(self, method: str, params: dict | None = None, timeout: float = 60.0) -> dict:
        return self.core.call(method, params or {}, timeout=timeout)

    def evaluate(self, js: str, arg=None):
        expr = _wrap_fn(js, arg)
        res = self._cdp("Runtime.evaluate", {
            "expression": expr, "returnByValue": True, "awaitPromise": True, "userGesture": True,
        })
        if res.get("exceptionDetails"):
            desc = (res["exceptionDetails"].get("exception") or {}).get("description") \
                or res["exceptionDetails"].get("text")
            raise RuntimeError(f"JS 异常: {desc}")
        return (res.get("result") or {}).get("value")

    @property
    def url(self) -> str:
        try:
            return str(self.evaluate("() => location.href") or "")
        except Exception:  # noqa: BLE001
            return ""

    def title(self) -> str:
        return str(self.evaluate("() => document.title") or "")

    def inner_text(self, selector: str) -> str:
        return str(self.evaluate(
            f"() => (document.querySelector({json.dumps(selector)}) || document.body || {{}}).innerText ?? ''") or "")

    def locator(self, selector: str) -> RelayLocator:
        return RelayLocator(self, selector)

    def goto(self, url: str, wait_until: str = "domcontentloaded", timeout: float = 45000) -> None:
        if not url or ("://" not in url and not url.startswith("/")):
            return
        cur = self.url
        if cur.rstrip("/") == url.rstrip("/"):
            return
        self._cdp("Page.navigate", {"url": url}, timeout=timeout / 1000)
        t0 = time.time()
        while time.time() - t0 < timeout / 1000:
            state = self.evaluate("() => document.readyState")
            if state == "complete":
                return
            time.sleep(0.4)

    def screenshot(self, path: str | None = None, **_) -> bytes:
        res = self._cdp("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
        data = (res.get("result") or {}).get("data") or res.get("data") or ""
        raw = base64.b64decode(data) if data else b""
        if path and raw:
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(raw)
        return raw

    def wait_for_timeout(self, ms: int) -> None:
        time.sleep(ms / 1000)

    def close(self) -> None:
        self.core.stop()


def open_relay_page(tab_id: int | None = None, port: int | None = None, timeout: float = 180.0,
                    create_url: str | None = None):
    token, found_port = load_token(port)
    core = Core(port or found_port, token, tab_id, create_url)
    core.start(timeout)
    page = RelayPage(core)
    return _Ctx(page), page


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="用扩展通道打开一个 Playwright 风格 page")
    ap.add_argument("--tab", type=int, default=None, help="不给就在你点扩展图标时自动取 tabId")
    ap.add_argument("--create", default=None, help="自建一个标签页来跑（自检用），如 about:blank")
    ap.add_argument("--js", default="() => JSON.stringify({url:location.href,title:document.title,chars:document.body.innerText.length})")
    args = ap.parse_args()
    ctx, page = open_relay_page(args.tab, create_url=args.create)
    print("[ok] tabId =", page.core.tab_id)
    print(page.evaluate(args.js))
    page.close()
