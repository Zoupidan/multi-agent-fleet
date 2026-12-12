#!/usr/bin/env python3
"""Cell-side Telegram poll hook.

Why this shape
--------------
The cell has no crontab and no systemd user bus, but it does have
`hooks.add(..., poll_interval_secs=5)`. A hook script is executed by the
platform on that interval and may print a `HATCH_HOOK_RESULT:` line to decide
whether the agent should be woken. That is exactly the "dumb script polls,
agent is woken only when something real arrived" design, with no daemon.

Writes (inbox/quarantine/audit/offset) are ordinary files under
`~/workspace/tgbot/`, which the shell may write. Standing files are not touched.

Protocol
--------
    HATCH_HOOK_RESULT:{"decision":"silent","reason":"..."}
    HATCH_HOOK_RESULT:{"decision":"wake","reason":"...","payload":{...}}

Exit 0 always: a hook that exits non-zero is a hook the platform has to reason
about, and this script must never be the reason a run is retried.

Config (`~/workspace/tgbot/config.env`)
--------------------------------------
    CHAT_ID=-100...            required, hand-filled
    ALLOW_SENDERS=111,222      numeric ids allowed to command (owner + bots)
    TOKEN_FILE=./.token        optional, default next to this script
    MAX_WAKE=10                optional, messages carried in one wake
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request

HOME = os.path.expanduser("~")
BASE = os.environ.get("FLEET_HOME") or os.path.join(HOME, "workspace", "tgbot")
INBOX = os.path.join(BASE, "inbox.jsonl")
QUARANTINE = os.path.join(BASE, "quarantine.jsonl")
AUDIT = os.path.join(BASE, "audit.jsonl")
OFFSET = os.path.join(BASE, "offset.txt")
HEARTBEAT = os.path.join(BASE, "heartbeat.json")
CONFIG = os.path.join(BASE, "config.env")
API = "https://api.telegram.org"
GROUP_ANONYMOUS = 1087968824


def beat(offset, last_id, verdict):
    """Write a heartbeat on every run, including silent ones.

    A watchdog cannot tell 'no messages' from 'nothing running' without this;
    that is exactly the false negative the old systemctl+pgrep check had.
    """
    try:
        tmp = HEARTBEAT + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump({"ts": int(time.time()), "offset": offset,
                       "last_update_id": last_id, "verdict": verdict,
                       "pid": os.getpid()}, handle)
        os.replace(tmp, HEARTBEAT)
    except OSError:
        pass


def load_cfg(path):
    cfg = {}
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                cfg[key.strip()] = value.strip()
    except OSError:
        pass
    return cfg


def as_ids(raw):
    out = set()
    for chunk in (raw or "").replace(";", ",").split(","):
        chunk = chunk.strip()
        if chunk.lstrip("-").isdigit():
            out.add(int(chunk))
    return out


def emit(decision, reason, payload=None):
    body = {"decision": decision, "reason": reason}
    if payload is not None:
        body["payload"] = payload
    print("\nHATCH_HOOK_RESULT:" + json.dumps(body, ensure_ascii=False))
    sys.exit(0)


def log(msg):
    print("HATCH_HOOK_LOG:" + json.dumps({"message": msg}, ensure_ascii=False), file=sys.stderr)


def read_offset():
    try:
        with open(OFFSET, encoding="utf-8") as handle:
            return int(handle.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def write_offset(value):
    tmp = OFFSET + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(str(value))
    os.replace(tmp, OFFSET)


def append_jsonl(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(obj, ensure_ascii=False) + "\n")


def call(token, method, params, timeout=8):
    url = f"{API}/bot{token}/{method}?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def classify(rec, chat_id, allow):
    """Return (verdict, reason). Kept pure so it can be tested without network."""
    from_id = rec.get("from_id")
    if rec.get("chat_id") != chat_id:
        return "drop", "not_command_chat"
    if rec.get("chat_type") == "private":
        return "drop", "private_chat"
    if from_id is None:
        return "drop", "no_from_id"
    if from_id == GROUP_ANONYMOUS:
        return "drop", "anonymous_admin"
    if from_id in allow:
        return "accept", "allowed_sender"
    return "quarantine", "sender_not_allowlisted"


def self_test():
    chat = -1006000000000
    allow = {111, 222}
    cases = [
        ({"chat_id": chat, "chat_type": "supergroup", "from_id": 111}, "accept"),
        ({"chat_id": chat, "chat_type": "supergroup", "from_id": 222}, "accept"),
        ({"chat_id": -1007777, "chat_type": "supergroup", "from_id": 222}, "drop"),
        ({"chat_id": chat, "chat_type": "private", "from_id": 111}, "drop"),
        ({"chat_id": chat, "chat_type": "supergroup", "from_id": None}, "drop"),
        ({"chat_id": chat, "chat_type": "supergroup", "from_id": GROUP_ANONYMOUS}, "drop"),
        ({"chat_id": chat, "chat_type": "supergroup", "from_id": 999}, "quarantine"),
    ]
    failed = 0
    for rec, want in cases:
        got, reason = classify(rec, chat, allow)
        ok = got == want
        failed += 0 if ok else 1
        print(f"{'ok  ' if ok else 'FAIL'} want={want:<10} got={got:<10} reason={reason}")
    print(f"self-test: {len(cases) - failed}/{len(cases)} passed")
    return 0 if failed == 0 else 1


def main():
    if "--self-test" in sys.argv:
        return self_test()
    cfg = load_cfg(CONFIG)
    chat_raw = cfg.get("CHAT_ID", "")
    if not chat_raw.lstrip("-").isdigit() or int(chat_raw) >= 0:
        emit("silent", "config: CHAT_ID missing or not a negative group id")
    chat_id = int(chat_raw)

    allow = as_ids(cfg.get("ALLOW_SENDERS")) | as_ids(cfg.get("ALLOW_BOT_IDS"))
    if not allow:
        emit("silent", "config: ALLOW_SENDERS empty; refusing to accept anyone")

    token_path = cfg.get("TOKEN_FILE") or os.path.join(BASE, ".token")
    if not os.path.isabs(token_path):
        token_path = os.path.join(BASE, token_path)
    try:
        with open(token_path, encoding="utf-8") as handle:
            token = handle.read().strip()
    except OSError:
        emit("silent", "no token file; nothing to poll")
    if not token:
        emit("silent", "token file empty")

    offset = read_offset()
    try:
        data = call(token, "getUpdates", {"offset": offset, "timeout": 0, "limit": 100})
    except Exception as exc:  # noqa: BLE001 - a hook must never crash the scheduler
        emit("silent", f"transport error: {type(exc).__name__}")

    if not data.get("ok"):
        code = data.get("error_code")
        emit("silent", f"api error {code}: {str(data.get('description'))[:120]}")

    accepted, quarantined, dropped = [], 0, 0
    last_id = offset - 1
    for upd in data.get("result", []):
        uid = upd.get("update_id")
        if not isinstance(uid, int):
            continue
        last_id = uid
        msg = upd.get("message") or {}
        chat = msg.get("chat") or {}
        sender = msg.get("from") or {}
        rec = {
            "update_id": uid,
            "chat_id": chat.get("id"),
            "chat_type": chat.get("type"),
            "message_id": msg.get("message_id"),
            "from_id": sender.get("id"),
            "from_is_bot": sender.get("is_bot"),
            "text": msg.get("text"),
            "caption": msg.get("caption"),
            "reply_to_message_id": (msg.get("reply_to_message") or {}).get("message_id"),
            "date": msg.get("date"),
        }
        from_id = rec["from_id"]
        verdict, reason = classify(rec, chat_id, allow)
        if verdict == "accept":
            append_jsonl(INBOX, rec)
            accepted.append(rec)
        elif verdict == "quarantine":
            quarantined += 1
            append_jsonl(QUARANTINE, dict(rec, reason=reason))
        else:
            dropped += 1
            append_jsonl(AUDIT, {"kind": "drop", "reason": reason, "update_id": uid})

    if last_id >= offset:
        write_offset(last_id + 1)

    if not accepted:
        beat(last_id + 1 if last_id >= offset else offset, last_id,
             f"silent dropped={dropped} quarantined={quarantined}")
        emit("silent", f"no new allowed messages (dropped={dropped} quarantined={quarantined})")

    cap = int(cfg.get("MAX_WAKE", "10") or 10)
    payload = {
        "count": len(accepted),
        "truncated": len(accepted) > cap,
        "messages": accepted[-cap:],
        "quarantined": quarantined,
        "dropped": dropped,
        "offset_after": last_id + 1,
    }
    beat(last_id + 1, last_id, f"wake count={len(accepted)}")
    emit("wake", f"{len(accepted)} allowed message(s) in the command group", payload)


if __name__ == "__main__":
    sys.exit(main())
