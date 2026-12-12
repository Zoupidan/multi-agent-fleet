#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""browse_relay —— 冒充 OpenCode 桌面端，接管 "OpenCode Browse" 扩展。

为什么可以这么做（协议逆自扩展 background.js v0.1.5，全部符号已核对）：

  扩展启动/定时 → ws://127.0.0.1:<port>/extension
  ① 扩展 → {"method":"protocol","params":{"protocolVersion":3}}
  ② 扩展 → {"method":"hello","params":{version,build,protocolVersion:3,capabilities,
              profileId,profileName,browser,pairing:{nonce:<extNonce>,mode:"token"}}}
  ③ 我   → {"method":"auth.challenge","params":{"nonce":<relayNonce>,"proof":<P_relay>}}
       P_relay = b64url(HMAC_SHA256(key=token,
                 msg="opencode-browser-pairing-v3|relay|127.0.0.1:<port>/extension|<extNonce>|<relayNonce>"))
  ④ 扩展 → {"method":"auth.response","params":{"proof":<P_ext>}}      # 我方可校验
       P_ext   = b64url(HMAC_SHA256(key=token,
                 msg="opencode-browser-pairing-v3|extension|127.0.0.1:<port>/extension|<relayNonce>|<extNonce>"))
  ⑤ 扩展 → {"method":"debugger.attached"/"ready" ...}   → 打通

  之后每次请求带自增 id，扩展回 {"id":N,"result":{...}} 或 {"id":N,"error":"..."}。
  可用方法（Vn 分派表实录）：
      debugger.attach {tabId}
      debugger.detach
      debugger.sendCommand {tabId, method:"<CDP 名>", params:{...}, sessionId?}   ← 裸 CDP 直通
      tabs.create / tabs.remove / tabs.group / tabs.ungroup / tabs.keepOpen
      settings.get / settings.set
  扩展主动推给我：
      debugger.event {tabId, method, params, sessionId?}   ← CDP 事件
      debugger.attached {tabId, agent?} / debugger.detached {tabId, reason}
      toolbar.clicked {tabId}    ← 你点扩展图标「把这个标签页借给 agent」时
      agents / settings / pong / pageStatus.* / log

  凭 token 即可免配对（token 明文存在扩展的 chrome.storage.local 里，脚本自动扒）。

用法：
  python tools\\browse_relay.py serve                       # 只握手，打印扩展推来的一切
  python tools\\browse_relay.py serve --keep 600            # 挂着当后台服务
  python tools\\browse_relay.py eval --tab 123 --js "document.title"
  python tools\\browse_relay.py shot --tab 123 --out state\\s.jpg
  python tools\\browse_relay.py nav  --tab 123 --url https://example.com
  python tools\\browse_relay.py type --tab 123 --text "你好" --enter
  python tools\\browse_relay.py key  --tab 123 --key Enter
  python tools\\browse_relay.py watch --seconds 120         # 等你点扩展图标，报出 tabId
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import os
import random
import re
import shutil
import sys
import time
from pathlib import Path

try:
    from websockets.asyncio.server import serve as ws_serve
except ImportError:  # pragma: no cover
    from websockets.server import serve as ws_serve

EXT_ID = "mfnicocicmmlkpjnaffgihfjhdgjkdjg"
NR = "opencode-browser-pairing-v3"
DEFAULT_PORT = 19988
CHROME_LOCAL = Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/User Data"
KV_SRC = CHROME_LOCAL / "Default" / "Local Extension Settings" / EXT_ID
KV_COPY = Path(__file__).resolve().parent.parent / "state" / "extkv"
T0 = time.time()


def log(msg: str) -> None:
    print(f"[{time.time() - T0:7.2f}s] {msg}", flush=True)


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def b64u_dec(txt: str) -> bytes:
    return base64.urlsafe_b64decode(txt + "=" * (-len(txt) % 4))


