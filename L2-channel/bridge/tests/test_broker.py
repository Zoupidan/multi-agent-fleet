"""B7 send path + B1 broker: rate limit, 401, unknown outcome, choke point."""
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
