#!/usr/bin/env python3
"""Set an emoji reaction on a message in the command group.

Usage: python3 react.py <message_id> [emoji]
Default emoji: 👍 (handled). Use 👀 for seen-but-pending.
Note: ✅ is NOT a valid Bot API reaction in this group (REACTION_INVALID);
👍/❤️/👌/👀 all work.
Reads the bot token from the configured token file (0600), never prints it.
Group chat_id comes from config.env.

Handled messages must be perceptible in the group: every processed message
gets a marker reaction, so nobody has to guess what was read/answered.
"""
import json
import sys
import urllib.request

import config

CHAT_ID = config.CHAT_ID


def main():
    if len(sys.argv) < 2:
        print("usage: react.py <message_id> [emoji]", file=sys.stderr)
        sys.exit(2)
    message_id = int(sys.argv[1])
    emoji = sys.argv[2] if len(sys.argv) > 2 else config.MARKER_EMOJI
    token = open(config.TOKEN_FILE).read().strip()
    payload = json.dumps({
        "chat_id": CHAT_ID,
        "message_id": message_id,
        "reaction": [{"type": "emoji", "emoji": emoji}],
    }).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/setMessageReaction",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        print(json.loads(resp.read().decode()).get("ok"))


if __name__ == "__main__":
    main()
