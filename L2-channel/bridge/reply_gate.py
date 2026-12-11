#!/usr/bin/env python3
"""Reply gate: claim -> send -> settle, with TTL and crash recovery.

What was wrong
--------------
`reply_gate.py:48-50` appended the key and THEN the caller sent. If the send
failed (exit 3 = outcome unknown), the key stayed claimed forever -> that
message could never be answered again. The "one message never answered" failure
has this shape.

`send.py:33-43` read `sent.jsonl` and then appended to it with no lock, so two
processes could both pass the duplicate check (TOCTOU) -> duplicate replies,
which is exactly what the gate was supposed to prevent.

State machine
-------------
    (absent) --claim--> pending(ts) --send ok-->  sent(ts, meta)
                       |  --send failed-->      released
                       --ttl expired-->         reclaimable

`pending` claims older than CLAIM_TTL_SECONDS are abandoned, not trusted. A
reclaim is audited as `claim` with `why=pending_expired_*s` so a real duplicate
can be traced to its cause.

File format stays line-oriented (`chat_id:message_id<TAB>state<TAB>ts<TAB>meta`)
so `grep` still works during an incident; a torn final line is ignored. Legacy
bare `chat:mid` lines are read as permanent `sent` claims so history cannot be
re-answered.

All mutations happen under one flock on `.reply-gate.lock`.
"""
from __future__ import annotations

import argparse
import os
import sys
import time

import config
import statefile
from fleetlock import LockTimeout, locked

PENDING = "pending"
SENT = "sent"
RELEASED = "released"


def _key(chat_id, mid) -> str:
    return f"{chat_id}:{mid}"


def load_claims(path: str | None = None) -> dict[str, dict]:
    path = path or config.CLAIM_FILE
    claims: dict[str, dict] = {}
    for line in statefile.read_text(path).splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            legacy = parts[0].strip()
            if legacy and ":" in legacy:
                claims[legacy] = {"state": SENT, "ts": 0, "meta": "legacy"}
            continue
        state = parts[1].strip()
        if state not in (PENDING, SENT, RELEASED):
            # A torn or hand-edited line. Do not guess a state: dropping the row
            # would allow a duplicate reply, so it is treated as a permanent
            # `sent` claim instead -- the safe direction.
            claims[parts[0]] = {"state": SENT, "ts": 0, "meta": "corrupt_line"}
            continue
        claims[parts[0]] = {
            "state": state,
            "ts": int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0,
            "meta": parts[3] if len(parts) > 3 else "",
        }
    return claims


def save_claims(claims: dict[str, dict], path: str | None = None) -> None:
    path = path or config.CLAIM_FILE
    lines = []
    for key in sorted(claims):
        row = claims[key]
        lines.append(f"{key}\t{row['state']}\t{row['ts']}\t{row.get('meta', '')}")
    statefile.atomic_write_text(path, "\n".join(lines) + ("\n" if lines else ""))


def status(key: str, claims: dict, ttl: int, now: int) -> tuple[str, str]:
    row = claims.get(key)
    if not row:
        return "free", "absent"
    state = row["state"]
    if state == SENT:
        return "taken", "already_sent"
    if state == PENDING:
        age = now - int(row.get("ts") or 0)
        # ttl <= 0 means "no expiry" and reintroduces B4 verbatim; config.py
        # refuses that value, and this branch only guards a hand-edited file.
        if ttl > 0 and age >= ttl:
            return "free", f"pending_expired_{age}s"
        return "taken", f"pending_{age}s"
    if state == RELEASED:
        return "free", "released"
    return "taken", f"unknown_state_{state}"


def claim(chat_id: str, mid: str, ttl: int) -> int:
    key = _key(chat_id, mid)
    try:
        with locked(config.CLAIM_LOCK, timeout=config.SEND_LOCK_TIMEOUT):
            claims = load_claims()
            now = int(time.time())
            verdict, why = status(key, claims, ttl, now)
            if verdict == "taken":
                print(f"DENY {why}")
                return 1
            claims[key] = {"state": PENDING, "ts": now, "meta": str(os.getpid())}
            save_claims(claims)
            statefile.append_jsonl(config.AUDIT, {
                "ts": now, "kind": "claim", "key": key, "why": why, "pid": os.getpid(),
            }, fsync=False)
            print("ALLOW")
            # The *reason* goes to stderr so stdout stays a single token that
            # shell callers can compare exactly.
            print(f"why {why}", file=sys.stderr)
            return 0
    except LockTimeout as exc:
        print(f"DENY lock_timeout {exc}")
        return 2


def settle(chat_id: str, mid: str, state: str, meta: str = "") -> int:
    if state not in (SENT, RELEASED):
        print(f"DENY bad state {state}")
        return 2
    key = _key(chat_id, mid)
    try:
        with locked(config.CLAIM_LOCK, timeout=config.SEND_LOCK_TIMEOUT):
            claims = load_claims()
            claims[key] = {"state": state, "ts": int(time.time()), "meta": meta}
            save_claims(claims)
            statefile.append_jsonl(config.AUDIT, {
                "ts": int(time.time()), "kind": f"settle_{state}", "key": key, "meta": meta,
            }, fsync=False)
            print("OK")
            return 0
    except LockTimeout as exc:
        print(f"DENY lock_timeout {exc}")
        return 2


def gc(ttl: int, dry: bool) -> int:
    try:
        with locked(config.CLAIM_LOCK, timeout=config.SEND_LOCK_TIMEOUT):
            claims = load_claims()
            keep, released = {}, []
            for key, row in claims.items():
                if row["state"] == RELEASED:
                    released.append(key)
                    continue
                keep[key] = row
            if not dry and released:
                save_claims(keep)
            print(f"released_rows={len(released)} kept={len(keep)} dry={dry} ttl={ttl}")
            return 0
    except LockTimeout as exc:
        print(f"DENY lock_timeout {exc}")
        return 2


def main() -> int:
    parser = argparse.ArgumentParser(prog="reply_gate")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_claim = sub.add_parser("claim")
    p_claim.add_argument("message_id")
    p_claim.add_argument("chat_id", nargs="?", default=None)

    p_settle = sub.add_parser("settle")
    p_settle.add_argument("message_id")
    p_settle.add_argument("state", choices=[SENT, RELEASED])
    p_settle.add_argument("--chat-id", default=None)
    p_settle.add_argument("--meta", default="")

    p_gc = sub.add_parser("gc")
    p_gc.add_argument("--ttl", type=int, default=config.CLAIM_TTL_SECONDS)
    p_gc.add_argument("--dry", action="store_true")

    # Back-compat: `reply_gate.py <mid> [chat]` behaves like `claim`, so any
    # existing prompt that calls the old form keeps working.
    if len(sys.argv) >= 2 and sys.argv[1] not in ("claim", "settle", "gc", "-h", "--help"):
        sys.argv.insert(1, "claim")

    args = parser.parse_args()
    chat = getattr(args, "chat_id", None) or config.CHAT_ID
    if chat is None:
        print("DENY no chat_id (config CHAT_ID missing)")
        return 2
    chat = str(chat)

    if args.cmd == "claim":
        mid = args.message_id.strip()
        if not mid.isdigit() or not chat.lstrip("-").isdigit():
            print("DENY bad message_id/chat_id")
            return 2
        return claim(chat, mid, config.CLAIM_TTL_SECONDS)
    if args.cmd == "settle":
        return settle(chat, args.message_id.strip(), args.state, args.meta)
    return gc(args.ttl, args.dry)


if __name__ == "__main__":
    sys.exit(main())
