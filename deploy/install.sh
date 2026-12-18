#!/usr/bin/env bash
# Vanilla Dream Radio 2.0.0 — idempotent installation / re-installation on the VPS.
#
# Usage:
#   sudo bash deploy/install.sh [--sha <git-sha>] [--admin-password-file <path>]
#
# A fresh installation starts with the platform gateway, shared Icecast and zero
# stations. An existing 1.5.1 single-station installation is migrated by
# deploy/migrate_v2.py (DB/media moved into the isolated station directory,
# existing owner hash/salt preserved). Safe to run twice: secrets, database,
# music and settings are never recreated. Does not touch Adminbot, its units,
# configuration, ports or files. DNS/BIND/DNSHE/timers are preserved.
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=permissions.sh
. "$SCRIPT_DIR/permissions.sh"

REPO_URL="${VDR_REPO_URL:-https://github.com/Henry-Case-dev/vanilla-dream.git}"
APP_DIR=/opt/vanilla-dream-radio
ETC_DIR=/etc/vanilla-dream-radio
MUSIC_DIR=/srv/vanilla-dream-radio/music
COVER_DIR=/srv/vanilla-dream-radio/covers
STATION_ROOT=/srv/vanilla-dream-radio/stations
STATE_DIR=/var/lib/vanilla-dream-radio
PLATFORM_DB="$STATE_DIR/platform.db"
LOG_DIR=/var/log/vanilla-dream-radio
BACKUP_DIR=/var/backups/vanilla-dream-radio
RUN_DIR=/run/vanilla-dream-radio
RADIO_USER=vdradio
RADIO_GROUP=vdradio
STATIONCTL=/usr/local/sbin/vd-stationctl

SHA=""
ADMIN_PASSWORD_FILE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --sha) SHA="${2:-}"; shift 2 ;;
    --admin-password-file) ADMIN_PASSWORD_FILE="${2:-}"; shift 2 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

log() { printf '\n== %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root"

if [[ -z "$SHA" ]]; then
  SHA="$(git -C "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)" rev-parse HEAD 2>/dev/null || true)"
fi
[[ -n "$SHA" ]] || die "cannot determine git sha; pass --sha"

log "Installing Vanilla Dream Radio at commit $SHA"

