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


def check_config_file() -> tuple[bool, str]:
    """The file init_env.py writes must exist and be readable as KEY=VALUE."""
    if not os.path.exists(config.ENV_FILE):
        return False, f"{config.ENV_FILE} missing; run: python init_env.py --write"
    cfg = policy_mod.read_env(config.ENV_FILE)
    if not cfg:
        return False, "config.env exists but parsed to zero keys"
    return True, f"{len(cfg)} keys: {','.join(sorted(cfg))}"


def check_allow_senders_numeric() -> tuple[bool, str]:
    """An id list with a username in it would silently authorise nobody."""
    cfg = policy_mod.read_env(config.ENV_FILE)
    try:
        pol = policy_mod.Policy(cfg)
    except policy_mod.ConfigError as exc:
        return False, str(exc)
    if not pol.allow_senders:
        return False, "ALLOW_SENDERS resolves to an empty set"
    return True, f"{len(pol.allow_senders)} numeric ids"


def check_filesystem() -> tuple[bool, str]:
    """flock over NFS/SMB is unreliable; the bridge assumes local disk."""
    if not hasattr(os, "statvfs"):
        return True, "skipped: no statvfs on this platform " \
                     "(Windows: assume local, verify on the deployment host)"
    try:
        vfs = os.statvfs(config.BASE)
    except OSError as exc:
        return False, str(exc)
    network = {"nfs", "nfs4", "cifs", "smbfs", "smb3", "afs", "9p"}
    # No portable way to read the fs type from statvfs alone; report the numbers
    # so an operator can spot one, and say what matters.
    return True, f"block={vfs.f_bsize} blocks={vfs.f_blocks} free={vfs.f_bavail} " \
                 f"(must be local; not {sorted(network)})"


def check_exit_certificate() -> tuple[bool, str]:
    """A leftover certificate older than the heartbeat is stale, not news.

    poller.py deletes it on a successful start, but a crash between start and
    the first poll can leave one behind. Reporting a fresh heartbeat as dead is
    worse than saying nothing.
    """
    cert_path = os.path.join(config.STATE_DIR, "poller.exit.json")
    cert = statefile.read_json(cert_path)
    if not cert:
        return True, "no death certificate"
    beat_age = statefile.age_seconds(config.HEARTBEAT_FILE)
    if beat_age is not None and beat_age < 120:
        return True, (f"certificate code={cert.get('code')} is stale "
                      f"(heartbeat {round(beat_age, 1)}s old wins)")
    return False, (f"poller exited {cert.get('code')}: {cert.get('reason')} "
                   "-- fix the cause; a restart cannot")


def check_token_not_in_config() -> tuple[bool, str]:
    """A token inside config.env survives .gitignore for .token and gets backed up."""
    try:
        value = config.token()
    except config.ConfigError:
        return True, "skipped: no token loaded, nothing to compare"
    try:
        text = open(config.ENV_FILE, encoding="utf-8").read()
    except OSError:
        return True, f"skipped: cannot read {config.ENV_FILE}"
    if value and value in text:
        return False, "the bot token appears inside config.env -- remove it and ROTATE the token"
    return True, "token does not appear in config.env"


def main() -> int:
    checks = [
        ("config.allowed_senders", check_policy),
        ("config.file", check_config_file),
        ("config.ids_numeric", check_allow_senders_numeric),
        ("token", check_token),
        ("token.not_in_config", check_token_not_in_config),
        ("lock", check_lock),
        ("dirs", check_writable),
        ("filesystem", check_filesystem),
        ("systemd", check_systemd),
        ("token_mode", check_modes),
        ("heartbeat", check_heartbeat),
        ("exit_certificate", check_exit_certificate),
    ]
    rows, blockers = [], 0
    for name, fn in checks:
        try:
            ok, detail = fn()
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        if not ok and name not in ("heartbeat", "exit_certificate"):
            # A missing heartbeat is normal before the first poll; a stale
            # certificate is only a warning. Everything else blocks.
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
