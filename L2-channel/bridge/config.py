"""Bridge configuration + the token provider.

Token resolution order (first hit wins)
--------------------------------------
1. `$CREDENTIALS_DIRECTORY/<TOKEN_CREDENTIAL_ID>` -- systemd `LoadCredential=`
   hands the service a 0400 copy in a private tmpfs; the original file stays
   root-only and is never opened by this process.
2. `$TG_TOKEN` -- only for tests and one-off CLI runs. Never set it in a unit.
3. `TOKEN_FILE` from config.env (default `./.token`, must be 0600).

What this is NOT
----------------
A filesystem permission is not an authorisation boundary against a process
running as the same uid. If the agent that drives this bridge is root on the
same machine, it can read the token no matter where the file lives -- including
`$CREDENTIALS_DIRECTORY`, because root can read the credentials tmpfs too.

The boundary is real only when the *process* is less privileged than the agent:
`User=fleetbot` (or `DynamicUser=yes`) with the token source `root:root 0400`.
Then `cat /etc/fleet/telegram.token` from the agent's shell fails, and the only
token-shaped thing the agent can reach is the unix socket, which accepts
`sendMessage` to one fixed chat and nothing else.

Therefore this module refuses to pretend: `describe_boundary()` returns which of
the three cases is true, and `doctor.py` prints it. Do not write "0600 is safe"
in any doc; that sentence is what B1 was.
"""
from __future__ import annotations

import os
import stat

BASE = os.path.dirname(os.path.abspath(__file__))

ENV_FILE = os.path.join(BASE, "config.env")
TOKEN_CREDENTIAL_ID = "telegram_token"

BOUNDARY_NONE = "none: same-uid file read is possible; 0600 is not a boundary"
BOUNDARY_CREDENTIAL = "credential: token handed over by systemd, original stays root-only"
BOUNDARY_UNPRIVILEGED = "unprivileged: token file is root-only and this uid cannot read it"


class ConfigError(RuntimeError):
    pass


def _load_env(path: str) -> dict[str, str]:
    cfg: dict[str, str] = {}
    if not os.path.exists(path):
        return cfg
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            cfg[key.strip()] = value.strip()
    return cfg


_CFG = _load_env(ENV_FILE)

BOT_USERNAME = _CFG.get("BOT_USERNAME", "")
CHAT_ID = int(_CFG["CHAT_ID"]) if _CFG.get("CHAT_ID") else None
TOKEN_FILE = _CFG.get("TOKEN_FILE") or os.path.join(BASE, ".token")
MARKER_EMOJI = _CFG.get("MARKER_EMOJI", "\U0001F44D")

# Command-channel policy (B2). ALLOW_SENDERS is authoritative and numeric.
OWNER_ID = _CFG.get("OWNER_ID", "")
ALLOW_SENDERS = _CFG.get("ALLOW_SENDERS", "")
ALLOW_BOT_IDS = _CFG.get("ALLOW_BOT_IDS", "")

# Bounds. Every one of these is a real ceiling, not a suggestion.
MAX_WAKE_BATCH = int(_CFG.get("MAX_WAKE_BATCH", "20"))
QUARANTINE_MAX_LINES = int(_CFG.get("QUARANTINE_MAX_LINES", "2000"))
CLAIM_TTL_SECONDS = int(_CFG.get("CLAIM_TTL_SECONDS", "900"))
SEND_LOCK_TIMEOUT = float(_CFG.get("SEND_LOCK_TIMEOUT", "15"))


def validate_ttl(value: int) -> int:
    """A non-expiring claim is the pre-fix bug; refuse it where it is read."""
    if value <= 0:
        raise ConfigError(
            f"CLAIM_TTL_SECONDS must be > 0 (got {value}); a non-expiring claim "
            "reintroduces the 'one message can never be answered again' failure"
        )
    return value


CLAIM_TTL_SECONDS = validate_ttl(CLAIM_TTL_SECONDS)

INBOX = os.path.join(BASE, _CFG.get("INBOX_FILE", "inbox.jsonl"))
QUARANTINE = os.path.join(BASE, _CFG.get("QUARANTINE_FILE", "quarantine.jsonl"))
AUDIT = os.path.join(BASE, "audit.jsonl")
SENT = os.path.join(BASE, "sent.jsonl")
OFFSET_FILE = os.path.join(BASE, "offset.txt")
CLAIM_FILE = os.path.join(BASE, "replied_ids.txt")
CLAIM_LOCK = os.path.join(BASE, ".reply-gate.lock")
SEND_LOCK = os.path.join(BASE, ".send.lock")
STATE_DIR = _CFG.get("STATE_DIR") or os.path.join(BASE, "state")
WATERMARK_FILE = _CFG.get("WATERMARK_FILE") or os.path.join(BASE, "announced.txt")
HEARTBEAT_FILE = os.path.join(BASE, "poller.heartbeat")


def token() -> str:
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY")
    if cred_dir:
        candidate = os.path.join(cred_dir, TOKEN_CREDENTIAL_ID)
        if os.path.exists(candidate):
            value = open(candidate, encoding="utf-8").read().strip()
            if value:
                return value
    env_value = os.environ.get("TG_TOKEN")
    if env_value:
        return env_value.strip()
    try:
        mode = stat.S_IMODE(os.stat(TOKEN_FILE).st_mode)
    except OSError as exc:
        raise ConfigError(
            f"no token: set LoadCredential={TOKEN_CREDENTIAL_ID}:... "
            f"or write {TOKEN_FILE} (0600)"
        ) from exc
    if os.name != "nt" and mode & 0o077:
        # POSIX only: on Windows, chmod 0600 is not honoured and reporting it
        # would be a lie dressed as a check. The system-unit deployment is what
        # makes the permission real; see deploy/README.md.
        raise ConfigError(f"{TOKEN_FILE} is mode {mode:o}; require 0600 (chmod 600)")
    value = open(TOKEN_FILE, encoding="utf-8").read().strip()
    if not value:
        raise ConfigError(f"{TOKEN_FILE} is empty")
    return value


def describe_boundary() -> str:
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY")
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    if cred_dir and os.path.exists(os.path.join(cred_dir, TOKEN_CREDENTIAL_ID)):
        return BOUNDARY_NONE if is_root else BOUNDARY_CREDENTIAL
    try:
        st = os.stat(TOKEN_FILE)
    except OSError:
        return BOUNDARY_NONE
    if (hasattr(os, "geteuid") and st.st_uid == 0 and os.geteuid() != 0
            and not stat.S_IMODE(st.st_mode) & 0o077):
        return BOUNDARY_UNPRIVILEGED
    return BOUNDARY_NONE