def proof(token: str, role: str, port: int, a: str, b: str) -> str:
    """role='relay': a=extNonce,b=relayNonce；role='extension': a=relayNonce,b=extNonce。"""
    msg = f"{NR}|{role}|127.0.0.1:{port}/extension|{a}|{b}".encode()
    return b64u(hmac.new(token.encode(), msg, hashlib.sha256).digest())


def load_token(port_hint: int | None = None) -> tuple[str, int]:
    """从扩展存储副本里扒出 token 与端口。找不到就现场拷一份再扒。"""
    for attempt in (0, 1):
        if KV_COPY.exists():
            blob = b"".join(f.read_bytes() for f in sorted(KV_COPY.glob("*")) if f.is_file())
            txt = blob.decode("latin-1")
            toks: dict[str, str] = {}
            for m in re.finditer(r"agentRelayTokensA(\{[^}]*\})", txt):
                try:
                    toks.update(json.loads(m.group(1)))
                except Exception:  # noqa: BLE001
                    pass
            if toks:
                if port_hint:
                    hit = toks.get(f"127.0.0.1:{port_hint}")
                    if hit:
                        return hit, port_hint
                key = next(iter(toks))
                return toks[key], int(key.rsplit(":", 1)[1])
        if attempt == 0 and KV_SRC.exists():
            KV_COPY.mkdir(parents=True, exist_ok=True)
            for f in KV_SRC.glob("*"):
                try:
                    if f.is_file():
                        shutil.copy2(f, KV_COPY / f.name)
                except Exception:  # noqa: BLE001
                    pass
    raise SystemExit("扒不到扩展 token：Chrome 里没装/没配对过 OpenCode Browse（%s）" % KV_SRC)


