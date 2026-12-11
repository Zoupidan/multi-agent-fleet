"""Small Telegram Bot API client with *typed* failures.

The pre-fix code caught `Exception` and slept 5 seconds. That collapses four
very different situations into one:

* 401 Unauthorized  -> the token is wrong/revoked. Retrying forever hides a dead
                       channel from the watchdog and burns the update queue
                       (Telegram drops updates after ~24h).
* 429 Too Many       -> must sleep exactly `parameters.retry_after` seconds.
  Requests             Retrying sooner is what turns a short throttle into a
                       ban, and the docs forbid working around it.
* 409 Conflict       -> a webhook is set; `getUpdates` cannot be used. Call
                       `deleteWebhook` once, then continue.
* transport error    -> genuinely transient: back off.

Every one of those now has a name and a distinct exit path. `TRANSPORT` is a
module-level seam so tests can drive all four without a network.
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request

API_ROOT = "https://api.telegram.org"
DEFAULT_TIMEOUT = 30.0


class ApiError(RuntimeError):
    def __init__(self, error_code: int, description: str, method: str, payload=None):
        super().__init__(f"{method}: {error_code} {description}")
        self.error_code = error_code
        self.description = description
        self.method = method
        self.payload = payload or {}

    @property
    def retry_after(self) -> int | None:
        params = self.payload.get("parameters") or {}
        value = params.get("retry_after")
        return int(value) if isinstance(value, (int, float, str)) else None

    @property
    def migrate_to_chat_id(self) -> int | None:
        params = self.payload.get("parameters") or {}
        value = params.get("migrate_to_chat_id")
        return int(value) if isinstance(value, (int, float, str)) else None


class Unauthorized(ApiError):
    """401/403: token invalid or bot blocked. Not retryable."""


class RateLimited(ApiError):
    """429: honour retry_after, never tighten the loop."""


class WebhookConflict(ApiError):
    """409: deleteWebhook first."""


class BadRequest(ApiError):
    """400/other 4xx except 401/403/409/429: our payload is wrong. Not retryable."""


class Transient(RuntimeError):
    """Transport-level failure: DNS, TLS, reset, timeout."""


def _urllib_transport(url: str, payload: bytes | None, timeout: float,
                      headers: dict[str, str]) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=payload, headers=headers,
                                     method="POST" if payload is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read()
        except Exception:  # noqa: BLE001 - body is best-effort
            pass
        return int(exc.code), body
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
        raise Transient(str(exc)) from exc


# Seam for tests.
TRANSPORT = _urllib_transport


def _build_url(token: str, method: str, params: dict | None, as_json: bool) -> tuple[str, bytes | None, dict]:
    base = f"{API_ROOT}/bot{token}/{method}"
    headers = {"User-Agent": "fleet-bridge/2"}
    if params is None:
        return base, None, headers
    if as_json:
        headers["Content-Type"] = "application/json"
        return base, json.dumps(params, ensure_ascii=False).encode("utf-8"), headers
    return base + "?" + urllib.parse.urlencode(params), None, headers


def call(token: str, method: str, params: dict | None = None, *,
         as_json: bool = False, timeout: float = DEFAULT_TIMEOUT):
    url, payload, headers = _build_url(token, method, params, as_json)
    status, body = TRANSPORT(url, payload, timeout, headers)
    try:
        data = json.loads(body.decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001
        data = {}
    if status == 200 and isinstance(data, dict) and data.get("ok"):
        return data.get("result")
    code = int(data.get("error_code") or status or 0)
    description = str(data.get("description") or f"http {status}")
    if code in (401, 403, 404):
        # 404 is what a malformed/truncated token returns ("Not Found"), not just
        # 401. Observed by running poller.py with a placeholder token. All three
        # mean the same thing operationally: the channel is dead, stop loudly.
        raise Unauthorized(code, description, method, data)
    if code == 429:
        raise RateLimited(code, description, method, data)
    if code == 409:
        raise WebhookConflict(code, description, method, data)
    raise BadRequest(code, description, method, data)


def get_updates(token: str, offset: int, timeout: int = 50,
                allowed_updates: list[str] | None = None, limit: int = 100):
    params = {"offset": offset, "timeout": timeout, "limit": limit}
    if allowed_updates:
        params["allowed_updates"] = json.dumps(allowed_updates)
    return call(token, "getUpdates", params, timeout=timeout + 20)


def delete_webhook(token: str):
    return call(token, "deleteWebhook", {"drop_pending_updates": "false"})


def send_message(token: str, chat_id: int, text: str, reply_to: int | None = None,
                 timeout: float = DEFAULT_TIMEOUT):
    params = {"chat_id": chat_id, "text": text}
    if reply_to:
        params["reply_to_message_id"] = reply_to
    return call(token, "sendMessage", params, timeout=timeout)


def set_reaction(token: str, chat_id: int, message_id: int, emoji: str,
                 timeout: float = DEFAULT_TIMEOUT):
    return call(token, "setMessageReaction", {
        "chat_id": chat_id, "message_id": message_id,
        "reaction": [{"type": "emoji", "emoji": emoji}],
    }, as_json=True, timeout=timeout)


def get_me(token: str):
    return call(token, "getMe")
