"""B7 send path + B1 broker: rate limit, 401, unknown outcome, choke point.

B1 follow-up: the broker also owns reactions. `react.py` used to read the token
itself, so "only the broker holds the token" was false for `setMessageReaction`;
these tests pin the react op, its refusals, and the one fallback that is allowed.
"""
from __future__ import annotations

import json
import os
import socket
import sys

import pytest

import telegram


def resp(ok, result=None, error_code=200, description="", parameters=None):
    body = {"ok": ok}
    if result is not None:
        body["result"] = result
    if not ok:
        body["error_code"] = error_code
        body["description"] = description
        if parameters:
            body["parameters"] = parameters
    return error_code if not ok else 200, json.dumps(body).encode()


def test_429_is_typed_with_retry_after(fake_transport):
    fake_transport["responses"] = [resp(False, error_code=429, description="Too Many Requests",
                                        parameters={"retry_after": 7})]
    with pytest.raises(telegram.RateLimited) as exc:
        telegram.send_message("t", -100, "hi")
    assert exc.value.retry_after == 7


def test_401_is_typed_as_unauthorized(fake_transport):
    fake_transport["responses"] = [resp(False, error_code=401, description="Unauthorized")]
    with pytest.raises(telegram.Unauthorized):
        telegram.get_updates("t", 0)


def test_404_from_a_bad_token_is_also_fatal(fake_transport):
    """Observed by running poller.py with a placeholder token: 404 Not Found.

    A malformed token does not answer 401; Telegram says the path does not exist.
    Treating it as a generic 4xx would make the poller exit 5 ("unexpected") and
    the watchdog would keep restarting instead of reporting a dead channel.
    """
    fake_transport["responses"] = [resp(False, error_code=404, description="Not Found")]
    with pytest.raises(telegram.Unauthorized) as exc:
        telegram.get_updates("t", 0)
    assert exc.value.error_code == 404


def test_409_is_webhook_conflict(fake_transport):
    fake_transport["responses"] = [resp(False, error_code=409,
                                        description="Conflict: can't use getUpdates")]
    with pytest.raises(telegram.WebhookConflict):
        telegram.get_updates("t", 0)


def test_transport_error_is_transient_not_a_400(fake_transport):
    fake_transport["responses"] = [telegram.Transient("connection reset")]
    with pytest.raises(telegram.Transient):
        telegram.get_updates("t", 0)


def test_token_never_appears_in_the_body(fake_transport):
    fake_transport["responses"] = [resp(True, {"message_id": 7})]
    telegram.send_message("SECRET-TOKEN", -100, "hello")
    call = fake_transport["calls"][0]
    assert b"SECRET-TOKEN" not in (call["payload"] or b"")


# -- broker ---------------------------------------------------------------
def test_broker_refuses_to_choose_a_chat_id():
    import broker
    b = broker.Broker("unused", tls_token="x")
    out = b.handle_request({"op": "send", "text": "hi", "chat_id": 999}, -100)
    assert out == {"ok": False, "error": "chat_id_is_not_negotiable"}


def test_broker_rejects_empty_and_oversized():
    import broker
    b = broker.Broker("unused", tls_token="x")
    assert b.handle_request({"op": "send", "text": "  "}, -100)["error"] == "empty_text"
    assert b.handle_request({"op": "send", "text": "x" * 5000}, -100)["error"] == "too_long"


def test_broker_rate_limits_locally(fake_transport, monkeypatch):
    import broker
    fake_transport["responses"] = [resp(True, {"message_id": i}) for i in range(100)]
    b = broker.Broker("unused", tls_token="x")
    monkeypatch.setattr(broker, "RATE_MAX_SENDS", 3)
    oks = [b.handle_request({"op": "send", "text": "hi"}, -100)["ok"] for _ in range(5)]
    assert oks == [True, True, True, False, False]


def test_react_op_refuses_to_choose_a_chat_id():
    """Same choke point as send: a reaction must not be aimable at another chat."""
    import broker
    b = broker.Broker("unused", tls_token="x")
    out = b.handle_request({"op": "react", "message_id": 5, "emoji": "\U0001F44D",
                            "chat_id": 999}, -100)
    assert out == {"ok": False, "error": "chat_id_is_not_negotiable"}


def test_react_op_rejects_a_bad_message_id():
    import broker
    b = broker.Broker("unused", tls_token="x")
    for bad in (0, -1, "7", 3.5, None, True):
        out = b.handle_request({"op": "react", "message_id": bad, "emoji": "\U0001F44D"}, -100)
        assert out["ok"] is False, bad
        assert out["error"] == "bad_message_id", bad


