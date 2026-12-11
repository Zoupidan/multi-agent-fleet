#!/usr/bin/env python3
"""Telegram Bot API long-poll listener for your fleet bot.

Appends every incoming message as one JSON line to inbox.jsonl.
Offset is persisted atomically so restarts do not re-deliver.
Stdlib only. Token is read from ./.token (0600), never logged.
"""
import json
import os
import time
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE = os.path.join(BASE, ".token")
INBOX = os.path.join(BASE, "inbox.jsonl")
OFFSET_FILE = os.path.join(BASE, "offset.txt")
LOG = os.path.join(BASE, "poller.log")


def log(msg):
    try:
        with open(LOG, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def load_offset():
    try:
        return int(open(OFFSET_FILE).read().strip())
    except Exception:
        return 0


def save_offset(value):
    tmp = OFFSET_FILE + ".tmp"
    with open(tmp, "w") as f:
        f.write(str(value))
    os.replace(tmp, OFFSET_FILE)


def main():
    token = open(TOKEN_FILE).read().strip()
    api = f"https://api.telegram.org/bot{token}/getUpdates"
    offset = load_offset()
    log(f"poller started, offset={offset}")
    backoff = 2
    while True:
        try:
            url = f"{api}?offset={offset}&timeout=50&allowed_updates=%5B%22message%22%5D"
            with urllib.request.urlopen(url, timeout=70) as resp:
                data = json.loads(resp.read().decode())
            backoff = 2
            if not data.get("ok"):
                log(f"api not ok: {str(data)[:200]}")
                time.sleep(5)
                continue
            for upd in data.get("result", []):
                uid = upd["update_id"]
                msg = upd.get("message") or {}
                chat = msg.get("chat") or {}
                sender = msg.get("from") or {}
                rec = {
                    "update_id": uid,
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
                # Media: keep the file handle so attachments are retrievable.
                # 2026-12-04 lesson: two file messages (snapshot + keypair) arrived
                # with text=null and no file_id was recorded, so they could not be
                # fetched afterwards.
                for kind in ("document", "photo", "video", "audio", "voice",
                             "video_note", "animation", "sticker"):
                    media = msg.get(kind)
                    if not media:
                        continue
                    if isinstance(media, list):  # photo: sizes, take largest
                        media = media[-1]
                    rec["media_kind"] = kind
                    rec["media_file_id"] = media.get("file_id")
                    rec["media_file_unique_id"] = media.get("file_unique_id")
                    rec["media_file_name"] = media.get("file_name")
                    rec["media_mime_type"] = media.get("mime_type")
                    rec["media_file_size"] = media.get("file_size")
                    break
                with open(INBOX, "a") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                offset = uid + 1
                save_offset(offset)
        except Exception as exc:  # network hiccups are expected; back off and retry
            log(f"error: {exc!r}")
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)


if __name__ == "__main__":
    main()
