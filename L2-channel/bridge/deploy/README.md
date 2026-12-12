# Deployment templates (this directory is the "how it is installed" record)

The 0a1db5f repo claimed a 5-second hook and a 30-second watchdog but contained
no registration for either, so nobody could reproduce the running system from the
repo. These files close that gap. Nothing here is auto-installed from inside the
agent's shell; each file says who runs it and with what privileges.

| File | Installed by | Privilege needed | Purpose |
|---|---|---|---|
| `tgbot-poller.user.service` | `install-service.sh` (auto) | user | poller under `systemd --user` |
| `tgbot-liveness.user.service/.timer` | `install-service.sh` (auto) | user | 30 s liveness |
| `tgbot-poller.system.service` | root, by hand | root | hardened variant: separate uid, `LoadCredential=`, token file root-only |
| `tgbot-broker.system.service` | root, by hand | root | token broker on a unix socket |
| `cron.fallback.txt` | user, by hand | user | when there is no systemd at all |

## Which one is a real boundary

`tgbot-poller.user.service` runs as the same uid as the agent. The token is a
0600 file that the agent can read. **That is not a permission boundary**; it only
keeps the token out of backups and out of the repo. `doctor.py` prints this.

`tgbot-poller.system.service` + `tgbot-broker.system.service` run as `fleetbot`
with the token at `/etc/fleet/telegram.token` (`root:root 0400`, handed over via
`LoadCredential=`). Now `cat /etc/fleet/telegram.token` from the agent's shell
fails, and the agent can only ask the broker to send to one fixed chat_id.

Caveat that stays true either way: if the agent is root *and* the broker runs on
the same host as root, there is no boundary. The system units are what make the
boundary real, and `User=fleetbot` is not decoration.

## First run

`python init_env.py --write` writes `config.env` and (unless `--token-credential`) a 0600 `.token`. With `--token-credential` it prints the two lines the system units need:

```
LoadCredential=telegram_token:/etc/fleet/telegram.token
User=fleetbot
```

`python doctor.py` reports which of the three boundary states this host is actually in (`none` / `credential` / `unprivileged`); it does not assume the good one.

## Hook contract

`tgbot-inbox.sh` and `tgbot-liveness.sh` call `wake`, `silent`, `log` from
`$HATCH_HOOK_RUNTIME`. Whether those functions `eval` their payload is **not in
this repo** and remains unverified. This repo therefore never passes message text
on a command line: the payload is a JSON blob produced by `inbox_batch.py` and
written to a file, and the hook is given that path/blob as data.