class Relay:
    def __init__(self, port: int, token: str, quiet: bool = False):
        self.port, self.token, self.quiet = port, token, quiet
        self.ws = None
        self.ready = asyncio.Event()
        self.tab_ids: set[int] = set()
        self.closed_reason: str | None = None
        self._next_id = random.randint(1, 1000)
        self._pending: dict[int, asyncio.Future] = {}
        self.events: list[dict] = []

    # ---------- 底层 ----------
    def _send(self, obj: dict) -> None:
        if self.ws is None:
            raise RuntimeError("还没连上扩展")
        self.ws.transport  # noqa: B018
        asyncio.ensure_future(self._send_async(obj))

    async def _send_async(self, obj: dict) -> None:
        raw = json.dumps(obj, ensure_ascii=False)
        if not self.quiet:
            log(f"  → {raw[:400]}")
        await self.ws.send(raw)

    async def request(self, method: str, params: dict | None = None, timeout: float = 30.0) -> dict:
        self._next_id += 1
        rid = self._next_id
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        await self._send_async({"id": rid, "method": method, "params": params or {}})
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(rid, None)

    async def cdp(self, tab_id: int, method: str, params: dict | None = None, timeout: float = 45.0) -> dict:
        return await self.request(
            "debugger.sendCommand",
            {"tabId": tab_id, "method": method, "params": params or {}},
            timeout=timeout,
        )

    def emit(self, method: str, params: dict) -> None:
        """子类可覆盖：每条非响应帧的钩子（事件/通知）。"""

    # ---------- 连接与握手 ----------
    async def handle(self, ws) -> None:
        self.ws = ws
        peer = getattr(getattr(ws, "request", None), "path", "?")
        log(f"扩展已连接 path={peer}")
        ext_nonce = None
        try:
            async for raw in ws:
                if not self.quiet:
                    log(f"  ← {raw[:500]}")
                try:
                    msg = json.loads(raw)
                except Exception:  # noqa: BLE001
                    continue

                if "id" in msg and ("result" in msg or "error" in msg):
                    fut = self._pending.pop(int(msg["id"]), None)
                    if fut and not fut.done():
                        fut.set_result(msg.get("result") if "error" not in msg else msg)
                    continue

                method = msg.get("method")
                params = msg.get("params") or {}
                if method:
                    try:
                        self.emit(method, params)
                    except Exception:  # noqa: BLE001
                        pass

                if method == "hello":
                    pair = params.get("pairing") or {}
                    ext_nonce = pair.get("nonce")
                    log(f"hello: v{params.get('version')} mode={pair.get('mode')} browser={params.get('browser')} nonce={ext_nonce}")
                    if not ext_nonce:
                        continue
                    relay_nonce = b64u(bytes(random.getrandbits(8) for _ in range(32)))
                    await self._send_async({
                        "method": "auth.challenge",
                        "params": {"nonce": relay_nonce, "proof": proof(self.token, "relay", self.port, ext_nonce, relay_nonce)},
                    })
                    self._relay_nonce = relay_nonce
                elif method == "auth.response":
                    expect = proof(self.token, "extension", self.port, getattr(self, "_relay_nonce", ""), ext_nonce or "")
                    ok = hmac.compare_digest(expect, str(params.get("proof", "")))
                    log(f"auth.response 校验 {'通过' if ok else '失败（token 对不上）'}")
                elif method == "ready":
                    log("★ 已认证：扩展认我为 agent 端（protocol 3）")
                    self.ready.set()
                elif method == "debugger.event":
                    self.events.append(msg)
                    if len(self.events) > 500:
                        self.events.pop(0)
                elif method in ("debugger.attached", "debugger.detached"):
                    tab = params.get("tabId")
                    if isinstance(tab, int):
                        if method == "debugger.attached":
                            self.tab_ids.add(tab)
                        else:
                            self.tab_ids.discard(tab)
                    log(f"{method}: tabId={tab} {params.get('reason', '')}")
                elif method == "toolbar.clicked":
                    log(f"★ 你点了扩展图标 → tabId={params.get('tabId')}（这个标签页现在归我调）")
                elif method == "pong":
                    pass
                else:
                    if method not in ("agents", "settings"):
                        log(f"通知 {method}: {json.dumps(params, ensure_ascii=False)[:300]}")
        except Exception as exc:  # noqa: BLE001
            self.closed_reason = f"{type(exc).__name__}: {exc}"
        finally:
            code = getattr(ws, "close_code", None)
            reason = getattr(ws, "close_reason", "") or self.closed_reason or ""
            log(f"连接断开 code={code} reason={reason}  (4004=别的 agent 占着, 4006=配对失败, 4003=协议不兼容)")
            self.ws = None


async def run_server(relay: Relay, seconds: float | None) -> None:
    async with ws_serve(relay.handle, "127.0.0.1", relay.port) as server:
        log(f"监听 ws://127.0.0.1:{relay.port}/extension —— 等扩展自己连过来（它每 30s 左右重试一次）")
        try:
            if seconds:
                await asyncio.wait_for(server.serve_forever(), timeout=seconds)
            else:
                await server.serve_forever()
        except asyncio.TimeoutError:
            pass


async def with_relay(args, action) -> int:
    token, port = load_token(args.port or None)
    port = args.port or port
    relay = Relay(port, token, quiet=args.quiet)
    async with ws_serve(relay.handle, "127.0.0.1", port):
        log(f"token={token[:6]}… port={port}")
        try:
            await asyncio.wait_for(relay.ready.wait(), timeout=args.wait)
        except asyncio.TimeoutError:
            log(f"{args.wait:.0f}s 内扩展没连过来。先在 Chrome 里点一下 OpenCode Browse 图标，或等它的 30s 重试。")
            return 2
        try:
            return await action(relay)
        finally:
            pass


async def act_eval(relay: Relay, args) -> int:
    tab = args.tab or (min(relay.tab_ids) if relay.tab_ids else None)
    if tab is None:
        log("没有可用 tabId：加 --tab，或先点扩展图标")
        return 2
    await relay.request("debugger.attach", {"tabId": tab})
    res = await relay.cdp(tab, "Runtime.evaluate", {"expression": args.js, "returnByValue": True, "awaitPromise": True})
    print(json.dumps(res, ensure_ascii=False, indent=2)[:4000])
    return 0