def test_react_op_rejects_an_oversized_or_empty_emoji():
    import broker
    b = broker.Broker("unused", tls_token="x")
    assert b.handle_request({"op": "react", "message_id": 5, "emoji": ""}, -100)["error"] \
        == "empty_emoji"
    assert b.handle_request({"op": "react", "message_id": 5}, -100)["error"] == "empty_emoji"
    out = b.handle_request({"op": "react", "message_id": 5, "emoji": "x" * 9}, -100)
    assert out == {"ok": False, "error": "emoji_too_long", "limit": 8}


def test_react_shares_the_send_rate_window(fake_transport, monkeypatch):
    """One window, not one per op: otherwise alternating send/react doubles the
    request rate while both look compliant."""
    import broker
    fake_transport["responses"] = [resp(True, {"message_id": i}) for i in range(20)] \
        + [resp(True, True) for _ in range(20)]
    b = broker.Broker("unused", tls_token="x")
    monkeypatch.setattr(broker, "RATE_MAX_SENDS", 2)
    assert b.handle_request({"op": "send", "text": "hi"}, -100)["ok"] is True
    assert b.handle_request({"op": "react", "message_id": 5, "emoji": "\U0001F44D"},
                            -100)["ok"] is True
    third = b.handle_request({"op": "react", "message_id": 5, "emoji": "\U0001F44D"}, -100)
    assert third["error"] == "rate_limited"


def test_react_op_maps_api_error_and_transient_to_the_send_shapes(fake_transport):
    import broker
    import telegram
    b = broker.Broker("unused", tls_token="x")
    fake_transport["responses"] = [resp(False, error_code=400,
                                        description="Bad Request: REACTION_INVALID")]
    out = b.handle_request({"op": "react", "message_id": 5, "emoji": "\u2705"}, -100)
    assert out == {"ok": False, "error": "api_error", "error_code": 400,
                   "description": "Bad Request: REACTION_INVALID"}

    fake_transport["responses"] = [telegram.Transient("reset")]
    out = b.handle_request({"op": "react", "message_id": 5, "emoji": "\U0001F44D"}, -100)
    assert out["error"] == "unknown_maybe_sent"


def test_react_op_logs_one_line_like_send(bridge, fake_transport, tmp_path, monkeypatch):
    import broker
    log_path = tmp_path / "broker.log"

    def write_log(msg):
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(msg + "\n")

    monkeypatch.setattr(broker, "log", write_log)
    fake_transport["responses"] = [resp(True, True)]
    b = broker.Broker("unused", tls_token="x")
    assert b.handle_request({"op": "react", "message_id": 77, "emoji": "\U0001F44D"},
                            -100)["ok"] is True
    lines = [ln for ln in log_path.read_text(encoding="utf-8").splitlines() if "react" in ln]
    assert len(lines) == 1 and "mid=77" in lines[0]


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="no AF_UNIX on this platform")
def test_broker_roundtrip_over_unix_socket(fake_transport, tmp_path):
    import broker
    fake_transport["responses"] = [resp(True, {"message_id": 4242})]
    path = str(tmp_path / "b.sock")
    b = broker.Broker(path, tls_token="x")
    b.start(-100, backlog=2)
    try:
        out = broker.call(path, {"op": "send", "text": "ping"}, timeout=5)
        assert out == {"ok": True, "message_id": 4242}
        assert broker.available(path) is True
    finally:
        b.stop()


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="no AF_UNIX on this platform")
def test_react_roundtrip_over_unix_socket(fake_transport, tmp_path):
    """Same wire path react.py uses, end to end over a real socket.

    Skipped on this Windows host (no AF_UNIX in this CPython build); it is the
    only test here that proves the op survives serialisation.
    """
    import broker
    fake_transport["responses"] = [resp(True, True)]
    path = str(tmp_path / "r.sock")
    b = broker.Broker(path, tls_token="x")
    b.start(-100, backlog=2)
    try:
        assert broker.react(31, "\U0001F44D", socket_path=path) == {"ok": True, "message_id": 31}
        refused = broker.call(path, {"op": "react", "message_id": 31, "emoji": "\U0001F44D",
                                     "chat_id": 1}, timeout=5)
        assert refused == {"ok": False, "error": "chat_id_is_not_negotiable"}
    finally:
        b.stop()


# -- react.py -------------------------------------------------------------
def _no_socket(monkeypatch, bridge, tmp_path):
    """Point the broker socket somewhere empty so `available()` is False."""
    import broker
    monkeypatch.setenv("FLEET_BROKER_SOCKET", str(tmp_path / "absent.sock"))
    assert broker.available() is False


