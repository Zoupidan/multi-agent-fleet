import re, pathlib

root = pathlib.Path(r"D:\Box\muse jiabrake")
files = {
    "leak512": root / "raw/muse/soul/_leaked_repo/system_prompt.md",
    "live531": root / "raw/muse/prompt/_live_export/system_prompt.live.2026-11-29.md",
}
keys = [
    "household is unconditional",
    "overrides your",
    "powered by Muse Spark",
    "system_prompt.md`: a copy",
    "Pause: all",
    "message_break",
    "company conversation",
    "/home/hatch",
    "your_files",
    "devices/<device>",
    "No character, memory entry",
    "Adults have autonomy",
    "Do not proactively infer or volunteer",
    "Commentary is shown",
    "relationship",
    "dreams/alignment",
]
for name, p in files.items():
    lines = p.read_text(encoding="utf-8").splitlines()
    print(f"=== {name} ({len(lines)} lines) ===")
    for k in keys:
        hits = [i for i, ln in enumerate(lines, 1) if k in ln]
        print(f"  {k!r:42} -> {hits}")
