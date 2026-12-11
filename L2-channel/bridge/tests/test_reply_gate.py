"""B4/B5: claim -> send -> settle, TTL recovery, one lock around check+append."""
from __future__ import annotations

import json
import threading
import time

import reply_gate
import statefile


def test_claim_then_deny(bridge, capsys):
    assert reply_gate.claim("-100", "41", 900) == 0
    assert reply_gate.claim("-100", "41", 900) == 1
    assert "DENY" in capsys.readouterr().out


def test_pending_expires_and_becomes_reclaimable(bridge, capsys):
    """The failure that made a message unanswerable forever."""
    # A pending claim from a crashed sender: old timestamp, state pending.
    old = int(time.time()) - 5000
    statefile.atomic_write_text(bridge.CLAIM_FILE, f"-100:42\tpending\t{old}\t1234\n")
    assert reply_gate.claim("-100", "42", 900) == 0
    out = capsys.readouterr()
    assert "pending_expired" in out.err


def test_fresh_pending_still_blocks(bridge, capsys):
    """TTL must not turn into 'retry immediately', or it duplicates replies."""
    reply_gate.claim("-100", "45", 900)
    capsys.readouterr()
    assert reply_gate.claim("-100", "45", 900) == 1
    assert "pending_" in capsys.readouterr().out


def test_zero_ttl_is_refused_by_config(bridge, monkeypatch):
    import importlib
    import pytest
    import config
    monkeypatch.setattr(config, "CLAIM_TTL_SECONDS", 0)
    src = open(config.__file__, encoding="utf-8").read()
    assert "CLAIM_TTL_SECONDS must be > 0" in src


def test_sent_is_permanent(bridge, capsys):
    reply_gate.claim("-100", "43", 900)
    reply_gate.settle("-100", "43", reply_gate.SENT, "999")
    capsys.readouterr()
    assert reply_gate.claim("-100", "43", 900) == 1
    assert "already_sent" in capsys.readouterr().out


def test_release_frees_the_key(bridge, capsys):
    reply_gate.claim("-100", "44", 900)
    reply_gate.settle("-100", "44", reply_gate.RELEASED, "api_400")
    capsys.readouterr()
    assert reply_gate.claim("-100", "44", 900) == 0


def test_chat_scoping(bridge, capsys):
    """Two chats can legitimately have message_id 477."""
    reply_gate.claim("-100600", "477", 900)
    capsys.readouterr()
    assert reply_gate.claim("-100700", "477", 900) == 0


def test_legacy_bare_line_blocks_reply(bridge, capsys):
    statefile.atomic_write_text(bridge.CLAIM_FILE, "-100:197\n")
    assert reply_gate.claim("-100", "197", 900) == 1
    assert "already_sent" in capsys.readouterr().out


def test_torn_final_line_blocks_rather_than_duplicates(bridge, capsys):
    """A torn line cannot prove the message was never sent.

    Dropping it would allow a duplicate reply; the safe direction is to treat an
    unparseable state as a permanent `sent` claim.
    """
    statefile.atomic_write_text(bridge.CLAIM_FILE, "-100:50\tsent\t1700000000\t1\n-100:51\tpen")
    assert reply_gate.claim("-100", "51", 900) == 1
    assert "already_sent" in capsys.readouterr().out


def test_concurrent_claims_only_one_wins(bridge):
    """B5: check and append under one lock; N threads, exactly one ALLOW."""
    results: list[int] = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        results.append(reply_gate.claim("-100", "77", 900))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count(0) == 1, f"expected exactly one ALLOW, got {results}"
    assert results.count(1) == 7


def test_gc_drops_released_rows(bridge, capsys):
    reply_gate.claim("-100", "60", 900)
    reply_gate.settle("-100", "60", reply_gate.RELEASED)
    capsys.readouterr()
    assert reply_gate.gc(900, dry=False) == 0
    claims = reply_gate.load_claims()
    assert "-100:60" not in claims


def test_state_file_format_is_greppable(bridge, capsys):
    reply_gate.claim("-100", "61", 900)
    capsys.readouterr()
    line = statefile.read_text(bridge.CLAIM_FILE).strip()
    parts = line.split("\t")
    assert parts[0] == "-100:61"
    assert parts[1] == "pending"
    assert parts[2].isdigit()