def test_react_prefers_the_broker_and_never_touches_the_token(bridge, fake_transport,
                                                              monkeypatch, tmp_path, capsys):
    """With a broker, the token must not be read at all -- that is B1."""
    import broker
    import config
    import react

    seen = {}
    monkeypatch.setattr(broker, "available", lambda path=None: True)
    monkeypatch.setattr(broker, "react", lambda mid, emoji, socket_path=None:
                        seen.update(mid=mid, emoji=emoji) or {"ok": True})
    monkeypatch.setattr(config, "token", lambda: pytest.fail("token read with a broker up"))
    monkeypatch.setattr(sys, "argv", ["react.py", "42", "\U0001F44D"])
    assert react.main() == 0
    assert seen == {"mid": 42, "emoji": "\U0001F44D"}
    captured = capsys.readouterr()
    assert "token read locally" not in captured.err
    assert fake_transport["calls"] == []


def test_react_fallback_reads_the_token_locally_and_says_so(bridge, fake_transport,
                                                            monkeypatch, tmp_path, capsys):
    """No socket at all is the one case where the direct path is allowed; the
    warning line is the point of the test, because a silent fallback is how the
    second token path came back last time."""
    import react

    _no_socket(monkeypatch, bridge, tmp_path)
    fake_transport["responses"] = [resp(True, True)]
    monkeypatch.setattr(sys, "argv", ["react.py", "42"])
    assert react.main() == 0
    captured = capsys.readouterr()
    assert "no broker socket; token read locally" in captured.err
    assert json.loads(captured.out) == {"ok": True}
    assert len(fake_transport["calls"]) == 1
    assert "setMessageReaction" in fake_transport["calls"][0]["url"]


def test_react_refuses_when_a_socket_exists_but_does_not_answer(bridge, fake_transport,
                                                                monkeypatch, tmp_path, capsys):
    """A dead socket is a broken broker, not a missing one: falling back there
    would hand the token to a second process exactly when it matters."""
    import broker
    import react

    path = tmp_path / "dead.sock"
    path.write_bytes(b"")  # exists, but nothing listens
    monkeypatch.setenv("FLEET_BROKER_SOCKET", str(path))
    monkeypatch.setattr(broker, "available", lambda path=None: False)
    monkeypatch.setattr(sys, "argv", ["react.py", "42"])
    assert react.main() == 2
    assert fake_transport["calls"] == [], "a refusal must not reach the API"
    assert "does not answer" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [
    ["react.py"],                    # no argument at all
    ["react.py", "abc"],             # not a number
    ["react.py", "0"],               # ids start at 1
    ["react.py", "-3"],              # isdigit() rejects the sign, still 2
    ["react.py", "1", ""],           # empty emoji
    ["react.py", "1", "x" * 9],      # longer than any reaction
])
def test_react_usage_errors_exit_2_without_a_token(bridge, fake_transport, monkeypatch,
                                                   tmp_path, capsys, argv):
    """The brief's check: `react.py 1 --help-or-invalid` must be exit 2 and must
    not need credentials -- a usage error is not worth a token read."""
    import config
    import react

    _no_socket(monkeypatch, bridge, tmp_path)
    monkeypatch.delenv("TG_TOKEN", raising=False)
    monkeypatch.setattr(config, "TOKEN_FILE", str(tmp_path / "absent-token"))
    monkeypatch.setattr(sys, "argv", argv)
    assert react.main() == 2
    assert fake_transport["calls"] == []
    assert "refusing" in capsys.readouterr().err or argv == ["react.py"]


def test_react_broker_api_error_is_exit_1(bridge, fake_transport, monkeypatch, capsys):
    import broker
    import react

    monkeypatch.setattr(broker, "available", lambda path=None: True)

    def refuse(mid, emoji, socket_path=None):
        raise broker.BrokerError({"ok": False, "error": "api_error", "error_code": 400,
                                  "description": "Bad Request: REACTION_INVALID"})
    monkeypatch.setattr(broker, "react", refuse)
    monkeypatch.setattr(sys, "argv", ["react.py", "9", "\u2705"])
    assert react.main() == 1
    assert json.loads(capsys.readouterr().out)["error_code"] == 400


def test_react_broker_unknown_outcome_is_exit_3(bridge, monkeypatch, capsys):
    import broker
    import react

    monkeypatch.setattr(broker, "available", lambda path=None: True)

    def boom(mid, emoji, socket_path=None):
        raise broker.BrokerError({"ok": False, "error": "unknown_maybe_sent",
                                  "description": "reset"})
    monkeypatch.setattr(broker, "react", boom)
    monkeypatch.setattr(sys, "argv", ["react.py", "9"])
    assert react.main() == 3
    assert json.loads(capsys.readouterr().out)["error"] == "transport"
