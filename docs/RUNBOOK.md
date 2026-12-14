# Runbook

## Units

| Unit | Role | Enabled |
| --- | --- | --- |
| `vanilla-dream-radio-api.service` | FastAPI backend on 127.0.0.1:8100 | yes |
| `vanilla-dream-radio-icecast.service` | Icecast on 127.0.0.1:8101 | yes |
| `vanilla-dream-radio-liquidsoap.service` | encoder/engine, started by the backend when the station is on air | no |
| `vanilla-dream-radio.slice` | memory/CPU/IO limits for all radio units | — |
| `vanilla-dream-radio-dns-primary.service` | hidden DNS primary (BIND) on `192.255.209.205:53` | yes |
| `vanilla-dream-radio-backup.timer` | daily database + configuration backup | yes |

## Everyday operations

Most day-to-day actions are in the panel; the commands are for recovery.

```bash
systemctl status vanilla-dream-radio-api vanilla-dream-radio-icecast vanilla-dream-radio-liquidsoap
journalctl -u vanilla-dream-radio-api -n 100 --no-pager
journalctl -u vanilla-dream-radio-liquidsoap -n 100 --no-pager
```

### The panel says "ошибка" or "восстановление соединения"

```bash
curl -s http://127.0.0.1:8101/status-json.xsl | head -c 400   # is a mount present?
sudo -u vdradio liquidsoap --check /etc/vanilla-dream-radio/liquidsoap.liq
systemctl restart vanilla-dream-radio-liquidsoap.service
```

### Change the bitrate

Panel → Настройки → Вещание. The backend rewrites
`/etc/vanilla-dream-radio/encoder.liq` and restarts the engine; the stream
reconnects for a few seconds.

### Playlists and «Вся медиатека»

«Вся медиатека» is a system playlist: it always exists and always contains every
available track. It cannot be deleted, and tracks cannot be added to or removed
from it — delete the file in «Медиатеке» instead. Its own cover and its
shuffle/repeat settings are editable. To return from a manual «В эфир» choice to
the schedule/rotation/default source, use «Вернуться к автоматическому».

Playlist covers live in `/srv/vanilla-dream-radio/covers/playlists` and are
removed together with their playlist; track covers are never touched.

### Upload rejected: «Аудиофайл повреждён»

Uploads and file replacements are decoded with `ffmpeg`, not just tag-checked.
A file whose headers parse but whose audio does not decode is rejected with 422
`corrupt_audio`; a broken replacement never displaces the working file, and the
other files in a batch still import. If `ffmpeg` is missing the API answers 503
`audio_probe_unavailable` instead of accepting the file silently:

```bash
command -v ffmpeg && ffmpeg -version | head -1
ffmpeg -v error -xerror -i /srv/vanilla-dream-radio/music/<file> -f null -   # manual check
```

`VD_FFMPEG_PATH` overrides the binary path. Decodes are capped at two at a time so
uploads cannot starve the engine.

State permissions: `/var/lib/vanilla-dream-radio` is `0750` and `app.db`,
`app.db-wal`, `app.db-shm` are `0600 vdradio:vdradio` (the API and backup run as
`vdradio`, so the owner needs write access). The API and backup units use
`UMask=0077`, because settings contain the provider key. Verify after a deploy:

```bash
stat -c '%a %U:%G %n' /var/lib/vanilla-dream-radio /var/lib/vanilla-dream-radio/app.db* \
  /var/backups/vanilla-dream-radio/app-*.db | tail -5
```

### Quantum shuffle (ANU)

Panel → Настройки → «Квантовое перемешивание». The existing Shuffle uses
ANU → LfDR → local fallback automatically; there is no separate quantum mode.
The ANU key is stored server-side and is never returned to the browser, logs or
public API. An empty field on normal save keeps the saved key; «Отключить»
removes the key and its buffer and the station continues via LfDR/local.

