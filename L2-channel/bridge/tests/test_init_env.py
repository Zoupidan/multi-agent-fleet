"""init_env.py: the first-run path must fail loudly, not silently."""

from __future__ import annotations

import os
import sys

import pytest


def run(monkeypatch, argv):
    import init_env
    monkeypatch.setattr(sys, "argv", ["init_env.py", *argv])
    return init_env.main()


@pytest.fixture(autouse=True)
def example_in_tmp(bridge, tmp_path, monkeypatch):
    """Render against a copy of config.env.example, so BASE can stay patched.

    The comments in that file are part of the product (they explain why the
    whitelist is not optional), so the test asserts they survive.
    """
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "config.env.example")
    monkeypatch.setattr(bridge, "BASE", str(tmp_path))
    with open(src, encoding="utf-8") as handle:
        body = handle.read()
    with open(tmp_path / "config.env.example", "w", encoding="utf-8") as handle:
        handle.write(body)
    return body


def fake_me(monkeypatch, payload=None):
    import telegram
    monkeypatch.setattr(telegram, "get_me",
                        lambda token: payload or {"id": 999000111, "username": "demo_bot",
                                                  "is_bot": True})


def base_args(tmp_path, bridge):
    token = tmp_path / "tok"
    token.write_text("123456:ABC")
    return ["--token-file", str(token), "--chat-id", "-1006000000000",
            "--owner-id", "111", "--allow-bot-ids", "222,333"]


def test_positive_chat_id_is_refused(tmp_path, bridge, monkeypatch, capsys):
    fake_me(monkeypatch)
    token = tmp_path / "tok"
    token.write_text("123456:ABC")
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, ["--token-file", str(token), "--chat-id", "12345",
                          "--owner-id", "111", "--allow-bot-ids", "222", "--write"])
    assert exc.value.code == 2
    assert "negative" in capsys.readouterr().err


def test_empty_bot_whitelist_is_refused(tmp_path, bridge, monkeypatch, capsys):
    fake_me(monkeypatch)
    token = tmp_path / "tok"
    token.write_text("123456:ABC")
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, ["--token-file", str(token), "--chat-id", "-100",
                          "--owner-id", "111", "--allow-bot-ids", "", "--write"])
    assert exc.value.code == 2
    assert "empty whitelist" in capsys.readouterr().err


def test_non_numeric_id_is_refused(tmp_path, bridge, monkeypatch, capsys):
    fake_me(monkeypatch)
    token = tmp_path / "tok"
    token.write_text("123456:ABC")
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, ["--token-file", str(token), "--chat-id", "-100",
                          "--owner-id", "@someone", "--allow-bot-ids", "222", "--write"])
    assert exc.value.code == 2


def test_dry_run_writes_nothing(tmp_path, bridge, monkeypatch, capsys):
    fake_me(monkeypatch)
    out = run(monkeypatch, base_args(tmp_path, bridge))
    assert out == 0
    assert not os.path.exists(bridge.ENV_FILE)
    assert "dry run" in capsys.readouterr().out


def test_write_produces_a_config_the_policy_accepts(tmp_path, bridge, monkeypatch, capsys):
    import policy
    fake_me(monkeypatch)
    assert run(monkeypatch, base_args(tmp_path, bridge) + ["--write"]) == 0
    cfg = policy.read_env(bridge.ENV_FILE)
    pol = policy.Policy(cfg)
    pol.validate()
    assert pol.chat_id == -1006000000000
    assert pol.allow_senders == {111, 222, 333}


def test_token_never_lands_in_config_env(tmp_path, bridge, monkeypatch, capsys):
    fake_me(monkeypatch)
    assert run(monkeypatch, base_args(tmp_path, bridge) + ["--write"]) == 0
    text = open(bridge.ENV_FILE, encoding="utf-8").read()
    assert "123456:ABC" not in text
    # Only the documented placeholder may mention a token file; no assignment
    # may carry a value, because config.env is what ends up in a backup.
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        assert "TOKEN" not in key.upper() or not value.strip(), stripped


def test_idempotent_second_write_is_identical(tmp_path, bridge, monkeypatch, capsys):
    fake_me(monkeypatch)
    args = base_args(tmp_path, bridge) + ["--write", "--force"]
    assert run(monkeypatch, args) == 0
    first = open(bridge.ENV_FILE, encoding="utf-8").read()
    assert run(monkeypatch, args) == 0
    second = open(bridge.ENV_FILE, encoding="utf-8").read()
    assert first == second


def test_existing_config_requires_force(tmp_path, bridge, monkeypatch, capsys):
    fake_me(monkeypatch)
    open(bridge.ENV_FILE, "w", encoding="utf-8").write("CHAT_ID=-100\n")
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, base_args(tmp_path, bridge) + ["--write"])
    assert exc.value.code == 2
    assert "--force" in capsys.readouterr().err


def test_credential_mode_does_not_write_a_token_file(tmp_path, bridge, monkeypatch, capsys):
    fake_me(monkeypatch)
    token_path = tmp_path / ".token"
    monkeypatch.setattr(bridge, "TOKEN_FILE", str(token_path))
    assert run(monkeypatch, base_args(tmp_path, bridge) + ["--write",
                                                          "--token-credential"]) == 0
    assert not token_path.exists()
    assert "LoadCredential" in capsys.readouterr().out


def test_comments_from_the_example_survive(tmp_path, bridge, monkeypatch, capsys):
    """The example's comments are the explanation of why 0600 is not a boundary.

    A generated file without them invites the next person to delete the line that
    says the token is not protected.
    """
    fake_me(monkeypatch)
    body = open(tmp_path / "config.env.example", encoding="utf-8").read()
    assert run(monkeypatch, base_args(tmp_path, bridge) + ["--write"]) == 0
    text = open(bridge.ENV_FILE, encoding="utf-8").read()
    marker = "permission boundary against a same-uid agent"
    assert marker in body
    assert marker in text


def test_rejected_token_exits_3(tmp_path, bridge, monkeypatch, capsys):
    import telegram
    monkeypatch.setattr(telegram, "get_me",
                        lambda token: (_ for _ in ()).throw(
                            telegram.Unauthorized(401, "Unauthorized", "getMe")))
    token = tmp_path / "tok"
    token.write_text("1:bad")
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, ["--token-file", str(token), "--chat-id", "-100",
                          "--owner-id", "111", "--allow-bot-ids", "222", "--write"])
    assert exc.value.code == 3
    assert "rejected" in capsys.readouterr().err
