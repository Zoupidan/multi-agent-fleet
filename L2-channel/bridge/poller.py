#!/usr/bin/env python3
"""Long-poll listener. Writes only what the policy accepts.

Fixes vs 0a1db5f
----------------
B2  every update is classified *before* it can touch a file. The old code wrote
    whatever arrived (`inbox.jsonl` held 136 lines from a retired group and one
    from GroupAnonymousBot) and left the whitelist to a shell hook that only
    compared `chat_id`.
B6  the offset advances only after the update is durably in `inbox.jsonl`.
B7  401 stops the process (a dead token must be visible to the watchdog), 429
    sleeps exactly `retry_after`, 409 calls `deleteWebhook` once. Only genuine
    transport errors back off. A heartbeat file is touched after every
    successful poll so liveness has something to read that is not `pgrep`.
"""
from __future__ import annotations

import os
import signal
import sys
import time

import config
import policy as policy_mod
import statefile
import telegram
from telegram import RateLimited, Transient, Unauthorized, WebhookConflict

LOG = os.path.join(config.BASE, "poller.log")
MAX_LOG_BYTES = 1_000_000
RUN = True


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n"
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > MAX_LOG_BYTES:
            os.replace(LOG, LOG + ".1")
    except OSError:
        pass
    try:
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass


def load_offset() -> int:
    raw = statefile.read_text(config.OFFSET_FILE).strip()
    try:
        return int(raw)
    except ValueError:
        return 0


def save_offset(value: int) -> None:
    statefile.atomic_write_text(config.OFFSET_FILE, f"{value}\n")


def record(update: dict) -> dict:
    msg = update.get("message") or {}
    chat = msg.get("chat") or {}
    sender = msg.get("from") or {}
    rec = {
        "update_id": update.get("update_id"),
        "chat_id": chat.get("id"),
        "chat_type": chat.get("type"),
        "chat_title": chat.get("title"),
        "message_id": msg.get("message_id"),
        "from_id": sender.get("id"),
        "from_name": sender.get("first_name"),
        "from_username": sender.get("username"),
        "from_is_bot": sender.get("is_bot"),
        "text": msg.get("text"),
        "caption": msg.get("caption"),
        "reply_to_message_id": (msg.get("reply_to_message") or {}).get("message_id"),
        "date": msg.get("date"),
    }
    # Media: keep the handle so attachments stay retrievable. 2026-12-04 lost
    # two file messages (snapshot + keypair) because text was null and no
    # file_id was recorded.
    for kind in ("document", "photo", "video", "audio", "voice",
                 "video_note", "animation", "sticker"):
        media = msg.get(kind)
        if not media:
            continue
        if isinstance(media, list):
            media = media[-1]
        rec["media_kind"] = kind
        rec["media_file_id"] = media.get("file_id")
        rec["media_file_unique_id"] = media.get("file_unique_id")
        rec["media_file_name"] = media.get("file_name")
        rec["media_mime_type"] = media.get("mime_type")
        rec["media_file_size"] = media.get("file_size")
        break
    return rec


def audit(kind: str, reason: str, rec: dict) -> None:
    statefile.append_jsonl(config.AUDIT, {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "kind": kind,
        "reason": reason,
        "update_id": rec.get("update_id"),
        "chat_id": rec.get("chat_id"),
        "from_id": rec.get("from_id"),
        "from_is_bot": rec.get("from_is_bot"),
    }, fsync=False)


def quarantine(reason: str, rec: dict) -> None:
    statefile.append_jsonl(config.QUARANTINE, {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "reason": reason,
        **rec,
    })
    audit("quarantine", reason, rec)


def touch_heartbeat(offset: int, last_update_id: int | None) -> None:
    statefile.atomic_write_json(config.HEARTBEAT_FILE, {
        "ts": int(time.time()),
        "offset": offset,
        "last_update_id": last_update_id,
        "pid": os.getpid(),
    }, mode=0o644)


def record_exit(code: int, reason: str) -> None:
    """Leave a death certificate the watchdog can read without systemd.

    `systemctl show --property=ExecMainStatus` only exists on the systemd path.
    On the nohup fallback a fatal 401/404 would look like an ordinary crash and be
    restarted forever -- the 511-restarts noise this fix is supposed to remove.
    """
    statefile.atomic_write_json(os.path.join(config.STATE_DIR, "poller.exit.json"), {
        "ts": int(time.time()),
        "code": code,
        "reason": reason,
        "pid": os.getpid(),
    }, mode=0o644)


