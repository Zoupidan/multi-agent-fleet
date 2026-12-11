#!/usr/bin/env python3
"""Self-check that answers "is this bridge actually deployable here?".

Every line is a fact read from this machine, not a promise. Exit 0 = all checks
that can be made locally pass; 1 = at least one blocker.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys

import config
import policy as policy_mod
import statefile


def check_policy() -> tuple[bool, str]:
    cfg = policy_mod.read_env(config.ENV_FILE)
    if config.CHAT_ID is not None:
        cfg.setdefault("CHAT_ID", str(config.CHAT_ID))
    pol = policy_mod.Policy(cfg)
    try:
        pol.validate()
    except policy_mod.ConfigError as exc:
        return False, str(exc)
    return True, json.dumps(pol.as_dict(), ensure_ascii=False)


def check_token() -> tuple[bool, str]:
    try:
        value = config.token()
    except config.ConfigError as exc:
        return False, str(exc)
    tail = value[-4:] if len(value) > 8 else ""
    return True, f"loaded (len={len(value)}, tail=...{tail}) boundary={config.describe_boundary()}"


def check_lock() -> tuple[bool, str]:
    try:
        from fleetlock import LockUnavailable, locked
        probe = os.path.join(config.STATE_DIR, ".lock-probe")
        with locked(probe, timeout=2):
            pass
        os.unlink(probe)
        return True, "flock/msvcrt available"
    except LockUnavailable as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def check_systemd() -> tuple[bool, str]:
    if not shutil.which("systemctl"):
        return False, "no systemctl; use the nohup fallback in install-service.sh"
    user_ok = os.path.isdir(os.path.expanduser("~/.config/systemd/user"))
    return True, f"systemctl present, user unit dir {'exists' if user_ok else 'missing (will be created)'}"


def check_writable() -> tuple[bool, str]:
    try:
        os.makedirs(config.STATE_DIR, exist_ok=True)
        statefile.atomic_write_text(os.path.join(config.STATE_DIR, ".probe"), "ok\n")
        return True, config.STATE_DIR
    except OSError as exc:
        return False, str(exc)


def check_heartbeat() -> tuple[bool, str]:
    age = statefile.age_seconds(config.HEARTBEAT_FILE)
    if age is None:
        return False, "no heartbeat yet (poller has not completed a poll)"
    return age < 180, f"age={round(age, 1)}s"


def check_modes() -> tuple[bool, str]:
    problems = []
    for path in (config.TOKEN_FILE,):
        try:
            mode = stat.S_IMODE(os.stat(path).st_mode)
        except OSError:
            continue
        if mode & 0o077:
            problems.append(f"{os.path.basename(path)} mode {mode:o} (want 0600)")
    return (not problems), "; ".join(problems) or "token file modes ok (0600)"


def main() -> int:
    checks = [
        ("config.allowed_senders", check_policy),
        ("token", check_token),
        ("lock", check_lock),
        ("dirs", check_writable),
        ("systemd", check_systemd),
        ("token_mode", check_modes),
        ("heartbeat", check_heartbeat),
    ]
    rows, blockers = [], 0
    for name, fn in checks:
        try:
            ok, detail = fn()
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        if not ok and name != "heartbeat":
            blockers += 1
        rows.append({"check": name, "ok": ok, "detail": detail})

    width = max(len(r["check"]) for r in rows)
    print(f"{'CHECK'.ljust(width)}  OK  DETAIL")
    for row in rows:
        print(f"{row['check'].ljust(width)}  {'y' if row['ok'] else 'n'}   {row['detail']}")
    if blockers:
        print(f"\nBLOCKERS: {blockers}")
    return 0 if blockers == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
