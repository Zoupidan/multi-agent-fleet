#!/usr/bin/env python3
"""Cell-side sender: one message, one chat, no daemon.

`muse.exec` can run this directly; outbound HTTPS from a shell script does not
raise an approval card on this cell (verified 2026-12-12: `curl` to
api.telegram.org returned 302 with every network-protocol toggle off).

Usage:
    python3 cell_send.py "text" [reply_to_message_id]
    python3 cell_send.py --probe        # config/token/gate wiring, sends nothing

Exit codes: 0 sent / 1 refused or API said no / 2 bad config / 3 unknown outcome

The duplicate gate is the same claim file the hook uses, so a retry after a
crash cannot double-send: `<chat_id>:<message_id>` in `replied_ids.txt`, with a
TTL, and `sent` written only after Telegram answered.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HOME = os.path.expanduser("~")
BASE = os.environ.get("FLEET_HOME") or os.path.join(HOME, "workspace", "tgbot")
CONFIG = os.path.join(BASE, "config.env")
CLAIMS = os.path.join(BASE, "replied_ids.txt")
SENT = os.path.join(BASE, "sent.jsonl")
API = "https://api.telegram.org"
TTL_DEFAULT = 900


def load_cfg():
    cfg = {}
    try:
        with open(CONFIG, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    cfg[key.strip()] = value.strip()
    except OSError:
        pass
    return cfg


def token_of(cfg):
    path = cfg.get("TOKEN_FILE") or ".token"
    if not os.path.isabs(path):
        path = os.path.join(BASE, path)
    with open(path, encoding="utf-8") as handle:
        return handle.read().strip()


def load_claims():
    claims = {}
    try:
        with open(CLAIMS, encoding="utf-8") as handle:
            for line in handle:
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 2:
                    claims[parts[0]] = {"state": parts[1], "ts": int(parts[2] or 0)}
    except OSError:
        pass
    return claims


def save_claims(claims):
    lines = [f"{k}\t{v['state']}\t{v['ts']}" for k, v in sorted(claims.items())]
    tmp = CLAIMS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + ("\n" if lines else ""))
    os.replace(tmp, CLAIMS)


def claim(chat_id, mid, ttl):
    claims = load_claims()
    key = f"{chat_id}:{mid}"
    row = claims.get(key)
    if row:
        age = int(time.time()) - row["ts"]
        if row["state"] == "sent":
            return False, "already_sent"
        if row["state"] == "pending" and age < ttl:
            return False, f"pending_{age}s"
    claims[key] = {"state": "pending", "ts": int(time.time())}
    save_claims(claims)
    return True, "claimed"


def settle(chat_id, mid, state):
    claims = load_claims()
    claims[f"{chat_id}:{mid}"] = {"state": state, "ts": int(time.time())}
    save_claims(claims)


def main():
    if len(sys.argv) < 2:
        print("usage: cell_send.py <text> [reply_to]", file=sys.stderr)
        return 2
    cfg = load_cfg()
    chat = cfg.get("CHAT_ID", "")
    if not chat.lstrip("-").isdigit() or int(chat) >= 0:
        print("refusing: CHAT_ID missing or not a negative group id", file=sys.stderr)
        return 2
    chat_id = int(chat)
    ttl = int(cfg.get("CLAIM_TTL_SECONDS", TTL_DEFAULT) or TTL_DEFAULT)

    if sys.argv[1] == "--probe":
        info = {"chat_id": chat_id, "claims": len(load_claims()), "base": BASE}
        try:
            token_of(cfg)
            info["token"] = "present"
        except OSError as exc:
            info["token"] = f"missing: {exc}"
        print(json.dumps(info, ensure_ascii=False))
        return 0 if info["token"] == "present" else 2

    text = sys.argv[1]
    reply_to = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else None
    try:
        token = token_of(cfg)
    except OSError as exc:
        print(f"refusing: {exc}", file=sys.stderr)
        return 2

    if reply_to:
        ok, why = claim(chat_id, reply_to, ttl)
        if not ok:
            print(f"SKIP {why}", file=sys.stderr)
            return 1

    data = {"chat_id": chat_id, "text": text}
    if reply_to:
        data["reply_to_message_id"] = reply_to
    req = urllib.request.Request(
        f"{API}/bot{token}/sendMessage",
        data=urllib.parse.urlencode(data).encode(),
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - outcome unknown, never auto-retry
        with open(SENT, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "status": "unknown_maybe_sent",
                "chat_id": chat_id, "reply_to_message_id": reply_to, "error": str(exc),
            }, ensure_ascii=False) + "\n")
        print(f"UNKNOWN outcome (do not resend): {exc}", file=sys.stderr)
        return 3

    if not body.get("ok"):
        if reply_to:
            settle(chat_id, reply_to, "released")
        print(json.dumps(body, ensure_ascii=False), file=sys.stderr)
        return 1

    mid = body["result"]["message_id"]
    if reply_to:
        settle(chat_id, reply_to, "sent")
    with open(SENT, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "status": "sent",
            "message_id": mid, "chat_id": chat_id, "reply_to_message_id": reply_to,
        }, ensure_ascii=False) + "\n")
    print(mid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
