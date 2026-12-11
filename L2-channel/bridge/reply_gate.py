#!/usr/bin/env python3
"""Atomic claim gate for Telegram group replies.

Usage: reply_gate.py <message_id> [chat_id]
Claims are scoped per chat: the claim key is "<chat_id>:<message_id>",
because Telegram message_ids are only unique within a chat. chat_id
defaults to CHAT_ID from config.env.
Prints "ALLOW" the first time a key is claimed and records it under an
flock, so two woken agents can never both reply to the same message.
Prints "DENY ..." on any later claim.

History: before 2026-12-05 claims were stored as bare message_ids across
all chats, which collided (an old-group 477 blocked the supergroup's 477).
The legacy file is replied_ids.legacy-20261205.txt; the scoped file was
seeded from sent.jsonl's reply_to ids (supergroup replies only).
"""
import fcntl
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
LOCK_PATH = os.path.join(BASE, ".reply-gate.lock")
CLAIMED_PATH = os.path.join(BASE, "replied_ids.txt")
import config

DEFAULT_CHAT_ID = str(config.CHAT_ID)


def main() -> int:
    if len(sys.argv) not in (2, 3):
        print("DENY usage: reply_gate.py <message_id> [chat_id]")
        return 2
    mid = sys.argv[1].strip()
    chat_id = sys.argv[2].strip() if len(sys.argv) == 3 else DEFAULT_CHAT_ID
    if not mid.isdigit() or not chat_id.lstrip("-").isdigit():
        print("DENY bad message_id/chat_id")
        return 2
    key = f"{chat_id}:{mid}"
    with open(LOCK_PATH, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        claimed = set()
        if os.path.exists(CLAIMED_PATH):
            with open(CLAIMED_PATH) as f:
                claimed = set(f.read().split())
        if key in claimed:
            print("DENY already-replied")
            return 1
        with open(CLAIMED_PATH, "a") as f:
            f.write(key + "\n")
        print("ALLOW")
        return 0


if __name__ == "__main__":
    sys.exit(main())
