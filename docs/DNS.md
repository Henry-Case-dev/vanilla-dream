# DNS and origin rollout

Before changing anything, keep a private dated snapshot outside the checkout of
the radio env, its imported site, previous release SHA and frontend, DNSHE records,
parent NS/DS and TTLs, active zone, BIND files and renewal state. Keep key includes
in protected backup only. Reuse the verified SQLite online backup. Never copy a
live database without its WAL or overwrite an existing snapshot.

## Stage the hidden primary

Example for an isolated test zone with documentation addresses only.

```bash
python3 deploy/dns/prepare.py /var/lib/bind/vanilla-dream/v1 --check \
  --zone radio.test --serial 1 --primary 192.0.2.10 --origin 192.0.2.10 \
  --rname hostmaster.owner.test \
  --peer ns1.provider.test 192.0.2.11 192.0.2.12 - \
  --peer ns2.other.test 192.0.2.13 - -
```

Generate in the final versioned directory because includes use absolute paths.
Use only confirmed NS names, transfer sources, NOTIFY targets and TSIG names,
in that order. A dash omits the NS (pending collector), NOTIFY or TSIG respectively.
Use IP-only transfer rules only where keys are unsupported. Provision each
`keys/<name>.conf` privately as 0600 accessible to the DNS daemon. Use an approved
public SOA mailbox. Check that existing records and DNSSEC requirements are
preserved before using this minimal unsigned zone. Stop if there is an existing
DS or required records the generated zone does not cover.

Use a dedicated distro BIND instance with the generated `check-primary.conf`
as configuration, a writable journal directory, readable zone and restricted
keys. Verify the daemon identity and package paths, TCP/UDP 53 availability,
automatic startup and reload on that instance before delegating. Never change
the system resolver. The generated secondary snippets describe transfer settings
for separate hosts. They do not register a provider. Check real transfers and
denial from an unauthorized client on an approved isolated stand first.

For vanilla-dream.cc.cd verify the DNSHE account and free external delegation,
then 1984 Slave zone and le_dns secondary. Add NS-Global only after collector
and mailbox confirmation. Require two independent working providers before moving
delegation. Check every NS directly over UDP and TCP for AA, current SOA serial,
apex A and exact NS set. Compare parent NS/DS and multiple recursive resolvers.
Keep DNSHE default and DuckDNS if readiness is unproven.

## Radio and timers

The shared Caddyfile must already import `sites/*.caddy`. After DNS, CAA and
ACME reachability checks, configure `VD_PUBLIC_ORIGINS=https://vanilla-dream.cc.cd,https://vanilladream.duckdns.org`
in the radio env. DuckDNS remains the default. Run the staged update, verify
both certificates, playlists and real MP3 externally, then select the new primary
through the authenticated station settings. SQLite selects the preferred member.
`VD_PUBLIC_BASE_URL` seeds new databases. Do not remove the selected member.

The five-minute monitor uses the radio env. Set `VD_DNS_DOMAIN`, `VD_DNS_IPV4`,
`VD_DNS_PRIMARY_ADDRESS`, `VD_DNS_PRIMARY_UNIT`, `VD_DNS_ZONE_FILE` (readable
zone only), `VD_DNS_RESOLVERS` (comma-separated), `VD_DNS_PARENT_SERVERS` and
`VD_DNS_PROVIDERS` (single-quoted JSON arrays) from verified data.

Daily renewal requires `/etc/vanilla-dream-dns` root 0700 with `renew.env` root
0600. Provision only DNSHE_API_KEY, DNSHE_API_SECRET, VD_DNS_DOMAIN, verified
VD_DNSHE_DOMAIN_ID, VD_DNSHE_TIMEZONE, VD_DNSHE_FREE_WINDOW_DAYS and
VD_DNSHE_FREE_POLICY_UNTIL. Keep the policy unset until free terms are confirmed.
Check both timers with `systemctl list-timers 'vanilla-dream-radio-dns*'` and
verify fresh observations and the registration snapshot. Preserve pending writes.

With renewal configured, install and update set `/var/lib/vanilla-dream-dns` to
`2750 vdrenew:vdradio`. They grant the API group read access to the worker's
existing `registration.json` (`0640`), preserving its contents. Keep credentials
in the root-only `renew.env`. If renewal holds `registration.lock`, retry after
it finishes. For a persistent failure check ownership and links on both files.

## Rollback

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
* For zone changes and rollback use a fresh directory, `--previous` pointing at
  the latest `radio.zone`, the desired records and a newer serial. Validate before
  switching the dedicated instance and reloading. Keep the last good config if
  reload fails. Verify each secondary again. Restore prior delegation only with
  working old records and matching DS, retaining both sets through TTL expiry.
