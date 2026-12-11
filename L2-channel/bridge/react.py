#!/usr/bin/env python3
"""Put a reaction marker on one message, so "who handled this" is visible.

Same marker convention as before: 👍 handled, 👀 seen-but-pending. `✅` is not a
valid Bot API reaction in this group (REACTION_INVALID); 👍/❤️/👌/👀 work.

Token handling is delegated to `config.token()` so this script has no second
token path (the old one read `.token` directly at :29, which is one more place to
patch when the token moves to a credential).
"""
from __future__ import annotations

import json
import sys

import config
import telegram
from telegram import ApiError, Transient


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: react.py <message_id> [emoji]", file=sys.stderr)
        return 2
    raw = sys.argv[1].strip()
    if not raw.isdigit():
        print(f"refusing: message_id must be digits, got {raw!r}", file=sys.stderr)
        return 2
    message_id = int(raw)
    emoji = sys.argv[2] if len(sys.argv) > 2 else config.MARKER_EMOJI
    if config.CHAT_ID is None:
        print("refusing: CHAT_ID not configured", file=sys.stderr)
        return 2
    try:
        result = telegram.set_reaction(config.token(), config.CHAT_ID, message_id, emoji)
    except ApiError as exc:
        print(json.dumps({"ok": False, "error_code": exc.error_code,
                          "description": exc.description}, ensure_ascii=False))
        return 1
    except Transient as exc:
        print(json.dumps({"ok": False, "error": "transport", "description": str(exc)},
                         ensure_ascii=False))
        return 3
    print(json.dumps({"ok": bool(result)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
