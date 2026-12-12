#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""侦察：OpenCode Browse 扩展会不会主动连我这个「假 app」。

背景（从扩展 background.js v0.1.5 反出来的协议）：
    ws://<host>:<port>/extension          ← 扩展主动拨号
    onopen → {"method":"protocol","params":{"protocolVersion":3}}
           → 之后 H.hello() 做配对口令校验（Crockford32/32 位 code、PBKDF2、
             串为 "opencode-browser-pairing-v3|<code>|<proof>"，失败 exit 4006）

本脚本只做一件事：占领端口、把扩展发来的每一帧原样打出来，然后按需回一帧，
用来判断（1）扩展是否还记得旧端口并自动重连；（2）握手到哪一步卡住。

用法：
    python tools\\browse_relay_probe.py                 # 抢 43017，等 60 秒
    python tools\\browse_relay_probe.py --port 43017 --seconds 120 --reply protocol
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time

try:
    import websockets
    from websockets.asyncio.server import serve
except ImportError:  # websockets < 13
    import websockets

    serve = None


T0 = time.time()


def log(msg: str) -> None:
    print(f"[{time.time() - T0:6.1f}s] {msg}", flush=True)


async def handler(ws, path: str | None = None) -> None:
    req = getattr(ws, "request", None)
    hdrs = dict(req.headers) if req is not None else {}
    log(f"CONNECTED path={path or req.path} origin={hdrs.get('origin','-')} ua={(hdrs.get('user-agent') or '-')[:40]}")
    log(f"  headers: {json.dumps({k: v for k, v in hdrs.items() if k.lower() in ('host','origin','sec-websocket-protocol','user-agent')}, ensure_ascii=False)}")
    n = 0
    try:
        async for raw in ws:
            n += 1
            pretty = raw
            try:
                pretty = json.dumps(json.loads(raw), ensure_ascii=False)
            except Exception:  # noqa: BLE001
                pass
            log(f"  ← frame#{n} ({len(raw)}B): {pretty[:1200]}")
            if args.reply == "protocol" and n == 1:
                server_frame = {"method": "protocol", "params": {"protocolVersion": 3}}
                await ws.send(json.dumps(server_frame))
                log(f"  → 已回 protocol 帧：{json.dumps(server_frame)}")
    except Exception as exc:  # noqa: BLE001
        log(f"  !! {type(exc).__name__}: {exc}")
    finally:
        log(f"DISCONNECTED after {n} frame(s), code={getattr(ws,'close_code',None)} reason={getattr(ws,'close_reason','')}")


async def main() -> None:
    global args
    if serve is not None:
        async with serve(handler, "127.0.0.1", args.port) as server:
            log(f"listening ws://127.0.0.1:{args.port}/extension  (reply={args.reply}, {args.seconds}s)")
            await asyncio.wait_for(server.serve_forever(), timeout=args.seconds)
    else:
        async with websockets.serve(handler, "127.0.0.1", args.port):
            log(f"listening (legacy api) ws://127.0.0.1:{args.port}/extension ({args.seconds}s)")
            await asyncio.sleep(args.seconds)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=43017, help="扩展上次配对的端口（service.json 里是 43017）")
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--reply", choices=["none", "protocol"], default="none")
    args = ap.parse_args()
    try:
        asyncio.run(main())
    except (asyncio.TimeoutError, KeyboardInterrupt):
        pass
    finally:
        log("probe done")
