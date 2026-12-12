#!/usr/bin/env bash
# Hook entry point: the platform runs this every `poll_interval_secs`.
# It must be executable, must source the hook runtime, and must exit 0.
set -uo pipefail
source "$HATCH_HOOK_RUNTIME"

BASE="${FLEET_HOME:-$HOME/workspace/tgbot}"
export FLEET_HOME="$BASE"

# A missing config is not an error: a fresh install should sit silent until the
# owner fills it in, not wake the agent every five seconds to say "no config".
if [ ! -f "$BASE/config.env" ]; then
  silent "tgbot: config.env missing" '{}'
  exit 0
fi

exec python3 "$BASE/cell_poll_hook.py"
