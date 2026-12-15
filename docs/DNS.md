# DNS and origin rollout

Before changing anything, keep a private dated snapshot outside the checkout of
the radio env, its imported site, previous release SHA and frontend, DNSHE records,
parent NS/DS and TTLs, active zone, BIND files and renewal state. Keep key includes
in protected backup only. Reuse the verified SQLite online backup. Never copy a
live database without its WAL or overwrite an existing snapshot.

## Hidden primary: generate, install, verify

`deploy/dns/prepare.py` renders one complete version directory: the zone, the
options and zone fragments, the offline check configuration and the `primary.conf`
wrapper the daemon reads. Includes are absolute, so a version lives in the
directory it was generated for and a change is always a new version.

The wrapper sets `directory "/var/cache/bind"` (journals need a writable cache),
`dnssec-validation no` and `version none`, and includes the versioned options and
zones. `check-primary.conf` stays separate and 0600 for offline checks. The
generated files and modes are:

| File | Mode | Purpose |
| --- | --- | --- |
| `primary.conf` | `0644` | daemon configuration (`listen`, includes) |
| `primary.options.conf` | `0644` | listen on the primary address only, recursion off |
| `primary.zones.conf` | `0644` | primary zone, transfer and NOTIFY ACL |
| `radio.zone` | `0644` | SOA, NS, apex A, hidden-primary A |
| `check-primary.conf`, `check-secondary-*.conf` | `0600` | offline `named-checkconf` |
| `secondary-<ip>.conf` | `0644` | snippet for a separate secondary host |
| `keys/<tsig>.conf` | `0640 root:bind` | TSIG include, provisioned privately, never in Git |

Stage a new version with the verified names, addresses and serial. The example
uses documentation addresses:

```bash
sudo python3 deploy/dns/prepare.py /etc/bind/vanilla-dream/v1 --check \
  --zone radio.test --serial 1 --primary 192.0.2.10 --origin 192.0.2.10 \
  --rname hostmaster.owner.test \
  --peer ns1.provider.test 192.0.2.11 192.0.2.12 - \
  --peer ns2.other.test 192.0.2.13 - -
```

`--check` runs `named-checkzone` and `named-checkconf -z` against the portable
check configuration; it needs the BIND utilities and the TSIG include. Secondary
names may be IPv4 or IPv6, so `check-secondary-2001:db8::11.conf` and the
`secondary-*` snippets are valid archive members. A dash omits the NS (pending
collector), the NOTIFY target or the TSIG respectively.
`--previous <file>` refuses a change or rollback whose serial does not advance.
Use IP-only transfer rules only where keys are unsupported, an approved public
SOA mailbox, and stop if the existing zone carries records or a DS this minimal
unsigned zone does not cover.

The production version on the VPS (`v3`, serial 3) was reproduced byte for byte
by this generator from:

```bash
sudo python3 deploy/dns/prepare.py /etc/bind/vanilla-dream/v3 --check \
  --zone vanilla-dream.cc.cd --serial 3 \
  --primary 192.255.209.205 --origin 192.255.209.205 \
  --rname hostmaster.vanilla-dream.cc.cd \
  --peer ns1.ledns.eu 51.75.96.82 51.83.90.178 customer-9c1b5e87.vanilla-dream.cc.cd \
  --peer ns2.ledns.eu 51.89.95.33 51.89.103.206 customer-9c1b5e87.vanilla-dream.cc.cd \
  --peer ns0.1984.is 93.95.224.6 93.95.224.6 - \
  --peer ns2.1984.is 93.95.226.52 93.95.226.52 -
```

### Install or upgrade the service

`deploy/dns/install_primary.sh` is the only supported way to install, upgrade or
restore the Hidden Primary. Run it from the checkout or, on the host, from
`/opt/vanilla-dream-radio/current/deploy/dns/`; both use the same release files.
It is standalone tooling: neither `install.sh` nor `update.sh` calls it, and
`deploy/dns/timers.sh` deliberately keeps the primary unit out of `DNS_UNITS`.
With `--prefix` the script only prepares files in that tree: it never calls
systemd and never restores state files outside the prefix.

1. Put the TSIG include in the new version directory first
   (`keys/<name>.conf`, `0600` while staging, `0640 root:bind` in service).
2. Run the script with the same arguments as `prepare.py` (it forwards them and
   adds `--check`), or `--check-only` to validate without touching `current`:

