#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""muse 登录 · 纯命令行（协议层，不开浏览器）

一条命令走完：邮箱 → 邮件验证码 → 激活 → 落盘 cookie，全程 HTTP。

  python tools/login.py                 # 交互式登录（推荐）
  python tools/login.py --email a@b.c   # 预填邮箱
  python tools/login.py --check         # 验现有 cookie 还活着没
  python tools/login.py --dump          # 不登录，直接抽本机现成 cookie 并打印
  python tools/login.py --token <frl>   # 已有 frl_access_token，直接激活换 cookie

产物：state/auth/muse.cookies.json（默认，含 values，别提交到 git）

协议链路（细节见 ../proto/docs/PROTOCOL.md）：
  POST /api/auth/native/restart              -> csrf_token, flow_state
  POST /api/auth/native/send-otp             -> 201 otp_sent
  POST /api/auth/native/confirm-otp          -> auth_meta_session.frl_access_token | completion_required
  POST /api/auth/native/register-completion  -> 仅新号需要（要生日，可选姓名）
  POST https://auth.meta.com/hatch/session/bootstrap/  -> Set-Cookie hatch_sess/hatch_gw/hatch_vml
  POST /api/auth/check                       -> 200 authenticated 才算真过闸
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

STATE = ROOT.parent / "state"        # 整个仓库共用一个 state/
OUT = STATE / "auth/muse.cookies.json"
MEMO = STATE / "auth/login.memo.json"

BASE = "https://muse.ai"
BOOTSTRAP_URL = "https://auth.meta.com/hatch/session/bootstrap/"
TRUSTED_HOSTS = frozenset({"auth.meta.com", "auth.muse.ai", "muse.ai"})
DEFAULT_TOS_VERSION = "ntm_create_account:default_v1_meta_account_v3+docs_v2"

CHROME_UA = {
    "sec-ch-ua": '"Chromium";v="142", "Google Chrome";v="142", "Not_A Brand";v="99"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"macOS"',
    "user-agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"),
}
ENC = "gzip, deflate, br, zstd"

HEADERS_JSON = {**CHROME_UA, "accept": "*/*", "content-type": "application/json",
                "origin": BASE, "referer": BASE + "/", "sec-fetch-site": "same-origin",
                "sec-fetch-mode": "cors", "sec-fetch-dest": "empty", "accept-encoding": ENC}

HEADERS_GET = {**CHROME_UA, "accept": "*/*", "referer": BASE + "/",
               "sec-fetch-site": "same-origin", "sec-fetch-mode": "cors",
               "sec-fetch-dest": "empty", "accept-encoding": ENC}

HEADERS_HTML = {"upgrade-insecure-requests": "1", **CHROME_UA,
                "accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
                           "image/avif,image/webp,image/apng,*/*;q=0.8"),
                "sec-fetch-site": "same-origin", "sec-fetch-mode": "navigate",
                "sec-fetch-user": "?1", "sec-fetch-dest": "document",
                "accept-encoding": ENC}

BANNER = r"""
 __  __ _   _ ___ ___   _    ___ ___ _  _
|  \/  | | | / __| __| | |  / _ \_ _| \| |
| |\/| | |_| \__ \ _|  | |_| (_) | || .` |
|_|  |_|\___/|___/___| |____\___/___|_|\_|
      protocol-only login · no browser
"""

TIPS = ("提示: 验证码在邮箱里，6 位数字；粘贴带空格也行。\n"
        "      想退出按 Ctrl+C —— 已发出的验证码 10 分钟内有效，重跑可续。")


def utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def say(tag: str, msg: str = "") -> None:
    print(f"{tag} {msg}".rstrip(), flush=True)