Status (`GET /api/admin/settings/qrng`) exposes configured/state, monthly quota,
last error category and the last completed source, never the key or raw bytes.
`POST /api/admin/settings/anu/check` checks the saved or draft key without
changing it; a temporary network/quota failure is not reported as an invalid key.
A QRNG outage never changes the station state or interrupts playback.

### Queue, pass remainder and recovery

- `GET /api/admin/station/state` reports desired vs actual state, unit/mount,
  engine instance, recovery pending/blocked and the queue snapshot.
- `GET /api/admin/queue/remainder` is a read-only page of the unstarted actual
  pass. It never shuffles or consumes QRNG; opening it does not change the queue.
- A present Icecast mount is not proof of sound. Technical silence and missing
  audio are reported as such.
- For a hung but active engine, the backend reconciles the queue first. A
  controlled restart is bounded and only happens when reconciliation is
  ineffective; a station stopped by the owner or an empty source is not restarted.
  After the cause is fixed, recovery proceeds without reloading the page.

### Switching sources (1.2.0)

- «В эфир» on a playlist = immediate switch in `playlist` mode; the button menu
  has «После текущего трека» and «Начать сначала».
- The overview source block has two modes, `Плейлист` and `Автоматически`; the
  dropdown selects the permanent playlist. Switching modes never starts a stopped
  station.
- A temporary switch appears as a banner with «Завершить переключение» and
  disappears with the override, not with the next track.
- To recover from a stuck switch: check `GET /api/admin/station/state`
  (`mode`, `selected_playlist_id`, `effective_source`, `pending_source`), then use
  the UI actions; manual SQL edits are not required.

### Database backup

```bash
sudo systemctl start vanilla-dream-radio-backup.service
ls -la /var/backups/vanilla-dream-radio
```

Restore: stop the API, copy the chosen `app-*.db` over
`/var/lib/vanilla-dream-radio/app.db`, start the API. A backup also restores the
schema version it was taken with, so the release you start afterwards must expect
that `SCHEMA_VERSION` (see “Rollback refused” below).

Backups contain the settings table including the provider key, so they are
created with `UMask=0077` and stored as `0600` under
`/var/backups/vanilla-dream-radio`. Keep that mode when copying a snapshot around
and delete any temporary copy afterwards.

### Hidden DNS primary (BIND)

The station is authoritative for `vanilla-dream.cc.cd` through
`vanilla-dream-radio-dns-primary.service`, a separate BIND instance that listens
on `192.255.209.205:53` only; the distribution `named.service` stays disabled.
Application deploys never touch it: the primary unit is not in `DNS_UNITS`, and
no install/update script starts, reloads or reconfigures BIND.

```bash
systemctl status vanilla-dream-radio-dns-primary.service
named-checkconf -z /etc/bind/vanilla-dream/current/primary.conf
dig +short @192.255.209.205 vanilla-dream.cc.cd SOA
ss -lntup | grep ':53 '
journalctl -u vanilla-dream-radio-dns-primary.service -n 50 --no-pager
```

A zone or ACL change stages a new version directory and lets the install script
validate it, switch `current` and restart the unit. It keeps the previous version
and restores it automatically when the daemon does not come up or does not answer
the new SOA serial; an unchanged tree is a no-op. The TSIG include
(`keys/<name>.conf`, `0640 root:bind`) must be in the new version directory
first. The complete procedure is in [DNS and origin rollout](DNS.md).

```bash
sudo /opt/vanilla-dream-radio/current/deploy/dns/install_primary.sh \
  --stage /etc/bind/vanilla-dream/v4 ... --check-only
sudo /opt/vanilla-dream-radio/current/deploy/dns/install_primary.sh \
  --stage /etc/bind/vanilla-dream/v4 ...
```

