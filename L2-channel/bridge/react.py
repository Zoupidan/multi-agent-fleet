#!/usr/bin/env python3
"""Put a reaction marker on one message, so "who handled this" is visible.

Same marker convention as before: 👍 handled, 👀 seen-but-pending. `✅` (U+2705) is
not a valid Bot API reaction in this group (REACTION_INVALID); 👍/❤️/👌/👀 work.

Token handling
--------------
This script used to call `config.token()` and post `setMessageReaction` itself,
which made B1's claim ("only the broker process holds the token") false for
reactions: the token was readable in two processes, and the choke point -- one
fixed chat_id, no caller-chosen target -- did not cover reactions at all.

So the broker is now the primary path: `broker.available()` then `op react`, and
the broker applies the same `chat_id_is_not_negotiable` refusal as `send`.

The direct path survives only for an install that has no broker socket at all
(`send.py` keeps the same fallback for the same reason: a no-broker install must
still work). When it is taken, one line goes to stderr naming the fact, because a
silent fallback is exactly how the second token path grew back last time. If a
socket exists but does not answer, that is not "no broker" -- it is a broken
broker, and this script refuses rather than quietly becoming the token holder.

Exit codes (unchanged for callers that already branch on them)
    0  the reaction landed
    1  the API said no, or the broker refused (nothing landed)
    2  bad usage or bad config
    3  UNKNOWN -- transport failed, the reaction may or may not be there
"""
from __future__ import annotations

import json
import os
import sys

import broker
import config
import telegram
from telegram import ApiError, Transient

# Local refusals: the broker answers these before any HTTP call, so they mean
# "you asked wrong", which is exit 2 -- not "the API said no".
USAGE_ERRORS = frozenset({
    "bad_json", "line_too_long", "unknown_op", "bad_message_id", "empty_emoji",
    "emoji_too_long", "chat_id_is_not_negotiable", "empty_text", "too_long",
    "reply_to_must_be_int",
})


def _usage(problem: str) -> int:
    print(f"refusing: {problem}", file=sys.stderr)
    return 2


def _emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def _via_broker(message_id: int, emoji: str) -> int:
    try:
        broker.react(message_id, emoji)
    except broker.BrokerError as exc:
        payload = exc.payload
        error = payload.get("error", "broker_error")
        if error in USAGE_ERRORS:
            return _usage(f"broker refused: {error}")
        if error == "unknown_maybe_sent":
            _emit({"ok": False, "error": "transport",
                   "description": payload.get("description", "")})
            return 3
        # api_error and rate_limited both mean nothing landed.
        _emit({"ok": False, "error": error,
               "error_code": payload.get("error_code", 0),
               "description": payload.get("description", "")})
        return 1
    except OSError as exc:
        # The socket was reachable enough to look available and then failed
        # mid-call: the request may have been served. Never claim success.
        _emit({"ok": False, "error": "transport", "description": str(exc)})
        return 3
    _emit({"ok": True})
    return 0


def _via_direct(message_id: int, emoji: str) -> int:
    if config.CHAT_ID is None:
        return _usage("CHAT_ID not configured")
    try:
        token = config.token()
    except config.ConfigError as exc:
        return _usage(str(exc))
    # Printed only once the token is actually in hand: a warning emitted before
    # the read would claim something that did not happen.
    print("react: no broker socket; token read locally (boundary="
          f"{config.describe_boundary()})", file=sys.stderr)
    try:
        result = telegram.set_reaction(token, config.CHAT_ID, message_id, emoji)
    except ApiError as exc:
        _emit({"ok": False, "error_code": exc.error_code,
               "description": exc.description})
        return 1
    except Transient as exc:
        _emit({"ok": False, "error": "transport", "description": str(exc)})
        return 3
    _emit({"ok": bool(result)})
    return 0


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: react.py <message_id> [emoji]", file=sys.stderr)
        return 2
    raw = sys.argv[1].strip()
    if not raw.isdigit():
        return _usage(f"message_id must be digits, got {raw!r}")
    message_id = int(raw)
    if message_id <= 0:
        return _usage("message_id must be > 0")

    emoji = sys.argv[2] if len(sys.argv) > 2 else config.MARKER_EMOJI
    # Checked here as well as in the broker so a bad emoji is a usage error with
    # no token touched and no socket dialled -- `react.py 1 --help` must exit 2
    # on an install with no credentials at all.
    if not emoji or not emoji.strip():
        return _usage("emoji must not be empty")
    if len(emoji) > broker.MAX_EMOJI_CHARS:
        return _usage(f"emoji must be at most {broker.MAX_EMOJI_CHARS} characters, "
                      f"got {len(emoji)}")

    socket_path = broker.default_socket_path()
    if broker.available(socket_path):
        return _via_broker(message_id, emoji)
    if os.path.exists(socket_path):
        # Deliberate: a socket that exists and does not answer is a broken
        # broker, not a missing one. Falling back here would hand the token to a
        # second process precisely when the deployment is misconfigured.
        return _usage(f"broker socket {socket_path} exists but does not answer "
                      "(refusing to fall back to a local token)")
    return _via_direct(message_id, emoji)


if __name__ == "__main__":
    sys.exit(main())
