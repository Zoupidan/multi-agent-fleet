"""Shared bridge configuration, loaded from config.env next to this file.

config.env is KEY=VALUE lines. Required: BOT_USERNAME, CHAT_ID.
Optional: TOKEN_FILE (default ./.token), MARKER_EMOJI (default 👍).
Copy config.env.example to config.env and fill in your own values.
"""
import os

BASE = os.path.dirname(os.path.abspath(__file__))


def _load():
    cfg = {}
    path = os.path.join(BASE, "config.env")
    if os.path.exists(path):
        for line in open(path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip()
    return cfg


_CFG = _load()
BOT_USERNAME = _CFG.get("BOT_USERNAME", "")
CHAT_ID = int(_CFG["CHAT_ID"]) if _CFG.get("CHAT_ID") else None
TOKEN_FILE = _CFG.get("TOKEN_FILE") or os.path.join(BASE, ".token")
MARKER_EMOJI = _CFG.get("MARKER_EMOJI", "👍")
