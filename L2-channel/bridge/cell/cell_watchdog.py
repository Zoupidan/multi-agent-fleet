#!/usr/bin/env python3
"""Cell-side watchdog: a hook that only speaks when the poll loop has stopped.

Why this is a hook and not cron
-------------------------------
`cron.add` has a 1-minute floor, and a 1-minute watchdog is useless when the
poll interval is 5 seconds. `hooks.add(poll_interval_secs=30)` is the closest
thing this cell has to the "30 second watchdog" in the design.

What it checks
--------------
`heartbeat.json` is written by `cell_poll_hook.py` on every run, silent or not.
So "stale heartbeat" means the poll hook itself stopped running — not "no
messages arrived". That distinction is the whole point; the old check
(`systemctl is-active && pgrep`) could not tell them apart.

Escalation
----------
One `wake` per outage, not one per tick. The escalation flag lives in a state
file next to the heartbeat, and is cleared as soon as a fresh heartbeat appears.
"""
from __future__ import annotations

import json
import os
import sys
import time

HOME = os.path.expanduser("~")
BASE = os.environ.get("FLEET_HOME") or os.path.join(HOME, "workspace", "tgbot")
HEARTBEAT = os.path.join(BASE, "heartbeat.json")
STATE = os.path.join(BASE, "watchdog.json")
DEFAULT_STALE = 300


def emit(decision, reason, payload=None):
    body = {"decision": decision, "reason": reason}
    if payload is not None:
        body["payload"] = payload
    print("\nHATCH_HOOK_RESULT:" + json.dumps(body, ensure_ascii=False))
    sys.exit(0)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(obj, handle)
    os.replace(tmp, path)


def main():
    stale_after = int(os.environ.get("WATCHDOG_STALE_SECS", DEFAULT_STALE))
    beat = read_json(HEARTBEAT)
    state = read_json(STATE)
    now = int(time.time())

    if not beat:
        # Never ran. Before the first run this is normal, so say nothing; if a
        # state file says we already escalated, stay quiet rather than nag.
        emit("silent", "no heartbeat yet")

    age = now - int(beat.get("ts") or 0)
    if age < stale_after:
        if state.get("escalated"):
            write_json(STATE, {"escalated": False, "recovered_at": now})
        emit("silent", f"poll hook fresh ({age}s)")

    if state.get("escalated") and now - int(state.get("last_wake") or 0) < 6 * 3600:
        emit("silent", f"still stale ({age}s), already escalated")

    write_json(STATE, {"escalated": True, "last_wake": now, "age": age})
    emit("wake", f"poll hook heartbeat is {age}s old",
         {"heartbeat_age_s": age, "offset": beat.get("offset"),
          "last_verdict": beat.get("verdict")})


if __name__ == "__main__":
    main()
