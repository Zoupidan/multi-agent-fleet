#!/usr/bin/env python3
"""Fleet protocol: talk to a Muse account in one line of JSON per operation.

Why this exists
---------------
Driving the account through screenshots and accessibility snapshots costs tokens
proportional to the page, not to the task. The same work fits in a request
envelope and a JSON reply: the transport (browser, DOM, a future HTTP endpoint)
stops mattering, and the caller only parses data.

Envelope
--------
    @@FLEET {"id":"r1","op":"exec","cmd":"whoami","timeout":20}

Reply (the only thing the caller needs to find in the answer):

    ```json
    {"id":"r1","ok":true,"data":{"stdout":"root\\n","code":0}}
    ```

Rules that keep it cheap
------------------------
* One operation per message. No "and also".
* The reply is a single fenced JSON block; prose is ignored by the parser.
* Unknown fields are rejected, so a typo fails loudly instead of silently
  doing the wrong thing.
* `op` is a closed set. Anything else is a protocol error, not a chat.

Ops
---
    ping                                   -> {"pong": true, "t": <int>}
    exec    cmd, workdir?, timeout?        -> {"stdout","stderr","code"}
    read    path, lines?                   -> {"text"}
    write   path, content                  -> {"bytes"}
    perms   which? = active|pending|history-> raw tool result
    hooks   which? = list|logs, id?        -> raw tool result
    probe   url                           -> {"status"}
"""
from __future__ import annotations

import json
import re
import time

PREFIX = "@@FLEET"
OPS = {"ping", "exec", "read", "write", "perms", "hooks", "probe"}
MAX_LINE = 20000

REQUIRED = {
    "ping": set(),
    "exec": {"cmd"},
    "read": {"path"},
    "write": {"path", "content"},
    "perms": set(),
    "hooks": set(),
    "probe": {"url"},
}
OPTIONAL = {
    "ping": set(),
    "exec": {"workdir", "timeout"},
    "read": {"lines"},
    "write": set(),
    "perms": {"which"},
    "hooks": {"which", "id"},
    "probe": set(),
}


class ProtocolError(ValueError):
    pass


def encode(op: str, **fields) -> str:
    if op not in OPS:
        raise ProtocolError(f"unknown op {op!r}; allowed: {sorted(OPS)}")
    missing = REQUIRED[op] - fields.keys()
    if missing:
        raise ProtocolError(f"{op} requires {sorted(missing)}")
    extra = fields.keys() - REQUIRED[op] - OPTIONAL[op]
    if extra:
        raise ProtocolError(f"{op} got unknown fields {sorted(extra)}")
    body = {"id": fields.pop("id", f"r{int(time.time() * 1000) % 1000000}"),
            "op": op, **fields}
    line = PREFIX + " " + json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    if len(line) > MAX_LINE:
        raise ProtocolError(f"request is {len(line)} chars; limit {MAX_LINE}")
    return line


_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def parse(text: str) -> dict:
    """Find the reply. Prefer a fenced JSON block; fall back to a bare object."""
    for match in _FENCE.finditer(text):
        try:
            obj = json.loads(match.group(1))
        except ValueError:
            continue
        if isinstance(obj, dict) and "ok" in obj:
            return obj
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and "ok" in obj:
                return obj
    raise ProtocolError("no reply object found")


def check(reply: dict, expect_id: str | None = None) -> dict:
    if not isinstance(reply, dict) or "ok" not in reply:
        raise ProtocolError("reply is not an object with 'ok'")
    if expect_id and reply.get("id") != expect_id:
        raise ProtocolError(f"reply id {reply.get('id')!r} != {expect_id!r}")
    if not reply["ok"] and "error" not in reply:
        raise ProtocolError("failed reply without 'error'")
    return reply


def data(reply: dict):
    check(reply)
    if not reply["ok"]:
        raise ProtocolError(str(reply.get("error")))
    return reply.get("data")