The only copy of the TSIG secret, the DNSHE API credentials, the renewal
snapshot and `/etc/vanilla-dream-radio/env` (the `VD_DNS_*` monitor settings and
`VD_PUBLIC_ORIGINS`, needed to restore the DNS/HTTPS monitor) is the private
archive, never in Git. The current one is
`/home/node/.secrets/vanilla-dream-dns/vanilla-dream-dns-backup-20261214T152649Z.tar.gz`
(`0600`, with a `.sha256` next to it, alongside the existing
`dns-credentials.txt`). After a host loss, upload it and restore:

```bash
sudo /opt/vanilla-dream-radio/current/deploy/dns/install_primary.sh \
  --restore /root/dns-backup.tar.gz --restore-state
dig +short @<secondary> vanilla-dream.cc.cd SOA   # transfers still work
rm /root/dns-backup.tar.gz                         # do not leave it on the host
```

The `.sha256` next to the archive is required: without it the restore stops. The
archive is parsed strictly (regular files and directories only, known paths only)
and every manifest path is re-validated, so symlinks, `..`, absolute paths,
duplicates, foreign paths and files not covered by the manifest are refused
before any write. The manifest must cover the whole archive, including
`MANIFEST.txt`, the unit and every version; archives made before this rule are
history only. `--restore-state` runs after the configuration is active and writes
`renew.env`, `registration.json` and the radio env only when they are absent or
identical; symlinks, hard links or a differing live file stop it before any state
is written. Compare and merge it by hand, then re-run. `--check-only` never
touches state.

Refresh the archive with `deploy/dns/backup_primary.sh` from the checkout after
a zone, TSIG or renewal change and copy it off the workstation as well. The
script refuses to replace an existing archive or checksum without `--force`, and
refuses symlinked output paths; keep the `.tar.gz` and its `.sha256` together.

After a `bind9` package upgrade check that `named.service` stayed disabled and
that the hidden primary is active. The versioned configuration and the `current`
symlink are not part of the package.

### DNSHE domain renewal

`vanilla-dream-radio-dnshe-renew.timer` checks the free `vanilla-dream.cc.cd`
registration daily. The free renewal window opens 180 days before expiry;
`VD_DNSHE_FREE_WINDOW_DAYS` is optional (unset or not positive means 180) and
`VD_DNSHE_FREE_POLICY_UNTIL` is diagnostic only. A closed window (`422
renewal_not_yet_available`, `not_due`) is normal and is not an error. A normal
renewal of an active free domain inside the window is free; `renewal_price` and
`renewal_cost` are optional in the read responses. A non-zero price or charge in
a read response vetoes the POST; a `paid`/`402` answer to the renewal request is
sticky for that expiry until DNSHE shows a later term or an operator re-arms it
with `--resolve=retry-refused`.

```bash
systemctl list-timers 'vanilla-dream-radio-dnshe*'
systemctl status vanilla-dream-radio-dnshe-renew.service
sudo cat /var/lib/vanilla-dream-dns/registration.json   # status snapshot, no secrets
```

A `pending` marker means a POST whose answer was lost. The worker keeps reading
and never repeats the POST; confirm the term in the DNSHE cabinet and resolve it
explicitly. Root reads the root-only `renew.env`, the worker runs as `vdrenew`:

```bash
sudo systemd-run --unit=vd-dnshe-resolve --property=Type=oneshot --wait --collect \
  --uid=vdrenew \
  --property=EnvironmentFile=/etc/vanilla-dream-dns/renew.env \
  --property=WorkingDirectory=/opt/vanilla-dream-radio/current/backend \
  /opt/vanilla-dream-radio/venv/bin/python -B -m app.dnshe_renew \
  --resolve=renewed --expires="2027-06-12 00:00:00"
```

Replace the last line with the decision that matches the cabinet:

- `--resolve=renewed` — the read API already shows the later term.
- `--resolve=renewed --expires="<term>"` — the cabinet shows a later term but the
  API is stale; pass it exactly as shown (`YYYY-MM-DD HH:MM:SS`, in
  `VD_DNSHE_TIMEZONE`).
