#!/usr/bin/env python3
"""Mirror selected files from the asgeirtj/system_prompts_leaks muse-agent dump."""
import os, sys, json, urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
REPO = "asgeirtj/system_prompts_leaks"
ROOT = "Meta/muse-agent"

FILES = [
    "system_prompt.md",
    "MEMORY.md", "USER.md", "SOUL.md", "IDENTITY.md", "AGENTS.md", "TOOLS.md",
    "HEARTBEAT.md", "PROACTIVE_PREFERENCES.md",
    "memory/bank/experience.md", "memory/bank/opinions.md", "memory/bank/world.md",
    "docs/memory.md", "docs/self_improvement.md", "docs/data-handling.md",
    "docs/spaces.md", "docs/chat-connections.md", "docs/client-surfaces.md",
    "docs/files-and-library.md", "docs/muse.md",
    "skills/forget/SKILL.md", "skills/forget/skill.yaml",
    "skills/self-awareness/SKILL.md",
    "assets/onboarding_tour/memory_import.md",
    "skills/muse_db/references/schema.md",
    "skills/muse_db/references/querying.md",
    "skills/muse_db/references/tables/memory.claims.md",
    "skills/muse_db/references/tables/memory.entries.md",
    "skills/muse_db/references/tables/memory.embeddings.md",
    "skills/muse_db/references/tables/memory.metadata.md",
    "skills/muse_db/references/tables/memory.entry_attributes.md",
    "skills/muse_db/references/tables/memory.embedding_models.md",
    "skills/muse_db/references/tables/self_improvement.relationship_briefs.md",
    "skills/muse_db/references/tables/agent.session_memory_capture_deadlines.md",
    "skills/muse_db/references/tables/agent.context_items.md",
    "skills/muse_db/references/tables/agent.compactions.md",
    "skills/muse_db/references/tables/runtime.summaries.md",
]

def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=45) as r:
        return r.status, r.read()

def main():
    outdir = sys.argv[1]
    for br in ("main", "master"):
        code, data = (None, None)
        try:
            code, data = get(f"https://raw.githubusercontent.com/{REPO}/{br}/{ROOT}/MEMORY.md")
            if code == 200:
                branch = br
                break
        except Exception as e:
            branch = None
    else:
        branch = None
    if not branch:
        print(json.dumps({"error": "cannot resolve branch"})); return 1
    os.makedirs(outdir, exist_ok=True)
    results = []
    for f in FILES:
        url = f"https://raw.githubusercontent.com/{REPO}/{branch}/{ROOT}/{f}"
        dest = os.path.join(outdir, f.replace("/", "__"))
        try:
            code, data = get(url)
            if code == 200:
                with open(dest, "wb") as fh:
                    fh.write(data)
                results.append({"file": f, "ok": True, "bytes": len(data)})
            else:
                results.append({"file": f, "ok": False, "status": code})
        except Exception as e:
            results.append({"file": f, "ok": False, "err": f"{type(e).__name__}: {e}"})
    print(json.dumps({"branch": branch, "dir": outdir, "results": results}, indent=1))
    return 0

if __name__ == "__main__":
    sys.exit(main())
