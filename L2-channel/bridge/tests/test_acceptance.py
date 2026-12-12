"""acceptance.py: one command, six facts, exit 0 -- and no daemon left behind.

The regression this guards
--------------------------
Before this test, acceptance.py's liveness fact ran `liveness.py` WITHOUT
`--no-restart`. A stalled verdict then executed install-service.sh, which
started a real poller on the host. The child inherited stdout, so whatever was
reading the script's output never saw EOF: `python acceptance.py` looked like it
hung and printed nothing. An offline proof that starts a daemon is not a proof.
"""
from __future__ import annotations

import os
import subprocess
import sys

BRIDGE = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPT = os.path.join(BRIDGE, "acceptance.py")


def test_six_facts_pass_offline():
    result = subprocess.run([sys.executable, "-u", SCRIPT], cwd=BRIDGE,
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=120)
    out = result.stdout
    assert result.returncode == 0, out + result.stderr
    passes = [ln for ln in out.splitlines() if ln.startswith("PASS ")]
    assert len(passes) == 6, out
    assert "6 passed, 0 failed" in out
    for fact in ("whitelist", "watermark", "duplicate_gate", "unknown_outcome",
                 "liveness", "token_boundary"):
        assert fact in out, f"{fact} missing from output"


def test_acceptance_never_starts_a_poller():
    """A started poller keeps the output pipe open; the run would not terminate.

    The timeout above is the real assertion; this one names the mechanism so a
    future edit that re-adds a restart call fails with a readable message.
    """
    src = open(SCRIPT, encoding="utf-8").read()
    assert "--no-restart" in src
    assert "must never restart the poller" in src


def test_acceptance_leaves_no_bridge_state_in_the_repo():
    """It copies modules to a temp dir; a real bridge directory stays untouched."""
    before = {name for name in os.listdir(BRIDGE) if name.endswith(".jsonl")}
    subprocess.run([sys.executable, "-u", SCRIPT], cwd=BRIDGE,
                   capture_output=True, text=True, encoding="utf-8",
                   errors="replace", timeout=120)
    after = {name for name in os.listdir(BRIDGE) if name.endswith(".jsonl")}
    assert before == after
