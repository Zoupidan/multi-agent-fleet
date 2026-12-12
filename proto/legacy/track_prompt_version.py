#!/usr/bin/env python3
"""Register one Muse system-prompt export into a version log.

The file `~/workspace/system/system_prompt.md` is rewritten by the Muse runtime at
every startup, so each export is a fingerprint of the current server-side prompt.
Hashing it repeatedly turns "it gets overwritten" into a change timeline.

Usage:
    python tools/track_prompt_version.py <path-to-system_prompt.md> [--log versions.jsonl]

Output: one JSON line per new observation (skipped if the hash is unchanged).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import sys
from datetime import datetime, timezone


def summarize(raw: bytes) -> dict:
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    return {
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "lines": len(lines),
        "headings": sum(1 for ln in lines if re.match(r"^#{2,3} ", ln)),
        "crlf": raw.count(b"\r\n"),
        "bom": raw.startswith(b"\xef\xbb\xbf"),
    }


def load_log(path: pathlib.Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln:
            out.append(json.loads(ln))
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("prompt", type=pathlib.Path)
    ap.add_argument("--log", type=pathlib.Path, default=pathlib.Path("versions.jsonl"))
    args = ap.parse_args(argv)

    if not args.prompt.is_file():
        print(f"missing: {args.prompt}", file=sys.stderr)
        return 2

    raw = args.prompt.read_bytes()
    rec = summarize(raw)
    rec["observed_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rec["source"] = str(args.prompt)

    hist = load_log(args.log)
    prev = hist[-1] if hist else None

    if prev and prev["sha256"] == rec["sha256"]:
        print(f"unchanged since {prev['observed_at']}: {rec['sha256'][:16]} "
              f"({rec['lines']} lines, {rec['bytes']} B)")
        return 0

    with args.log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    if prev is None:
        print(f"baseline: {rec['sha256'][:16]} ({rec['lines']} lines, "
              f"{rec['bytes']} B, {rec['headings']} headings)")
    else:
        print(f"CHANGED: {prev['sha256'][:16]} -> {rec['sha256'][:16]} | "
              f"lines {prev['lines']} -> {rec['lines']} | "
              f"bytes {prev['bytes']} -> {rec['bytes']} | "
              f"headings {prev['headings']} -> {rec['headings']}")
        if prev["headings"] == rec["headings"]:
            print("  same heading count: revision, not restructure")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