def ask(prompt: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default else ""
    while True:
        try:
            v = input(f"{prompt}{suffix}: ").strip()
        except EOFError:
            raise SystemExit("\n[!] 没有输入了（stdin 关闭）。带 --email/--code 参数跑。")
        if not v and default:
            return default
        if v:
            return v
        say("[!]", "不能为空")


def ask_code(prompt: str = "验证码") -> str:
    while True:
        v = ask(prompt).replace(" ", "").replace("-", "")
        if v.isdigit() and 4 <= len(v) <= 8:
            return v
        say("[!]", f"看起来不是验证码: {v!r}（要 6 位数字）")


def memo_read() -> dict:
    try:
        return json.loads(MEMO.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def memo_write(**kv) -> None:
    MEMO.parent.mkdir(parents=True, exist_ok=True)
    data = memo_read()
    data.update({k: v for k, v in kv.items() if v is not None})
    data["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    MEMO.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def registrable(host: str) -> str:
    parts = (host or "").lower().split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else (host or "").lower()


def sec_fetch_site(prev: str | None, nxt: str | None) -> str:
    if not prev or not nxt:
        return "none"
    return "same-origin" if registrable(prev) == registrable(nxt) else "cross-site"


def new_session(proxy: str | None = None, impersonate: str = "chrome142"):
    try:
        from curl_cffi import requests as cr
    except ImportError:
        raise SystemExit("[!] 缺 curl_cffi：pip install curl_cffi")
    s = cr.Session(
        impersonate=impersonate, default_headers=False, timeout=60,
        proxies={"http": proxy, "https": proxy} if proxy else {"http": "", "https": ""},
    )
    s.trust_env = False
    return s


class Muse:
    def __init__(self, proxy: str | None = None, impersonate: str = "chrome142"):
        self.fp = impersonate
        self.s = new_session(proxy, impersonate)
        self.csrf: str | None = None
        self.waterfall = str(uuid.uuid4())
        self.tos_version: str | None = None
        self.requires_name = True
        self.account_id: str | None = None

    # -- 基础 ---------------------------------------------------------------

    def _json(self, r) -> dict:
        try:
            return r.json() or {}
        except Exception:  # noqa: BLE001
            return {}

    def _auth_headers(self) -> dict:
        h = dict(HEADERS_JSON)
        if self.csrf:
            h["X-Hatch-CSRF-Token"] = self.csrf
            h["X-Hatch-Waterfall-Id"] = self.waterfall
            h["X-Hatch-Caa-Reg-Entry-Point"] = "login_home"
        return h

    def cookies(self) -> dict[str, str]:
        out: dict[str, str] = {}
        try:
            jar = self.s.cookies.jar
        except Exception:  # noqa: BLE001
            return out
        for c in jar:
            if "muse.ai" in (c.domain or "") or "meta.com" in (c.domain or ""):
                out[c.name] = c.value
        return out

    def set_cookie(self, name: str, value: str, domain: str = ".muse.ai") -> None:
        if value:
            self.s.cookies.set(name, value, domain=domain, path="/")

    # -- 五个动作 ------------------------------------------------------------

    def restart(self) -> dict:
        self.waterfall = str(uuid.uuid4())
        r = self.s.post(f"{BASE}/api/auth/native/restart", impersonate=self.fp,
                        headers={**self._auth_headers(),
                                 "X-Hatch-Waterfall-Id": self.waterfall},
                        data=json.dumps({"resume": False}, separators=(",", ":")))
        d = self._json(r)
        if r.status_code not in (200, 201):
            raise SystemExit(f"[!] restart {r.status_code}: {r.text[:200]}")
        self.csrf = d.get("csrf_token")
        if not self.csrf:
            raise SystemExit(f"[!] restart 没给 csrf_token: {list(d)[:8]}")
        return d

    def send_otp(self, email: str, region: str | None = None) -> dict:
        body = {"contact_point": email}
        if region:
            body["region"] = region
        r = self.s.post(f"{BASE}/api/auth/native/send-otp", impersonate=self.fp,
                        headers=self._auth_headers(),
                        data=json.dumps(body, separators=(",", ":")))
        d = self._json(r)
        if r.status_code not in (200, 201):
            raise SystemExit(f"[!] send-otp {r.status_code}: {r.text[:300]}")
        return d

    def confirm_otp(self, code: str) -> dict:
        r = self.s.post(f"{BASE}/api/auth/native/confirm-otp", impersonate=self.fp,
                        headers=self._auth_headers(),
                        data=json.dumps({"otp_code": code, "remember_device": True,
                                         "supports_muse_link_transparency": True},
                                        separators=(",", ":")))
        d = self._json(r)
        if r.status_code != 200:
            raise SystemExit(f"[!] confirm-otp {r.status_code}: {r.text[:300]}")
        if "requires_name" in d:
            self.requires_name = bool(d.get("requires_name"))
        tos = d.get("tos")
        if isinstance(tos, dict) and isinstance(tos.get("content_version"), str):
            self.tos_version = tos["content_version"].strip() or None
        return d

    def register_completion(self, dob: str, first: str, last: str) -> dict:
        body = {"date_of_birth": dob, "remember_device": True,
                "tos_content_version": self.tos_version or DEFAULT_TOS_VERSION}
        if self.requires_name:
            body["first_name"] = first
            body["last_name"] = last
        r = self.s.post(f"{BASE}/api/auth/native/register-completion", impersonate=self.fp,
                        headers=self._auth_headers(),
                        data=json.dumps(body, ensure_ascii=False, separators=(",", ":")))
        d = self._json(r)
        if r.status_code != 200:
            hint = ""
            if "registrationBlocked" in r.text:
                hint = "  (号被风控，换号或换出口)"
            elif "checkpoint" in r.text:
                hint = "  (要过 checkpoint，见 ../proto/docs/BOUNDARIES.md)"
            raise SystemExit(f"[!] register-completion {r.status_code}: {r.text[:200]}{hint}")
        self.account_id = (d.get("auth_meta_session") or {}).get("frl_account_id")
        return d

    def bootstrap(self, token: str) -> tuple[str, str]:
        """用 frl_access_token 激活 → 拿 hatch_* cookie。递归跟跳转，只落 muse.ai。"""
        url, method, prev, hops = BOOTSTRAP_URL, "POST", "muse.ai", 0
        r = None
        while True:
            cur = urlsplit(url).hostname
            h = dict(HEADERS_HTML)
            h["sec-fetch-site"] = sec_fetch_site(prev, cur)
            if method == "POST":
                h.update({"content-type": "application/x-www-form-urlencoded",
                          "origin": BASE, "referer": BASE + "/", "cache-control": "max-age=0"})
                r = self.s.post(url, impersonate=self.fp, headers=h,
                                data=urlencode({"frl_access_token": token}),
                                allow_redirects=False)
            else:
                r = self.s.get(url, impersonate=self.fp, headers=h, allow_redirects=False)
            if r.status_code in (301, 302, 303, 307, 308):
                hops += 1
                if hops > 8:
                    raise SystemExit("[!] bootstrap 跳转过多")
                loc = r.headers.get("location") or ""
                nxt = urljoin(url, loc)
                host = urlsplit(nxt).hostname
                if host not in TRUSTED_HOSTS:
                    raise SystemExit(f"[!] bootstrap 跳到不可信域: {host}")
                prev = cur
                url = urlunsplit(("https", host, urlsplit(nxt).path or "/",
                                  urlsplit(nxt).query, ""))
                method = method if r.status_code in (307, 308) else "GET"
                continue
            break
        if r is None or r.status_code != 200:
            code = r.status_code if r else "?"
            raise SystemExit(f"[!] bootstrap {code}: {(r.text[:200] if r else '')}")
        return (url, r.text)

    def check(self) -> tuple[int, dict]:
        """准入闸门：200 authenticated 才算能用。"""
        h = dict(HEADERS_GET)
        h["cache-control"] = "no-store"
        r = self.s.post(f"{BASE}/api/auth/check", impersonate=self.fp, headers=h)
        return r.status_code, self._json(r)

    def session(self) -> tuple[int, dict]:
        r = self.s.get(f"{BASE}/api/session", impersonate=self.fp,
                       headers={**HEADERS_GET, "cache-control": "no-store"})
        return r.status_code, self._json(r)


# ------------------------------------------------------------------ 输出

def redact(v: str) -> str:
    return f"{v[:12]}…{v[-6:]}({len(v)})" if len(v) > 24 else v


def save_cookies(jar: dict[str, str], out: Path, host_filter: str = "muse") -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "host_filter": host_filter,
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "cookies": [{"name": k, "value": v, "domain": ".muse.ai"} for k, v in jar.items()],
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(out, 0o600)
    except Exception:  # noqa: BLE001
        pass
    return out


def print_jar(jar: dict[str, str], full: bool = False) -> None:
    for k in sorted(jar):
        say("   ", f"{k:<26} {jar[k] if full else redact(jar[k])}")


# ------------------------------------------------------------------ 模式

def mode_dump(args) -> int:
    import locked_read as lr
    import muse_cookies as mc
    import shutil
    import tempfile
    import sqlite3

    targets = args.src or [
        ("Antigravity(hub)", Path(os.path.expandvars(r"%APPDATA%\Antigravity")),
         Path(os.path.expandvars(
             r"%APPDATA%\Antigravity\Partitions\hub-browser-anonymous\Network\Cookies"))),
        ("Chrome(default)", Path(os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data")),
         Path(os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data\Default\Network\Cookies"))),
        ("Edge(default)", Path(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\User Data")),
         Path(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\User Data\Default\Network\Cookies"))),
    ]
    alljar: dict[str, str] = {}
    for label, prof, db in targets:
        if not db.exists() or not (prof / "Local State").exists():
            say("[skip]", f"{label}: 没有 {db}")
            continue
        tmp = Path(tempfile.gettempdir()) / "muse_login_dump.db"
        try:
            shutil.copy2(db, tmp)
        except PermissionError:
            hits = lr.find_handles(db)
            if not hits:
                say("[skip]", f"{label}: 库被占用且找不到句柄")
                continue
            lr.copy_via_handle(*hits[0], tmp)
        try:
            got, _ = mc.extract(tmp, mc.local_state_key(prof), "muse")
        except Exception as exc:  # noqa: BLE001
            say("[skip]", f"{label}: {type(exc).__name__}: {exc}")
            continue
        jar = {c["name"]: c["value"] for c in got}
        alljar.update(jar)
        say("[ok]", f"{label}: {len(jar)} 个"
                    f"{'，含 hatch_sess' if 'hatch_sess' in jar else '，无 hatch_sess'}")
        print_jar(jar, full=True)

    if not alljar:
        say("[!]", "一处都没抽到。用浏览器登录过一次再来，或直接用 tools/login.py 走协议登录。")
        return 1
    out = save_cookies(alljar, Path(args.out))
    say("[+]", f"{len(alljar)} 个 cookie -> {out}")
    return 0


def mode_check(args) -> int:
    path = Path(args.out)
    if not path.exists():
        raise SystemExit(f"[!] 没有 {path}，先 login.py 或 login.py --dump")
    data = json.loads(path.read_text(encoding="utf-8"))
    jar = {c["name"]: c["value"] for c in data.get("cookies", [])}
    if not jar:
        raise SystemExit("[!] cookie 文件是空的")
    m = Muse(args.proxy)
    for k, v in jar.items():
        m.set_cookie(k, v, ".muse.ai" if not k.startswith("__Host") else "muse.ai")
    code, body = m.check()
    say("[1/2]", f"POST /api/auth/check -> {code} {json.dumps(body, ensure_ascii=False)[:200]}")
    scode, sbody = m.session()
    say("[2/2]", f"GET  /api/session    -> {scode} "
                f"status={sbody.get('status')} "
                f"cvm={(sbody.get('cvm_eligibility') or {}).get('state')}")
    ok = code == 200 and body.get("ok", True)
    say("[=]", "两道闸门都过，这套 cookie 能用" if ok else "没过闸门：cookie 过期或被 checkpoint 拦")
    return 0 if ok else 1


def mode_token(args) -> int:
    m = Muse(args.proxy)
    say("[1/2]", "用 frl_access_token 激活 auth.meta.com/hatch/session/bootstrap/")
    url, _html = m.bootstrap(args.token)
    say("   ", f"落在 {url}")
    jar = m.cookies()
    if "hatch_sess" not in jar:
        say("[!]", f"激活回来了但没 hatch_sess：{sorted(jar)}")
        return 1
    code, body = m.check()
    say("[2/2]", f"POST /api/auth/check -> {code} {json.dumps(body, ensure_ascii=False)[:160]}")
    out = save_cookies(jar, Path(args.out))
    say("[+]", f"{len(jar)} 个 cookie -> {out}")
    print_jar(jar)
    return 0 if code == 200 else 1


def mode_login(args) -> int:
    memo = memo_read()
    email = args.email or memo.get("email")
    if not email:
        email = ask("邮箱")
    code_arg = args.code

    m = Muse(args.proxy)
    say("[1/6]", "POST /api/auth/native/restart")
    m.restart()
    say("   ", f"csrf={redact(m.csrf or '')}")
    memo_write(email=email)

    say("[2/6]", "POST /api/auth/native/send-otp")
    sent = m.send_otp(email, args.region)
    state = sent.get("registration_state") or "?"
    say("   ", f"registration_state={state} flow={sent.get('flow')} "
               f"has_muse_account={sent.get('has_muse_account')}")
    if sent.get("has_muse_account") is False:
        say("[!]", "这个邮箱在 Muse 上还没有账号 —— 收码后走的是注册（会要生日/条款）。")
    if sent.get("password_login_available"):
        say("[*]", "这个号设过密码，也可以走密码登录（本脚本只做邮件码）。")
    if sent.get("password_required"):
        say("[!]", "服务端要求密码，邮件码不给用。")
        return 3
    say("[*]", f"验证码已发到 {email}。{TIPS}")

    code = code_arg or ask_code()
    say("[3/6]", "POST /api/auth/native/confirm-otp")
    d = m.confirm_otp(code)
    state = d.get("registration_state") or d.get("state") or ""
    token = ((d.get("auth_meta_session") or {}).get("frl_access_token")
             or d.get("frl_access_token"))
    say("   ", f"state={state!r} keys={list(d)[:8]}")

    if not token and "hatch_sess" not in m.cookies():
        if d.get("requires_name") is not None or "completion" in str(state):
            say("[4/6]", "新号：POST /api/auth/native/register-completion（要生日）")
            dob = ask("生日 YYYY-MM-DD")
            first = last = ""
            if m.requires_name:
                first = ask("名")
                last = ask("姓")
            d = m.register_completion(dob, first, last)
            state = d.get("registration_state") or ""
            token = ((d.get("auth_meta_session") or {}).get("frl_access_token")
                     or d.get("frl_access_token"))
            say("   ", f"state={state!r} token={'有' if token else '无'}")
        elif d.get("redirect_to"):
            say("[!]", f"服务端要求跳转 {d['redirect_to']}（多半是要邀请码/选账号）")
            return 4

    if token and "hatch_sess" not in m.cookies():
        say("[5/6]", "POST https://auth.meta.com/hatch/session/bootstrap/")
        url, _ = m.bootstrap(token)
        say("   ", f"落在 {url}")
    else:
        say("[5/6]", "跳过 bootstrap（confirm-otp 已直接下发 hatch_sess）")

    jar = m.cookies()
    if "hatch_sess" not in jar:
        say("[!]", f"没拿到 hatch_sess，现有 cookie: {sorted(jar)}")
        return 5

    say("[6/6]", "POST /api/auth/check")
    code_, body = m.check()
    say("   ", f"{code_} {json.dumps(body, ensure_ascii=False)[:200]}")
    if code_ != 200:
        say("[!]", "过了登录但没过准入闸门（403 checkpointRequired 就要做引导，见 README）。")
        save_cookies(jar, Path(args.out))
        return 6

    out = save_cookies(jar, Path(args.out))
    say("[+]", f"{len(jar)} 个 cookie -> {out}")
    print_jar(jar, full=args.show)
    if args.show:
        say("[*]", "上面是明文；默认只看前后几位。")
    return 0


def mode_probe(args) -> int:
    """只跑 restart：验证 TLS 指纹/请求头/CSRF 通了，不发邮件、不建号。"""
    m = Muse(args.proxy)
    d = m.restart()
    keys = sorted(k for k in d if k != "csrf_token")
    say("[ok]", f"/api/auth/native/restart 201 csrf={redact(m.csrf or '')} "
                f"其余字段={keys[:10]}")
    say("[=]", "链路通。下一步不带 --probe 跑就是真的发验证码。")
    return 0


def main(argv=None) -> int:
    utf8_stdout()
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--email")
    ap.add_argument("--code", help="验证码（不填就交互输入）")
    ap.add_argument("--region", help="例如 US / SG；国内邮箱一般不用填")
    ap.add_argument("--token", help="已有 frl_access_token，直接激活")
    ap.add_argument("--proxy", help="http://user:pass@host:port")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--probe", action="store_true", help="只跑 restart 验链路")
    ap.add_argument("--check", action="store_true", help="验现有 cookie")
    ap.add_argument("--dump", action="store_true", help="抽本机浏览器 cookie 并打印")
    ap.add_argument("--src", help=argparse.SUPPRESS)
    ap.add_argument("--show", action="store_true", help="登录后打印完整 cookie 值")
    ap.add_argument("--no-banner", action="store_true")
    args = ap.parse_args(argv)

    if not args.no_banner:
        print(BANNER)

    if args.probe:
        return mode_probe(args)
    if args.dump:
        return mode_dump(args)
    if args.check:
        return mode_check(args)
    if args.token:
        return mode_token(args)
    return mode_login(args)


if __name__ == "__main__":
    raise SystemExit(main())
