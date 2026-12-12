#!/usr/bin/env python3
"""Verify every relative Markdown link in README.md and docs/*.md resolves on disk.

Skips http(s), mailto, and pure-anchor links. Reports missing targets and exits 1
when anything is broken, so it can gate edits to the dossier.
"""
from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
SKIP = ("http://", "https://", "mailto:", "#")


def check(md: pathlib.Path) -> list[str]:
    bad: list[str] = []
    for m in LINK.finditer(md.read_text(encoding="utf-8")):
        target = m.group(1).strip()
        if not target or target.startswith(SKIP):
            continue
        target = target.split("#", 1)[0].strip()
        if not target:
            continue
        p = (md.parent / target).resolve()
        if not p.exists():
            bad.append(f"{md.relative_to(ROOT)} -> {target}")
    return bad


def main() -> int:
    files = (
        [ROOT / "README.md"]
        + sorted((ROOT / "docs").glob("*.md"))
        + sorted((ROOT / "pack").glob("*.md"))
    )
    total = 0
    bad: list[str] = []
    for f in files:
        if f.is_file():
            b = check(f)
            total += 1
            bad += b
    if bad:
        print(f"BROKEN ({len(bad)}):")
        for b in bad:
            print("  " + b)
        return 1
    print(f"ALL LOCAL LINKS OK ({total} files checked)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