- `--resolve=renewed --charge-confirmed` — the renewal happened and nothing was
  charged.
- `--resolve=not-performed` — the old term is still in place and nothing was
  charged (refused while a possible charge is recorded).
- `--resolve=retry-refused` — re-arm a `paid` refusal after an explicit decision.

`pending` is required for `renewed`/`not-performed`; `--resolve=renewed
--charge-confirmed` also works after automatic reconciliation closed `pending`
but left `charge_unconfirmed` (an optional later `--expires` updates the term).
Otherwise the command changes nothing. If the timer currently holds
`registration.lock`, it exits non-zero; retry after it finishes.
`charge_unconfirmed: true` means the renewal is confirmed but the absence of a
charge is not: check the cabinet. It is a warning, not a failed renewal, and it
does not block the next period.

### Deploy / rollback

```bash
# from the developer machine
pwsh deploy/deploy.ps1

# directly on the host: always run the script of the release being deployed.
# The installed current/deploy/update.sh can be an older copy, so stage the
# commit first and use its own script; it re-execs the staged copy and refuses a
# staged SHA mismatch (install.sh verifies the staged identity the same way).
sudo git clone --no-checkout https://github.com/Henry-Case-dev/vanilla-dream.git \
  /opt/vanilla-dream-radio/releases/<sha>
sudo git -C /opt/vanilla-dream-radio/releases/<sha> checkout <sha>
sudo bash /opt/vanilla-dream-radio/releases/<sha>/deploy/update.sh \
  --sha <sha> --frontend /path/frontend.tar.gz
```

Each release is staged under `/opt/vanilla-dream-radio/releases/<sha>` with its
own virtualenv in `/opt/vanilla-dream-radio/venvs/<sha>`. The API is stopped only
for the switch and is health-checked before success. Liquidsoap is restarted only
when it was active and the engine script/unit actually changed; frontend-only and
backend-only releases do not touch it, and a stopped station stays stopped.

On a failed health check `update.sh` restores the previous release, virtualenv,
frontend build and configuration, then verifies the API (and the engine only if
it was restarted). Before it starts the previous release it compares that
release's own `SCHEMA_VERSION` (`releases/<old-sha>/backend/app/db.py`) with the
actual `PRAGMA user_version` of `/var/lib/vanilla-dream-radio/app.db`; rollback is
allowed only when both are equal, or when no database exists yet. The database is
**not** rolled back automatically; migrations are additive and idempotent, so new
uploads and edits survive.

### Application tree permissions

`/opt/vanilla-dream-radio` is code, not user data. It is `root:root 0755` and the
service user (`vdradio`) can read but never write it. The same policy covers the
release checkouts, the per-release virtualenvs and the built frontend:

| Path | Owner | Mode | Why |
| --- | --- | --- | --- |
| `/opt/vanilla-dream-radio` | `root:root` | `0755` | the service and Caddy must traverse it, nobody may replace `current` |
| `/opt/vanilla-dream-radio/current` | `root:root` | symlink | points at the active `releases/<sha>`; the link lives in a root-owned directory |
| `/opt/vanilla-dream-radio/releases/<sha>` | `root:root` | dirs `0755`, files `0644` | immutable source; `vdradio` reads and executes it |
| `/opt/vanilla-dream-radio/venvs/<sha>` | `root:root` | dirs `0755`, executables keep `x` | virtualenv used by the units; entry points must stay executable |
| `/opt/vanilla-dream-radio/frontend-dist` | `root:root` | dirs `0755`, files `0644` | Caddy serves it as an unprivileged user |

Executable bits are preserved, so the venv keeps working; only group/other write
bits are removed and read/traverse bits are added (`a+rX,go-w`). No recursive
`chmod -R 777`/`chmod -R 755` is used: the latter would strip the virtualenv
executables.

