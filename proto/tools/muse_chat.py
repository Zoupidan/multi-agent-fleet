#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Muse 对话协议层：chat.send / chat.history / chat.wait_reply。

底层是 tools/muse_proto.py（cookie → /api/hatch/token → Noise_XX → /v1/noise）。
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from muse_proto import Gateway, MuseAuth  # noqa: E402


class MuseChat:
    def __init__(self, gateway: Gateway):
        self.g = gateway

    async def send(self, text: str) -> dict:
        body = json.dumps({"message": text}).encode()
        r = await self.g.request("daemon", "POST", "/chat/stream", body=body, timeout=90)
        if r.get("status") != 200:
            raise RuntimeError(f"chat.stream {r.get('status')}: {r.get('body', b'')[:300]!r}")
        out = json.loads(r["body"])
        out["sent_at_ms"] = int(time.time() * 1000)
        return out

    async def history(self, limit: int = 200) -> dict:
        r = await self.g.request("daemon", "GET", "/chat/history", timeout=60)
        if r.get("status") != 200:
            raise RuntimeError(f"chat.history {r.get('status')}")
        return json.loads(r["body"])

    async def wait_reply(self, message_id: str | None = None, since_ms: int | None = None,
                         timeout: float = 180.0, poll: float = 2.0) -> dict | None:
        """等 assistant 回复。parent_message_id 实测恒为 null，按 occurred_at_ms 定位：
        since_ms 传"发送前最后一条事件的时间"，命中严格大于它的第一条 assistant。"""
        since = since_ms if since_ms is not None else int(time.time() * 1000)
        deadline = time.time() + timeout
        prev_text = ""
        stable = 0
        while time.time() < deadline:
            data = await self.history()
            events = (data.get("result") or {}).get("chat_events") or []
            cand = [e for e in events
                    if e.get("event_name") == "message.assistant"
                    and (e.get("occurred_at_ms") or 0) > since]
            if cand:
                best = max(cand, key=lambda e: len(e.get("display_text") or ""))
                text = best.get("display_text") or ""
                if text and text == prev_text:
                    stable += 1
                    if stable >= 2:
                        return best
                else:
                    stable = 0
                prev_text = text
            await asyncio.sleep(poll)
        if prev_text:
            return {"display_text": prev_text}
        return None

    async def send_and_wait(self, text: str, timeout: float = 240.0) -> dict:
        data = await self.history()
        events = (data.get("result") or {}).get("chat_events") or []
        prev = max([e.get("occurred_at_ms") or 0 for e in events] or [0])
        sent = await self.send(text)
        reply = await self.wait_reply(since_ms=prev, timeout=timeout)
        return {"sent": sent, "reply": reply}

    @staticmethod
    def last_assistant(events: list[dict]) -> dict | None:
        for ev in reversed(events):
            if ev.get("event_name") == "message.assistant":
                return ev
        return None