```bash
sudo deploy/dns/install_primary.sh --stage /etc/bind/vanilla-dream/v4 \
  --zone vanilla-dream.cc.cd --serial 4 \
  --primary 192.255.209.205 --origin 192.255.209.205 \
  --rname hostmaster.vanilla-dream.cc.cd \
  --peer ns1.ledns.eu 51.75.96.82 51.83.90.178 customer-9c1b5e87.vanilla-dream.cc.cd \
  --peer ns2.ledns.eu 51.89.95.33 51.89.103.206 customer-9c1b5e87.vanilla-dream.cc.cd \
  --peer ns0.1984.is 93.95.224.6 93.95.224.6 - \
  --peer ns2.1984.is 93.95.226.52 93.95.226.52 -
```

What it does, in order: verifies `named-checkconf`/`named-checkzone` (installs
`bind9` only when they are missing), refuses to fight the distribution
`named.service` unless `--stop-system-named` is explicit, creates
`/etc/bind/vanilla-dream` (`2755 root:bind`), the version directory (`2750
root:bind`) and `/var/cache/bind`, checks the TSIG includes and their modes, runs
`prepare.py --check`, normalizes file modes, validates `primary.conf`, installs
`deploy/systemd/vanilla-dream-radio-dns-primary.service`, switches
`/etc/bind/vanilla-dream/current` atomically and enables/restarts the unit. It
never edits `/etc/resolv.conf`, `/etc/default/bind9`, `/etc/bind/named.conf*`,
network settings or the firewall, and it never rewrites an existing version.

If the service does not become active or does not answer SOA with the generated
serial within a few seconds, the previous `current` target is restored, the
service is restarted with it and the command exits non-zero. Without a previous
version the unit is stopped and disabled. The failed version directory is kept
for inspection. Re-running with the same arguments and an unchanged tree is a
no-op that does not restart BIND.

```bash
sudo deploy/dns/install_primary.sh --stage /etc/bind/vanilla-dream/v3 ... --check-only
sudo deploy/dns/install_primary.sh --stage /etc/bind/vanilla-dream/v4 ... --self-test
systemctl status vanilla-dream-radio-dns-primary.service
named-checkconf -z /etc/bind/vanilla-dream/current/primary.conf
ss -lntup | grep ':53 '       # expect 192.255.209.205:53 only
```

`--self-test` additionally requires an authoritative SOA, the configured apex A
and a refused unkeyed AXFR. Opening 53/tcp and 53/udp and any delegation change
are separate, deliberate steps:

```bash
ufw allow 53/tcp && ufw allow 53/udp   # never change 22/80/443
```

Check a secondary host with `dig @<secondary> SOA`, the exact NS/A answer and
`dig AXFR` from an unapproved source (it must be refused). The generated
`secondary-<ip>.conf` snippets describe transfer settings for separate hosts;
they do not register a provider.

## Private backup and restore

The TSIG secret, the DNSHE API credentials, the renewal snapshot and the radio
environment existed only on the VPS; the archive below is their backup.
`deploy/dns/backup_primary.sh` builds a checksummed archive of
`/etc/bind/vanilla-dream` (all versions, including `keys/`), the unit file,
`/etc/vanilla-dream-radio/env` (the `VD_DNS_*` monitor settings and
`VD_PUBLIC_ORIGINS`; without it the DNS/HTTPS monitor cannot be restored),
`/etc/vanilla-dream-dns/renew.env` and
`/var/lib/vanilla-dream-dns/registration.json`, with a `MANIFEST.txt` (zone,
serial, active version, host, BIND version, unit state, presence of the state
files) and a `MANIFEST.sha256` that covers every regular file in the archive
except itself: every version, the unit file, `MANIFEST.txt` and the state files.
It prints no file contents.

The current private copy is
`/home/node/.secrets/vanilla-dream-dns/vanilla-dream-dns-backup-20261214T152649Z.tar.gz`
(`0600`, adjacent `.sha256`, 42 files, zone `vanilla-dream.cc.cd` serial 3,
`current=v3`) and was verified by a full restore round-trip. The earlier archives
`…20261214T142859Z.tar.gz` and `…20261214T141403Z.tar.gz` are kept beside it as
history; they predate the full-file manifest and are not accepted by the current
restore. This is the owner's protected local storage, outside Git, and already
holds `dns-credentials.txt` (`0600`). Copy the
archive off the workstation as well; rotate it whenever the zone, the TSIG, the
radio environment or the renewal state changes, and keep the previous one until
the new copy is verified elsewhere.

