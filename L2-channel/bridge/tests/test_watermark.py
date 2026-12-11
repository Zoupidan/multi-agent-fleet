"""B6: the watermark moves only after a successful wake; truncation is visible."""
from __future__ import annotations

import json

import statefile


def seed(config, ids):
    for uid in ids:
        statefile.append_jsonl(config.INBOX, {
            "update_id": uid, "chat_id": config.CHAT_ID, "chat_type": "supergroup",
            "from_id": 111, "from_is_bot": False, "message_id": uid, "text": f"m{uid}",
        })


def test_idle_when_nothing_new(bridge, tmp_path, capsys):
    import inbox_batch
    seed(bridge, [10, 11])
    inbox_batch.save_watermark(11)
    out = tmp_path / "batch.json"
    rc = inbox_batch.collect(str(out), cap=20, allow_partial=False, dry=False)
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["hint"] == "idle"
    assert payload["eligible_count"] == 0


def test_collect_does_not_advance_watermark(bridge, tmp_path, capsys):
    """The B6 core: collect must be side-effect free on the watermark."""
    import inbox_batch
    seed(bridge, [20, 21, 22])
    inbox_batch.save_watermark(19)
    out = tmp_path / "batch.json"
    inbox_batch.collect(str(out), cap=20, allow_partial=False, dry=False)
    capsys.readouterr()
    assert inbox_batch.load_watermark() == 19, "collect moved the watermark"
    assert out.exists()


def test_commit_after_wake_advances(bridge, tmp_path, capsys):
    import inbox_batch
    seed(bridge, [30, 31])
    inbox_batch.save_watermark(29)
    out = tmp_path / "batch.json"
    inbox_batch.collect(str(out), cap=20, allow_partial=False, dry=False)
    capsys.readouterr()
    assert inbox_batch.commit(str(out), dry=False) == 0
    assert inbox_batch.load_watermark() == 31
    assert not out.exists()


def test_failed_wake_replays_same_batch(bridge, tmp_path, capsys):
    """Simulate: collect -> wake fails (no commit) -> next tick sees the same rows."""
    import inbox_batch
    seed(bridge, [40, 41, 42])
    inbox_batch.save_watermark(39)
    out = tmp_path / "batch.json"

    inbox_batch.collect(str(out), cap=20, allow_partial=False, dry=False)
    capsys.readouterr()
    # wake fails: caller never commits.
    assert inbox_batch.load_watermark() == 39

    inbox_batch.collect(str(out), cap=20, allow_partial=False, dry=False)
    second = json.loads(capsys.readouterr().out)
    assert second["eligible_count"] == 3
    assert [m["update_id"] for m in second["messages"]] == [40, 41, 42]


def test_truncation_is_explicit_not_silent(bridge, tmp_path, capsys):
    """Past the cap the old code did eligible[-20:] and reported only a count."""
    import inbox_batch
    seed(bridge, list(range(100, 130)))  # 30 messages
    inbox_batch.save_watermark(99)
    out = tmp_path / "batch.json"

    rc = inbox_batch.collect(str(out), cap=20, allow_partial=False, dry=False)
    payload = json.loads(capsys.readouterr().out)
    assert rc == 3, "silent truncation must be a visible failure"
    assert payload["truncated"] is True
    assert payload["remaining"] == 10
    assert "exceeds MAX_WAKE_BATCH" in payload["error"]
    assert len(payload["messages"]) == 20


def test_truncation_with_allow_partial_still_flags(bridge, tmp_path, capsys):
    import inbox_batch
    seed(bridge, list(range(200, 230)))
    inbox_batch.save_watermark(199)
    out = tmp_path / "batch.json"
    rc = inbox_batch.collect(str(out), cap=20, allow_partial=True, dry=False)
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["truncated"] is True and payload["remaining"] == 10
    assert len(payload["messages"]) == 20


def test_batch_sorted_by_update_id(bridge, tmp_path, capsys):
    import inbox_batch
    seed(bridge, [55, 53, 54])
    inbox_batch.save_watermark(52)
    out = tmp_path / "batch.json"
    inbox_batch.collect(str(out), cap=20, allow_partial=False, dry=False)
    payload = json.loads(capsys.readouterr().out)
    assert [m["update_id"] for m in payload["messages"]] == [53, 54, 55]
