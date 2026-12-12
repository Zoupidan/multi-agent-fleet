#!/usr/bin/env python3
"""First-run setup: turn a fresh clone into a working config.env.

Why this file exists
--------------------
Before this, a new user had to hand-write config.env, copy a token into the right
place, and guess two numeric ids. Every one of those steps is a place to get it
wrong in a way that fails *silently* later: a missing ALLOW_SENDERS starts nothing
(refused, which is correct), but a wrong CHAT_ID accepts nothing while looking
configured, and a token in config.env is a leak that survives the .gitignore.

What it deliberately does NOT do
--------------------------------
* It does not detect CHAT_ID. Any "first message wins" detection hands the command
  channel to the first stranger who DMs the bot. The id is asked for, printed back,
  and written only if it is a negative number (a group, not a user).
* It does not put the token in config.env. The token goes to .token (0600) or is
  left to systemd `LoadCredential=`, and this script prints which one happened.
* It does not claim a permission boundary. `--token-credential` prints the unit
  lines for the hardened path; without it, doctor.py will report `boundary=none`.

Usage
-----
    python init_env.py                          # interactive
    python init_env.py --write                  # interactive, then write
    python init_env.py --token-stdin --chat-id -1001234567890 \
        --owner-id 111 --allow-bot-ids 222,333 --write
    python init_env.py --token-file /path/token --chat-id ... --write --force

Exit codes: 0 ok / 2 bad input or existing config without --force / 3 token
rejected by Telegram.
"""
from __future__ import annotations

import argparse
import os
import stat
import sys

import config
import telegram
from telegram import ApiError, Transient

KEYS = ("BOT_USERNAME", "CHAT_ID", "OWNER_ID", "ALLOW_BOT_IDS")


def die(msg: str, code: int = 2) -> "NoReturn":  # noqa: F821
    print(f"init_env: {msg}", file=sys.stderr)
    raise SystemExit(code)


