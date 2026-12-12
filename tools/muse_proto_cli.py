#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Muse 协议层 CLI 入口（补在 muse_proto.py 末尾）。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from muse_proto import METHODS_FILE, Gateway, MuseAuth  # noqa: E402


def load_methods() -> dict[str, dict]:
    if not METHODS_FILE.exists():
        return {}
    return {m["method"]: m for m in json.loads(METHODS_FILE.read_text(encoding="utf-8"))}


async def run(args) -> int:
    auth = MuseAuth()
    if args.cmd == "status":
        gw = auth.bootstrap(force=True)
        print(json.dumps({
            "vmName": gw.get("vmName"),
            "gatewayUrl": gw.get("gatewayUrl"),
            "viewerId": gw.get("viewerId"),
            "token_chars": len(gw.get("authToken", "")),
            "cookie_count": len(auth.data["cookies"]),
        }, ensure_ascii=False, indent=2))
        return 0

    g = Gateway(auth)
    await g.connect()
    try:
        if args.cmd == "identity":
            r = await g.request("daemon", "GET", "/identity")
        elif args.cmd == "settings":
            r = await g.request("sentinel", "GET", "/permissions/settings")
        elif args.cmd == "inventory":
            r = await g.request("daemon", "GET", "/permissions/inventory")
        elif args.cmd == "approvals":
            r = await g.request("sentinel", "GET", "/approvals")
        elif args.cmd == "model":
            r = await g.request("daemon", "GET", "/model")
        elif args.cmd == "raw":
            body = args.body.encode() if args.body else b""
            r = await g.request(args.service, args.verb, args.path, body=body)
        else:  # call
            m = load_methods().get(args.method)
            if not m:
                print(f"unknown method {args.method}", file=sys.stderr)
                return 2
            body = b""
            if args.params_file:
                body = Path(args.params_file).read_bytes()
            elif args.params:
                body = args.params.encode()
            r = await g.request(m.get("service") or "daemon",
                                m.get("httpMethod", "GET"), m.get("path", "/"),
                                body=body)
        out = {
            "status": r.get("status"),
            "timeout": r.get("timeout", False),
            "body_len": len(r.get("body", b"")),
        }
        print(json.dumps(out, ensure_ascii=False))
        text = r.get("body", b"").decode("utf-8", "replace")
        print(text[:4000])
        return 0
    finally:
        await g.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("identity")
    sub.add_parser("settings")
    sub.add_parser("inventory")
    sub.add_parser("approvals")
    sub.add_parser("model")
    p_call = sub.add_parser("call")
    p_call.add_argument("--method", required=True)
    p_call.add_argument("--params")
    p_call.add_argument("--params-file")
    p_raw = sub.add_parser("raw")
    p_raw.add_argument("--service", default="daemon")
    p_raw.add_argument("--verb", default="GET")
    p_raw.add_argument("--path", required=True)
    p_raw.add_argument("--body")
    args = ap.parse_args(argv)
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
