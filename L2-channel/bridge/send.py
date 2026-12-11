#!/usr/bin/env python3
"""Send one message, exactly once, through the gate.

Usage
-----
    send.py "<text>" [reply_to_message_id]
    send.py --probe                 # check config/token/gate wiring, send nothing

Exit codes (unchanged for callers that already branch on them)
    0  sent, message_id printed on stdout
    1  refused: duplicate / refused by gate / API said no
    2  bad usage or bad config
    3  UNKNOWN -- the request may have landed; do NOT resend

What changed vs 0a1db5f
-----------------------
B4 claim now happens in `reply_gate.py` with a state machine; after the send we
   either `settle sent` (ok) or `settle released` (definite API refusal) or we
   leave the claim pending with the TTL as the recovery path (unknown outcome).
   Previously a single failure left a permanent DENY.
B5 the duplicate check and the append to `sent.jsonl` happen under the same
   lock, and the HTTP call is serialised by a second lock. Two concurrent
   callers can no longer both pass the check.
"""
from __future__ import annotations

import json
import os
import sys
import time

import config
import broker
import reply_gate
import statefile
import telegram
from fleetlock import LockTimeout, locked
from telegram import ApiError, Transient


def _sender(token_available: bool):
    """Prefer the broker; fall back to holding the token ourselves.

    The fallback is not a secret-keeping measure -- it is the same-uid case, which
    `doctor` reports as `boundary=none`. It exists so a no-broker install still
    works; the hardened deployment uses the broker and never loads the token here.
    """
    import broker
    if broker.available():
        def via_broker(text, reply_to):
            return broker.send(text, reply_to)
        return via_broker, "broker"
    if not token_available:
        raise config.ConfigError("no broker and no token")
    def direct(text, reply_to):
        result = telegram.send_message(config.token(), config.CHAT_ID, text, reply_to)
        return result.get("message_id") if isinstance(result, dict) else None
    return direct, "direct"


def _log_sent(rec: dict) -> None:
    statefile.append_jsonl(config.SENT, rec)


def probe() -> int:
    info = {
        "chat_id": config.CHAT_ID,
        "token_boundary": config.describe_boundary(),
        "claim_file": config.CLAIM_FILE,
        "sent_file": config.SENT,
    }
    try:
        config.token()
    except config.ConfigError as exc:
        info["token_error"] = str(exc)
        print(json.dumps(info, ensure_ascii=False))
        return 2
    claims = reply_gate.load_claims()
    info["claims"] = len(claims)
    info["inbox_exists"] = os.path.exists(config.INBOX)
    print(json.dumps(info, ensure_ascii=False))
    return 0


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "--probe":
        return probe()
    if len(sys.argv) < 2:
        print("usage: send.py <text> [reply_to_message_id]", file=sys.stderr)
        return 2
    text = sys.argv[1]
    reply_to = None
    if len(sys.argv) > 2:
        raw = sys.argv[2].strip()
        if not raw.isdigit():
            print(f"refusing: reply_to must be digits, got {raw!r}", file=sys.stderr)
            return 2
        reply_to = int(raw)

    if config.CHAT_ID is None:
        print("refusing: CHAT_ID not configured", file=sys.stderr)
        return 2

    try:
        direct, mode = _sender(token_available=True)
    except config.ConfigError as exc:
        print(f"refusing: {exc}", file=sys.stderr)
        return 2
    if mode == "direct":
        try:
            config.token()
        except config.ConfigError as exc:
            print(f"refusing: {exc}", file=sys.stderr)
            return 2

    chat_id = str(config.CHAT_ID)

    if reply_to is not None:
        # Claim first, under the gate lock. A DENY here is authoritative.
        rc = reply_gate.claim(chat_id, str(reply_to), config.CLAIM_TTL_SECONDS)
        if rc != 0:
            print(f"SKIP already claimed for {reply_to}", file=sys.stderr)
            return 1

    try:
        with locked(config.SEND_LOCK, timeout=config.SEND_LOCK_TIMEOUT):
            mid = direct(text, reply_to)
    except LockTimeout as exc:
        # Never sent; release so the next attempt is not blocked by our timeout.
        if reply_to is not None:
            reply_gate.settle(chat_id, str(reply_to), reply_gate.RELEASED, "lock_timeout")
        print(f"refusing: send lock timeout {exc}", file=sys.stderr)
        return 1
    except Transient as exc:
        return _unknown(exc, text, reply_to)
    except ApiError as exc:
        return _api_refusal(exc.error_code, exc.description, text, reply_to)
    except broker.BrokerError as exc:
        payload = exc.payload
        if payload.get("error") == "unknown_maybe_sent":
            return _unknown(payload.get("description", ""), text, reply_to)
        return _api_refusal(payload.get("error_code") or 0,
                            payload.get("error", "broker_error"), text, reply_to)

    _log_sent({
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "message_id": mid,
        "status": "sent",
        "chat_id": config.CHAT_ID,
        "reply_to_message_id": reply_to,
        "text": text,
    })
    if reply_to is not None:
        reply_gate.settle(chat_id, str(reply_to), reply_gate.SENT, str(mid))
    print(mid)
    return 0


def _unknown(exc, text: str, reply_to: int | None) -> int:
    """Outcome unknown: the request may have reached Telegram.

    B4: leave the claim *pending* so the TTL is the recovery path, and never
    resend automatically -- resending is what produced five copies of one
    confirmation on 2026-12-04.
    """
    _log_sent({
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "message_id": None,
        "status": "unknown_maybe_sent",
        "chat_id": config.CHAT_ID,
        "reply_to_message_id": reply_to,
        "text": text,
        "error": str(exc),
    })
    print(f"UNKNOWN outcome (may have been sent, do not resend): {exc}", file=sys.stderr)
    return 3


def _api_refusal(error_code: int, description: str, text: str,
                 reply_to: int | None) -> int:
    """Definite refusal: nothing landed, so the key is free again."""
    if reply_to is not None:
        reply_gate.settle(str(config.CHAT_ID), str(reply_to), reply_gate.RELEASED,
                          f"api_{error_code}")
    _log_sent({
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "message_id": None,
        "status": "api_error",
        "error_code": error_code,
        "chat_id": config.CHAT_ID,
        "reply_to_message_id": reply_to,
        "text": text,
        "error": description,
    })
    print(json.dumps({"ok": False, "error_code": error_code,
                      "description": description}, ensure_ascii=False),
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
