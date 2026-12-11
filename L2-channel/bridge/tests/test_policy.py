"""B2: nothing reaches the inbox unless chat_id AND from_id are allowed."""
from __future__ import annotations

import policy


def rec(**kw):
    base = {
        "update_id": 1, "chat_id": -1006000000000, "chat_type": "supergroup",
        "from_id": 111, "from_is_bot": False, "message_id": 5, "text": "hi",
    }
    base.update(kw)
    return base


def make(cfg):
    pol = policy.Policy(cfg)
    pol.validate()
    return pol


BASE = {"CHAT_ID": "-1006000000000", "OWNER_ID": "111",
        "ALLOW_BOT_IDS": "222,333"}


def test_owner_accepted():
    assert make(BASE).classify(rec())[0] == policy.ACCEPT


def test_allowed_member_bot_accepted():
    pol = make(BASE)
    assert pol.classify(rec(from_id=222, from_is_bot=True))[0] == policy.ACCEPT


def test_other_group_dropped_even_if_sender_allowed():
    pol = make(BASE)
    verdict, why = pol.classify(rec(chat_id=-1009999))
    assert verdict == policy.DROP and why == "not_command_chat"


def test_retired_group_bot_never_reaches_inbox():
    """The 136 lines from the retired group in production."""
    pol = make(BASE)
    assert pol.classify(rec(chat_id=-1007777, from_id=222, from_is_bot=True))[0] == policy.DROP


def test_unknown_bot_quarantined_not_accepted():
    pol = make(BASE)
    verdict, why = pol.classify(rec(from_id=999, from_is_bot=True))
    assert verdict == policy.QUARANTINE
    assert why == "bot_not_allowlisted"


def test_unknown_human_quarantined():
    pol = make(BASE)
    assert pol.classify(rec(from_id=777))[0] == policy.QUARANTINE


def test_anonymous_admin_dropped():
    pol = make(BASE)
    verdict, why = pol.classify(rec(from_id=1087968824, from_is_bot=True))
    assert verdict == policy.DROP and why == "anonymous_admin"


def test_private_chat_dropped_even_from_owner():
    pol = make(BASE)
    verdict, why = pol.classify(rec(chat_id=-1006000000000, chat_type="private"))
    assert verdict == policy.DROP and why == "private_chat"


def test_missing_from_id_dropped():
    pol = make(BASE)
    assert pol.classify(rec(from_id=None))[0] == policy.DROP


def test_empty_whitelist_refuses_to_start():
    import pytest
    import policy
    pol = policy.Policy({"CHAT_ID": "-1006000000000"})
    with pytest.raises(policy.ConfigError):
        pol.validate()


def test_missing_chat_id_refuses_to_start():
    import pytest
    pol = policy.Policy({"OWNER_ID": "111"})
    with pytest.raises(policy.ConfigError):
        pol.validate()


def test_positive_chat_id_refuses_to_start():
    import pytest
    pol = policy.Policy({"CHAT_ID": "12345", "OWNER_ID": "111"})
    with pytest.raises(policy.ConfigError):
        pol.validate()


def test_username_in_allowlist_is_a_config_error():
    import pytest
    with pytest.raises(policy.ConfigError):
        policy.Policy({"CHAT_ID": "-1006000000000", "ALLOW_SENDERS": "@someone"})
