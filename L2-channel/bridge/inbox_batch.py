#!/usr/bin/env python3
"""Wake-batch builder. Watermark advances only after the wake succeeded.

Why this exists
---------------
`tgbot-inbox.sh` used to do three things in the wrong order:

    printf '%s' "$maxid" > "$STATE"     # :63  watermark advanced first
    log ...                             # :69
    wake ...                            # :70  wake might fail here

If `wake` failed, the watermark had already moved: that batch was lost forever,
and nothing replayed it. `eligible[-20:]` (:52) additionally dropped everything
past the twentieth message *silently* -- only the count was reported. Under
backlog (743 inbox lines in production) that is silent command loss.

Contract
--------
collect  -> prints a batch payload, writes it to a batch file, does NOT move the
            watermark. Exit 0 with `hint=idle` when there is nothing new.
commit   -> moves the watermark to the batch's `max_update_id`, then deletes the
            batch file. Only call it after the wake returned success.

Backlog larger than MAX_WAKE_BATCH is now an explicit, visible condition:
`--allow-partial` is required to send more than the cap, and the payload carries
`truncated: true` plus `remaining: N` so the agent knows it is mid-backlog
instead of believing it saw everything.

`max_update_id` is the highest id among the messages in this payload, i.e. the
watermark *after* this batch -- never the highest id in the inbox. `omitted` is
the number of fresh rows left for the next batch and is the same number as
`remaining` (0 when not truncated); both exist so callers can read either name.
commit refuses any batch whose `max_update_id` is not the max id in its own
`messages`, so a hand-edited or torn batch cannot jump the watermark.

Usage
-----
    python3 inbox_batch.py collect --out batch.json --max 20
    python3 inbox_batch.py commit --batch batch.json
    python3 inbox_batch.py show
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import config
import statefile


def _int(text: str) -> int:
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return 0


def load_watermark() -> int:
    return _int(statefile.read_text(config.WATERMARK_FILE, "0"))


def save_watermark(value: int) -> None:
    statefile.atomic_write_text(config.WATERMARK_FILE, f"{value}\n")


def collect(batch_path: str, cap: int, allow_partial: bool, dry: bool) -> int:
    # cap=0 would mean "deliver nothing and still commit", which loses the batch;
    # a nonsensical --max must not become a crash or a silent no-op.
    cap = max(1, int(cap))
    watermark = load_watermark()
    rows = statefile.read_jsonl(config.INBOX)
    fresh = [r for r in rows if _int(r.get("update_id")) > watermark]
    fresh.sort(key=lambda r: _int(r.get("update_id")))

    if not fresh:
        payload = {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "watermark": watermark,
            "eligible_count": 0,
            # Nothing delivered, so the watermark must stay exactly where it is.
            "max_update_id": watermark,
            "truncated": False,
            "remaining": 0,
            "omitted": 0,
            "hint": "idle",
        }
        _write(batch_path, payload, dry)
        print(json.dumps(payload, ensure_ascii=False))
        return 0

    truncated = len(fresh) > cap
    # The cap decides what is delivered; the watermark follows the delivery, not
    # the backlog. Taking max() over `fresh` here is what silently dropped rows
    # past the cap: the watermark jumped over messages nobody ever saw.
    delivered = fresh[:cap] if truncated else fresh
    omitted = len(fresh) - len(delivered)

    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "watermark": watermark,
        "eligible_count": len(fresh),
        "max_update_id": max(_int(r.get("update_id")) for r in delivered),
        "truncated": truncated,
        "remaining": omitted,
        "omitted": omitted,
        "messages": delivered,
    }

    if truncated and not allow_partial:
        # Visible failure, not a silent slice. The batch is still written so the
        # caller can decide; the exit code says "read the field". Committing it
        # is safe because max_update_id only covers the delivered rows.
        payload["error"] = (
            f"backlog {len(fresh)} exceeds MAX_WAKE_BATCH={cap}; "
            "re-run with --allow-partial or raise the cap"
        )
        _write(batch_path, payload, dry)
        print(json.dumps(payload, ensure_ascii=False))
        return 3

    payload["hint"] = "wake"
    _write(batch_path, payload, dry)
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def _write(path: str, payload: dict, dry: bool) -> None:
    if dry:
        return
    statefile.atomic_write_text(path, json.dumps(payload, ensure_ascii=False) + "\n")


def commit(batch_path: str, dry: bool) -> int:
    payload = statefile.read_json(batch_path)
    if not payload:
        print(json.dumps({"ok": False, "error": "no batch file"}, ensure_ascii=False))
        return 2
    max_id = _int(payload.get("max_update_id"))
    if max_id <= 0:
        print(json.dumps({"ok": False, "error": "batch has no max_update_id"}, ensure_ascii=False))
        return 2
    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages:
        print(json.dumps({"ok": False, "error": "batch has no messages to commit"}, ensure_ascii=False))
        return 2
    # The watermark is derived from the delivered rows; if the file disagrees,
    # someone edited or half-wrote it and committing would jump the watermark
    # over undelivered messages. Refuse instead of guessing.
    delivered_max = max(_int(m.get("update_id")) for m in messages if isinstance(m, dict))
    if delivered_max != max_id:
        print(json.dumps({
            "ok": False,
            "error": (
                f"batch watermark mismatch: max_update_id={max_id} but messages "
                f"end at {delivered_max}; refusing to advance"
            ),
        }, ensure_ascii=False))
        return 2
    if not dry:
        save_watermark(max_id)
        try:
            os.remove(batch_path)
        except OSError:
            pass
    print(json.dumps({"ok": True, "watermark": max_id, "dry": dry}, ensure_ascii=False))
    return 0


def show() -> int:
    print(json.dumps({
        "watermark": load_watermark(),
        "inbox_lines": len(statefile.read_jsonl(config.INBOX)),
        "heartbeat_age_s": statefile.age_seconds(config.HEARTBEAT_FILE),
    }, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="inbox_batch")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_collect = sub.add_parser("collect")
    p_collect.add_argument("--out", default=os.path.join(config.STATE_DIR, "wake-batch.json"))
    p_collect.add_argument("--max", type=int, default=config.MAX_WAKE_BATCH)
    p_collect.add_argument("--allow-partial", action="store_true")
    p_collect.add_argument("--dry", action="store_true")

    p_commit = sub.add_parser("commit")
    p_commit.add_argument("--batch", default=os.path.join(config.STATE_DIR, "wake-batch.json"))
    p_commit.add_argument("--dry", action="store_true")

    sub.add_parser("show")
    args = parser.parse_args()

    if args.cmd == "collect":
        return collect(args.out, args.max, args.allow_partial, args.dry)
    if args.cmd == "commit":
        return commit(args.batch, args.dry)
    return show()


if __name__ == "__main__":
    sys.exit(main())
