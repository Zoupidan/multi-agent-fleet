"""The single place that decides "may this update reach the manager?".

Before this file, the whitelist existed nowhere: `poller.py` wrote every update
to `inbox.jsonl`, and `tgbot-inbox.sh` compared `chat_id` only, while recording
`from_is_bot` and never using it. Production evidence (743 inbox lines, 136 from
a retired group, 1 from GroupAnonymousBot) shows that this was not theoretical.

Rules, in order
---------------
1. `chat_id != CHAT_ID`                 -> drop      (never written to disk)
2. chat is private                      -> drop      (a DM is not a command channel)
3. sender is GroupAnonymousBot          -> drop      (no attributable id)
4. no `from_id` (channel post, service) -> drop
5. `from_id` in ALLOW_SENDERS           -> accept
6. `from_is_bot` true and not allowed   -> quarantine (audit, never wakes)
7. anything else                        -> quarantine (audit, never wakes)

`quarantine` is bounded and never feeds the agent. It exists so that "why did
nothing happen?" has an answer; it is not a queue.

Fail-closed
-----------
`Policy.validate()` refuses to construct a usable policy when CHAT_ID is missing
or ALLOW_SENDERS is empty. An empty whitelist means "accept nobody", not
"accept everybody" -- the pre-fix code's `OWNER_ID="${OWNER_ID:-0}"` default made
a missing config silently authorise user id 0, which is nobody, and the real
failure mode was the opposite: no whitelist at all.
"""
from __future__ import annotations

import os

GROUP_ANONYMOUS_BOT_ID = 1087968824  # Telegram's GroupAnonymousBot
GROUP_TYPES = {"group", "supergroup"}

ACCEPT = "accept"
QUARANTINE = "quarantine"
DROP = "drop"


class ConfigError(RuntimeError):
    pass


def _parse_int_set(raw: str | None) -> set[int]:
    out: set[int] = set()
    if not raw:
        return out
    for chunk in raw.replace(";", ",").replace(" ", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            out.add(int(chunk))
        except ValueError:
            # A username in the numeric allowlist is a config mistake, not a
            # reason to accept everything. Fail loudly and skip the token.
            raise ConfigError(f"ALLOW_SENDERS must be numeric ids, got {chunk!r}")
    return out


def read_env(path: str) -> dict[str, str]:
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


class Policy:
    def __init__(self, cfg: dict[str, str]):
        chat_raw = (cfg.get("CHAT_ID") or "").strip()
        self.chat_id = int(chat_raw) if chat_raw else None

        self.owner_ids = _parse_int_set(cfg.get("OWNER_ID"))
        self.allow_senders = _parse_int_set(cfg.get("ALLOW_SENDERS"))
        # Convenience: the owner is always allowed when listed in OWNER_ID, but
        # ALLOW_SENDERS is the authoritative list and is what gets audited.
        self.allow_senders |= self.owner_ids

        self.allow_bots = _parse_int_set(cfg.get("ALLOW_BOT_IDS"))
        self.allow_senders |= self.allow_bots

        self.require_group = (cfg.get("POLICY_REQUIRE_GROUP", "1").strip() != "0")

    # -- validation ---------------------------------------------------
    def validate(self) -> None:
        problems: list[str] = []
        if self.chat_id is None:
            problems.append("CHAT_ID is required (hand-filled; no auto-detection exists)")
        elif self.chat_id > 0:
            problems.append("CHAT_ID looks like a user id; a command channel is a group/supergroup")
        if not self.allow_senders:
            problems.append("ALLOW_SENDERS is empty; refusing to run with an empty whitelist")
        if problems:
            raise ConfigError("; ".join(problems))

    # -- classification -----------------------------------------------
    def classify(self, rec: dict) -> tuple[str, str]:
        chat_id = rec.get("chat_id")
        chat_type = rec.get("chat_type")
        from_id = rec.get("from_id")
        is_bot = rec.get("from_is_bot")

        if chat_id is None:
            return DROP, "no_chat_id"
        if self.chat_id is not None and chat_id != self.chat_id:
            return DROP, "not_command_chat"
        if chat_type == "private":
            return DROP, "private_chat"
        if self.require_group and chat_type not in GROUP_TYPES:
            return DROP, f"chat_type_{chat_type}"
        if from_id is None:
            return DROP, "no_from_id"
        if from_id == GROUP_ANONYMOUS_BOT_ID:
            return DROP, "anonymous_admin"
        if from_id in self.allow_senders:
            if is_bot and from_id not in self.allow_bots:
                # Listed as a human-style sender but Telegram says it is a bot:
                # accept, but let the audit line say so.
                return ACCEPT, "allowed_sender_is_bot"
            return ACCEPT, "allowed_sender"
        if is_bot:
            return QUARANTINE, "bot_not_allowlisted"
        return QUARANTINE, "sender_not_allowlisted"

    def as_dict(self) -> dict:
        return {
            "chat_id": self.chat_id,
            "allow_senders": sorted(self.allow_senders),
            "allow_bots": sorted(self.allow_bots),
            "require_group": self.require_group,
        }