# ---------------------------------------------------------------- packages
log "Checking system packages"
missing=()
command -v icecast2 >/dev/null || missing+=(icecast2)
command -v liquidsoap >/dev/null || missing+=(liquidsoap)
command -v ffmpeg >/dev/null || missing+=(ffmpeg)
command -v fpcalc >/dev/null || missing+=(libchromaprint-tools)
if [[ ${#missing[@]} -gt 0 ]]; then
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${missing[@]}"
fi
systemctl disable --now icecast2.service >/dev/null 2>&1 || true

# ---------------------------------------------------------------- user/dirs
log "Creating user and directories"
if ! id "$RADIO_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$RADIO_USER"
fi

install -d -o root -g root -m 0755 "$APP_DIR" "$APP_DIR/releases" "$APP_DIR/frontend-dist"
# Traversal root is root:root 0755; each station directory itself is
# station-user:vdradio 2770 with group rwX files, other=0 so only its station
# and the trusted gateway group can access it.
install -d -o root -g root -m 0755 /srv/vanilla-dream-radio "$STATION_ROOT"
# Legacy media paths are kept for 1.5.1 migration/rollback; new stations use
# isolated directories under /srv/vanilla-dream-radio/stations/<station_id>.
install -d -o "$RADIO_USER" -g "$RADIO_GROUP" -m 0755 "$MUSIC_DIR" "$COVER_DIR" "$COVER_DIR/playlists" "$LOG_DIR" "$LOG_DIR/icecast"
# The state directory holds the platform SQLite registry and secrets. Keep it
# traversable only by the service user/group; root always retains access.
install -d -o "$RADIO_USER" -g "$RADIO_GROUP" -m 0750 "$STATE_DIR"
install -d -o "$RADIO_USER" -g "$RADIO_GROUP" -m 0750 "$STATE_DIR/exports"
install -d -o "$RADIO_USER" -g "$RADIO_GROUP" -m 0750 "$STATE_DIR/backups"
install -d -o root -g root -m 0700 "$BACKUP_DIR"
install -d -o "$RADIO_USER" -g "$RADIO_GROUP" -m 0750 "$MUSIC_DIR/.pending"
[[ ! -L "$ETC_DIR" ]] || die 'Check the radio configuration directory.'
install -d -o root -g "$RADIO_GROUP" -m 0750 "$ETC_DIR"
install -d -o root -g root -m 0755 "$ETC_DIR/stations"
vdr_secure_config "$ETC_DIR" "$RADIO_GROUP" || die 'Check radio configuration files and links.'
# /run/vanilla-dream-radio is root:vdradio 0750 with the provisioning socket
# 0660 root:vdradio; Icecast keeps a separate group-writable subdirectory for
# its pidfile. The gateway can connect to the socket but cannot replace it.
install -d -o root -g "$RADIO_GROUP" -m 0750 "$RUN_DIR"
install -d -o "$RADIO_USER" -g "$RADIO_GROUP" -m 0750 "$RUN_DIR/icecast"
install -d -o root -g root -m 0755 /usr/local/sbin

# An existing installation can carry legacy modes (a historical manual
# `chmod -R 777` or a Windows-built frontend artifact). Bring the whole
# application tree to the documented root:root policy before adding anything.
vdr_harden_app_layout "$APP_DIR" || die "could not normalize application permissions"

# ---------------------------------------------------------------- release
log "Fetching release $SHA"
REL="$APP_DIR/releases/$SHA"
if [[ ! -d "$REL/.git" ]]; then
  tmp="$(mktemp -d)"
  git clone --quiet --no-checkout "$REPO_URL" "$tmp/repo"
  git -C "$tmp/repo" fetch --quiet origin "$SHA" 2>/dev/null || true
  git -C "$tmp/repo" checkout --quiet "$SHA"
  mv "$tmp/repo" "$REL"
  rm -rf "$tmp"
fi
STAGED_SHA="$(git -C "$REL" rev-parse HEAD 2>/dev/null || true)"
[[ "$STAGED_SHA" == "$SHA" ]] \
  || die "release $REL is '${STAGED_SHA:-missing}', expected '$SHA'"
[[ -f "$REL/deploy/update.sh" ]] || die "release $REL has no deploy/update.sh"
vdr_harden_tree "$REL" || die "could not harden release permissions"
git -C "$REL" diff --quiet "$SHA" -- deploy || die 'Modified deployment files.'
. "$REL/deploy/caddy/site.sh"
. "$REL/deploy/dns/timers.sh"
prepare_dns_timers || die 'Check DNSHE renewal configuration permissions.'
radio_site_boundary /etc/caddy || die 'Check the existing Caddy sites/*.caddy import and radio site path.'

log "Activating release"
ln -sfn "$REL" "$APP_DIR/current.tmp"
mv -Tf "$APP_DIR/current.tmp" "$APP_DIR/current"

ls -1dt "$APP_DIR"/releases/* 2>/dev/null | tail -n +4 | while read -r old; do
  if [[ "$(readlink -f "$APP_DIR/current")" != "$(readlink -f "$old")" ]]; then
    rm -rf "$old"
  fi
done

# ---------------------------------------------------------------- python env
log "Python virtual environment"
if [[ ! -x "$APP_DIR/venv/bin/python" ]]; then
  python3 -m venv "$APP_DIR/venv"
fi
"$APP_DIR/venv/bin/pip" install --quiet --upgrade pip wheel
"$APP_DIR/venv/bin/pip" install --quiet -r "$APP_DIR/current/backend/requirements.txt"
vdr_harden_app_layout "$APP_DIR" || die "could not harden virtualenv permissions"

# ---------------------------------------------------------------- secrets / env
log "Configuration and secrets"
if [[ ! -f "$ETC_DIR/env" ]]; then
  : > "$ETC_DIR/env"
fi
chown root:"$RADIO_GROUP" "$ETC_DIR/env"
chmod 0640 "$ETC_DIR/env"
python3 -IB "$REL/deploy/platform_env.py" "$ETC_DIR/env" || die 'Check the radio environment.'
radio_env_check() { python3 -IB "$REL/deploy/radio_env.py" "$ETC_DIR/env" || die 'Check the radio environment.'; }
radio_env_check
chown root:"$RADIO_GROUP" "$ETC_DIR/env"
chmod 0640 "$ETC_DIR/env"
vdr_secure_config "$ETC_DIR" "$RADIO_GROUP" || die 'Check radio configuration files and links.'

# Shared Icecast configuration: no legacy single-station root mount; station mounts
# are added only by station provisioning (unique mount/credentials).
python3 -IB "$REL/deploy/icecast_config.py" render \
  --template "$REL/deploy/icecast.xml.template" \
  --env-file "$ETC_DIR/env" \
  --stations-dir "$ETC_DIR/stations" \
  --etc-dir "$ETC_DIR" \
  --output "$ETC_DIR/icecast.xml" || die 'Check the Icecast configuration.'
chown root:"$RADIO_GROUP" "$ETC_DIR/icecast.xml" "$ETC_DIR/icecast-source-password" "$ETC_DIR/icecast-relay-password"
chmod 0640 "$ETC_DIR/icecast.xml" "$ETC_DIR/icecast-source-password" "$ETC_DIR/icecast-relay-password"

# Legacy compatibility files remain available for rollback and 1.5.1 tools;
# 2.0.0 stations use per-station configs under /etc/vanilla-dream-radio/stations.
install -o root -g root -m 0644 "$REL/radio/liquidsoap.liq" "$ETC_DIR/liquidsoap.liq"
if [[ ! -f "$ETC_DIR/encoder.liq" ]]; then
  printf 'encoder_bitrate = 128\n' > "$ETC_DIR/encoder.liq"
fi
if [[ ! -f "$ETC_DIR/station.liq" ]]; then
  cat > "$ETC_DIR/station.liq" <<'EOF'
station_name = "Vanilla Dream Radio"
station_description = "Круглосуточный сиреневый эфир"
station_genre = "Eclectic"
EOF
fi
chown root:"$RADIO_GROUP" "$ETC_DIR/encoder.liq" "$ETC_DIR/station.liq"
chmod 0660 "$ETC_DIR/encoder.liq" "$ETC_DIR/station.liq"
vdr_secure_config "$ETC_DIR" "$RADIO_GROUP" || die 'Check radio configuration files and links.'
chmod 0751 "$ETC_DIR" || die 'Check radio configuration directory traversal.'

# ---------------------------------------------------------------- units
log "Installing systemd units, sudoers, logrotate, tmpfiles"
copy_dns_units "$REL/deploy/systemd" /etc/systemd/system
install -o root -g root -m 0644 "$APP_DIR/current/deploy/systemd/vanilla-dream-radio.slice" /etc/systemd/system/vanilla-dream-radio.slice
for unit in api icecast backup provision; do
  install -o root -g root -m 0644 "$APP_DIR/current/deploy/systemd/vanilla-dream-radio-$unit.service" "/etc/systemd/system/vanilla-dream-radio-$unit.service"
done
install -o root -g root -m 0644 "$APP_DIR/current/deploy/systemd/vanilla-dream-radio-station@.service" /etc/systemd/system/vanilla-dream-radio-station@.service
install -o root -g root -m 0644 "$APP_DIR/current/deploy/systemd/vanilla-dream-radio-liquidsoap@.service" /etc/systemd/system/vanilla-dream-radio-liquidsoap@.service
install -o root -g root -m 0644 "$APP_DIR/current/deploy/systemd/vanilla-dream-radio-platform-recovery@.service" /etc/systemd/system/vanilla-dream-radio-platform-recovery@.service
install -o root -g root -m 0644 "$APP_DIR/current/deploy/systemd/vanilla-dream-radio-backup.timer" /etc/systemd/system/vanilla-dream-radio-backup.timer
install -o root -g root -m 0755 "$APP_DIR/current/deploy/stationctl.sh" "$STATIONCTL"
install -o root -g root -m 0440 "$APP_DIR/current/deploy/sudoers/vanilla-dream-radio" /etc/sudoers.d/vanilla-dream-radio
visudo -cf /etc/sudoers.d/vanilla-dream-radio >/dev/null
install -o root -g root -m 0644 "$APP_DIR/current/deploy/logrotate/vanilla-dream-radio" /etc/logrotate.d/vanilla-dream-radio
install -o root -g root -m 0644 "$APP_DIR/current/deploy/tmpfiles/vanilla-dream-radio.conf" /etc/tmpfiles.d/vanilla-dream-radio.conf
systemd-tmpfiles --create /etc/tmpfiles.d/vanilla-dream-radio.conf

# Remove the legacy single-engine unit after migrating/stopping it; the shared
# Icecast service and all other units stay untouched.
LEGACY_ENGINE_WAS_ACTIVE=0
if systemctl is-active --quiet vanilla-dream-radio-liquidsoap.service 2>/dev/null; then
  LEGACY_ENGINE_WAS_ACTIVE=1
fi
if [[ -f /etc/systemd/system/vanilla-dream-radio-liquidsoap.service ]]; then
  systemctl stop vanilla-dream-radio-liquidsoap.service >/dev/null 2>&1 || true
  systemctl disable vanilla-dream-radio-liquidsoap.service >/dev/null 2>&1 || true
  rm -f /etc/systemd/system/vanilla-dream-radio-liquidsoap.service
fi
systemctl daemon-reload

# ---------------------------------------------------------------- database / migration
log "Platform database"
harden_database_permissions() {
  if [[ -d "$STATE_DIR" ]]; then
    chmod 0750 "$STATE_DIR"
  fi
  local db_file
  for db_file in "$STATE_DIR/app.db" "$STATE_DIR/app.db-wal" "$STATE_DIR/app.db-shm" "$STATE_DIR/platform.db" "$STATE_DIR/platform.db-wal" "$STATE_DIR/platform.db-shm" "$STATE_DIR/platform.secret"; do
    [[ -e "$db_file" ]] || continue
    chown "$RADIO_USER:$RADIO_GROUP" "$db_file"
    chmod 0600 "$db_file"
  done
}
harden_database_permissions

PYTHON_BIN="$APP_DIR/venv/bin/python"
MIGRATION_STATION_ID=""
MIGRATION_DESIRED=""
MIGRATION_STATION_PORT=""
MIGRATION_STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
MIGRATION_MANIFEST="/var/backups/vanilla-dream-radio/v2-migration/$MIGRATION_STAMP/manifest.json"
# Stop any previous single-station API before moving its database/media.
if systemctl is-active --quiet vanilla-dream-radio-api.service 2>/dev/null; then
  systemctl stop vanilla-dream-radio-api.service >/dev/null 2>&1 || die 'Could not stop the old API before migration.'
fi
if [[ -f "$STATE_DIR/app.db" && ! -L "$STATE_DIR/app.db" ]]; then
  log "Migrating 1.5.1 station data to the 2.0.0 platform"
  migration_out="$(mktemp)"
  if ! "$PYTHON_BIN" -IB "$REL/deploy/migrate_v2.py" migrate \
      --manifest-path "$MIGRATION_MANIFEST" > "$migration_out"; then
    cat "$migration_out" >&2 || true
    if [[ -f "$MIGRATION_MANIFEST" ]]; then
      "$PYTHON_BIN" -IB "$REL/deploy/migrate_v2.py" rollback-manifest "$MIGRATION_MANIFEST" --force >/dev/null 2>&1 \
        || echo "ERROR: migration rollback failed; inspect $MIGRATION_MANIFEST" >&2
    fi
    rm -f "$migration_out"
    die "migration failed; old database kept in backup (see /var/backups/vanilla-dream-radio/pre-v2)"
  fi
  cat "$migration_out"
  MIGRATION_STATION_ID="$(python3 - "$migration_out" <<'PY'
import json, sys
try:
    print(json.load(open(sys.argv[1])).get("station_id", ""))
except Exception:
    print("")
PY
)"
  MIGRATION_DESIRED="$(python3 - "$migration_out" <<'PY'
import json, sys
try:
    print(json.load(open(sys.argv[1])).get("desired_state", ""))
except Exception:
    print("")
PY
)"
  MIGRATION_STATION_PORT="$(python3 - "$migration_out" <<'PY'
import json, sys
try:
    print(json.load(open(sys.argv[1])).get("port", ""))
except Exception:
    print("")
PY
)"
  rm -f "$migration_out"
fi
if [[ -n "$MIGRATION_STATION_ID" ]]; then
  harden_database_permissions
else
  owner_username="${VD_PLATFORM_OWNER_USERNAME:-Henry-Case-dev}"
  init_args=(init-fresh --platform-db "$PLATFORM_DB" --owner-username "$owner_username")
  if [[ -n "$ADMIN_PASSWORD_FILE" ]]; then
    [[ -f "$ADMIN_PASSWORD_FILE" ]] || die 'Admin password file is missing.'
    init_args+=(--admin-password-file "$ADMIN_PASSWORD_FILE")
  fi
  "$PYTHON_BIN" -IB "$REL/deploy/migrate_v2.py" "${init_args[@]}" || die "platform database initialisation failed"
  harden_database_permissions
fi
find "$BACKUP_DIR" -maxdepth 1 -type f -name '*.db' -exec chmod 0600 {} + 2>/dev/null || true
find "$STATE_DIR" -maxdepth 1 -type f -name '*.db' -exec chmod 0600 {} + 2>/dev/null || true

# Metadata compatibility block: old tests/tools may invoke this block against a
# station DB and an Icecast XML file. New station mounts get their metadata from
# the Liquidsoap source; this only updates legacy tags if they exist.
"$APP_DIR/venv/bin/python" - "$STATE_DIR/app.db" "$ETC_DIR/icecast.xml" "$SCRIPT_DIR" <<'PY'
import re
import sqlite3
import sys
from pathlib import Path

db_path, cfg_path = sys.argv[1], sys.argv[2]
try:
    sys.path.insert(0, sys.argv[3])
    from sqlite_snapshot import snapshot_connection
    conn = snapshot_connection(Path(db_path), timeout=10.0, prefix=".vd-install-metadata-")
except Exception:
    conn = None


def setting(key: str, default: str = "") -> str:
    if conn is None:
        return default
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        row = None
    return row[0] if row and row[0] is not None else default


values = {
    "stream-name": setting("station_name", "Vanilla Dream Radio"),
    "stream-description": setting("station_description", ""),
    "stream-url": setting("public_base_url", ""),
    "genre": setting("station_genre", ""),
}


def escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


try:
    with open(cfg_path, encoding="utf-8") as fh:
        text = fh.read()
    for tag, value in values.items():
        text = re.sub(rf"<{tag}>.*?</{tag}>", f"<{tag}>{escape(value)}</{tag}>", text, count=1, flags=re.S)
    with open(cfg_path, "w", encoding="utf-8") as fh:
        fh.write(text)
except OSError:
    pass
print("icecast metadata:", values["stream-name"])
desired = setting('desired_state')
if desired in ('playing', 'stopped'):
    print(f'Saved station setting: desired_state={desired}. Check live playback in the panel.')
else:
    print('Saved station setting unavailable. Check playback in the panel.')
if conn is not None:
    conn.close()
PY

if [[ -n "$ADMIN_PASSWORD_FILE" && -f "$ADMIN_PASSWORD_FILE" ]]; then
  if [[ -z "$MIGRATION_STATION_ID" && ! -f "$PLATFORM_DB" ]]; then
    die 'Platform database was not initialised.'
  fi
fi

# ---------------------------------------------------------------- services
log "Icecast"
icecast_was_active=0
if systemctl is-active --quiet vanilla-dream-radio-icecast.service; then
  icecast_was_active=1
fi
systemctl enable vanilla-dream-radio-icecast.service
if [[ "$icecast_was_active" == "1" ]]; then
  # Reload configuration with SIGHUP only; never restart the shared server.
  systemctl kill -s HUP vanilla-dream-radio-icecast.service
else
  systemctl start vanilla-dream-radio-icecast.service
fi
for _ in $(seq 1 20); do
  if curl -fsS --max-time 2 http://127.0.0.1:8101/status-json.xsl >/dev/null 2>&1; then break; fi
  sleep 0.5
done
curl -fsS --max-time 3 http://127.0.0.1:8101/status-json.xsl >/dev/null || die "icecast did not start"

log "Provision worker"
systemctl enable vanilla-dream-radio-provision.service >/dev/null
systemctl restart vanilla-dream-radio-provision.service
worker_ok=0
for _ in $(seq 1 40); do
  if [[ -S "$RUN_DIR/provision.sock" ]]; then worker_ok=1; break; fi
  sleep 0.25
done
[[ $worker_ok -eq 1 ]] || { journalctl -u vanilla-dream-radio-provision.service -n 40 --no-pager || true; die "Provision worker did not start"; }

log "Platform gateway API"
systemctl enable vanilla-dream-radio-api.service
systemctl restart vanilla-dream-radio-api.service
ok=0
for _ in $(seq 1 40); do
  if curl -fsS --max-time 2 http://127.0.0.1:8100/api/public/stations >/dev/null 2>&1; then ok=1; break; fi
  sleep 0.5
done
[[ $ok -eq 1 ]] || { journalctl -u vanilla-dream-radio-api.service -n 40 --no-pager; die "API did not start"; }

if [[ -n "$MIGRATION_STATION_ID" ]]; then
  log "Starting migrated station $MIGRATION_STATION_ID"
  systemctl enable "vanilla-dream-radio-station@$MIGRATION_STATION_ID.service" >/dev/null
  systemctl start "vanilla-dream-radio-station@$MIGRATION_STATION_ID.service"
  if [[ -n "$MIGRATION_STATION_PORT" ]]; then
    station_ok=0
    for _ in $(seq 1 40); do
      if curl -fsS --max-time 2 "http://127.0.0.1:$MIGRATION_STATION_PORT/api/internal/health" >/dev/null 2>&1; then station_ok=1; break; fi
      sleep 0.5
    done
    [[ $station_ok -eq 1 ]] || { journalctl -u "vanilla-dream-radio-station@$MIGRATION_STATION_ID.service" -n 40 --no-pager || true; die "station backend did not start"; }
  fi
  if [[ "$LEGACY_ENGINE_WAS_ACTIVE" == "1" || "$MIGRATION_DESIRED" == "playing" ]]; then
    systemctl enable "vanilla-dream-radio-liquidsoap@$MIGRATION_STATION_ID.service" >/dev/null
    systemctl restart "vanilla-dream-radio-liquidsoap@$MIGRATION_STATION_ID.service"
  fi
fi

systemctl enable vanilla-dream-radio-backup.timer >/dev/null
systemctl start vanilla-dream-radio-backup.timer

# ---------------------------------------------------------------- caddy
log "Caddy virtual host"
ADMINBOT_HEALTHY_BEFORE=0
if curl -fsS --max-time 5 http://127.0.0.1:8000/healthz >/dev/null 2>&1; then
  ADMINBOT_HEALTHY_BEFORE=1
fi
radio_apply_site /etc/caddy "$REL" "$ETC_DIR/env" install || die 'Radio site installation failed. Check Caddy and configured origins.'
ADMINBOT_HEALTHY_AFTER=0
if curl -fsS --max-time 5 http://127.0.0.1:8000/healthz >/dev/null 2>&1; then
  ADMINBOT_HEALTHY_AFTER=1
fi
if [[ "$ADMINBOT_HEALTHY_BEFORE" == "1" && "$ADMINBOT_HEALTHY_AFTER" != "1" ]]; then
  die 'Adminbot regressed during the radio site installation.'
fi

activate_dns_timers || { restore_dns_timers || true; die 'Check radio DNS timers.'; }
log "Installation finished"
cat <<EOF

  Release:   $(readlink -f "$APP_DIR/current")
  Gateway:   http://127.0.0.1:8100/api/public/stations
  Icecast:   http://127.0.0.1:8101/status-json.xsl
  Stations:  $STATION_ROOT
  Platform:  $PLATFORM_DB
  Config:    $ETC_DIR
  Adminbot:  $(curl -s --max-time 5 http://127.0.0.1:8000/healthz)

  Permission check (platform DB and isolated station dirs contain secrets):
    stat -c '%a %U:%G %n' $STATE_DIR $STATE_DIR/platform.db $STATION_ROOT

  Login URL: https://vanilla-dream.cc.cd/admin (owner account preserved/created during migration/init).

EOF
