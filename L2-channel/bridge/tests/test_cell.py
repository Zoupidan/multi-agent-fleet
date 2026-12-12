"""Cell-side bundle: classification is pure, so it can be tested without a network."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys

BRIDGE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CELL = os.path.join(BRIDGE, "cell")
HOOK = os.path.join(CELL, "cell_poll_hook.py")


def load():
    spec = importlib.util.spec_from_file_location("cell_poll_hook", HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_self_test_command_passes():
    result = subprocess.run([sys.executable, HOOK, "--self-test"],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "self-test: 7/7 passed" in result.stdout


def test_other_group_is_dropped_even_for_an_allowed_sender():
    hook = load()
    verdict, reason = hook.classify(
        {"chat_id": -1007777, "chat_type": "supergroup", "from_id": 111},
        -1006000000000, {111})
    assert (verdict, reason) == ("drop", "not_command_chat")


def test_private_chat_is_dropped():
    hook = load()
    verdict, _ = hook.classify(
        {"chat_id": -1006000000000, "chat_type": "private", "from_id": 111},
        -1006000000000, {111})
    assert verdict == "drop"


def test_unknown_sender_is_quarantined_not_accepted():
    hook = load()
    verdict, reason = hook.classify(
        {"chat_id": -1006000000000, "chat_type": "supergroup", "from_id": 999},
        -1006000000000, {111})
    assert (verdict, reason) == ("quarantine", "sender_not_allowlisted")


def test_anonymous_admin_is_dropped():
    hook = load()
    verdict, reason = hook.classify(
        {"chat_id": -1006000000000, "chat_type": "supergroup",
         "from_id": hook.GROUP_ANONYMOUS},
        -1006000000000, {111})
    assert (verdict, reason) == ("drop", "anonymous_admin")


def test_allow_list_must_be_numeric():
    hook = load()
    assert hook.as_ids("111, @someone, 222") == {111, 222}
    assert hook.as_ids("") == set()
