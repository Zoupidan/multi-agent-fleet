"""End-to-end shape: the poller writes, the gate decides, the sender sends once.

The transport is scripted, so this is a *behavioural* test, not a live test. It
proves the wiring and the ordering; it cannot prove Telegram's real answers, and
the docs say so.
"""
from __future__ import annotations

import json
import os
import sys
import time

import statefile


def resp(ok, result=None, error_code=200, description="", parameters=None):
    body = {"ok": ok}
    if result is not None:
        body["result"] = result
    if not ok:
        body["error_code"] = error_code
        body["description"] = description
        if parameters:
            body["parameters"] = parameters
    return (error_code if not ok else 200), json.dumps(body).encode()


def update(uid, chat=-1006000000000, frm=111, is_bot=False, mid=None, text="go"):
    return {
        "update_id": uid,
        "message": {
            "message_id": mid or uid,
            "date": 1700000000,
            "chat": {"id": chat, "type": "supergroup", "title": "cmd"},
            "from": {"id": frm, "is_bot": is_bot, "first_name": "x"},
            "text": text,
        },
    }


def make_policy(bridge, monkeypatch):
    import policy
    pol = policy.Policy({
        "CHAT_ID": str(bridge.CHAT_ID),
        "OWNER_ID": "111",
        "ALLOW_BOT_IDS": "222",
    })
    pol.validate()
    return pol


def test_allowed_message_lands_in_inbox(bridge, monkeypatch):
    import poller
    pol = make_policy(bridge, monkeypatch)
    poller.handle([update(10)], pol)
    rows = statefile.read_jsonl(bridge.INBOX)
    assert len(rows) == 1 and rows[0]["update_id"] == 10
    assert poller.load_offset() == 11


def test_foreign_group_never_touches_inbox(bridge, monkeypatch):
    import poller
    pol = make_policy(bridge, monkeypatch)
    poller.handle([update(20, chat=-1009999, frm=222, is_bot=True)], pol)
    assert statefile.read_jsonl(bridge.INBOX) == []
    assert poller.load_offset() == 21, "offset must still advance or we loop forever"
    assert os.path.exists(bridge.AUDIT)


def test_unknown_bot_goes_to_quarantine_only(bridge, monkeypatch):
    import poller
    pol = make_policy(bridge, monkeypatch)
    poller.handle([update(30, frm=999, is_bot=True)], pol)
    assert statefile.read_jsonl(bridge.INBOX) == []
    q = statefile.read_jsonl(bridge.QUARANTINE)
    assert len(q) == 1 and q[0]["reason"] == "bot_not_allowlisted"


def test_batch_then_commit_then_inbox_is_idle(bridge, monkeypatch, tmp_path, capsys):
    import inbox_batch
    import poller
    pol = make_policy(bridge, monkeypatch)
    poller.handle([update(40), update(41)], pol)
    batch = tmp_path / "b.json"
    inbox_batch.collect(str(batch), 20, False, False)
    payload = json.loads(capsys.readouterr().out)
    assert payload["eligible_count"] == 2
    inbox_batch.commit(str(batch), False)
    capsys.readouterr()  # drop the commit line so the next read is the collect
    inbox_batch.collect(str(batch), 20, False, False)
    assert json.loads(capsys.readouterr().out)["hint"] == "idle"


def test_send_once_then_refuse_second(bridge, fake_transport, monkeypatch, capsys):
    """The 2026-12-04 duplicate: msg 199 and 201 both approved one submission."""
    import send
    fake_transport["responses"] = [resp(True, {"message_id": 199})]
    monkeypatch.setattr(sys, "argv", ["send.py", "approved", "197"])
    assert send.main() == 0
    capsys.readouterr()

    monkeypatch.setattr(sys, "argv", ["send.py", "approved again", "197"])
    assert send.main() == 1
    captured = capsys.readouterr()
    assert "SKIP" in captured.err
    assert len(statefile.read_jsonl(bridge.SENT)) == 1


def test_unknown_outcome_leaves_claim_pending_but_recovers(bridge, fake_transport,
                                                           monkeypatch, capsys):
    """Exit 3 = may have landed: do not resend now, but the TTL frees it later."""
    import reply_gate
    import send
    import telegram

    fake_transport["responses"] = [telegram.Transient("RemoteDisconnected")]
    monkeypatch.setattr(sys, "argv", ["send.py", "hello", "300"])
    assert send.main() == 3
    rows = statefile.read_jsonl(bridge.SENT)
    assert rows[-1]["status"] == "unknown_maybe_sent"
    capsys.readouterr()

    # Immediately after: still pending, so a second attempt is refused (no dupes).
    monkeypatch.setattr(sys, "argv", ["send.py", "hello again", "300"])
    assert send.main() == 1
    capsys.readouterr()

    # After the TTL the key is reclaimable: this is the B4 fix.
    claims = reply_gate.load_claims()
    old = int(time.time()) - 5000
    claims[f"{bridge.CHAT_ID}:300"] = {"state": reply_gate.PENDING, "ts": old, "meta": "1"}
    reply_gate.save_claims(claims)
    fake_transport["responses"] = [resp(True, {"message_id": 301})]
    monkeypatch.setattr(sys, "argv", ["send.py", "hello finally", "300"])
    assert send.main() == 0


def test_definite_api_error_releases_the_key(bridge, fake_transport, monkeypatch, capsys):
    import send
    fake_transport["responses"] = [resp(False, error_code=400,
                                        description="Bad Request: message is too long")]
    monkeypatch.setattr(sys, "argv", ["send.py", "boom", "400"])
    assert send.main() == 1
    capsys.readouterr()
    import reply_gate
    assert reply_gate.load_claims()[f"{bridge.CHAT_ID}:400"]["state"] == reply_gate.RELEASED


def test_no_token_means_no_send(bridge, monkeypatch, capsys):
    import send
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.delenv("TG_TOKEN", raising=False)
    monkeypatch.setattr(bridge, "TOKEN_FILE", "/nonexistent/.token")
    monkeypatch.setattr(sys, "argv", ["send.py", "hi"])
    assert send.main() == 2