```bash
# refresh: a 0600 temporary copy on the BIND host is removed by the script
stamp=$(date -u +%Y%m%dT%H%M%SZ)
dir=/home/node/.secrets/vanilla-dream-dns
ssh vanilla-dream-vps 'bash -s -- --stdout' \
  < deploy/dns/backup_primary.sh > "$dir/vanilla-dream-dns-backup-$stamp.tar.gz"
chmod 0600 "$dir/vanilla-dream-dns-backup-$stamp.tar.gz"
(cd "$dir" && sha256sum "vanilla-dream-dns-backup-$stamp.tar.gz" \
  > "vanilla-dream-dns-backup-$stamp.tar.gz.sha256" \
  && chmod 0600 "vanilla-dream-dns-backup-$stamp.tar.gz.sha256")
```

`backup_primary.sh --output` never replaces a previous copy on its own: an
existing archive or checksum is an error until `--force` is given, and a symlink
or dangling symlink at either path is refused outright. The checksum is written
next to the archive and the pair must stay together.

Restore on the same or a rebuilt host. The `.sha256` sidecar is mandatory and
must name the archive itself; without it the restore stops. The archive is read
by a strict parser, not by `tar`: only regular files and directories inside the
known layout are accepted, so `../`, absolute paths, symlinks, hardlinks, devices,
fifos, duplicate names and foreign paths are refused before anything is written.
Each line of `MANIFEST.sha256` is then validated as a safe relative path against
the same allowlist: absolute paths, `..`/`.` components, backslashes, duplicates
and unknown paths are rejected before a hash is read or a path is used. Coverage
is checked for the whole archive - every version, the unit, `MANIFEST.txt` and
the state files - so an unlisted file stops the restore; only listed files are
copied into the selected version directory. `MANIFEST.txt` is read only after it
is verified. The configuration is restored into its original directory (it embeds
absolute paths), modes are fixed and it is activated exactly like an install:

```bash
sudo deploy/dns/install_primary.sh --restore /root/dns-backup.tar.gz --restore-state
```

`--restore-state` also restores the radio env
(`/etc/vanilla-dream-radio/env`, `0750` directory, `0640 root:vdradio`),
`renew.env` (`0700` directory, `0600` file) and `registration.json`
(`2750 vdrenew:vdradio`, `0640`). It runs only after the configuration was
validated and activated, and never with `--check-only`. The restore is TOCTOU
safe: targets are opened with `O_NOFOLLOW`, permissions and ownership are applied
to the file descriptor, and hard-linked files are refused. All three targets are
checked first: a symlink (including a dangling one) at the file or any parent
path, an unexpected file type or different content stops the restore before any
state file is written. Absent files are staged and renamed into place; existing
byte-identical files get their mode and owner back through the same descriptor. Without `--restore-state` only the BIND configuration
is restored. Delete the copy you uploaded to the host afterwards; never leave the
archive in Git, a shared directory or the checkout.

## Ordinary releases do not touch BIND

`deploy/install.sh` and `deploy/update.sh` copy only
`dns-monitor`/`dnshe-renew` units and set up the renewal state. The hidden
primary is not in `DNS_UNITS`, is never enabled, restarted or reconfigured by an
application deploy, and its files live under `/etc/bind` where the release
tooling has no business. A frontend or backend release therefore cannot
interrupt authoritative DNS. Use `install_primary.sh` for every BIND change.

The BIND package remains a distribution package: after a `bind9` upgrade check
that `named.service` is still disabled and that the unit is active. Upgrading
the package does not touch the versioned configuration.

## Providers, DNSHE and the monitor

For `vanilla-dream.cc.cd` verify the DNSHE account and free external delegation,
then 1984 Slave zone and le_dns secondary. Add NS-Global only after collector
and mailbox confirmation. Require two independent working providers before
moving delegation. Check every NS directly over UDP and TCP for AA, current SOA
serial, apex A and exact NS set. Compare parent NS/DS and multiple recursive
resolvers. Keep DNSHE default and DuckDNS if readiness is unproven.

### DNSHE renewal

The free renewal window opens 180 days before expiry. `VD_DNSHE_FREE_WINDOW_DAYS`
is optional: when it is unset, empty or not positive the worker uses 180 days, so
a missing value cannot silently disable renewal. `VD_DNSHE_FREE_POLICY_UNTIL` is
diagnostic only and never gates a write; it can be left out.

A normal renewal of an active free domain inside the window is free. The `get`
and `list` responses are not required to contain `renewal_price` or
`renewal_cost`; their absence is normal and is neither proof of a charge nor a
zero quote. A present non-zero or malformed price, cost or charged amount in a
read response vetoes the POST: no write happens and the cycle reports `paid`
without inventing a charge. A `paid`/`402` answer to the renewal request itself
is sticky for that expiry - it is retried only after DNSHE reports a later term
or an operator explicitly re-arms it with `--resolve=retry-refused`.

