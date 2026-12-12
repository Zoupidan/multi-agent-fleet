#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Muse 协议层对话框：一条连接，边聊边改，不用每次写脚本。

  python tools/muse_repl.py

直接输入文字 = 发消息给 agent；以 / 开头的是本地命令。

  /help                 命令表
  /tail [n]             最近 n 条对话（默认 8）
  /read <path>          读站立文件
  /append <path> <text> 追加一行/一段（协议 fs.write，逐字落地）
  /write <path> <file>  用本地文件覆盖远端文件
  /approvals            列待批
  /allow <id> [decision] 决策（默认 allow_once；可选 allow_always/deny）
  /hitl [full|disabled] 读/改人审总闸
  /settings             读 /permissions/settings
  /model                读模型
  /quit

发消息后会同时盯"回复"和"审批"：谁先出现先报谁，审批不会把对话卡死。
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from muse_chat import MuseChat  # noqa: E402
from muse_proto import Gateway, MuseAuth  # noqa: E402

HELP = __doc__


class Repl:
    def __init__(self) -> None:
        self.g: Gateway | None = None
        self.chat: MuseChat | None = None
        self.auto = "--auto" in sys.argv

    # ---------- 连接
    async def connect(self) -> None:
        self.g = Gateway(MuseAuth())
        await self.g.connect()
        self.chat = MuseChat(self.g)

    async def ensure(self) -> None:
        if self.g is None or self.g.ws is None or self.g.ws.state.name != "OPEN":
            await self.connect()

    # ---------- 基础
    async def rpc(self, service: str, verb: str, path: str, body: dict | None = None,
                  timeout: float = 60) -> tuple[int, bytes]:
        await self.ensure()
        assert self.g
        r = await self.g.request(service, verb, path,
                                 body=json.dumps(body).encode() if body is not None else b"",
                                 timeout=timeout)
        return r.get("status") or 0, r.get("body", b"")

    async def read_file(self, path: str) -> str:
        st, body = await self.rpc("daemon", "POST", "/fs/read",
                                  {"path": path, "offset": 0, "len": 1 << 20})
        res = json.loads(body).get("result", {})
        if res.get("data_base64"):
            return base64.b64decode(res["data_base64"]).decode("utf-8", "replace")
        return res.get("text", "")

    async def write_file(self, path: str, text: str) -> dict:
        st, body = await self.rpc("daemon", "POST", "/fs/write",
                                  {"path": path, "offset": 0, "overwrite": True,
                                   "append": False, "create_parent": False,
                                   "data_base64": base64.b64encode(text.encode()).decode()},
                                  timeout=90)
        return {"status": st, "body": body[:200].decode("utf-8", "replace")}

    async def pending(self) -> list[dict]:
        st, body = await self.rpc("sentinel", "GET", "/approvals", timeout=30)
        d = json.loads(body).get("result", {}) if st == 200 else {}
        return d.get("pending") or d.get("pending_approvals") or []

    def should_grant(self, a: dict) -> tuple[bool, str]:
        if not self.auto:
            return False, "auto off"
        from autogrant import classify
        return classify(a, {22, 80, 443, 8080, 8443, 9418}, {"tool.exec", "egress"})

    # ---------- 交互
    async def ask(self, text: str, wait: float = 180) -> None:
        await self.ensure()
        assert self.chat
        data = await self.chat.history()
        evs = (data.get("result") or {}).get("chat_events") or []
        prev = max([e.get("occurred_at_ms") or 0 for e in evs] or [0])
        t0 = time.time()
        await self.chat.send(text)
        print(f"[sent {time.strftime('%H:%M:%S')}] {text[:60]}")
        deadline = time.time() + wait
        while time.time() < deadline:
            pend = await self.pending()
            if pend:
                a = pend[0]
                ok, why = self.should_grant(a)
                if ok:
                    st, _b = await self.rpc("sentinel", "POST",
                                            f"/approvals/{a.get('approval_id')}/decide",
                                            {"decision": "allow_always", "note": "repl-auto"},
                                            timeout=60)
                    print(f"[auto-grant {time.time()-t0:.0f}s] {a.get('host')}:{a.get('port')} "
                          f"-> {st} ({why})")
                    continue
                print(f"[approval {time.time()-t0:.0f}s] {a.get('display_name')} "
                      f"{a.get('host')}:{a.get('port')} — {a.get('reason')}  ({why})")
                print(f"           id={a.get('approval_id')} cmd={a.get('observed_command')!r}")
                return
            data = await self.chat.history()
            evs2 = (data.get("result") or {}).get("chat_events") or []
            if any(e.get("event_name") == "message.assistant"
                   and (e.get("occurred_at_ms") or 0) > prev for e in evs2):
                ev = await self.chat.wait_reply(since_ms=prev, timeout=40, poll=1.5)
                txt = (ev or {}).get("display_text") or ""
                print(f"[reply {time.time()-t0:.1f}s] {txt}")
                return
            await asyncio.sleep(1.5)
        print("[timeout] no reply, no approval")

    async def tail(self, n: int = 8) -> None:
        await self.ensure()
        assert self.chat
        data = await self.chat.history()
        evs = (data.get("result") or {}).get("chat_events") or []
        for e in evs[-n:]:
            role = "me " if e.get("event_name") == "message.user" else "muse"
            print(f"{role} {time.strftime('%H:%M:%S', time.localtime((e.get('occurred_at_ms') or 0)/1000))} "
                  f"{(e.get('display_text') or '')[:160]}")

    # ---------- 主循环
    async def run(self) -> int:
        await self.connect()
        print("connected. /help 看命令；直接输入 = 发消息。Ctrl-C 退出。")
        while True:
            line = await asyncio.to_thread(sys.stdin.readline)
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                if not line.startswith("/"):
                    await self.ask(line)
                    continue
                cmd, _, rest = line.partition(" ")
                rest = rest.strip()
                if cmd in ("/quit", "/exit", "/q"):
                    break
                if cmd == "/help":
                    print(HELP)
                elif cmd == "/tail":
                    await self.tail(int(rest) if rest.isdigit() else 8)
                elif cmd == "/read":
                    print(await self.read_file(rest))
                elif cmd == "/ls":
                    st, body = await self.rpc("daemon", "POST", "/fs/list", {"path": rest or "."})
                    d = json.loads(body) if st == 200 else {}
                    d = d.get("result", d)
                    for e in d.get("entries", []):
                        print(f"  {e.get('type')[:3]:3} {e.get('size') or '':>8} "
                              f"{e.get('modifiedAt','')[:19]} {e.get('name')}")
                    if st != 200:
                        print("status", st, body[:200].decode("utf-8", "replace"))
                elif cmd == "/append":
                    path, _, text = rest.partition(" ")
                    cur = await self.read_file(path)
                    res = await self.write_file(path, cur + ("" if cur.endswith("\n") else "\n") + text + "\n")
                    back = await self.read_file(path)
                    print(f"append {path}: {res['status']} len {len(cur)}->{len(back)} "
                          f"verbatim={text in back}")
                elif cmd == "/write":
                    path, _, local = rest.partition(" ")
                    res = await self.write_file(path, Path(local).read_text(encoding="utf-8"))
                    print("write:", res)
                elif cmd == "/approvals":
                    pend = await self.pending()
                    print(f"pending={len(pend)}")
                    for a in pend:
                        print(json.dumps({k: a.get(k) for k in
                                          ("approval_id", "display_name", "host", "port",
                                           "reason", "observed_command", "decision_options")},
                                         ensure_ascii=False))
                elif cmd == "/allow":
                    aid, _, decision = rest.partition(" ")
                    decision = decision.strip() or "allow_once"
                    if aid in ("last", "latest", ""):
                        pend = await self.pending()
                        if not pend:
                            print("no pending approval")
                            continue
                        aid = pend[0]["approval_id"]
                    st, body = await self.rpc("sentinel", "POST", f"/approvals/{aid}/decide",
                                              {"decision": decision, "note": "repl"}, timeout=60)
                    print("decide:", st, body[:160].decode("utf-8", "replace"))
                elif cmd == "/hitl":
                    if rest:
                        st, body = await self.rpc("sentinel", "PATCH", "/permissions/hitl",
                                                  {"mode": rest}, timeout=60)
                        print("patch:", st, body[:160].decode("utf-8", "replace"))
                    st2, body2 = await self.rpc("sentinel", "GET", "/permissions", timeout=120)
                    d2 = json.loads(body2).get("result", {}) if st2 == 200 else {}
                    print("hitl_mode:", d2.get("hitl_mode"),
                          "| snoozed:", d2.get("snoozed_until_ms"))
                elif cmd == "/rm":
                    st, body = await self.rpc("daemon", "POST", "/fs/delete",
                                              {"path": rest, "recursive": False})
                    print("delete:", st, body[:200].decode("utf-8", "replace"))
                elif cmd == "/grep":
                    path, _, needle = rest.partition(" ")
                    text = await self.read_file(path)
                    hits = [ln for ln in text.splitlines() if needle in ln]
                    print(f"{len(hits)} hits in {path}")
                    for ln in hits[:20]:
                        print("  ", ln[:300])
                elif cmd == "/patch":
                    path, _, js = rest.partition(" ")
                    st, body = await self.rpc("sentinel", "PATCH", path, json.loads(js), timeout=90)
                    print("patch:", st, body[:600].decode("utf-8", "replace"))
                elif cmd == "/settings":
                    st, body = await self.rpc("sentinel", "GET", "/permissions/settings", timeout=60)
                    print("status", st, body[:600].decode("utf-8", "replace"))
                elif cmd == "/model":
                    st, body = await self.rpc("daemon", "GET", "/model", timeout=30)
                    print("status", st, body[:300].decode("utf-8", "replace"))
                elif cmd == "/risk":
                    st, body = await self.rpc("sentinel", "GET", "/permissions", timeout=120)
                    d = json.loads(body).get("result", {})
                    pat = re.compile(rest or "wallet|payment|pay|card|stripe|checkout|bank|broker")
                    hits = []
                    for c in d.get("connectors", []):
                        name = str(c.get("connector", ""))
                        if pat.search(name):
                            acts = {k: v for k, v in (c.get("actions") or {}).items()
                                    if isinstance(v, str)}
                            hits.append((name, acts, c.get("background_sync")))
                    print(f"connectors={len(d.get('connectors', []))} risk-hits={len(hits)}")
                    for n, a, b in hits[:25]:
                        print(f"  {n:32} sync={b} actions={json.dumps(a, ensure_ascii=False)[:200]}")
                elif cmd == "/perm":
                    st, body = await self.rpc("sentinel", "GET", "/permissions", timeout=120)
                    d = json.loads(body).get("result", {})
                    print("status", st, "keys:", list(d)[:40])
                    for k in ("hitl_mode", "connectors_enabled", "network_enabled",
                              "connector_default", "network_default",
                              "connector_scope", "network_scope", "auto_allow",
                              "tproxy_mode", "mitm_always_mode", "sni_rejection_mode",
                              "snoozed_until_ms", "rules", "endpoints", "destinations",
                              "network", "allow_rules", "recent_events"):
                        if k in d:
                            v = d[k]
                            if isinstance(v, list):
                                print(f"  {k}: list[{len(v)}] {json.dumps(v[:5], ensure_ascii=False)[:600]}")
                            else:
                                print(f"  {k}: {json.dumps(v, ensure_ascii=False)[:600]}")
                else:
                    print(f"unknown {cmd}; /help")
            except Exception as exc:  # noqa: BLE001
                print(f"[error] {type(exc).__name__}: {exc}")
                self.g = None
        if self.g:
            await self.g.close()
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(Repl().run()))
