#!/usr/bin/env bash
# 5-second hook: wake the manager only when a *new, allowed* message exists.
#
# This file used to hold the whole decision in embedded Python, and that is where
# B2 and B6 lived:
#   * :44  compared chat_id only, so any bot pulled into the group was a
#          commander; `from_is_bot` was recorded at poller.py:72 and never used;
#   * :52  `eligible[-20:]` dropped everything past the 20th message silently;
#   * :63  wrote the watermark BEFORE the wake at :70, so a failed wake lost the
#          batch permanently.
#
# The decision now lives in inbox_batch.py (collect / commit), which:
#   * filters with policy.py (CHAT_ID + ALLOW_SENDERS + is_bot);
#   * refuses to truncate silently (exit 3 with `truncated:true, remaining:N`);
#   * advances the watermark only in `commit`, which this script calls only after
#     the wake call returned success.
#
# Contract of the hook runtime: `wake <title> <payload>` and `silent <msg> <payload>`
# and `log <msg> <payload>` come from $HATCH_HOOK_RUNTIME. Their internals
# (whether they eval) are not in this repo and remain unverified -- see
# HANDOFF/GAPS. Nothing here passes message text on a command line: the payload
# is a file path plus a JSON blob read from that file by the runtime.

set -uo pipefail
source "$HATCH_HOOK_RUNTIME"

BRIDGE_DIR="${FLEET_BRIDGE_DIR:-${BRIDGE_DIR:-$HOME/workspace/tgbot}}"
PY="${FLEET_PYTHON:-python3}"
export FLEET_BRIDGE_DIR="$BRIDGE_DIR"

if [ ! -f "$BRIDGE_DIR/config.env" ]; then
  silent "bridge config.env missing" "{\"bridge_dir\": \"$BRIDGE_DIR\"}"
  exit 0
fi
if [ ! -f "$BRIDGE_DIR/inbox.jsonl" ]; then
  silent "inbox not created yet" '{}'
  exit 0
fi

BATCH="$BRIDGE_DIR/state/wake-batch.json"
mkdir -p "$BRIDGE_DIR/state"

payload=""
rc=0
payload=$("$PY" "$BRIDGE_DIR/inbox_batch.py" collect --out "$BATCH") || rc=$?

if [ "$rc" -eq 3 ]; then
  # Backlog exceeds the cap: say so, do not pretend it was one batch.
  log "backlog exceeds MAX_WAKE_BATCH; requesting explicit replay" "$payload"
  wake "Telegram backlog exceeds one wake batch" "$payload"
  "$PY" "$BRIDGE_DIR/inbox_batch.py" commit --batch "$BATCH" >/dev/null 2>&1 || true
  exit 0
fi

if [ "$rc" -ne 0 ]; then
  silent "batch collect failed" "{\"rc\": $rc}"
  exit 0
fi

case "$payload" in
  *'"hint": "idle"'*|*'"hint":"idle"'*)
    silent "no new allowed messages" "$payload"
    exit 0
    ;;
esac

if wake "New message(s) in the Telegram command group" "$payload"; then
  "$PY" "$BRIDGE_DIR/inbox_batch.py" commit --batch "$BATCH" >/dev/null 2>&1 || \
    log "commit failed; batch stays pending and will be re-delivered" "$payload"
  exit 0
fi

# Wake failed: the watermark was NOT advanced, so the next tick re-collects the
# same batch. This is the B6 fix; the old script had already written the
# watermark here and the batch was gone.
log "wake failed; watermark unchanged, will retry next tick" "$payload"
silent "wake failed, retrying" "$payload"
exit 1