def handle(updates: list[dict], pol: policy_mod.Policy) -> int:
    """Persist accepted updates, then advance the offset past everything seen.

    Order matters: append to inbox first, then bump offset. A crash between the
    two re-delivers the same update (duplicate, harmless: the reply gate is
    idempotent per chat:message). A crash the other way round would lose it,
    which is the B6 failure that cost 23 messages on 2026-11-26.
    """
    offset = load_offset()
    last_id = None
    for update in updates:
        uid = update.get("update_id")
        if not isinstance(uid, int):
            continue
        rec = record(update)
        verdict, reason = pol.classify(rec)
        if verdict == policy_mod.ACCEPT:
            statefile.append_jsonl(config.INBOX, rec)
            last_id = uid
        elif verdict == policy_mod.QUARANTINE:
            quarantine(reason, rec)
        else:
            audit("drop", reason, rec)
        offset = uid + 1
        save_offset(offset)
    touch_heartbeat(offset, last_id)
    return offset


def trim_quarantine() -> None:
    try:
        if not os.path.exists(config.QUARANTINE):
            return
        with open(config.QUARANTINE, "rb") as handle:
            lines = handle.read().split(b"\n")
        keep = [ln for ln in lines if ln.strip()][-config.QUARANTINE_MAX_LINES:]
        statefile.atomic_write(config.QUARANTINE, b"\n".join(keep) + b"\n", mode=0o600)
    except OSError as exc:
        log(f"quarantine trim skipped: {exc!r}")


def main() -> int:
    cfg = policy_mod.read_env(config.ENV_FILE)
    if config.CHAT_ID is not None:
        cfg.setdefault("CHAT_ID", str(config.CHAT_ID))
    for key, value in (("OWNER_ID", config.OWNER_ID),
                       ("ALLOW_SENDERS", config.ALLOW_SENDERS),
                       ("ALLOW_BOT_IDS", config.ALLOW_BOT_IDS)):
        if value:
            cfg.setdefault(key, value)

    pol = policy_mod.Policy(cfg)
    try:
        pol.validate()
    except policy_mod.ConfigError as exc:
        log(f"REFUSING TO START: {exc}")
        print(f"poller: refusing to start: {exc}", file=sys.stderr)
        return 2
    log(f"policy: {pol.as_dict()}")

    token = config.token()
    log(f"token boundary: {config.describe_boundary()}")
    offset = load_offset()
    log(f"poller started pid={os.getpid()} offset={offset}")
    backoff = 2.0
    webhook_cleared = False
    # A successful start clears any previous death certificate, otherwise the
    # watchdog would keep reading an old 401 after the token was fixed.
    try:
        os.remove(os.path.join(config.STATE_DIR, "poller.exit.json"))
    except OSError:
        pass

    while RUN:
        try:
            updates = telegram.get_updates(token, offset, timeout=50,
                                           allowed_updates=["message"])
            backoff = 2.0
            offset = handle(updates or [], pol)
            trim_quarantine()
        except Unauthorized as exc:
            log(f"FATAL unauthorized: {exc} -- token is dead, stopping so liveness reports it")
            print(f"poller: unauthorized: {exc}", file=sys.stderr)
            record_exit(3, f"unauthorized: {exc}")
            return 3
        except RateLimited as exc:
            wait = exc.retry_after or 30
            log(f"rate limited, sleeping retry_after={wait}s (not retrying sooner)")
            time.sleep(wait)
        except WebhookConflict as exc:
            if webhook_cleared:
                log(f"409 again after deleteWebhook: {exc} -- stopping")
                print(f"poller: webhook conflict: {exc}", file=sys.stderr)
                record_exit(4, f"webhook conflict: {exc}")
                return 4
            log(f"409 conflict, calling deleteWebhook once: {exc}")
            try:
                telegram.delete_webhook(token)
            except Exception as inner:  # noqa: BLE001
                log(f"deleteWebhook failed: {inner!r}")
            webhook_cleared = True
        except Transient as exc:
            log(f"transport: {exc!r}, backoff {backoff}s")
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
        except Exception as exc:  # noqa: BLE001 - unexpected: log then stop loudly
            log(f"UNEXPECTED {type(exc).__name__}: {exc!r} -- stopping")
            print(f"poller: unexpected: {exc}", file=sys.stderr)
            record_exit(5, f"unexpected {type(exc).__name__}: {exc}")
            return 5
    log("poller stopped on signal")
    return 0


def _stop(signum, frame):  # noqa: ARG001
    global RUN
    RUN = False


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    sys.exit(main())
