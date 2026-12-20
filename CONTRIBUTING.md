# Contributing

Contributions that improve protocol reliability, bridge test coverage, documentation clarity, or Linux/Windows compatibility are welcome.

## Repository Layout

- `onboard/` — Protocol-based login, browser fallback capture, and local cookie extraction.
- `proto/` — Muse Noise_XX WebSocket client, Plexi protobuf codec, interactive REPL, and benchmark harness.
- `L0-principles.md` & `L1-memory/` — Standing rules, memory blocks, and verification criteria.
- `L2-channel/` — Telegram command bridge (zero third-party runtime dependencies; stdlib only).
- `L3-automation/` & `L5-fleet/` — Automation, watchdogs, fleet governance, and backup SOPs.
- `fleet/` — Unified CLI and library (`python -m fleet`): `init` / `tune` / `work` / `collab` plus memory curation (`tune memory`). New features go here, not into `proto/tools/` or `onboard/tools/` copies.

## Local Verification (No Account Required)

Before opening a pull request, run the offline verification suite:

```bash
# 1. L2 bridge unit tests and offline acceptance
cd L2-channel/bridge
python -m pytest tests -q
python acceptance.py

# 2. Unified fleet modules (offline, no real cookies/network)
python -m pytest tests -q

# 3. Protocol crypto, autogrant policy, and mock benchmark
cd ../../
python proto/tools/noise_xx.py --self-test
python proto/tools/test_autogrant_policy.py
python proto/tools/bench.py --transport mock --accounts main --tag verify

# 4. Syntax check across all Python modules
python -m compileall -q fleet onboard/tools proto/tools L2-channel/bridge
```

On POSIX systems, also syntax-check the shell scripts:

```bash
bash -n L2-channel/bridge/install-service.sh \
        L2-channel/bridge/tgbot-inbox.sh \
        L2-channel/bridge/tgbot-liveness.sh \
        L2-channel/bridge/cell/tgbot_poll.sh
```

## Guidelines

1. **Evidence over claims**: Mark platform behaviors as verified only when backed by reproducible commands or test cases; label untested platform assumptions explicitly.
2. **No secrets or local paths**: Never commit `state/`, tokens, cookies, or machine-specific absolute paths (`C:\Users\...`, `D:\...`).
3. **Line endings**: Keep `.sh`, `.py`, `.md`, `.service`, and `.timer` files in LF (enforced by `.gitattributes`).
4. **Zero-dependency bridge**: Keep `L2-channel/bridge/` restricted to the Python standard library so it runs inside minimal containers without `pip`.