async def act_shot(relay: Relay, args) -> int:
    tab = args.tab or (min(relay.tab_ids) if relay.tab_ids else None)
    if tab is None:
        log("没有可用 tabId")
        return 2
    await relay.request("debugger.attach", {"tabId": tab})
    res = await relay.cdp(tab, "Page.captureScreenshot", {"format": "jpeg", "quality": 80})
    data = (res or {}).get("result", {}).get("data") or (res or {}).get("data")
    if not data:
        print(json.dumps(res, ensure_ascii=False)[:800])
        return 1
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(base64.b64decode(data))
    log(f"截图 → {out}  ({out.stat().st_size} B)")
    return 0


async def act_nav(relay: Relay, args) -> int:
    tab = args.tab or (min(relay.tab_ids) if relay.tab_ids else None)
    if tab is None:
        return 2
    await relay.request("debugger.attach", {"tabId": tab})
    print(json.dumps(await relay.cdp(tab, "Page.navigate", {"url": args.url}), ensure_ascii=False))
    return 0


async def act_type(relay: Relay, args) -> int:
    tab = args.tab
    if tab is None:
        return 2
    await relay.request("debugger.attach", {"tabId": tab})
    await relay.cdp(tab, "Input.insertText", {"text": args.text})
    if args.enter:
        for typ in ("keyDown", "keyUp"):
            await relay.cdp(tab, "Input.dispatchKeyEvent", {
                "type": typ, "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
            })
    log("已输入" + ("并回车" if args.enter else ""))
    return 0


async def act_key(relay: Relay, args) -> int:
    tab = args.tab
    if tab is None:
        return 2
    await relay.request("debugger.attach", {"tabId": tab})
    for typ in ("keyDown", "keyUp"):
        await relay.cdp(tab, "Input.dispatchKeyEvent", {"type": typ, "key": args.key, "code": args.key})
    return 0


async def act_watch(relay: Relay, args) -> int:
    log("等你点 Chrome 工具栏上的 OpenCode Browse 图标（点完它会把那个 tabId 报给我）…")
    await asyncio.sleep(args.seconds)
    log(f"已知 tabId: {sorted(relay.tab_ids) or '无'}")
    return 0


async def act_targets(relay: Relay, args) -> int:
    """试探 Target.* 域能不能用（能用 = 可直接枚举你所有标签页，自己找 Muse）。"""
    created = await relay.request("tabs.create", {"url": "about:blank", "active": False})
    tab = (created or {}).get("tabId")
    log(f"探针 tabId={tab}")
    if not isinstance(tab, int):
        return 1
    try:
        await relay.request("debugger.attach", {"tabId": tab})
        for expr in ("Target.getTargets", "Target.getBrowserContexts", "Browser.getVersion"):
            try:
                res = await relay.cdp(tab, expr, {}, timeout=8)
                log(f"{expr} → OK: {json.dumps(res, ensure_ascii=False)[:1200]}")
            except Exception as exc:  # noqa: BLE001
                log(f"{expr} → 失败: {str(exc)[:220]}")
        try:
            res = await relay.cdp(tab, "Page.getFrameTree", {}, timeout=8)
            log(f"Page.getFrameTree → {json.dumps(res, ensure_ascii=False)[:300]}")
        except Exception as exc:  # noqa: BLE001
            log(f"Page.getFrameTree → {str(exc)[:200]}")
    finally:
        await relay.request("tabs.remove", {"tabId": tab})
    return 0


async def act_serve(relay: Relay, args) -> int:
    if args.keep:
        log(f"保持 {args.keep}s …（Ctrl-C 结束）")
        try:
            await asyncio.sleep(args.keep)
        except asyncio.CancelledError:
            pass
    return 0


