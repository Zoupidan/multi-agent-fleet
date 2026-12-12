"""Watchdog: silent while fresh, one wake per outage, quiet again after recovery."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

BRIDGE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CELL = os.path.join(BRIDGE, "cell")
WATCHDOG = os.path.join(CELL, "cell_watchdog.py")


def run(base, stale=300):
    env = dict(os.environ, FLEET_HOME=str(base), WATCHDOG_STALE_SECS=str(stale))
    return subprocess.run([sys.executable, WATCHDOG], capture_output=True, text=True,
                          env=env, timeout=30)


def result_of(stdout):
    for line in stdout.splitlines():
        if line.startswith("HATCH_HOOK_RESULT:"):
            return json.loads(line.split(":", 1)[1])
    raise AssertionError(f"no hook result in output: {stdout!r}")


def write(base, name, obj):
    with open(os.path.join(base, name), "w", encoding="utf-8") as handle:
        json.dump(obj, handle)


def test_fresh_heartbeat_is_silent(tmp_path):
    write(tmp_path, "heartbeat.json", {"ts": int(time.time()), "offset": 5, "verdict": "silent"})
    out = run(tmp_path)
    assert out.returncode == 0
    payload = result_of(out.stdout)
    assert payload["decision"] == "silent"
    assert "fresh" in payload["reason"]


def test_stale_heartbeat_wakes_once(tmp_path):
    write(tmp_path, "heartbeat.json", {"ts": int(time.time()) - 900, "offset": 5,
                                       "verdict": "silent"})
    first = result_of(run(tmp_path).stdout)
    assert first["decision"] == "wake"
    assert first["payload"]["heartbeat_age_s"] >= 900

    second = result_of(run(tmp_path).stdout)
    assert second["decision"] == "silent", "a second tick must not wake again"
    assert "already escalated" in second["reason"]


def test_recovery_clears_the_escalation(tmp_path):
    write(tmp_path, "heartbeat.json", {"ts": int(time.time()) - 900, "offset": 5, "verdict": "x"})
    assert result_of(run(tmp_path).stdout)["decision"] == "wake"

    write(tmp_path, "heartbeat.json", {"ts": int(time.time()), "offset": 6, "verdict": "x"})
    assert result_of(run(tmp_path).stdout)["decision"] == "silent"

    write(tmp_path, "heartbeat.json", {"ts": int(time.time()) - 900, "offset": 6, "verdict": "x"})
    assert result_of(run(tmp_path).stdout)["decision"] == "wake", "a new outage wakes again"


def test_missing_heartbeat_is_not_an_alarm(tmp_path):
    out = run(tmp_path)
    payload = result_of(out.stdout)
    assert payload["decision"] == "silent"
    assert "no heartbeat" in payload["reason"]
