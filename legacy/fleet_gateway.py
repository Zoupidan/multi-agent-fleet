#!/usr/bin/env python3
"""Fleet gateway: one RPC surface for N Muse accounts, modelled on OpenClaw's
Gateway WS protocol (docs/gateway/protocol in openclaw/openclaw).

Why model it on that repo instead of inventing one
--------------------------------------------------
OpenClaw already solved the shape we need: a single control plane, clients that
declare a role and scopes at handshake, method families (`chat.send`,
`sessions.list`, approval families), and a strict request/reply frame. Copying
the shape means our tooling is recognisable, and the day a real WS transport is
available we change the transport, not the callers.

What is different here
----------------------
Muse has no WS gateway. The transport is therefore pluggable:

  local  in-process adapter (tests, CLI against a fake account)
  dom    emits one JavaScript expression per call; a browser executor runs it
         and returns the JSON. No screenshots, no accessibility dumps: the
         token cost is proportional to the reply, not to the page.

Frames
------
    req : {"v":1,"type":"req","id":"r1","account":"a1","method":"chat.send",
           "params":{"text":"hi"}}
    res : {"v":1,"type":"res","id":"r1","ok":true,"result":{...}}
          {"v":1,"type":"res","id":"r1","ok":false,
           "error":{"code":"SCOPE_DENIED","message":"...","details":{...}}}

Scopes (same vocabulary as OpenClaw)
    operator.read       chat.history, session.status, approvals.list
    operator.write      chat.send, fs.write, exec.run
    operator.approvals  approvals.resolve
"""
from __future__ import annotations

import argparse
import json
import sys

V = 1
READ = "operator.read"
WRITE = "operator.write"
APPROVALS = "operator.approvals"

# method -> (scope, required params, optional params)
METHODS = {
    "chat.send": (WRITE, {"text"}, {"timeout_ms"}),
    "chat.history": (READ, set(), {"limit"}),
    "session.status": (READ, set(), set()),
    "approvals.list": (READ, set(), {"which"}),
    "approvals.resolve": (APPROVALS, {"id", "decision"}, set()),
    "fs.read": (READ, {"path"}, {"lines"}),
    "fs.write": (WRITE, {"path", "content"}, set()),
    "exec.run": (WRITE, {"cmd"}, {"cwd", "timeout"}),
}

ERR = {
    "BAD_FRAME": 400,
    "UNKNOWN_METHOD": 404,
    "BAD_PARAMS": 422,
    "SCOPE_DENIED": 403,
    "ACCOUNT_UNKNOWN": 404,
    "UNSUPPORTED": 501,
    "TRANSPORT": 502,
}


