#!/usr/bin/env python3
"""Send a message to the command group as your bot and log it.

Usage: send.py "<text>" [reply_to_message_id]
Appends the sent message to sent.jsonl next to this script so there is a local
audit trail of what the bot said (inbound inbox.jsonl alone cannot show it).
Prints the Telegram message_id on success.
"""
import json
import sys
import time
import urllib.request
import urllib.parse

import os
import config

CHAT_ID = config.CHAT_ID
TOKEN_PATH = config.TOKEN_FILE
LOG_PATH = os.path.join(config.BASE, "sent.jsonl")


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: send.py <text> [reply_to_message_id]", file=sys.stderr)
        return 2
    text = sys.argv[1]
    reply_to = int(sys.argv[2]) if len(sys.argv) > 2 else None
    if reply_to:
        # Duplicate guard (2026-12-04: msg 199 and 201 both approved the same
        # submission because a stale gate claim outlived its sender). Never
        # send a second reply to a message that already has one in the log.
        try:
            with open(LOG_PATH, encoding="utf-8") as f:
                for line in f:
                    try:
                        if json.loads(line).get("reply_to_message_id") == reply_to:
                            print(f"SKIP already replied to {reply_to}", file=sys.stderr)
                            return 1
                    except json.JSONDecodeError:
                        continue
        except FileNotFoundError:
            pass
    token = open(TOKEN_PATH).read().strip()
    data = {"chat_id": CHAT_ID, "text": text}
    if reply_to:
        data["reply_to_message_id"] = reply_to
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    # ONE attempt only. Telegram sendMessage has no idempotency key: when
    # the connection drops after the request was sent (RemoteDisconnected),
    # the message usually DID land and only the response was lost — every
    # retry posts a duplicate (2026-12-04: one confirmation landed 5x,
    # group msgs 252-256). On a transport error, log an "unknown" record
    # (its reply_to still trips the duplicate guard) and exit 3 so the
    # caller knows the outcome is unknown and must not resend.
    req = urllib.request.Request(
        url, data=urllib.parse.urlencode(data).encode(), method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            out = json.load(resp)
    except Exception as e:  # noqa: BLE001 - outcome unknown, see above
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "message_id": None,
                "status": "unknown_maybe_sent",
                "chat_id": CHAT_ID,
                "reply_to_message_id": reply_to,
                "text": text,
                "error": str(e),
            }, ensure_ascii=False) + "\n")
        print(f"UNKNOWN outcome (may have been sent, do not resend): {e}",
              file=sys.stderr)
        return 3
    if not out.get("ok"):
        print(json.dumps(out), file=sys.stderr)
        return 1
    mid = out["result"]["message_id"]
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "message_id": mid,
            "chat_id": CHAT_ID,
            "reply_to_message_id": reply_to,
            "text": text,
        }, ensure_ascii=False) + "\n")
    print(mid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