def parse_ids(raw: str, what: str) -> list[int]:
    out: list[int] = []
    for chunk in raw.replace(";", ",").replace(" ", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if not chunk.lstrip("-").isdigit():
            die(f"{what} must be numeric Telegram ids, got {chunk!r}")
        out.append(int(chunk))
    return out


def read_token(args) -> str:
    if args.token_stdin:
        value = sys.stdin.read().strip()
    elif args.token_file:
        try:
            value = open(args.token_file, encoding="utf-8").read().strip()
        except OSError as exc:
            die(f"cannot read --token-file: {exc}")
    else:
        # getpass would hide input, but a pasted token is the common case and
        # hiding it makes typos expensive. It is never echoed back.
        value = input("bot token (from BotFather, not echoed later): ").strip()
    if not value or ":" not in value:
        die("token looks wrong: expected '<digits>:<secret>'")
    return value


def lookup_bot(token: str) -> dict:
    try:
        me = telegram.get_me(token)
    except ApiError as exc:
        die(f"token rejected by Telegram ({exc.error_code} {exc.description})", 3)
    except Transient as exc:
        die(f"cannot reach api.telegram.org: {exc}", 3)
    return me if isinstance(me, dict) else {}


def ask(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{label}{suffix}: ").strip()
    return value or default


def render_config(example_path: str, values: dict[str, str]) -> str:
    """Replace known keys in the example, keeping its comments.

    Keeping comments is not cosmetic: the example explains why the whitelist is
    not optional and why 0600 is not a boundary. A generated file without those
    lines invites somebody to "simplify" them away.
    """
    template = ""
    if os.path.exists(example_path):
        with open(example_path, encoding="utf-8") as handle:
            template = handle.read()
    seen: set[str] = set()
    lines: list[str] = []
    for line in template.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in values:
                lines.append(f"{key}={values[key]}")
                seen.add(key)
                continue
        lines.append(line)
    for key in KEYS:
        if key in values and key not in seen:
            lines.append(f"{key}={values[key]}")
    return "\n".join(lines).rstrip() + "\n"


def write_token_file(token: str) -> str:
    path = config.TOKEN_FILE
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (token + "\n").encode())
    finally:
        os.close(fd)
    if os.name != "nt":
        os.chmod(path, 0o600)
        mode = stat.S_IMODE(os.stat(path).st_mode)
        if mode & 0o077:
            die(f"could not restrict {path} to 0600 (mode {mode:o})")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(prog="init_env", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--token-file", help="read the token from this file")
    parser.add_argument("--token-stdin", action="store_true",
                        help="read the token from stdin (for scripts)")
    parser.add_argument("--chat-id", help="command group id (negative)")
    parser.add_argument("--owner-id", help="the human owner's numeric user id")
    parser.add_argument("--allow-bot-ids", help="comma-separated bot user ids")
    parser.add_argument("--token-credential", action="store_true",
                        help="print the systemd LoadCredential lines instead of writing .token")
    parser.add_argument("--write", action="store_true", help="actually write files")
    parser.add_argument("--force", action="store_true", help="overwrite an existing config.env")
    args = parser.parse_args()

    if os.path.exists(config.ENV_FILE) and not args.force:
        die(f"{config.ENV_FILE} already exists; re-run with --force to overwrite")

    token = read_token(args)
    me = lookup_bot(token)
    bot_username = str(me.get("username") or "")
    bot_id = me.get("id")
    print(f"bot: @{bot_username} id={bot_id}")

    chat_raw = args.chat_id or ask("command group chat_id (negative, hand-filled)")
    chat_ids = parse_ids(chat_raw, "CHAT_ID")
    if len(chat_ids) != 1:
        die("CHAT_ID must be exactly one id")
    chat_id = chat_ids[0]
    if chat_id >= 0:
        die("CHAT_ID must be negative: a positive id is a user, not a group")

    owner_raw = args.owner_id or ask("owner user id (the human)")
    owner_ids = parse_ids(owner_raw, "OWNER_ID")
    if len(owner_ids) != 1 or owner_ids[0] <= 0:
        die("OWNER_ID must be exactly one positive user id")

    bots_raw = args.allow_bot_ids
    if bots_raw is None:
        bots_raw = ask("bot user ids allowed to command this bridge "
                       "(comma-separated; include the manager bot)", "")
    bot_ids = parse_ids(bots_raw, "ALLOW_BOT_IDS")
    if not bot_ids:
        # An empty whitelist is a hard stop in policy.py. Refusing here, before
        # writing, is friendlier than a bridge that starts and accepts nothing.
        die("ALLOW_BOT_IDS is empty; the bridge refuses to run with an empty whitelist")

    values = {
        "BOT_USERNAME": bot_username,
        "CHAT_ID": str(chat_id),
        "OWNER_ID": str(owner_ids[0]),
        "ALLOW_BOT_IDS": ",".join(str(i) for i in bot_ids),
    }
    text = render_config(os.path.join(config.BASE, "config.env.example"), values)

    print("\n--- config.env ---")
    print(text, end="")
    print("------------------")

    if args.token_credential:
        print("\nHardened path: keep the token out of this directory entirely.")
        print("  sudo install -d -m 0700 /etc/fleet")
        print("  sudo install -m 0400 -o root -g root /dev/stdin /etc/fleet/telegram.token <<< '<TOKEN>'")
        print("  # then deploy/tgbot-poller.system.service with:")
        print("  #   LoadCredential=telegram_token:/etc/fleet/telegram.token")
        print("  #   User=fleetbot")
        print("Token file NOT written. Describe the boundary in doctor.py output.")
    else:
        if args.write:
            path = write_token_file(token)
            print(f"\ntoken written to {path} (mode 0600).")
        else:
            print(f"\nwould write the token to {config.TOKEN_FILE} (0600)")

    if not args.write:
        print("dry run: nothing written. Re-run with --write.")
        return 0

    path = config.ENV_FILE
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    print(f"config written to {path}")
    print("next: python doctor.py && python acceptance.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