`deploy/update.sh` applies this policy at the start of every deploy and again to
the new frontend build and virtualenv, so it also repairs an inherited
world-writable installation. `deploy/install.sh` applies the same policy. The
frontend artifact is extracted with `--no-same-permissions` because a build made
on Windows records every entry as `0777`/`0666` and GNU tar, when run as root,
would otherwise restore those modes.

To repair an existing installation without deploying a new release, run the
newly staged release's script (an older `/opt/.../current` still lacks the flag):

```bash
sudo bash /opt/vanilla-dream-radio/releases/<sha>/deploy/update.sh --fix-permissions
```

It is idempotent, does not touch `/etc`, the database, music or backups, does not
restart any service and exits after normalizing the tree. Verify:

```bash
stat -c '%a %U:%G %n' /opt/vanilla-dream-radio \
  /opt/vanilla-dream-radio/releases /opt/vanilla-dream-radio/frontend-dist
# expect 755 root:root for all three
find /opt/vanilla-dream-radio/releases /opt/vanilla-dream-radio/frontend-dist \
  -perm /022 -print -quit   # must print nothing
```

### Rollback refused: the previous release does not match the database schema

`update.sh` never starts a release that cannot handle the actual schema. If the
failed release already migrated the database (`PRAGMA user_version` grew), the
automatic rollback stops the API, then refuses to continue and prints:

```text
ERROR: rollback refused: incompatible: previous release expects schema 6 but database is 7
ERROR: previous release was not started; the API stays stopped
ERROR: forward-fix by deploying a compatible release, or restore the database
ERROR: from the pre-deploy backup explicitly (see docs/RUNBOOK.md)
ERROR: pre-deploy database backup: /var/backups/vanilla-dream-radio/pre-deploy/app-<stamp>.db
ERROR: configuration snapshot kept at: /opt/vanilla-dream-radio/.config-backup.<random>
```

Nothing is switched back: `current`, the units and the configuration stay at the
failed release (the only release that matches the migrated database), the API is
stopped and the command exits non-zero. Decide explicitly — this choice is never
automatic:

1. **Forward-fix (preferred).** Fix the defect and deploy a commit whose
   `SCHEMA_VERSION` is equal to or newer than the database. Migrations are
   additive and idempotent, so the corrected release starts on the already
   migrated database; the data written by the failed release is kept.
2. **Roll the database back — only if data written after the pre-deploy backup
   can be discarded.** The backup was taken before the migration, so it has the
   old schema and the old data:
   ```bash
   systemctl stop vanilla-dream-radio-api.service
   sudo -u vdradio cp /var/backups/vanilla-dream-radio/pre-deploy/app-<stamp>.db \
     /var/lib/vanilla-dream-radio/app.db
   rm -f /var/lib/vanilla-dream-radio/app.db-wal /var/lib/vanilla-dream-radio/app.db-shm
   chown vdradio:vdradio /var/lib/vanilla-dream-radio/app.db
   chmod 0600 /var/lib/vanilla-dream-radio/app.db
   # must print the SCHEMA_VERSION of the release you are about to start:
   sudo -u vdradio /opt/vanilla-dream-radio/venv/bin/python -c \
     "import sqlite3;print(sqlite3.connect('file:/var/lib/vanilla-dream-radio/app.db?mode=ro',uri=True).execute('PRAGMA user_version').fetchone()[0])"
   ```
   Then point `current`/`venv` at the old release (below), start the API and
   verify it. The configuration snapshot named in the error message holds the
   previous units, `env`, `liquidsoap.liq`, sudoers, logrotate and tmpfiles.
3. A database older than the previous release, a missing or unparsable
   `backend/app/db.py` in the previous release, an unreadable database, or a
   missing previous release directory are refused as well: compatibility is not
   proven, so the gate fails closed and the operator decides.

Manual rollback to a previous release:

```bash
# check the target release against the live schema first (both must print the same N):
grep -m1 '^SCHEMA_VERSION' /opt/vanilla-dream-radio/releases/<old-sha>/backend/app/db.py
sudo -u vdradio /opt/vanilla-dream-radio/venv/bin/python -c \
  "import sqlite3;print(sqlite3.connect('file:/var/lib/vanilla-dream-radio/app.db?mode=ro',uri=True).execute('PRAGMA user_version').fetchone()[0])"

sudo ln -sfn /opt/vanilla-dream-radio/releases/<old-sha> /opt/vanilla-dream-radio/current.tmp
sudo mv -Tf /opt/vanilla-dream-radio/current.tmp /opt/vanilla-dream-radio/current
# only for a release that has its own venv directory:
sudo ln -sfn /opt/vanilla-dream-radio/venvs/<old-sha> /opt/vanilla-dream-radio/venv
sudo systemctl restart vanilla-dream-radio-api.service
```

A manual rollback has the same rule: if the two numbers differ, do not start the
old release; forward-fix or restore the database explicitly as described above.

Releases before 1.4.0 may keep the virtualenv as a plain directory or at the path
recorded by the previous deploy; check `readlink /opt/vanilla-dream-radio/venv`
and restore the matching one instead of pointing at a missing directory.

Verify the API, the public stream and ICY metadata afterwards; do not treat an
HTTP 200 from an old API as proof that rollback succeeded.

### Disk space

Music lives in `/srv/vanilla-dream-radio/music`. The backend refuses uploads
when free space is below 3 GiB or above `max_library_gb`. Check with
`df -h /srv`.

Exports live under `state/exports/<job>/`. An archive is kept while any download
is active and expires after the configured TTL once idle; finishing one transfer
does not free another. Replaced or deleted audio versions stay on disk until the
engine, an export snapshot, an open download or a preview releases the concrete
version hold, so short-term free space can be lower than the catalog size.

## Safety notes

- Never disable `caddy`, `admin_bot.service`, fail2ban or the firewall.
- The hidden DNS primary is not part of an application release. Never add its
  unit to `DNS_UNITS`, never restart or reconfigure BIND from a deploy, and never
  copy the TSIG include into Git or a shared directory; use
  `deploy/dns/install_primary.sh` for every BIND change.
- Never publish ports 8100/8101 or the UNIX socket.
- Never log or paste the ANU key or raw QRNG bytes. The settings API returns only
  status; `/etc/vanilla-dream-radio/env` and the database are not public. The
  database and its `-wal`/`-shm` files must stay `0600 vdradio:vdradio` in a `0750`
  directory; do not relax this to “make a script work”.
- `/opt/vanilla-dream-radio` and everything below it is `root:root`, never
  writable by `vdradio` or Caddy. Both the API and the engine units run with
  `ProtectSystem=strict` and deliberately do not list the application tree in
  `ReadWritePaths`; a regressed on-disk mode would still not allow a service to
  modify the code or the frontend build.
- The only sudo rights of `vdradio` are start/stop/restart/is-active of
  `vanilla-dream-radio-liquidsoap.service`.
- `/etc/vanilla-dream-radio` is `0750 root:vdradio`. Only `encoder.liq` and
  `station.liq` are group writable (`0660`). The backend updates these two
  pre-existing files in place. The API unit grants write access to these files
  individually. The environment and Icecast configuration are `0640 root:vdradio`.
  Use single-line `VD_NAME=value` assignments. Quote JSON arrays with single
  quotes. Shell expressions are never evaluated. Check legacy configuration
  against a trusted snapshot before upgrading, especially on hosts that allowed
  group writes to the directory. Both scripts reject links to other files.
  `deploy/update.sh` re-installs the supervisor-owned units, sudoers,
  logrotate and tmpfiles from the release on every deploy, validates and reloads
  Caddy, so a stale or tampered copy of those files is corrected on the next
  update. Both scripts render the radio site from the verified release and reload
  Caddy only on change. See [DNS and origin rollout](DNS.md) for prerequisites and rollback.