A closed window is a normal scheduling state, not a failure: `422
renewal_not_yet_available` and `not_due` end the cycle quietly, set no error and
no `retry_at`, and the panel keeps showing "Автопродление включено". An expired
or otherwise inconsistent term is a `state` error and needs the cabinet.

Every POST is preceded by a durable `pending` marker (`previous`, `started_at`).
If the answer is lost the following runs only read: a later `expires_at` proves
the renewal, while an unchanged or stale term keeps the marker and the POST is
never repeated. Nothing clears the marker except an observed later expiry or an
explicit operator decision made after checking the cabinet:

```bash
# root reads root-only renew.env; the worker itself runs as vdrenew
sudo systemd-run --unit=vd-dnshe-resolve --property=Type=oneshot --wait --collect \
  --uid=vdrenew \
  --property=EnvironmentFile=/etc/vanilla-dream-dns/renew.env \
  --property=WorkingDirectory=/opt/vanilla-dream-radio/current/backend \
  /opt/vanilla-dream-radio/venv/bin/python -B -m app.dnshe_renew \
  --resolve=renewed --expires="2027-06-12 00:00:00"
```

* `--resolve=renewed` — the read API already shows the later term; the marker is
  closed from that observation.
* `--resolve=renewed --expires="<term>"` — the cabinet shows a later term but the
  read API is stale; pass it exactly as DNSHE shows it (`YYYY-MM-DD HH:MM:SS`,
  in `VD_DNSHE_TIMEZONE`).
* `--resolve=renewed --charge-confirmed` — the renewal happened and the cabinet
  proves nothing was charged.
* `--resolve=not-performed` — the cabinet still shows the old term and no charge;
  refused while a possible charge is recorded.
* `--resolve=retry-refused` — re-arm a `paid` refusal after an explicit decision.

`--expires` and `--charge-confirmed` are accepted only together with
`--resolve=renewed`. A `pending` marker is required for `renewed`/`not-performed`;
`--resolve=renewed --charge-confirmed` also works after the automatic read-only
reconciliation already closed `pending` but left `charge_unconfirmed` (with an
optional later `--expires`). Otherwise the command changes nothing; if the daily
timer currently holds `registration.lock`, it exits non-zero, so retry after the
timer finishes.

The fact of renewal and the confirmation that nothing was charged are separate:
`renewed_until`, `charged_amount`, `last_renewal` and `charge_unconfirmed` are
recorded independently. When only the renewal is proven, the snapshot keeps
`charge_unconfirmed: true` and the panel warns that the absence of a charge is
unconfirmed. That warning is not a failed renewal and does not block the next
period.

The five-minute monitor runs on the station server, so its DNS, parent and HTTPS
observations come from the same network position as the radio itself. Set
`VD_DNS_DOMAIN`, `VD_DNS_IPV4`, `VD_DNS_PRIMARY_ADDRESS`, `VD_DNS_PRIMARY_UNIT`,
`VD_DNS_ZONE_FILE` (readable zone only), `VD_DNS_RESOLVERS` (comma-separated),
`VD_DNS_PARENT_SERVERS` and `VD_DNS_PROVIDERS` (single-quoted JSON arrays) from
verified data.

The periodic service `vanilla-dream-radio-dns-monitor.service` runs
`python -B -m app.platform.dns_monitor`; the same `app.platform.domains.collect`
path powers the owner's manual check (`POST /api/platform/domains/check`). It
probes the platform itself (`/` SPA and `/api/public/stations` plus
topology/certificate checks), never the removed single-station
`/api/public/now-playing` or `/radio.mp3`. The snapshot separates DNS
(`ok`/`mismatch`/`unconfigured`/`unknown`), HTTPS connection/certificate, page
and public API (`ok`/`http_error`/`invalid`/`unavailable`/`unknown`) and
aggregate broadcast state (`no_stations`/`stopped`/`on_air`/`unavailable`/
`degraded`); a page/API error is not reported as a certificate/HTTPS error.
Primary promotion requires a fresh confirmed check, including an explicit
boolean `detail.dns.mismatch` value; a missing or non-boolean flag fails closed.
A platform with zero
stations, only hidden stations or only stopped stations is a normal state and
must not be reported as a DNS/HTTPS failure. The owner broadcast summary reads
all ready non-deleting platform stations including hidden (`visible=0`) ones,
so hidden stations are counted there while `/api/public/stations` keeps its
visible-only filter and hidden stations remain directly reachable. Each
declared on-air station is checked with a lightweight prefix GET of its
canonical `/<slug>/radio.mp3` route (a few KiB, MP3 frame check, no full
decode); the snapshot keeps declared runtime status separate from the probe:
`broadcast.stream_ok` / `stream_status` (`ok|failed|unavailable|not_checked`)
plus `broadcast.streams` counters and per-station `broadcast.stations`
entries. Unchecked streams are never reported as independently verified;
stopped/zero/faulty stations do not mark the domain as a DNS/HTTPS failure and
one station's outage does not mark the platform or other stations offline.
DNS/origins remain shared infrastructure: station creation does not
create DNS zones, wildcard/CNAME records, Caddy sites or DNSHE timers, and deploy
never duplicates them per station.

