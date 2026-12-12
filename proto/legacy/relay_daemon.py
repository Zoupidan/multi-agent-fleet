#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""relay_daemon —— 常驻版 browse_relay：扩展连一次、标签页一直握着，之后不再点图标。

为什么之前每次都要点：借标签页跟「连接」绑定，连接一断（code 1001）借出就作废。
所以做法是把连接做成常驻进程，命令从另一个本地端口进来：

    Chrome ──ws://127.0.0.1:19988/extension──▶ 本 daemon（唯一持有连接）
                                                    ▲
    你的脚本 ──tcp 127.0.0.1:19989（一行一 JSON）────┘

命令（一行 JSON，回一行 JSON）：
  {"cmd":"status"}                    连接/标签页/挂载状态
  {"cmd":"use","tab":1950946590}      指定标签页
  {"cmd":"attach"}                    对当前标签页重新挂载
  {"cmd":"eval","js":"document.title"}  Runtime.evaluate，returnByValue
  {"cmd":"type","text":"你好"}         Input.insertText（先 focus）
  {"cmd":"key","key":"Enter"}          真实按键（Enter/Tab/Escape/Backspace/方向键）
  {"cmd":"click","x":100,"y":200}
  {"cmd":"shot","path":"state/x.png"}  Page.captureScreenshot
  {"cmd":"quit"}

启动：
  python tools\\relay_daemon.py            # 前台
  python tools\\relay_daemon.py --bg       # 自己起后台（写 state/daemon/daemon.log）
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import pathlib
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from browse_relay import Relay, load_token, log, ws_serve  # noqa: E402

ROOT = HERE.parent
STATE = ROOT / "state" / "daemon"
STATE.mkdir(parents=True, exist_ok=True)
TABFILE = STATE / "tab.json"
CTRL_PORT = 19989
T0 = time.time()

KEYMAP = {
    "Enter": (13, "Enter", "\r"),
    "Tab": (9, "Tab", "\t"),
    "Escape": (27, "Escape", "\x1b"),
    "Backspace": (8, "Backspace", "\b"),
    "Delete": (46, "Delete", ""),
    "ArrowUp": (38, "ArrowUp", ""),
    "ArrowDown": (40, "ArrowDown", ""),
    "ArrowLeft": (37, "ArrowLeft", ""),
    "ArrowRight": (39, "ArrowRight", ""),
    "Home": (36, "Home", ""),
    "End": (35, "End", ""),
}


def stamp(msg: str) -> None:
    print(f"[{time.time() - T0:8.2f}s] {msg}", flush=True)


