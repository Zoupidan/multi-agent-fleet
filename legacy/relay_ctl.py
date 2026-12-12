#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""relay_ctl —— 跟常驻 daemon 说话的小客户端（连 127.0.0.1:19989，不碰 19988）。

用法：
  python tools\\relay_ctl.py status
  python tools\\relay_ctl.py attach
  python tools\\relay_ctl.py eval --js "document.title"
  python tools\\relay_ctl.py type --text "你好" --enter
  python tools\\relay_ctl.py key --key Enter
  python tools\\relay_ctl.py shot --out state/daemon/x.png
  python tools\\relay_ctl.py quit
"""
from __future__ import annotations

import argparse
import json
import pathlib
import socket
import sys

CTRL_PORT = 19989


class DaemonError(RuntimeError):
    pass


def call(req: dict, port: int = CTRL_PORT, timeout: float = 120.0) -> dict:
    s = socket.create_connection(("127.0.0.1", port), timeout=min(timeout, 20))
    try:
        s.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
        s.settimeout(timeout)
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        if not buf.strip():
            raise DaemonError("daemon 没回话（进程还在吗？python tools\\relay_ctl.py status 试一下）")
        return json.loads(buf.decode("utf-8").split("\n")[0])
    finally:
        s.close()


def ok(req: dict, **kw) -> dict:
    res = call(req, **kw)
    if not res.get("ok"):
        raise DaemonError(res.get("err") or json.dumps(res, ensure_ascii=False))
    return res


class RelayClient:
    """给脚本用的薄客户端：evaluate / insert_text / press / screenshot。"""

    def __init__(self, port: int = CTRL_PORT):
        self.port = port

    def status(self) -> dict:
        return call({"cmd": "status"}, self.port, timeout=15)

    def attach(self) -> dict:
        return ok({"cmd": "attach"}, port=self.port)

    def use(self, tab: int) -> dict:
        return ok({"cmd": "use", "tab": tab}, port=self.port)

    def evaluate(self, js: str, timeout: float = 60.0):
        return ok({"cmd": "eval", "js": js, "timeout": timeout}, port=self.port, timeout=timeout + 15)["value"]

    def insert_text(self, text: str) -> dict:
        return ok({"cmd": "type", "text": text}, port=self.port, timeout=90)

    def press(self, key: str = "Enter") -> dict:
        return ok({"cmd": "key", "key": key}, port=self.port, timeout=60)

    def click(self, x: float, y: float) -> dict:
        return ok({"cmd": "click", "x": x, "y": y}, port=self.port, timeout=40)

    def screenshot(self, path: str) -> dict:
        return ok({"cmd": "shot", "path": path}, port=self.port, timeout=90)

    def send(self, text: str, settle: float = 0.6) -> dict:
        import time
        self.evaluate("() => { const t=document.querySelector('textarea'); if(t){t.focus();} return 1; }")
        import time as _t
        r = self.insert_text(text)
        _t.sleep(settle)
        got = self.evaluate("() => (document.querySelector('textarea')||{}).value || ''")
        if text[:16] not in (got or ""):
            raise DaemonError(f"输入没落地（框里是 {len(got or '')} 字）")
        self.press("Enter")
        return r


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["status", "attach", "eval", "type", "key", "shot", "quit", "use"])
    ap.add_argument("--js", default="")
    ap.add_argument("--text", default="")
    ap.add_argument("--key", default="Enter")
    ap.add_argument("--out", default="state/daemon/shot.png")
    ap.add_argument("--tab", type=int, default=0)
    ap.add_argument("--enter", action="store_true")
    ap.add_argument("--port", type=int, default=CTRL_PORT)
    a = ap.parse_args()

    req: dict = {"cmd": a.cmd}
    if a.cmd == "eval":
        req["js"] = a.js or sys.stdin.read()
    if a.cmd == "type":
        req["text"] = a.text or sys.stdin.read()
    if a.cmd == "key":
        req["key"] = a.key
    if a.cmd == "shot":
        req["path"] = a.out
    if a.cmd == "use":
        req["tab"] = a.tab
    try:
        res = call(req, a.port)
        if a.cmd == "type" and a.enter and res.get("ok"):
            res = call({"cmd": "key", "key": "Enter"}, a.port)
        if a.cmd == "eval" and res.get("ok"):
            v = res.get("value")
            print(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, indent=1))
            return 0
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0 if res.get("ok") else 2
    except (DaemonError, OSError) as exc:
        print(json.dumps({"ok": False, "err": str(exc)[:400]}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())
