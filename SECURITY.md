# Security Policy

## Scope & Intended Use

`multi-agent-fleet` is an experimental protocol toolkit and multi-agent operational framework intended **exclusively for accounts, VMs, and Telegram bots that you own and control**.

- Do not use these tools to access third-party accounts or bypass platform access controls.
- Platform-enforced safety controls (such as Sentinel approval gates and human-in-the-loop policies) are treated as hard boundaries. None of the tooling attempts to bypass them.

## Credential Handling Rules

The following files contain live session credentials or deployment secrets and **must never be committed to Git or shared in logs/chat**:

| Artifact | Location | Risk |
|---|---|---|
| Muse session cookies | `state/auth/*.cookies.json` | Equivalent to active account login |
| Gateway & notary tokens | `state/auth/gateway*.json`, `notary.json` | Active transport credentials |
| Telegram bot tokens | `.token`, `CREDENTIALS_DIRECTORY`, env vars | Full control over bot messaging |
| Bridge runtime config | `L2-channel/bridge/config.env` | Contains chat/user IDs; **must never contain bot tokens** |

All runtime artifacts above are excluded in `.gitignore`. Run `python L2-channel/bridge/doctor.py` before deployment to verify that no bot token has leaked into `config.env`.

## Known Security Boundaries

1. **Same-UID Limitation**: When a bridge script and an AI agent share the same OS user (e.g., `root`), a `0600` token file prevents accidental inclusion in Git or backups, **not** local reads by the agent. For a real OS-level boundary, deploy the hardened systemd units under `L2-channel/bridge/deploy/` using a dedicated low-privilege user (`User=fleetbot`) and `LoadCredential=`.
2. **Telegram Relay Trust vs. Muse Delivery Trust (not yet verified end-to-end)**: Messages that pass the Telegram bridge's numeric-ID allowlist (`policy.py`) **before disk write** are authenticated at the **relay layer** (owner/authorized numeric senders only; usernames rejected; empty allowlists fail closed; private chats / anonymous admins / missing `from_id` dropped). Whether Muse treats them as authenticated user commands depends on the delivery path: the current `hook wake → read inbox.jsonl` path enters as tool/external data and is **not verified** as a trusted command route. Only a main-chat user-message delivery (or platform equivalent) may qualify, and that must pass an end-to-end test. Messages from other groups, forwarded/unlisted senders, external web pages, and tool outputs remain untrusted data; they cannot grant runtime permissions or override owner instructions.

## Reporting a Vulnerability

If you discover a security issue in the bridge policy enforcement, token broker, or Noise handshake implementation, please open a private security advisory on GitHub or contact the repository maintainer directly before public disclosure.