Daily renewal requires `/etc/vanilla-dream-dns` root 0700 with `renew.env` root
0600. Provision DNSHE_API_KEY, DNSHE_API_SECRET, VD_DNS_DOMAIN, the verified
VD_DNSHE_DOMAIN_ID and VD_DNSHE_TIMEZONE. VD_DNSHE_FREE_WINDOW_DAYS is optional
(default 180 days) and VD_DNSHE_FREE_POLICY_UNTIL is diagnostic only. The worker
reads the registration path from `VD_DNS_REGISTRATION_FILE` when it is set. Check
both timers with `systemctl list-timers 'vanilla-dream-radio-dns*'` and verify
fresh observations and the registration snapshot. Never delete a `pending` marker
by hand: resolve it as described above.

With renewal configured, install and update set `/var/lib/vanilla-dream-dns` to
`2750 vdrenew:vdradio`. They grant the API group read access to the worker's
existing `registration.json` (`0640`), preserving its contents. Keep credentials
in the root-only `renew.env`. If renewal holds `registration.lock`, retry after
it finishes. For a persistent failure check ownership and links on both files.

## Radio and timers

The shared Caddyfile must already import `sites/*.caddy`. After DNS, CAA and
ACME reachability checks, configure `VD_PUBLIC_ORIGINS=https://vanilla-dream.cc.cd,https://vanilladream.duckdns.org`
in the radio env. An explicit `VD_PUBLIC_ORIGINS` list is authoritative and is not
augmented with DuckDNS; without the variable, older installations keep DuckDNS as
the default plus their seed. An empty or whitespace-only value is treated as
absent by both the backend and the Caddy helper, so `VD_PUBLIC_ORIGINS=` keeps
the legacy default instead of producing an empty host list. Keep both production addresses during this release.
`VD_PUBLIC_BASE_URL` is the primary origin seed and must belong to the explicit
pool; the migration also persists the explicit pool in platform settings.
Run the staged update, verify both certificates, the platform
`/api/public/stations` endpoint, canonical station playlists and real MP3
externally. Both origins serve identical station-scoped paths (`/<slug>/radio.*`,
`/api/public/stations/<slug>/...`); changing the primary address is a
configuration decision (`VD_PUBLIC_BASE_URL`/`VD_PUBLIC_ORIGINS` reviewed and
deployed together with Caddy), not a per-station setting. The backend fails
closed instead of silently restoring a removed domain.

## Rollback

* A zone change is rolled back like a change: a fresh directory, the previous
  records restored with a newer serial, `prepare.py --check`, then
  `install_primary.sh`. If the service cannot start, the script restores the
  previous `current` target itself. Verify every secondary again and restore
  prior delegation only with working records, retaining both sets through TTL
  expiry.

* A lost host is rebuilt from the private archive:
  `install_primary.sh --restore <archive> --restore-state`. Verify the unit,
  `192.255.209.205:53`, the SOA serial and then each secondary transfer. The
  archive is the only copy of the TSIG; without it a new key has to be
  provisioned with every secondary.

* Update restores the prior enabled and active states of the DNS timers even
  when API shutdown fails or schema compatibility prevents application rollback.
  If a timer operation fails, check `systemctl list-timers --all` and
  `systemctl is-enabled` for both radio DNS timers.

* Caddy failure restores only `/etc/caddy/sites/vanilla-dream.caddy` or its
  previous absence. After a reload attempt validate and reload the restored
  configuration and verify Adminbot health and each previous HTTPS radio site,
  including DuckDNS. Check that the JS response has the correct media type and
  matches the installed bundle byte for byte. A failed HTTPS check means recovery
  is incomplete. Check the previous site, certificates and frontend before retrying.
  Never restore shared files.
* For application rollback follow the schema gate in RUNBOOK.md. Restore matching
  frontend, venv, units and radio env, including any pre-edit origin settings.
  Select DuckDNS before withdrawing another primary. Preserve renewal state and
  verify timers. Never restore SQLite automatically.
