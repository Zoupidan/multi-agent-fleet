#!/usr/bin/env python3
"""Token broker: the only process that holds the token.

Why a broker instead of "put the token somewhere safer"
-----------------------------------------------------
There is no filesystem location that hides a secret from a process running as
root on the same host. `0600` stops a backup, not a `cat`. systemd
`LoadCredential=` is better (the service gets a 0400 copy on a private tmpfs and
the source file stays root-only) but root can read that tmpfs too.

So the honest statement is: **in-cell, with the agent as root, no token placement
is a boundary.** What *is* achievable, and what this file does:

  * the token stops existing anywhere the agent's shell naturally reaches
    (no `.token` in the workspace, no token in an env var, no token in a command
    line, no token in the hook payload);
  * every send goes through one choke point with one fixed chat_id, so an
    injection cannot redirect traffic to an attacker's chat;
  * the broker can run as its own uid (`User=fleetbot`, `DynamicUser=yes`) or on
    a different host, and *then* the permission is a real boundary.

The doc must say exactly that. "Token is safe because it is 0600" is the
sentence that B1 was; it is not allowed back in.

Protocol
--------
AF_UNIX stream, one JSON object per line.

    -> {"op": "ping"}
    <- {"ok": true, "chat_id": -100..., "pid": 123}
    -> {"op": "send", "text": "...", "reply_to": 41}
    <- {"ok": true, "message_id": 99}
    <- {"ok": false, "error": "rate_limited", "retry_after": 5}
    -> {"op": "react", "message_id": 99, "emoji": "\ud83d\udc4d"}
    <- {"ok": true, "message_id": 99}

There is deliberately no `op` that accepts a chat_id. The broker sends to its own
configured chat or refuses; that is the whole point of the choke point.

`react` exists because the choke point was a lie for reactions: `react.py` used to
read the token itself and post `setMessageReaction` directly, so the token lived in
two processes. Anything that needs the token has to come through here, or the claim
"only the broker holds the token" is false again.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time

import config
import statefile
import telegram
from telegram import ApiError, Transient

MAX_LINE = 64 * 1024
DEFAULT_SOCKET_NAME = "tgbot-broker.sock"
RATE_WINDOW = 60
RATE_MAX_SENDS = 30

# Telegram counts a reaction as one emoji from a fixed set. A long string here is
# not a reaction, it is a caller bug (or an attempt to smuggle a payload through
# the field), so it is refused before any request is built.
MAX_EMOJI_CHARS = 8


def default_socket_path() -> str:
    explicit = os.environ.get("FLEET_BROKER_SOCKET")
    if explicit:
        return explicit
    return os.path.join(config.STATE_DIR, DEFAULT_SOCKET_NAME)


def log(msg: str) -> None:
    path = os.path.join(config.BASE, "broker.log")
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n"
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass


class Broker:
    def __init__(self, socket_path: str, tls_token: str | None = None):
        self.socket_path = socket_path
        self._token = tls_token
        self._sends: list[float] = []
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None

    # -- token ---------------------------------------------------------
    def token(self) -> str:
        if self._token is None:
            self._token = config.token()
            log(f"token loaded, boundary={config.describe_boundary()}")
        return self._token

    # -- local rate window ---------------------------------------------
    def _take_send_slot(self) -> dict | None:
        """Charge one call against the shared window, or return the refusal.

        Shared on purpose: a reaction is an API call like any other, so if the
        window were per-op a caller could double the request rate by alternating
        send and react. The counter is `_sends` for that historical reason.
        """
        now = time.time()
        with self._lock:
            self._sends = [t for t in self._sends if now - t < RATE_WINDOW]
            if len(self._sends) >= RATE_MAX_SENDS:
                return {"ok": False, "error": "rate_limited", "retry_after": RATE_WINDOW}
            self._sends.append(now)
        return None

    # -- request handling ----------------------------------------------
    def handle_request(self, req: dict, chat_id: int) -> dict:
        op = req.get("op")
        if op == "ping":
            return {"ok": True, "chat_id": chat_id, "pid": os.getpid()}
        if op == "react":
            return self._handle_react(req, chat_id)
        if op != "send":
            return {"ok": False, "error": "unknown_op"}
        if "chat_id" in req:
            return {"ok": False, "error": "chat_id_is_not_negotiable"}
        text = req.get("text")
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "error": "empty_text"}
        if len(text) > 4096:
            return {"ok": False, "error": "too_long", "limit": 4096}
        reply_to = req.get("reply_to")
        if reply_to is not None and not isinstance(reply_to, int):
            return {"ok": False, "error": "reply_to_must_be_int"}

        refused = self._take_send_slot()
        if refused is not None:
            return refused

        try:
            result = telegram.send_message(self.token(), chat_id, text, reply_to)
        except ApiError as exc:
            log(f"send api_error {exc.error_code} {exc.description}")
            out = {"ok": False, "error": "api_error", "error_code": exc.error_code,
                   "description": exc.description}
            if exc.retry_after is not None:
                out["retry_after"] = exc.retry_after
            return out
        except Transient as exc:
            log(f"send unknown outcome: {exc!r}")
            return {"ok": False, "error": "unknown_maybe_sent", "description": str(exc)}

        mid = result.get("message_id") if isinstance(result, dict) else None
        log(f"sent chat={chat_id} mid={mid} reply_to={reply_to} len={len(text)}")
        return {"ok": True, "message_id": mid}

    def _handle_react(self, req: dict, chat_id: int) -> dict:
        """Reaction variant of `send`: same chat_id refusal, same error shapes.

        The chat_id is the one the broker was started with, never the caller's,
        so a reaction cannot be aimed at another chat either.
        """
        if "chat_id" in req:
            return {"ok": False, "error": "chat_id_is_not_negotiable"}
        message_id = req.get("message_id")
        # bool is an int subclass; True must not become message_id 1.
        if isinstance(message_id, bool) or not isinstance(message_id, int) or message_id <= 0:
            return {"ok": False, "error": "bad_message_id",
                    "detail": "message_id must be an int > 0"}
        emoji = req.get("emoji")
        if not isinstance(emoji, str) or not emoji.strip():
            return {"ok": False, "error": "empty_emoji"}
        if len(emoji) > MAX_EMOJI_CHARS:
            return {"ok": False, "error": "emoji_too_long", "limit": MAX_EMOJI_CHARS}

        refused = self._take_send_slot()
        if refused is not None:
            return refused

        try:
            telegram.set_reaction(self.token(), chat_id, message_id, emoji)
        except ApiError as exc:
            # Same shape as the send path, because react.py branches on it.
            log(f"react api_error mid={message_id} {exc.error_code} {exc.description}")
            out = {"ok": False, "error": "api_error", "error_code": exc.error_code,
                   "description": exc.description}
            if exc.retry_after is not None:
                out["retry_after"] = exc.retry_after
            return out
        except Transient as exc:
            log(f"react unknown outcome mid={message_id}: {exc!r}")
            return {"ok": False, "error": "unknown_maybe_sent", "description": str(exc)}

        log(f"react chat={chat_id} mid={message_id} emoji={emoji!r}")
        return {"ok": True, "message_id": message_id}

    # -- serving --------------------------------------------------------
    def _serve_client(self, conn: socket.socket, chat_id: int) -> None:
        with conn:
            buf = b""
            while True:
                try:
                    chunk = conn.recv(4096)
                except OSError:
                    return
                if not chunk:
                    return
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if len(line) > MAX_LINE:
                        conn.sendall(b'{"ok":false,"error":"line_too_long"}\n')
                        return
                    if not line.strip():
                        continue
                    try:
                        req = json.loads(line.decode("utf-8"))
                    except ValueError:
                        conn.sendall(b'{"ok":false,"error":"bad_json"}\n')
                        continue
                    resp = self.handle_request(req if isinstance(req, dict) else {}, chat_id)
                    try:
                        conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode())
                    except OSError:
                        return

    def start(self, chat_id: int, backlog: int = 8) -> None:
        if not hasattr(socket, "AF_UNIX"):
            raise RuntimeError("this Python has no AF_UNIX; the broker requires it")
        path = self.socket_path
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if os.path.exists(path):
            os.unlink(path)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(path)
        os.chmod(path, 0o600)
        server.listen(backlog)
        self._sock = server
        log(f"broker listening {path} chat_id={chat_id}")

        def loop():
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                threading.Thread(target=self._serve_client, args=(conn, chat_id),
                                 daemon=True).start()

        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        try:
            if os.path.exists(self.socket_path):
                os.unlink(self.socket_path)
        except OSError:
            pass


# -- client side ---------------------------------------------------------
class BrokerError(RuntimeError):
    def __init__(self, payload: dict):
        super().__init__(payload.get("error", "broker_error"))
        self.payload = payload


def call(socket_path: str, req: dict, timeout: float = 30.0) -> dict:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(socket_path)
        sock.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode())
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        if not buf.strip():
            raise BrokerError({"error": "no_reply"})
        return json.loads(buf.split(b"\n")[0].decode("utf-8"))
    finally:
        sock.close()


def send(text: str, reply_to: int | None = None, socket_path: str | None = None) -> int | None:
    path = socket_path or default_socket_path()
    payload = {"op": "send", "text": text}
    if reply_to is not None:
        payload["reply_to"] = reply_to
    resp = call(path, payload)
    if not resp.get("ok"):
        raise BrokerError(resp)
    return resp.get("message_id")


def react(message_id: int, emoji: str, socket_path: str | None = None) -> dict:
    """Ask the broker to react. Raises BrokerError with the payload on refusal."""
    path = socket_path or default_socket_path()
    resp = call(path, {"op": "react", "message_id": message_id, "emoji": emoji})
    if not resp.get("ok"):
        raise BrokerError(resp)
    return resp


def available(socket_path: str | None = None) -> bool:
    path = socket_path or default_socket_path()
    if not os.path.exists(path):
        return False
    try:
        return bool(call(path, {"op": "ping"}, timeout=3).get("ok"))
    except (OSError, ValueError, BrokerError):
        return False


def main() -> int:
    parser = argparse.ArgumentParser(prog="broker")
    parser.add_argument("--socket", default=None)
    parser.add_argument("--chat-id", default=None)
    args = parser.parse_args()

    chat_raw = args.chat_id or (str(config.CHAT_ID) if config.CHAT_ID else "")
    if not chat_raw.lstrip("-").isdigit():
        print("broker: CHAT_ID required (hand-filled, numeric)", file=sys.stderr)
        return 2
    chat_id = int(chat_raw)
    if chat_id > 0:
        print("broker: CHAT_ID is a user id; refusing (command channel is a group)",
              file=sys.stderr)
        return 2

    broker = Broker(args.socket or default_socket_path())
    try:
        broker.start(chat_id)
    except (RuntimeError, OSError) as exc:
        print(f"broker: {exc}", file=sys.stderr)
        return 3
    print(json.dumps({"ok": True, "socket": broker.socket_path, "chat_id": chat_id}))
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        broker.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
