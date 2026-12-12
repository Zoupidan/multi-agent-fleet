#!/usr/bin/env python3
"""Dumb liveness check. No agent, no LLM, no network call of its own.

What "alive" means now
----------------------
The old check was `systemctl is-active && pgrep -f poller.py`. A poller stuck in
a 401 retry loop, or throttled into silence, satisfied both while the fleet was
deaf. Production watched this happen and only noticed by asking the owner.

Alive is now three facts, all local files:
    1. heartbeat written after the last successful getUpdates  -> age < max_age
    2. offset.txt parseable and non-decreasing vs last known
    3. poller process present (pgrep/setsid), used only to *explain* a stall

Exit / action table
-------------------
  healthy                     -> silent, exit 0
  heartbeat stale, proc alive  -> restart, verify, log only
  proc dead                   -> restart, verify, log only
  restart failed              -> retry next tick, stay silent
  dead > escalate_after       -> wake once per outage
  poller exited 3 (auth)      -> do NOT restart blindly; wake once, explain token

The last one matters: restarting a dead-token poller 511 times, which is what
`poller.log` shows, is noise that hides the real state. A 401 must surface.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time

import config
import statefile

LOG = os.path.join(config.BASE, "liveness.log")
STATE = os.path.join(config.STATE_DIR, "liveness.json")


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n"
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass


def _pid_running(pid: int) -> bool:
    """Is this pid alive? Never signal it.

    `os.kill(pid, 0)` is a probe on POSIX but on Windows it calls
    TerminateProcess: a liveness check would KILL the process it is inspecting,
    with exit code 0, so the caller sees a clean exit and no reason. That is not
    hypothetical -- acceptance.py recorded its own pid in a heartbeat and ended
    silently after PASS 4 until this was fixed.
    """
    if os.name == "nt":  # pragma: no cover - exercised on Windows CI
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def proc_alive() -> bool:
    """Only used to explain a stall, never as the sole liveness proof."""
    if shutil.which("pgrep"):
        rc = subprocess.call(["pgrep", "-f", "bridge/poller.py"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if rc == 0:
            return True
    # Fallback: heartbeat's recorded pid, if it is still ours.
    beat = statefile.read_json(config.HEARTBEAT_FILE) or {}
    pid = beat.get("pid")
    if isinstance(pid, int) and pid > 1:
        return _pid_running(pid)
    return False


def offset_now() -> int | None:
    raw = statefile.read_text(config.OFFSET_FILE).strip()
    try:
        return int(raw)
    except ValueError:
        return None


def load_state() -> dict:
    return statefile.read_json(STATE) or {}


def save_state(**kw) -> None:
    current = load_state()
    current.update(kw)
    statefile.atomic_write_json(STATE, current, mode=0o600)


def restart() -> bool:
    script = os.path.join(config.BASE, "install-service.sh")
    env = dict(os.environ, FLEET_BRIDGE_DIR=config.BASE)
    try:
        with open(LOG, "a", encoding="utf-8") as out:
            rc = subprocess.call(["bash", script], env=env,
                                 stdout=out, stderr=subprocess.STDOUT, timeout=90)
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"restart script failed: {exc!r}")
        return False
    return rc == 0


def verify(timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        age = statefile.age_seconds(config.HEARTBEAT_FILE)
        if age is not None and age < 120 and proc_alive():
            return True
        time.sleep(1.0)
    return False


def exit_code() -> int | None:
    """Last exit code, from the death certificate first, then systemd.

    `poller.py` writes `state/poller.exit.json` on every fatal exit, so the nohup
    fallback has the same information as `systemctl show --property=ExecMainStatus`.
    Without this, a dead token on a non-systemd host looks like a crash and gets
    restarted forever.
    """
    cert = statefile.read_json(os.path.join(config.STATE_DIR, "poller.exit.json")) or {}
    code = cert.get("code")
    if isinstance(code, int) and code > 0:
        return code
    if not shutil.which("systemctl"):
        return None
    try:
        out = subprocess.check_output(
            ["systemctl", "--user", "show", "tgbot-poller.service",
             "--property=ExecMainStatus"],
            stderr=subprocess.DEVNULL, timeout=10).decode()
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        if "=" in line:
            value = line.split("=", 1)[1].strip()
            if value.isdigit():
                return int(value)
    return None


def main() -> int:
    parser = argparse.ArgumentParser(prog="liveness")
    parser.add_argument("--max-age", type=int, default=180,
                        help="heartbeat older than this means stalled")
    parser.add_argument("--escalate-after", type=int, default=3600)
    parser.add_argument("--no-restart", action="store_true")
    parser.add_argument("--dry", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    now = int(time.time())
    state = load_state()
    age = statefile.age_seconds(config.HEARTBEAT_FILE)
    offset = offset_now()
    last_offset = state.get("last_offset")
    alive = proc_alive()
    code = exit_code()

    verdict = "healthy"
    reasons: list[str] = []

    if age is None:
        verdict = "stalled"
        reasons.append("no_heartbeat")
    elif age > args.max_age:
        verdict = "stalled"
        reasons.append(f"heartbeat_age_{int(age)}s")
    if offset is None:
        verdict = "stalled"
        reasons.append("offset_unreadable")
    elif isinstance(last_offset, int) and offset < last_offset:
        verdict = "stalled"
        reasons.append(f"offset_regressed_{last_offset}->{offset}")
    if not alive:
        reasons.append("process_absent")

    report = {
        "verdict": verdict,
        "reasons": reasons,
        "heartbeat_age_s": None if age is None else round(age, 1),
        "offset": offset,
        "proc_alive": alive,
        "last_exit_code": code,
    }

    if verdict == "healthy":
        save_state(last_offset=offset, dead_since=0, escalated=False, last_tick=now)
        if args.json:
            print(json.dumps(report, ensure_ascii=False))
        return 0

    # Auth death is not a crash: restarting cannot fix a revoked token.
    if code == 3 or (code in (4, 5) and age is not None and age > args.max_age):
        dead_since = state.get("dead_since") or now
        report["action"] = "auth_fault_wake"
        save_state(dead_since=dead_since, escalated=True, last_tick=now)
        log(f"poller exited {code} (auth/fatal). Not restarting; token or webhook must be fixed.")
        if args.json:
            print(json.dumps(report, ensure_ascii=False))
        return 4

    dead_since = state.get("dead_since") or now
    report["dead_since"] = dead_since
    report["downtime_s"] = now - dead_since

    if args.no_restart or args.dry:
        report["action"] = "would_restart"
        if args.json:
            print(json.dumps(report, ensure_ascii=False))
        return 0

    log(f"stalled ({', '.join(reasons)}), restarting")
    ok = restart()
    if ok and verify():
        log("restart verified")
        save_state(last_offset=offset, dead_since=0, escalated=False, last_tick=now)
        report["action"] = "restarted"
        if args.json:
            print(json.dumps(report, ensure_ascii=False))
        return 0

    downtime = now - dead_since
    report["action"] = "restart_failed"
    log(f"restart not verified (downtime {downtime}s)")
    save_state(dead_since=dead_since, last_tick=now)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    return 5 if downtime >= args.escalate_after else 0


if __name__ == "__main__":
    sys.exit(main())
