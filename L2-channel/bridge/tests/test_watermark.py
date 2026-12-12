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
    assert payload["omitted"] == 10
    assert "exceeds MAX_WAKE_BATCH" in payload["error"]
    assert len(payload["messages"]) == 20

    # The refusal must not have consumed anything: the same 20 come back.
    inbox_batch.collect(str(out), cap=20, allow_partial=False, dry=False)
    again = json.loads(capsys.readouterr().out)
    assert [m["update_id"] for m in again["messages"]] == list(range(100, 120))


def test_truncation_with_allow_partial_still_flags(bridge, tmp_path, capsys):
    import inbox_batch
    seed(bridge, list(range(200, 230)))
    inbox_batch.save_watermark(199)
    out = tmp_path / "batch.json"
    rc = inbox_batch.collect(str(out), cap=20, allow_partial=True, dry=False)
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["truncated"] is True and payload["remaining"] == 10
    assert payload["omitted"] == 10
    assert len(payload["messages"]) == 20


def test_allow_partial_delivers_backlog_in_two_rounds_without_loss(bridge, tmp_path, capsys):
    """B6 again: the watermark must follow the delivered rows, not the backlog.

    Old code wrote max(fresh) on a capped batch, so rows 20..29 of a 30-row
    backlog were skipped by the watermark and never delivered by anyone.
    """
    import inbox_batch
    ids = list(range(300, 330))  # 30 rows, cap 20 -> 20 then 10
    seed(bridge, ids)
    inbox_batch.save_watermark(299)
    out = tmp_path / "batch.json"
    seen = []

    for round_no in (1, 2):
        rc = inbox_batch.collect(str(out), cap=20, allow_partial=True, dry=False)
        payload = json.loads(capsys.readouterr().out)
        assert rc == 0, f"round {round_no} should be allowed"
        assert payload["truncated"] is (round_no == 1)
        seen.extend(m["update_id"] for m in payload["messages"])
        assert inbox_batch.commit(str(out), dry=False) == 0
        capsys.readouterr()

    assert seen == ids, "gap or duplicate across the two rounds"
    assert inbox_batch.load_watermark() == ids[-1]
    assert inbox_batch.collect(str(out), cap=20, allow_partial=True, dry=False) == 0
    assert json.loads(capsys.readouterr().out)["hint"] == "idle"


def test_max_update_id_is_last_delivered_not_global_max(bridge, tmp_path, capsys):
    """A capped batch may only claim the rows it actually carries."""
    import inbox_batch
    seed(bridge, list(range(400, 430)))
    inbox_batch.save_watermark(399)
    out = tmp_path / "batch.json"

    inbox_batch.collect(str(out), cap=20, allow_partial=True, dry=False)
    payload = json.loads(capsys.readouterr().out)
    assert payload["max_update_id"] == 419
    assert payload["max_update_id"] == max(m["update_id"] for m in payload["messages"])
    assert payload["max_update_id"] != 429, "watermark jumped over undelivered rows"

    # And commit trusts the payload, so the watermark lands on 419, not 429.
    assert inbox_batch.commit(str(out), dry=False) == 0
    assert inbox_batch.load_watermark() == 419


def test_commit_refuses_batch_whose_watermark_is_ahead_of_messages(bridge, tmp_path, capsys):
    """A hand-edited or torn batch must not be able to skip messages."""
    import inbox_batch
    seed(bridge, [500, 501, 502])
    inbox_batch.save_watermark(499)
    out = tmp_path / "batch.json"
    # cap=2 so the batch legitimately ends at 501 and 502 stays undelivered;
    # bumping max_update_id to 502 is exactly the "jump the watermark" edit.
    inbox_batch.collect(str(out), cap=2, allow_partial=True, dry=False)
    capsys.readouterr()

    payload = json.loads(out.read_text())
    payload["max_update_id"] = 502  # messages still end at 501
    out.write_text(json.dumps(payload))

    assert inbox_batch.commit(str(out), dry=False) == 2
    assert "mismatch" in json.loads(capsys.readouterr().out)["error"]
    assert inbox_batch.load_watermark() == 499, "watermark advanced on a bad batch"


def test_batch_sorted_by_update_id(bridge, tmp_path, capsys):
    import inbox_batch
    seed(bridge, [55, 53, 54])
    inbox_batch.save_watermark(52)
    out = tmp_path / "batch.json"
    inbox_batch.collect(str(out), cap=20, allow_partial=False, dry=False)
    payload = json.loads(capsys.readouterr().out)
    assert [m["update_id"] for m in payload["messages"]] == [53, 54, 55]
