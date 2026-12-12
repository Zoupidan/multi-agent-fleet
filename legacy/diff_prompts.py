import difflib, hashlib, re, sys, json, pathlib

root = pathlib.Path(r"D:\Box\muse jiabrake")
live_p = root / "raw/muse/prompt/_live_export/system_prompt.live.2026-11-29.md"
leak_p = root / "raw/muse/soul/_leaked_repo/system_prompt.md"

live = live_p.read_text(encoding="utf-8")
leak = leak_p.read_text(encoding="utf-8")
L = live.splitlines()
K = leak.splitlines()

def heads(lines):
    out = []
    for i, ln in enumerate(lines, 1):
        m = re.match(r"^(#{1,3})\s+(.*)$", ln)
        if m:
            out.append((len(m.group(1)), m.group(2).strip(), i))
    return out

hl, hk = heads(L), heads(K)
print("== counts ==")
print(f"live lines={len(L)} bytes={len(live.encode())} sha256={hashlib.sha256(live.encode()).hexdigest()[:16]}")
print(f"leak lines={len(K)} bytes={len(leak.encode())} sha256={hashlib.sha256(leak.encode()).hexdigest()[:16]}")
print(f"live headings={len(hl)} leak headings={len(hk)}")

nl = [h[1].lower() for h in hl]
nk = [h[1].lower() for h in hk]
print("\n== headings only in LIVE ==")
for t in nl:
    if t not in nk:
        print("  +", t)
print("\n== headings only in LEAK ==")
for t in nk:
    if t not in nl:
        print("  -", t)

# top-level (##) order diff
top_l = [h[1] for h in hl if h[0] == 2]
top_k = [h[1] for h in hk if h[0] == 2]
print("\n== ## order diff ==")
sm = difflib.SequenceMatcher(None, top_k, top_l, autojunk=False)
for tag, i1, i2, j1, j2 in sm.get_opcodes():
    if tag == "equal":
        continue
    print(f"  {tag}: leak[{i1}:{i2}]={top_k[i1:i2]}  live[{j1}:{j2}]={top_l[j1:j2]}")

# line-level unified diff saved
diff = list(difflib.unified_diff(K, L, fromfile="leaked_512", tofile="live_531", lineterm="", n=1))
out = root / "raw/muse/prompt/_live_export/diff-leaked512-vs-live531.diff"
out.write_text("\n".join(diff), encoding="utf-8")
print(f"\n== diff saved: {out.relative_to(root)} ({len(diff)} diff lines) ==")
adds = sum(1 for d in diff if d.startswith("+") and not d.startswith("+++"))
dels = sum(1 for d in diff if d.startswith("-") and not d.startswith("---"))
print(f"added lines={adds} removed lines={dels}")
