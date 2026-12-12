"""Test fixtures: every test gets its own bridge directory.

`config` reads `config.env` at import time and exposes absolute paths, so the
tests point those paths at a tmp dir instead of touching a real bridge.
"""
from __future__ import annotations

import importlib
import os
import sys

import pytest

BRIDGE = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture()
def bridge(tmp_path, monkeypatch):
    sys.path.insert(0, BRIDGE)
    import config

    # isolate every path the bridge writes
    monkeypatch.setattr(config, "ENV_FILE", str(tmp_path / "config.env"))
    monkeypatch.setattr(config, "INBOX", str(tmp_path / "inbox.jsonl"))
    monkeypatch.setattr(config, "QUARANTINE", str(tmp_path / "quarantine.jsonl"))
    monkeypatch.setattr(config, "AUDIT", str(tmp_path / "audit.jsonl"))
    monkeypatch.setattr(config, "SENT", str(tmp_path / "sent.jsonl"))
    monkeypatch.setattr(config, "OFFSET_FILE", str(tmp_path / "offset.txt"))
    monkeypatch.setattr(config, "CLAIM_FILE", str(tmp_path / "replied_ids.txt"))
    monkeypatch.setattr(config, "CLAIM_LOCK", str(tmp_path / ".reply-gate.lock"))
    monkeypatch.setattr(config, "SEND_LOCK", str(tmp_path / ".send.lock"))
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(config, "WATERMARK_FILE", str(tmp_path / "announced.txt"))
    monkeypatch.setattr(config, "HEARTBEAT_FILE", str(tmp_path / "poller.heartbeat"))
    monkeypatch.setattr(config, "TOKEN_FILE", str(tmp_path / ".token"))
    monkeypatch.setattr(config, "CHAT_ID", -1006000000000)
    monkeypatch.setattr(config, "CLAIM_TTL_SECONDS", 900)
    monkeypatch.setattr(config, "MAX_WAKE_BATCH", 20)
    # The transport is scripted in these tests, so a fake token is enough; it
    # also proves the token never reaches a payload (test_broker).
    monkeypatch.setenv("TG_TOKEN", "TEST-TOKEN")
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)

    for mod in ("poller", "reply_gate", "send", "inbox_batch", "liveness", "broker", "statefile"):
        if mod in sys.modules:
            importlib.reload(sys.modules[mod])
    return config


@pytest.fixture()
def fake_transport(monkeypatch):
    """Install a programmable transport into telegram.call's seam."""
    import telegram

    state = {"responses": [], "calls": []}

    def transport(url, payload, timeout, headers):
        state["calls"].append({"url": url, "payload": payload, "timeout": timeout})
        if not state["responses"]:
            raise AssertionError("no scripted response left")
        item = state["responses"].pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(telegram, "TRANSPORT", transport)
    return state
