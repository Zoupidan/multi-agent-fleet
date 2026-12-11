#!/usr/bin/env bash
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

BRIDGE_DIR="${BRIDGE_DIR:-$HOME/workspace/tgbot}"
# shellcheck disable=SC1091
[ -f "$BRIDGE_DIR/config.env" ] && set -a && . "$BRIDGE_DIR/config.env" && set +a
INBOX="$BRIDGE_DIR/inbox.jsonl"
STATE="$HOME/hooks/state/tgbot-announced.txt"
OWNER_ID="${OWNER_ID:-0}"
BOT_USERNAME="${BOT_USERNAME:-}"
COMMAND_CHAT="${CHAT_ID:-0}"

announced=0
if [ -f "$STATE" ]; then
  announced=$(cat "$STATE" 2>/dev/null || echo 0)
  case "$announced" in ''|*[!0-9]*) announced=0 ;; esac
fi

if [ ! -f "$INBOX" ]; then
  silent "inbox not created yet" '{}'
  exit 0
fi

payload=$(python3 - "$INBOX" "$announced" "$OWNER_ID" "$BOT_USERNAME" "$COMMAND_CHAT" <<'PY'
import json, re, sys
path, announced, pi_id, bot_username, command_chat = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4].lower(), int(sys.argv[5])
eligible, context = [], []
maxid = announced
with open(path) as f:
    for line in f:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        uid = rec.get("update_id") or 0
        if uid <= announced:
            continue
        maxid = max(maxid, uid)
        # Command group: EVERY new message wakes the manager (Pi's order 2026-12-04).
        if rec.get("chat_id") == command_chat:
            eligible.append(rec)
            continue
        # Every other source (DMs, other groups) is ignored outright — Pi's order
        # 2026-12-04: nothing outside the command group may reach the manager,
        # so a scanned bot ID gets no response surface at all.
        context.append(rec)
print(json.dumps({
    "eligible_messages": eligible[-20:],
    "eligible_count": len(eligible),
    "context_count": len(context),
    "max_update_id": maxid,
}, ensure_ascii=False))
PY
)

count=$(printf '%s' "$payload" | python3 -c "import json,sys; print(json.load(sys.stdin)['eligible_count'])")
maxid=$(printf '%s' "$payload" | python3 -c "import json,sys; print(json.load(sys.stdin)['max_update_id'])")
if [ "${HATCH_HOOK_DRY_RUN:-0}" != "1" ]; then
  printf '%s' "$maxid" > "$STATE"
fi
if [ "$count" -eq 0 ]; then
  silent "no new messages in the command group" "$payload"
  exit 0
fi
log "new command-group messages wake the manager" "{\"count\": $count, \"max_update_id\": $maxid}"
wake "New message(s) in the Telegram command group" "$payload"