class ProtocolError(Exception):
    def __init__(self, code: str, message: str, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def reply(self, frame_id):
        return {
            "v": V, "type": "res", "id": frame_id, "ok": False,
            "error": {"code": self.code, "message": self.message, "details": self.details},
        }


def ok(frame_id, result):
    return {"v": V, "type": "res", "id": frame_id, "ok": True, "result": result}


def validate(frame: dict) -> None:
    if not isinstance(frame, dict):
        raise ProtocolError("BAD_FRAME", "frame must be an object")
    if frame.get("type") != "req":
        raise ProtocolError("BAD_FRAME", "type must be 'req'")
    if not isinstance(frame.get("id"), str) or not frame["id"]:
        raise ProtocolError("BAD_FRAME", "id must be a non-empty string")
    method = frame.get("method")
    if method not in METHODS:
        raise ProtocolError("UNKNOWN_METHOD", f"unknown method {method!r}",
                            {"known": sorted(METHODS)})
    scope, required, optional = METHODS[method]
    params = frame.get("params", {})
    if not isinstance(params, dict):
        raise ProtocolError("BAD_PARAMS", "params must be an object")
    missing = required - params.keys()
    if missing:
        raise ProtocolError("BAD_PARAMS", f"{method} requires {sorted(missing)}")
    extra = params.keys() - required - optional
    if extra:
        raise ProtocolError("BAD_PARAMS", f"{method} got unknown params {sorted(extra)}")


class LocalAdapter:
    """Deterministic adapter for tests and offline CLI use."""

    def __init__(self, replies=None):
        self.replies = list(replies or [])
        self.calls = []

    def call(self, method: str, params: dict):
        self.calls.append((method, dict(params)))
        if method == "chat.send":
            return {"sent": True, "text": params["text"]}
        if method == "chat.history":
            return {"messages": self.replies[-int(params.get("limit", 10)):]}
        if method == "session.status":
            return {"alive": True}
        if method == "approvals.list":
            return {"pending": [], "remaining_count": 0}
        if method == "exec.run":
            return {"stdout": "", "stderr": "", "code": 0}
        if method == "fs.write":
            return {"bytes": len(params["content"])}
        if method == "fs.read":
            return {"text": ""}
        raise ProtocolError("UNSUPPORTED", f"{method} not implemented by LocalAdapter")


class DomAdapter:
    """Emits one JS expression; the browser executor returns the JSON string.

    The mapping is deliberately thin: the JS lives in tools/muse_rpc.js and the
    envelope is ours. Values are JSON-encoded so quotes survive.
    """

    def call(self, method: str, params: dict):
        fn = {
            "chat.send": "send",
            "chat.history": "last",
            "session.status": "ready",
            "approvals.list": "approvals",
            "fs.write": "write",
            "fs.read": "read",
            "exec.run": "exec",
        }.get(method)
        if fn is None:
            raise ProtocolError("UNSUPPORTED", f"{method} has no DOM mapping")
        args = {
            "chat.send": [params["text"]],
            "chat.history": [],
            "session.status": [],
            "approvals.list": [params.get("which", "pending")],
            "fs.write": [params["path"], params["content"]],
            "fs.read": [params["path"]],
            "exec.run": [params["cmd"]],
        }[method]
        argv = ", ".join(json.dumps(a, ensure_ascii=False) for a in args)
        return {"js": f"await window.__fleet.{fn}({argv})"}

    def js_for(self, method: str, params: dict) -> str:
        return self.call(method, params)["js"]


class Gateway:
    def __init__(self, accounts: dict[str, dict]):
        # account -> {"adapter": adapter, "scopes": set[str], "enabled": bool}
        self.accounts = accounts

    def handle(self, frame: dict) -> dict:
        frame_id = frame.get("id") if isinstance(frame, dict) else None
        try:
            validate(frame)
            account = frame.get("account")
            entry = self.accounts.get(account)
            if not entry:
                raise ProtocolError("ACCOUNT_UNKNOWN", f"no such account {account!r}",
                                    {"known": sorted(self.accounts)})
            if not entry.get("enabled", True):
                raise ProtocolError("ACCOUNT_UNKNOWN", f"account {account!r} disabled")
            scope = METHODS[frame["method"]][0]
            if scope not in entry.get("scopes", set()):
                raise ProtocolError("SCOPE_DENIED", f"{frame['method']} needs {scope}",
                                    {"granted": sorted(entry.get("scopes", set()))})
            result = entry["adapter"].call(frame["method"], frame.get("params", {}))
            return ok(frame["id"], result)
        except ProtocolError as exc:
            return exc.reply(frame_id)
        except Exception as exc:  # noqa: BLE001 - never kill the loop
            return ProtocolError("TRANSPORT", f"{type(exc).__name__}: {exc}").reply(frame_id)

    def serve(self, stdin=sys.stdin, stdout=sys.stdout) -> None:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                frame = json.loads(line)
            except ValueError:
                reply = ProtocolError("BAD_FRAME", "not JSON").reply(None)
            else:
                reply = self.handle(frame)
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()


def main() -> int:
    parser = argparse.ArgumentParser(prog="fleet_gateway")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_call = sub.add_parser("call")
    p_call.add_argument("--account", required=True)
    p_call.add_argument("--method", required=True)
    p_call.add_argument("--params", default="{}")

    p_js = sub.add_parser("js")
    p_js.add_argument("--method", required=True)
    p_js.add_argument("--params", default="{}")

    sub.add_parser("methods")

    args = parser.parse_args()

    if args.cmd == "methods":
        print(json.dumps({m: {"scope": s[0], "required": sorted(s[1]), "optional": sorted(s[2])}
                          for m, s in METHODS.items()}, ensure_ascii=False, indent=1))
        return 0

    if args.cmd == "js":
        print(DomAdapter().js_for(args.method, json.loads(args.params)))
        return 0

    frame = {"v": V, "type": "req", "id": "cli-1", "account": args.account,
             "method": args.method, "params": json.loads(args.params)}
    gw = Gateway({args.account: {"adapter": LocalAdapter(), "scopes": {READ, WRITE, APPROVALS}}})
    reply = gw.handle(frame)
    print(json.dumps(reply, ensure_ascii=False, indent=1))
    return 0 if reply["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