async def act_demo(relay: Relay, args) -> int:
    """端到端自检：开一个空白页 → attach → 跑 JS → 截图 → 关掉。"""
    created = await relay.request("tabs.create", {"url": "about:blank", "active": False})
    tab = (created or {}).get("tabId")
    log(f"tabs.create → tabId={tab}")
    if not isinstance(tab, int):
        print(json.dumps(created, ensure_ascii=False))
        return 1
    try:
        log(f"debugger.attach → {json.dumps(await relay.request('debugger.attach', {'tabId': tab}))}")
        await relay.cdp(tab, "Page.enable")
        res = await relay.cdp(tab, "Runtime.evaluate", {
            "expression": "JSON.stringify({ua:navigator.userAgent,url:location.href,w:innerWidth,h:innerHeight,"
                          "cookies:document.cookie.length,tz:Intl.DateTimeFormat().resolvedOptions().timeZone})",
            "returnByValue": True,
        })
        val = ((res or {}).get("result") or {}).get("value")
        log(f"CDP Runtime.evaluate → {val}")
        shot = await relay.cdp(tab, "Page.captureScreenshot", {"format": "jpeg", "quality": 70})
        data = ((shot or {}).get("result") or {}).get("data") or (shot or {}).get("data")
        if data:
            out = Path(args.out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(base64.b64decode(data))
            log(f"截图 → {out} ({out.stat().st_size} B)   ← 说明拿到的是你**正在用的**浏览器")
        else:
            log(f"截图失败：{json.dumps(shot, ensure_ascii=False)[:300]}")
        return 0 if val else 1
    finally:
        log(f"tabs.remove → {json.dumps(await relay.request('tabs.remove', {'tabId': tab}))}")


def main() -> int:
    ap = argparse.ArgumentParser(description="冒充 OpenCode 桌面端接管 Browse 扩展")
    ap.add_argument("--port", type=int, default=None, help="默认用扩展里记着的端口（19988）")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--wait", type=float, default=75.0, help="等扩展连上来的秒数")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="只握手 + 打印一切")
    s.add_argument("--keep", type=float, default=0)
    s.set_defaults(fn=act_serve)

    s = sub.add_parser("targets", help="试探 Target.* 能否枚举全部标签页")
    s.set_defaults(fn=act_targets)

    s = sub.add_parser("demo", help="端到端自检：建页→attach→eval→截图→关闭")
    s.add_argument("--out", default="state/browse_demo.jpg")
    s.set_defaults(fn=act_demo)

    s = sub.add_parser("watch", help="等点击图标，报 tabId")
    s.add_argument("--seconds", type=float, default=120)
    s.set_defaults(fn=act_watch)

    s = sub.add_parser("eval", help="在标签页里跑 JS")
    s.add_argument("--tab", type=int)
    s.add_argument("--js", required=True)
    s.set_defaults(fn=act_eval)

    s = sub.add_parser("shot", help="截屏")
    s.add_argument("--tab", type=int)
    s.add_argument("--out", default="state/browse_shot.jpg")
    s.set_defaults(fn=act_shot)

    s = sub.add_parser("nav", help="导航到 URL")
    s.add_argument("--tab", type=int)
    s.add_argument("--url", required=True)
    s.set_defaults(fn=act_nav)

    s = sub.add_parser("type", help="输入文本")
    s.add_argument("--tab", type=int, required=True)
    s.add_argument("--text", required=True)
    s.add_argument("--enter", action="store_true")
    s.set_defaults(fn=act_type)

    s = sub.add_parser("key", help="按一个键")
    s.add_argument("--tab", type=int, required=True)
    s.add_argument("--key", required=True)
    s.set_defaults(fn=act_key)

    args = ap.parse_args()
    if args.cmd == "serve":
        token, port = load_token(args.port or None)
        port = args.port or port
        relay = Relay(port, token, quiet=args.quiet)
        try:
            asyncio.run(run_server(relay, args.keep or None))
        except KeyboardInterrupt:
            pass
        return 0
    return asyncio.run(with_relay(args, lambda r: args.fn(r, args)))


if __name__ == "__main__":
    sys.exit(main())