class Daemon(Relay):
    def __init__(self, port: int, token: str):
        super().__init__(port, token, quiet=True)
        self.tab: int | None = None
        self.attached = False
        self.connects = 0
        if TABFILE.exists():
            try:
                self.tab = int(json.loads(TABFILE.read_text("utf-8")).get("tab"))
            except Exception:  # noqa: BLE001
                self.tab = None

    def remember(self, tab: int | None) -> None:
        self.tab = tab
        try:
            TABFILE.write_text(json.dumps({"tab": tab, "at": time.time()}), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    def emit(self, method: str, params: dict) -> None:
        if method == "debugger.attached":
            tab = params.get("tabId")
            if isinstance(tab, int):
                self.attached = True
                self.remember(tab)
                stamp(f"★ 自动接回标签页 tabId={tab}（不用点图标了）")
        elif method == "debugger.detached":
            self.attached = False
            stamp(f"标签页被摘掉 tabId={params.get('tabId')} reason={params.get('reason','')}")
        elif method == "toolbar.clicked":
            tab = params.get("tabId")
            if isinstance(tab, int):
                self.attached = True
                self.remember(tab)
                stamp(f"你点了图标 → tabId={tab}")

    async def ensure(self) -> int:
        if self.ws is None:
            raise RuntimeError("扩展没连着（等它 30s 重连；Chrome 要在运行）")
        if self.tab is None:
            raise RuntimeError("还没有标签页：在 Muse 标签页上点一次扩展图标")
        if not self.attached:
            stamp(f"重新挂载 tabId={self.tab}")
            await self.request("debugger.attach", {"tabId": self.tab}, timeout=20)
            self.attached = True
        return self.tab

    async def dispatch(self, req: dict) -> dict:
        cmd = str(req.get("cmd", ""))
        t0 = time.time()
        try:
            if cmd == "status":
                return {"ok": True, "connected": self.ws is not None, "ready": self.ready.is_set(),
                        "tab": self.tab, "attached": self.attached, "connects": self.connects,
                        "uptime": round(time.time() - T0, 1), "tabs_seen": sorted(self.tab_ids)}
            if cmd == "use":
                self.remember(int(req["tab"]))
                self.attached = False
                tab = await self.ensure()
                return {"ok": True, "tab": tab}
            if cmd == "attach":
                tab = await self.ensure()
                return {"ok": True, "tab": tab}
            if cmd == "quit":
                asyncio.get_running_loop().call_later(0.3, lambda: os._exit(0))
                return {"ok": True, "bye": True}

            tab = await self.ensure()
            if cmd == "eval":
                js = req["js"]
                try:  # 允许直接写 () => ...（未调用），这里帮它补一次调用；已经带 () 的不动
                    probe = js.strip()
                    if probe.startswith("(") and "=>" in probe and not probe.endswith(")()"):
                        js = f"({probe})()"
                except Exception:  # noqa: BLE001
                    pass
                res = await self.cdp(tab, "Runtime.evaluate",
                                     {"expression": js, "returnByValue": True, "awaitPromise": True},
                                     timeout=float(req.get("timeout", 45)))
                return self._eval_result(res)
            if cmd == "type":
                await self.cdp(tab, "Runtime.evaluate",
                               {"expression": "(document.activeElement||document.body).focus?.()"}, timeout=10)
                await self.cdp(tab, "Input.insertText", {"text": req["text"]}, timeout=30)
                return {"ok": True, "len": len(req["text"]), "ms": int((time.time() - t0) * 1000)}
            if cmd == "key":
                name = str(req.get("key", "Enter"))
                code, key, text = KEYMAP.get(name, (13, name, ""))
                base = {"key": key, "code": key, "windowsVirtualKeyCode": code, "nativeVirtualKeyCode": code}
                await self.cdp(tab, "Input.dispatchKeyEvent", dict(base, type="rawKeyDown"), timeout=20)
                if text:
                    await self.cdp(tab, "Input.dispatchKeyEvent", dict(base, type="char", text=text), timeout=20)
                await self.cdp(tab, "Input.dispatchKeyEvent", dict(base, type="keyUp"), timeout=20)
                return {"ok": True, "key": name}
            if cmd == "click":
                x, y = float(req["x"]), float(req["y"])
                for t in ("mousePressed", "mouseReleased"):
                    await self.cdp(tab, "Input.dispatchMouseEvent",
                                   {"type": t, "x": x, "y": y, "button": "left", "clickCount": 1}, timeout=20)
                return {"ok": True, "x": x, "y": y}
            if cmd == "shot":
                out = pathlib.Path(req["path"])
                if not out.is_absolute():
                    out = ROOT / out
                out.parent.mkdir(parents=True, exist_ok=True)
                res = await self.cdp(tab, "Page.captureScreenshot",
                                     {"format": "jpeg", "quality": 80}, timeout=45)
                data = (res or {}).get("result", {}).get("data") or (res or {}).get("data")
                if not data:
                    return {"ok": False, "err": json.dumps(res, ensure_ascii=False)[:600]}
                out.write_bytes(base64.b64decode(data))
                return {"ok": True, "path": str(out), "bytes": out.stat().st_size}
            return {"ok": False, "err": f"未知命令 {cmd}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "err": f"{type(exc).__name__}: {exc}"[:400]}

    @staticmethod
    def _eval_result(res) -> dict:
        """CDP 的返回有两层包装（{result:{result:{type,value}}}），逐层剥到值为止。"""
        body = (res or {}).get("result") if isinstance(res, dict) else None
        if body is None:
            body = res
        for _ in range(3):
            if not isinstance(body, dict):
                break
            if body.get("exceptionDetails"):
                return {"ok": False, "err": str(body["exceptionDetails"])[:600]}
            if "result" in body:
                body = body["result"]
                continue
            break
        if isinstance(body, dict):
            if body.get("subtype") == "null":
                return {"ok": True, "value": None}
            return {"ok": True, "value": body.get("value")}
        return {"ok": True, "value": body}

    async def control(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=10)
            if not line.strip():
                return
            req = json.loads(line.decode("utf-8"))
            res = await self.dispatch(req)
            writer.write((json.dumps(res, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception as exc:  # noqa: BLE001
            try:
                writer.write((json.dumps({"ok": False, "err": str(exc)[:300]}, ensure_ascii=False) + "\n").encode())
                await writer.drain()
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    async def ping_loop(self) -> None:
        while True:
            await asyncio.sleep(20)
            if self.ws is not None:
                try:
                    await self.request("ping", {}, timeout=8)
                except Exception:  # noqa: BLE001
                    stamp("ping 没回（可能扩展忙），连接还在就不管")

    async def attach_loop(self) -> None:
        """没人点图标也自己挂回去：拿着上次的 tabId 每 12s 试一次，成了就不再点。"""
        while True:
            await asyncio.sleep(12)
            if self.ws is None or self.attached or self.tab is None:
                continue
            try:
                await self.request("debugger.attach", {"tabId": self.tab}, timeout=20)
                self.attached = True
                stamp(f"自动挂上 tabId={self.tab}（不用点图标）")
            except Exception as exc:  # noqa: BLE001
                stamp(f"自动挂载失败（tabId={self.tab}）：{str(exc)[:120]}（点一次图标即可）")


async def main_async(port: int) -> int:
    token, tok_port = load_token()
    port = port or tok_port
    d = Daemon(port, token)
    stamp(f"token={token[:6]}… ws=127.0.0.1:{port} ctrl=127.0.0.1:{CTRL_PORT}")
    ctrl = await asyncio.start_server(d.control, "127.0.0.1", CTRL_PORT)
    asyncio.create_task(d.ping_loop())
    asyncio.create_task(d.attach_loop())
    stamp(f"控制端口就绪：tcp 127.0.0.1:{CTRL_PORT}")

    async def on_ws(ws):
        d.connects += 1
        stamp(f"扩展第 {d.connects} 次连入")
        await d.handle(ws)

    async with ws_serve(on_ws, "127.0.0.1", port):
        stamp("等扩展连过来（它 30s 左右重试一次；Chrome 得开着）")
        async with ctrl:
            await asyncio.gather(ctrl.serve_forever())
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--bg", action="store_true", help="自己后台化，日志写 state/daemon/daemon.log")
    a = ap.parse_args()
    if a.bg:
        logf = STATE / "daemon.log"
        DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        with open(logf, "ab") as fh:
            subprocess.Popen([sys.executable, "-u", str(pathlib.Path(__file__)), "--port", str(a.port)],
                             stdout=fh, stderr=fh, stdin=subprocess.DEVNULL,
                             creationflags=DETACHED, cwd=str(ROOT))
        print(f"daemon 起在后台，日志 {logf}")
        return 0
    try:
        return asyncio.run(main_async(a.port))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
