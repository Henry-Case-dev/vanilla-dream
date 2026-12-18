#!/usr/bin/env bash
# Vanilla Dream Radio — deploy a new release of an existing installation.
#
# Usage: sudo bash deploy/update.sh --sha <git-sha> [--frontend <tar.gz>]
#        sudo bash deploy/update.sh --fix-permissions
#
# Keeps database, music, covers and settings. Rolls the symlink back when the
# API does not come up healthy. --fix-permissions only normalizes the
# application tree to the documented root:root policy and exits; it is the
# manual repair path for an inherited world-writable installation.
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=permissions.sh
. "$SCRIPT_DIR/permissions.sh"

APP_DIR=/opt/vanilla-dream-radio
ETC_DIR=/etc/vanilla-dream-radio
STATE_DIR="${VDR_STATE_DIR:-/var/lib/vanilla-dream-radio}"
DB_PATH="${VDR_DB_PATH:-/var/lib/vanilla-dream-radio/app.db}"
PLATFORM_DB="${VDR_PLATFORM_DB:-/var/lib/vanilla-dream-radio/platform.db}"
STATION_ROOT="${VDR_STATION_ROOT:-/srv/vanilla-dream-radio/stations}"
STATIONCTL=/usr/local/sbin/vd-stationctl
RADIO_USER=vdradio
RADIO_GROUP=vdradio
REPO_URL="${VDR_REPO_URL:-https://github.com/Henry-Case-dev/vanilla-dream.git}"

# BEGIN ARG PARSING
# Keep the exact caller argv before the parser consumes positional parameters;
# the staged re-exec must forward the same arguments (order and quoting).
ORIG_ARGS=("$@")
SHA=""
FRONTEND=""
FRONTEND_REQUESTED=0
FIX_PERMISSIONS=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --sha) SHA="${2:-}"; shift 2 ;;
    --frontend)
      FRONTEND="${2:-}"
      [[ -n "$FRONTEND" ]] || { echo "--frontend requires a path" >&2; exit 2; }
      FRONTEND_REQUESTED=1
      shift 2
      ;;
    --fix-permissions) FIX_PERMISSIONS=1; shift ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done
# END ARG PARSING

log() { printf '\n== %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# BEGIN TESTABLE HELPERS

# Optional Chromaprint helper for media enrichment. Never restart Icecast or
# stations and never fail a release deploy when the package is unavailable.
ensure_fpcalc_package() {
  command -v fpcalc >/dev/null 2>&1 && return 0
  if [[ "${EUID:-$(id -u)}" -ne 0 ]] || ! command -v apt-get >/dev/null 2>&1; then
    log "WARNING: fpcalc is unavailable; audio recognition stays disabled"
    return 0
  fi
  if DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends libchromaprint-tools >/dev/null 2>&1; then
    return 0
  fi
  log "WARNING: could not install libchromaprint-tools; audio recognition stays disabled"
  return 0
}

# A restart is required only when the engine is already active and the engine
# script/unit actually changed. Frontend/backend-only releases and a stopped
# station must not touch the engine.
engine_restart_needed() {
  local active="$1" script_changed="$2" unit_changed="$3"
  [[ "$active" == "1" ]] || return 1
  [[ "$script_changed" == "1" || "$unit_changed" == "1" ]]
}

rollback_engine_needed() {
  local active="$1" process_updated="$2"
  [[ "$active" == "1" && "$process_updated" == "1" ]]
}

frontend_artifact_ok() {
  local artifact="$1" listing
  [[ -n "$artifact" && -f "$artifact" && -s "$artifact" ]] || return 1
  listing="$(tar -tzf "$artifact" 2>/dev/null)" || return 1
  grep -qE '(^|/)index\.html$' <<<"$listing"
}

release_backend_changed() {
  local prev="$1" rel="$2"
  [[ -n "$prev" && -d "$prev/backend" && -d "$rel/backend" ]] || return 0
  diff -qr --exclude=__pycache__ --exclude='*.pyc' "$prev/backend" "$rel/backend" >/dev/null 2>&1 && return 1
  return 0
}

# The release being deployed must be executed with its own update script. The
# installed /opt/vanilla-dream-radio/current script can belong to the previous
# release, so a staged release script is preferred and re-executed once.
staged_update_script() {
  local app="$1" sha="$2"
  printf '%s/releases/%s/deploy/update.sh\n' "$app" "$sha"
}

staged_release_sha() {
  local app="$1" sha="$2"
  git -C "$app/releases/$sha" rev-parse HEAD 2>/dev/null || true
}

should_reexec_staged_update() {
  local self="$1" candidate="$2" self_real candidate_real
  [[ -n "$candidate" && -f "$candidate" ]] || return 1
  self_real="$(readlink -f "$self" 2>/dev/null || printf '%s' "$self")"
  candidate_real="$(readlink -f "$candidate" 2>/dev/null || printf '%s' "$candidate")"
  [[ "$candidate_real" != "$self_real" ]]
}

reexec_staged_update() {
  local self="$1" app="$2" sha="$3"
  shift 3
  local candidate staged_sha
  candidate="$(staged_update_script "$app" "$sha")"
  should_reexec_staged_update "$self" "$candidate" || return 0
  staged_sha="$(staged_release_sha "$app" "$sha")"
  if [[ "$staged_sha" != "$sha" ]]; then
    printf 'ERROR: staged release %s is %s, expected %s\n' \
      "$app/releases/$sha" "${staged_sha:-missing}" "$sha" >&2
    return 3
  fi
  printf 'Re-executing staged release script for %s\n' "$sha" >&2
  VDR_UPDATE_REEXEC=1 exec bash "$candidate" "$@"
}

backup_file() {
  local src="$1" backup="$2"
  mkdir -p "$(dirname "$backup")"
  if [[ -e "$src" ]]; then
    cp -a "$src" "$backup"
  else
    : > "$backup.absent"
  fi
}

restore_file() {
  local backup="$1" target="$2"
  if [[ -e "$backup.absent" ]]; then
    rm -f "$target"
  elif [[ -e "$backup" ]]; then
    mkdir -p "$(dirname "$target")"
    cp -a "$backup" "$target"
  fi
}

snapshot_config() {
  local i status=0
  for i in "${!CONFIG_NAMES[@]}"; do
    backup_file "${CONFIG_PATHS[$i]}" "$ROLLBACK_DIR/${CONFIG_NAMES[$i]}" || status=1
  done
  return $status
}

restore_config() {
  local i status=0
  for i in "${!CONFIG_NAMES[@]}"; do
    restore_file "$ROLLBACK_DIR/${CONFIG_NAMES[$i]}" "${CONFIG_PATHS[$i]}" || status=1
  done
  return $status
}

switch_venv_link() {
  local app="$1" target="$2" previous_dir="$3" existing_link
  existing_link="$(readlink "$app/venv" 2>/dev/null || true)"
  if [[ -e "$app/venv" && -z "$existing_link" ]]; then
    rm -rf "$previous_dir" || return 1
    mv "$app/venv" "$previous_dir" || return 1
  fi
  # Portable atomic-enough replacement of a symlink. GNU ln -sfn replaces the
  # link itself and does not require mv -Tf (whose Git Bash semantics differ).
  ln -sfn "$target" "$app/venv" || return 1
}

restore_venv_link() {
  local app="$1" previous_link="$2" previous_dir="$3"
  if [[ -n "$previous_link" ]]; then
    ln -sfn "$previous_link" "$app/venv" || return 1
  elif [[ -n "$previous_dir" && -d "$previous_dir" ]]; then
    rm -rf "$app/venv" || return 1
    mv "$previous_dir" "$app/venv" || return 1
  fi
}

venv_requires_install() {
  local app="$1" target="$2" current
  current="$(readlink -f "$app/venv" 2>/dev/null || true)"
  [[ -n "$current" && "$current" == "$(readlink -f "$target" 2>/dev/null || true)" ]] && return 1
  return 0
}

venv_disk_ok() {
  local path="$1" required_kb="${2:-1048576}"
  mkdir -p "$path" || return 1
  local available
  available="$(df -Pk "$path" 2>/dev/null | awk 'NR==2 {print $4}')"
  [[ -n "$available" && "$available" -ge "$required_kb" ]]
}

venv_in_use() {
  local target="$1" pid command_line proc_root="${VDR_PROC_ROOT:-/proc}"
  [[ -n "$target" ]] || return 1
  for pid in "$proc_root"/[0-9]*; do
    [[ -r "$pid/cmdline" ]] || continue
    command_line="$(tr '\0' ' ' < "$pid/cmdline" 2>/dev/null || true)"
    [[ "$command_line" == *"$target"* ]] && return 0
  done
  return 1
}

cleanup_old_venvs() {
  local root="$1" current="$2" previous="$3"
  shift 3
  local retained=("$@")
  [[ -d "$root" ]] || return 0
  local entry target name keep retained_name
  while IFS= read -r entry; do
    target="$(readlink -f "$entry" 2>/dev/null || true)"
    name="$(basename "$entry")"
    [[ "$target" == "$current" ]] && continue
    [[ -n "$previous" && "$target" == "$previous" ]] && continue
    if [[ -e "$entry/.deploy-incomplete" ]]; then
      if venv_in_use "$target" || venv_in_use "$entry"; then
        log "WARNING: keeping incomplete venv used by a live process: $entry"
        continue
      fi
      rm -rf "$entry" || true
      continue
    fi
    keep=0
    for retained_name in "${retained[@]}"; do
      if [[ "$retained_name" == "$name" ]]; then keep=1; break; fi
    done
    [[ $keep -eq 1 ]] && continue
    if venv_in_use "$target" || venv_in_use "$entry"; then continue; fi
    rm -rf "$entry" || true
  done < <(ls -1dt "$root"/* 2>/dev/null || true)
}

cleanup_old_legacy_venvs() {
  local app="$1" previous="$2"
  local entry target
  for entry in "$app"/venv.previous.*; do
    [[ -d "$entry" ]] || continue
    [[ "$entry" == "$previous" ]] && continue
    target="$(readlink -f "$entry" 2>/dev/null || true)"
    [[ "$target" == "$(readlink -f "$app/venv" 2>/dev/null || true)" ]] && continue
    if venv_in_use "$target" || venv_in_use "$entry"; then continue; fi
    rm -rf "$entry"
  done
}

rollback_and_die() {
  local reason="$1"
  rollback_release "$reason" || true
  die "$reason"
}

sqlite_integrity_ok() {
  local db="$1" python_bin="${PYTHON_BIN:-python3}"
  [[ -f "$db" && -s "$db" ]] || return 1
  "$python_bin" - "$db" "$SCRIPT_DIR" <<'PY'
import sys
from pathlib import Path
try:
    sys.path.insert(0, sys.argv[2])
    from sqlite_snapshot import snapshot_connection
    conn = snapshot_connection(Path(sys.argv[1]), timeout=10.0, prefix=".vd-update-integrity-")
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise SystemExit(1)
        conn.execute("SELECT COUNT(*) FROM settings").fetchone()
    finally:
        conn.close()
except SystemExit:
    raise
except Exception:
    raise SystemExit(1)
PY
}

# The schema version a release expects is its own SCHEMA_VERSION constant. The
# release tree is immutable and already staged, so this reads the exact code that
# would be executed by the rollback target instead of trusting a marker file.
release_schema_version() {
  local release="$1" source matches version
  [[ -n "$release" && -d "$release" ]] || return 1
  source="$release/backend/app/db.py"
  [[ -f "$source" ]] || return 1
  matches="$(sed -n 's/^SCHEMA_VERSION[[:space:]]*=[[:space:]]*\([0-9][0-9]*\).*$/\1/p' \
    "$source" 2>/dev/null || true)"
  version="$(head -n1 <<<"$matches")"
  [[ -n "$version" ]] || return 1
  printf '%s\n' "$version"
}

# Actual schema version recorded by the application in PRAGMA user_version.
# A missing database is not an error: a previous release creates it on start.
database_schema_version() {
  local db="$1" python_bin="${2:-${PYTHON_BIN:-python3}}"
  [[ -f "$db" && -s "$db" ]] || return 1
  "$python_bin" - "$db" "$SCRIPT_DIR" <<'PY'
import sys
from pathlib import Path

try:
    sys.path.insert(0, sys.argv[2])
    from sqlite_snapshot import snapshot_connection
    conn = snapshot_connection(Path(sys.argv[1]), timeout=10.0, prefix=".vd-update-schema-")
    try:
        value = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
    finally:
        conn.close()
except SystemExit:
    raise
except Exception:
    raise SystemExit(1)
print(value)
PY
}

# Fail-closed gate before a rollback starts the previous release. Returns 0 only
# when the previous release provably expects exactly the schema the database has
# (or when no database exists yet). Prints a human-readable reason either way.
# The database is only read here; it is never restored automatically.
rollback_schema_check() {
  local prev="$1" db="$2" python_bin="${3:-${PYTHON_BIN:-python3}}"
  local prev_version db_version
  if [[ -z "$prev" || ! -d "$prev" ]]; then
    echo "unknown: previous release directory is missing"
    return 1
  fi
  if ! prev_version="$(release_schema_version "$prev")"; then
    echo "unknown: cannot read SCHEMA_VERSION from $prev/backend/app/db.py"
    return 1
  fi
  if [[ ! -e "$db" ]]; then
    echo "compatible: no database yet (previous release expects schema $prev_version)"
    return 0
  fi
  if ! db_version="$(database_schema_version "$db" "$python_bin")"; then
    echo "unknown: cannot read PRAGMA user_version from $db"
    return 1
  fi
  if [[ "$prev_version" == "$db_version" ]]; then
    echo "compatible: previous release schema $prev_version matches database $db_version"
    return 0
  fi
  if [[ "$prev_version" -lt "$db_version" ]]; then
    echo "incompatible: previous release expects schema $prev_version but database is $db_version"
  else
    echo "incompatible: previous release expects schema $prev_version but database is older ($db_version)"
  fi
  return 1
}

adminbot_compare_states() {
  local before="$1" after="$2"
  if [[ "$before" == "1" && "$after" != "1" ]]; then
    echo regressed
  elif [[ "$before" != "1" && "$after" != "1" ]]; then
    echo preexisting
  elif [[ "$before" != "1" && "$after" == "1" ]]; then
    echo recovered
  else
    echo healthy
  fi
}

backup_timer_ok() {
  systemctl is-active --quiet vanilla-dream-radio-backup.timer
}

rollback_release() {
  local reason="$1" restore_errors=0 api_stop_failed=0
  trap - ERR
  log "Rolling back release: $reason"
  # Timer activation is independent of API shutdown and database compatibility.
  if [[ "${DNS_TIMERS_TOUCHED:-0}" == 1 ]] && ! restore_dns_timers; then
    echo 'ERROR: DNS timer rollback incomplete. Check the radio DNS timers with systemctl list-timers --all.' >&2
    restore_errors=1
  fi
  if [[ "${API_WAS_ACTIVE_BEFORE:-0}" == "1" || "${API_STARTED:-0}" == "1" ]]; then
    if ! systemctl stop vanilla-dream-radio-api.service; then
      api_stop_failed=1
      restore_errors=1
    fi
  fi
  if [[ "$api_stop_failed" == "1" ]]; then
    echo "ERROR: could not stop API; refusing destructive restore; manual attention required" >&2
    return 1
  fi
  local schema_detail="" schema_python
  schema_python="$APP_DIR/venv/bin/python"
  [[ -x "$schema_python" ]] || schema_python="${PYTHON_BIN:-python3}"
  if [[ "${MIGRATED_STATION_STARTED:-0}" == "1" || "${MIGRATED_STATION_ENGINE_STARTED:-0}" == "1" ]]; then
    local sid="${MIGRATION_STATION_ID:-}"
    if [[ -n "$sid" ]]; then
      systemctl stop "vanilla-dream-radio-liquidsoap@$sid.service" >/dev/null 2>&1 || true
      systemctl stop "vanilla-dream-radio-station@$sid.service" >/dev/null 2>&1 || true
      systemctl disable "vanilla-dream-radio-station@$sid.service" >/dev/null 2>&1 || true
      systemctl disable "vanilla-dream-radio-liquidsoap@$sid.service" >/dev/null 2>&1 || true
    fi
  fi
  # Undo the 1.5.1 -> 2.0.0 data move only when this deploy performed it and
  # no post-migration platform data exists (the migration helper enforces that).
  if [[ -n "${MIGRATION_MANIFEST:-}" && -f "${MIGRATION_MANIFEST:-}" ]]; then
    if ! "$schema_python" -IB "${REL:-$APP_DIR/current}/deploy/migrate_v2.py" \
      rollback-manifest "$MIGRATION_MANIFEST" --force; then
      echo "ERROR: migration rollback failed; refusing destructive restore" >&2
      restore_errors=1
    fi
  fi
  # Never start a release that cannot handle the actual database schema. The
  # pre-deploy backup is kept; restoring it stays an explicit operator decision.
  if ! schema_detail="$(rollback_schema_check "$PREV" "$DB_PATH" "$schema_python")"; then
    echo "ERROR: rollback refused: $schema_detail" >&2
    echo "ERROR: previous release was not started; the API stays stopped" >&2
    echo "ERROR: forward-fix by deploying a compatible release, or restore the database" >&2
    echo "ERROR: from the pre-deploy backup explicitly (see docs/RUNBOOK.md)" >&2
    if [[ -n "${BACKUP_FILE:-}" && -f "${BACKUP_FILE:-}" ]]; then
      echo "ERROR: pre-deploy database backup: $BACKUP_FILE" >&2
    fi
    if [[ -n "$ROLLBACK_DIR" ]]; then
      echo "ERROR: configuration snapshot kept at: $ROLLBACK_DIR" >&2
    fi
    if [[ -n "$STAGE" ]]; then rm -rf "$STAGE" || true; fi
    if [[ -n "$FRONTEND_STAGE" ]]; then rm -rf "$FRONTEND_STAGE" || true; fi
    return 1
  fi
  log "Rollback schema check: $schema_detail"
  restore_config || restore_errors=1
  if [[ -n "$PREV" && -d "$PREV" ]]; then
    ln -sfn "$PREV" "$APP_DIR/current.tmp" || restore_errors=1
    mv -Tf "$APP_DIR/current.tmp" "$APP_DIR/current" || restore_errors=1
  fi
  systemctl daemon-reload || restore_errors=1
  if [[ -f /etc/systemd/system/vanilla-dream-radio-provision.service ]] \
    && systemctl is-active --quiet vanilla-dream-radio-provision.service 2>/dev/null; then
    systemctl restart vanilla-dream-radio-provision.service || restore_errors=1
  fi
  if [[ "$VENV_TOUCHED" == "1" ]]; then
    restore_venv_link "$APP_DIR" "$PREV_VENV_LINK" "$PREV_VENV_DIR" || restore_errors=1
    VENV_TOUCHED=0
  fi
  if [[ "$FRONTEND_BACKUP_READY" == "1" ]]; then
    restore_frontend "$FRONTEND_BACKUP" "$APP_DIR/frontend-dist" || restore_errors=1
  fi
  if [[ -n "$FRONTEND_BACKUP" ]]; then rm -rf "$FRONTEND_BACKUP" || log "WARNING: could not remove frontend backup"; fi
  FRONTEND_BACKUP=""
  FRONTEND_BACKUP_READY=0
  local ok=1
  if [[ "${API_WAS_ACTIVE_BEFORE:-0}" == "1" && "$api_stop_failed" == "0" ]]; then
    systemctl start vanilla-dream-radio-api.service || ok=0
    if [[ $ok -eq 1 ]]; then
      ok=0
      for _ in $(seq 1 40); do
        if api_healthy; then ok=1; break; fi
        sleep 0.5
      done
    fi
  fi
  if rollback_engine_needed "$ENGINE_WAS_ACTIVE" "$ENGINE_PROCESS_UPDATED"; then
    systemctl restart vanilla-dream-radio-liquidsoap.service || restore_errors=1
  fi
  systemd-tmpfiles --create /etc/tmpfiles.d/vanilla-dream-radio.conf >/dev/null 2>&1 \
    || restore_errors=1
  if systemctl is-active --quiet vanilla-dream-radio-icecast.service; then
    systemctl kill -s HUP vanilla-dream-radio-icecast.service || restore_errors=1
  fi
  if [[ "${RADIO_SITE_CHECK:-0}" == 1 ]]; then
    radio_adminbot_health_ok || restore_errors=1
    if ! radio_restored_site_ok /etc/caddy/sites/vanilla-dream.caddy update || [[ ${SITE_ROLLBACK_FAILED:-0} == 1 ]]; then
      echo 'ERROR: Rollback incomplete. Check Adminbot and the previous HTTPS radio hosts including DuckDNS.' >&2
      restore_errors=1
    fi
  fi
  if [[ $restore_errors -ne 0 ]]; then
    ok=0
  fi
  if [[ $ok -eq 1 ]]; then
    echo "rollback restored $PREV"
  else
    echo "ERROR: rollback restore/health failed; manual attention required" >&2
  fi
  if [[ -n "${RELEASE_VENV:-}" && -e "$RELEASE_VENV/.deploy-incomplete" ]]; then
    local release_target current_target previous_target
    release_target="$(readlink -f "$RELEASE_VENV" 2>/dev/null || true)"
    current_target="$(readlink -f "$APP_DIR/venv" 2>/dev/null || true)"
    previous_target="$(readlink -f "${PREV_VENV_LINK:-}" 2>/dev/null || true)"
    if venv_in_use "$release_target" || venv_in_use "$RELEASE_VENV"; then
      log "WARNING: keeping incomplete release venv used by a live process"
    elif [[ "$release_target" != "$current_target" && "$release_target" != "$previous_target" ]]; then
      rm -rf "$RELEASE_VENV" || log "WARNING: could not remove incomplete release venv"
    fi
  fi
  local rollback_status=0
  if [[ $ok -ne 1 ]]; then rollback_status=1; fi
  if [[ -n "$STAGE" ]]; then rm -rf "$STAGE" || true; fi
  if [[ -n "$FRONTEND_STAGE" ]]; then rm -rf "$FRONTEND_STAGE" || true; fi
  if [[ -n "$ROLLBACK_DIR" ]]; then rm -rf "$ROLLBACK_DIR" || true; fi
  ROLLBACK_DIR=""
  return $rollback_status
}

# Restore a previous frontend build over the shared dist directory.
restore_frontend() {
  local backup="$1" target="$2"
  [[ -n "$backup" && -d "$backup" ]] || return 0
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --checksum --delete "$backup"/ "$target"/
  else
    # Last-resort restore for installations without rsync. The staged
    # production path uses rsync, but rollback must never leave a mixed build.
    find "$target" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
    cp -a "$backup"/. "$target"/
  fi
}

# Accept the 2.0.0 platform endpoint first; keep the 1.5.1 endpoint as a
# rollback/health fallback when a previous release is started again.
api_healthy() {
  curl -fsS --max-time 2 http://127.0.0.1:8100/api/public/stations >/dev/null 2>&1 \
    || curl -fsS --max-time 2 http://127.0.0.1:8100/api/public/now-playing >/dev/null 2>&1
}

api_gateway_healthy() {
  curl -fsS --max-time 2 http://127.0.0.1:8100/api/public/stations >/dev/null 2>&1
}

icecast_mount_present() {
  local mount="${1:-/s-st_unknown.mp3}" body
  body="$(curl -fsS --max-time 3 http://127.0.0.1:8101/status-json.xsl 2>/dev/null)" || return 1
  printf '%s' "$body" | "${APP_DIR}/venv/bin/python" -c '
import json, sys
mount = sys.argv[1]
try:
    data = json.load(sys.stdin)
except Exception:
    raise SystemExit(1)
stats = data.get("icestats", data)
source = stats.get("source")
items = source if isinstance(source, list) else [source] if isinstance(source, dict) else []
for item in items:
    value = str(item.get("listenurl") or item.get("mount") or "")
    if value == mount or value.endswith(mount):
        raise SystemExit(0)
raise SystemExit(1)
' "$mount"
}

station_unit_ids() {
  local dir="$1" entry id
  [[ -d "$dir" ]] || return 0
  for entry in "$dir"/st_*; do
    [[ -d "$entry" && ! -L "$entry" ]] || continue
    id="$(basename "$entry")"
    [[ "$id" =~ ^st_[a-f0-9]+$ ]] || continue
    printf '%s\n' "$id"
  done
}

station_env_value() {
  local env_file="$1" key="$2" python_bin="${PYTHON_BIN:-python3}"
  "$python_bin" - "$env_file" "$key" <<'PY'
import sys
value = ""
with open(sys.argv[1], encoding="utf-8") as handle:
    for number, line in enumerate(handle, 1):
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        name, sep, raw = line.partition("=")
        if not sep:
            raise SystemExit(1)
        if name == sys.argv[2]:
            raw = raw.strip()
            if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
                raw = raw[1:-1].replace('\\"', '"').replace('\\\\', '\\')
            value = raw
print(value)
PY
}

station_port_value() {
  station_env_value "$1" VD_STATION_PORT
}

station_desired_value() {
  local db="$1" python_bin="${PYTHON_BIN:-${APP_DIR}/venv/bin/python}"
  "$python_bin" - "$db" "$SCRIPT_DIR" <<'PY'
import sys
from pathlib import Path
try:
    sys.path.insert(0, sys.argv[2])
    from sqlite_snapshot import snapshot_connection
    conn = snapshot_connection(Path(sys.argv[1]), timeout=10.0, prefix=".vd-update-desired-")
    try:
        row = conn.execute("SELECT value FROM settings WHERE key='desired_state'").fetchone()
    finally:
        conn.close()
    print(row[0] if row and row[0] else "stopped")
except Exception:
    print("stopped")
PY
}

reload_icecast_if_active() {
  if systemctl is-active --quiet vanilla-dream-radio-icecast.service; then
    systemctl kill -s HUP vanilla-dream-radio-icecast.service
  fi
}

platform_migration_result_field() {
  local file="$1" key="$2" python_bin="${PYTHON_BIN:-python3}"
  "$python_bin" - "$file" "$key" <<'PY'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
    value = data.get(sys.argv[2], "")
    print("" if value is None else value)
except Exception:
    print("")
PY
}

runtime_expects_stream() {
  # Uses the effective program snapshot, not only the library row count.
  # A stopped/exhausted/schedule-gap source is intentionally silent.
  local body
  body="$(curl -fsS --max-time 3 http://127.0.0.1:8100/api/public/now-playing 2>/dev/null)" || return 1
  printf '%s' "$body" | "${APP_DIR}/venv/bin/python" -c '
import json, sys
try:
    data = json.load(sys.stdin)
except Exception:
    raise SystemExit(1)
station = data.get("station") or {}
desired = station.get("desired")
source = station.get("effective_source")
playable = bool(data.get("track") or data.get("next_track"))
print("1" if desired == "playing" and source and playable else "0")
'
}

stream_audio_state() {
  # yes / no / unknown. Only a mounted stream with a current track makes a
  # "no" fatal; unknown (no ffmpeg) is reported, never silently assumed good.
  local mount="${1:-/s-st_unknown.mp3}" output
  command -v ffmpeg >/dev/null 2>&1 || { echo unknown; return 0; }
  output="$(ffmpeg -hide_banner -v info -t 1 -i "http://127.0.0.1:8101${mount}" \
    -af volumedetect -f null - 2>&1)" || { echo unknown; return 0; }
  local max matches
  # Capture all matching lines before selecting the first; piping sed into head
  # would make sed receive SIGPIPE under pipefail if ffmpeg reports several.
  matches="$(printf '%s\n' "$output" | sed -n 's/.*max_volume: \(-\{0,1\}[0-9.]*\) dB.*/\1/p')"
  max="$(head -n1 <<<"$matches")"
  if [[ -z "$max" ]]; then
    echo unknown
  elif awk -v value="$max" 'BEGIN { exit !(value > -90.0) }'; then
    echo yes
  else
    echo no
  fi
}
# END TESTABLE HELPERS

[[ $EUID -eq 0 ]] || die "run as root"

# Manual repair path: no release is staged, no service is restarted. This is
# safe to run repeatedly and is also applied automatically at the start of
# every normal deployment.
if [[ "$FIX_PERMISSIONS" == "1" ]]; then
  log "Normalizing application tree permissions under $APP_DIR"
  vdr_harden_app_layout "$APP_DIR" || die "could not normalize application permissions"
  log "Permissions normalized"
  exit 0
fi

[[ -n "$SHA" ]] || die "--sha is required"

# BEGIN STAGED RE-EXEC
# Run the staged candidate script before any deployment work. This is what
# makes the first 1.4.0 deploy use the new release's update script even when
# /opt/vanilla-dream-radio/current still points at 1.3.0.
if [[ -n "$SHA" && "${VDR_UPDATE_REEXEC:-0}" != "1" ]]; then
  reexec_staged_update "${BASH_SOURCE[0]}" "$APP_DIR" "$SHA" "${ORIG_ARGS[@]}" \
    || die "staged release script does not match $SHA"
fi
# END STAGED RE-EXEC


# Repair an inherited tree before any new files are staged. This also runs for
# backend-only releases, where the frontend build is not rewritten at all, and
# removes legacy 0777 modes that a previous manual chmod may have left behind.
vdr_harden_app_layout "$APP_DIR" || die "could not normalize application permissions"

vdr_secure_config "$ETC_DIR" "$RADIO_GROUP" || die 'Check radio configuration files and links.'
chmod 0751 "$ETC_DIR" || die 'Check radio configuration directory traversal.'
PREV="$(readlink -f "$APP_DIR/current" || true)"
REL="$APP_DIR/releases/$SHA"
ENGINE_UNIT_FILE=/etc/systemd/system/vanilla-dream-radio-liquidsoap.service
STATION_UNIT_FILE=/etc/systemd/system/vanilla-dream-radio-station@.service
ENGINE_TEMPLATE_FILE=/etc/systemd/system/vanilla-dream-radio-liquidsoap@.service
SWITCHED=0
FRONTEND_BACKUP=""
FRONTEND_BACKUP_READY=0
FRONTEND_STAGE=""
STAGE=""
CONFIG_APPLIED=0
ENGINE_SCRIPT_APPLIED=0
ENGINE_PROCESS_UPDATED=0
ROLLBACK_DIR="$(mktemp -d "$APP_DIR/.config-backup.XXXXXX")"
ENGINE_WAS_ACTIVE=0
if systemctl is-active --quiet vanilla-dream-radio-liquidsoap.service; then
  ENGINE_WAS_ACTIVE=1
fi
OLD_LIQ_SHA="$(sha256sum "$ETC_DIR/liquidsoap.liq" 2>/dev/null | cut -d' ' -f1 || true)"
OLD_UNIT_SHA="$(sha256sum "$ENGINE_UNIT_FILE" 2>/dev/null | cut -d' ' -f1 || true)"
OLD_STATION_UNIT_SHA="$(sha256sum "$STATION_UNIT_FILE" 2>/dev/null | cut -d' ' -f1 || true)"
OLD_ENGINE_TEMPLATE_SHA="$(sha256sum "$ENGINE_TEMPLATE_FILE" 2>/dev/null | cut -d' ' -f1 || true)"
VENV_ROOT="$APP_DIR/venvs"
RELEASE_VENV="$VENV_ROOT/$SHA"
PREV_VENV_LINK="$(readlink "$APP_DIR/venv" 2>/dev/null || true)"
CURRENT_VENV_TARGET="$(readlink -f "$APP_DIR/venv" 2>/dev/null || true)"
PREV_VENV_DIR=""
VENV_TOUCHED=0
VENV_CREATED=0
ADMINBOT_HEALTHY_BEFORE=0
if curl -fsS --max-time 5 http://127.0.0.1:8000/healthz >/dev/null 2>&1; then
  ADMINBOT_HEALTHY_BEFORE=1
fi
API_WAS_ACTIVE_BEFORE=0
if systemctl is-active --quiet vanilla-dream-radio-api.service; then
  API_WAS_ACTIVE_BEFORE=1
fi
API_STOPPED=0
API_STARTED=0
LEGACY_ENGINE_WAS_ACTIVE="$ENGINE_WAS_ACTIVE"
MIGRATION_APPLIED=0
MIGRATION_MANIFEST=""
MIGRATION_STATION_ID=""
MIGRATION_DESIRED="stopped"
MIGRATION_STATION_PORT=""
MIGRATED_STATION_STARTED=0
MIGRATED_STATION_ENGINE_STARTED=0

CONFIG_NAMES=(
  liquidsoap.liq env icecast.xml icecast-source-password icecast-relay-password
  slice api.service liquidsoap.service station@.service liquidsoap@.service
  platform-recovery@.service icecast.service backup.service backup.timer
  provision.service sudoers stationctl logrotate tmpfiles
)
CONFIG_PATHS=(
  "$ETC_DIR/liquidsoap.liq" "$ETC_DIR/env" "$ETC_DIR/icecast.xml"
  "$ETC_DIR/icecast-source-password" "$ETC_DIR/icecast-relay-password"
  /etc/systemd/system/vanilla-dream-radio.slice
  /etc/systemd/system/vanilla-dream-radio-api.service
  /etc/systemd/system/vanilla-dream-radio-liquidsoap.service
  /etc/systemd/system/vanilla-dream-radio-station@.service
  /etc/systemd/system/vanilla-dream-radio-liquidsoap@.service
  /etc/systemd/system/vanilla-dream-radio-platform-recovery@.service
  /etc/systemd/system/vanilla-dream-radio-icecast.service
  /etc/systemd/system/vanilla-dream-radio-backup.service
  /etc/systemd/system/vanilla-dream-radio-backup.timer
  /etc/systemd/system/vanilla-dream-radio-provision.service
  /etc/sudoers.d/vanilla-dream-radio
  /usr/local/sbin/vd-stationctl
  /etc/logrotate.d/vanilla-dream-radio
  /etc/tmpfiles.d/vanilla-dream-radio.conf
)

on_error() {
  local code=$?
  if [[ "$SWITCHED" == "1" || "$CONFIG_APPLIED" == "1" ]]; then
    rollback_release "unexpected failure during staged release"
  else
    if [[ "$VENV_CREATED" == "1" && -n "$RELEASE_VENV" ]]; then
      rm -rf "$RELEASE_VENV"
      VENV_CREATED=0
    fi
    if [[ -n "$STAGE" ]]; then rm -rf "$STAGE"; fi
    if [[ -n "$FRONTEND_STAGE" ]]; then rm -rf "$FRONTEND_STAGE"; fi
    if [[ -n "$ROLLBACK_DIR" ]]; then rm -rf "$ROLLBACK_DIR"; fi
    ROLLBACK_DIR=""
  fi
  exit "$code"
}
trap on_error ERR

log "Fetching $SHA"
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
BACKEND_CHANGED=0
if release_backend_changed "$PREV" "$REL"; then BACKEND_CHANGED=1; fi
git -C "$REL" diff --quiet "$SHA" -- deploy || die 'Modified deployment files.'
. "$REL/deploy/caddy/site.sh"
. "$REL/deploy/dns/timers.sh"
prepare_dns_timers || die 'Check DNSHE renewal configuration permissions.'
for unit in "${DNS_UNITS[@]}"; do
  CONFIG_NAMES+=("$unit")
  CONFIG_PATHS+=("/etc/systemd/system/vanilla-dream-radio-$unit")
done
snapshot_config || die "could not snapshot current configuration"
radio_site_boundary /etc/caddy || die 'Check the existing Caddy sites/*.caddy import and radio site path.'
RADIO_SITE_CHECK=1

if [[ "$FRONTEND_REQUESTED" == "1" ]]; then
  frontend_artifact_ok "$FRONTEND" || die "invalid or missing --frontend artifact: $FRONTEND"
  FRONTEND_STAGE="$(mktemp -d "$APP_DIR/.frontend-stage.XXXXXX")"
  # The artifact can be built on Windows, where bsdtar records 0777/0666 for
  # every entry. As root GNU tar would restore those modes verbatim, so the
  # archive permissions must not be trusted.
  tar -xzf "$FRONTEND" -C "$FRONTEND_STAGE" --no-same-permissions --no-same-owner
  if [[ -d "$FRONTEND_STAGE/dist" ]]; then
    FRONTEND_ROOT="$FRONTEND_STAGE/dist"
  else
    FRONTEND_ROOT="$FRONTEND_STAGE"
  fi
  [[ -f "$FRONTEND_ROOT/index.html" ]] || die "frontend artifact has no index.html"
  vdr_harden_tree "$FRONTEND_ROOT" || die "could not normalize frontend stage permissions"
fi

ensure_fpcalc_package
log "Staging and validating configuration"
STAGE="$(mktemp -d "$APP_DIR/.config-stage.XXXXXX")"
# The runtime user runs `liquidsoap --check` on the staged file; make the
# directory traversable by its group while keeping it root-owned and
# non-writable for the service user. The staged files themselves stay 0644.
chown "root:$RADIO_GROUP" "$STAGE" || die "could not set config stage ownership"
chmod 0750 "$STAGE" || die "could not set config stage permissions"
copy_dns_units "$REL/deploy/systemd" "$STAGE"
[[ -f "$ETC_DIR/env" && ! -L "$ETC_DIR/env" ]] || die 'Check the radio environment file.'
cp -a "$ETC_DIR/env" "$STAGE/env"
if ! grep -q '^VD_PLAYLIST_COVER_DIR=' "$ETC_DIR/env"; then
  printf 'VD_PLAYLIST_COVER_DIR=/srv/vanilla-dream-radio/covers/playlists\n' >> "$STAGE/env"
fi
for line in \
  'VD_PENDING_DIR=/srv/vanilla-dream-radio/music/.pending' \
  'VD_EXPORT_DIR=/var/lib/vanilla-dream-radio/exports' \
  'VD_UPLOAD_TTL_HOURS=24' \
  'VD_EXPORT_TTL_HOURS=6' \
  'VD_EXPORT_RESERVE_BYTES=536870912' \
  'VD_MIN_FREE_BYTES=3221225472' \
  'VD_HISTORY_RETENTION_DAYS=0'; do
  key="${line%%=*}"
  grep -q "^${key}=" "$STAGE/env" || printf '%s\n' "$line" >> "$STAGE/env"
done
# Add the 2.0.0 platform keys/secrets once without overwriting existing DNS
# monitor settings or existing secrets.
python3 -IB "$REL/deploy/platform_env.py" "$STAGE/env" || die 'Check the platform environment.'
python3 -IB "$REL/deploy/radio_env.py" "$STAGE/env" || die 'Check the radio environment.'
install -o root -g root -m 0644 "$REL/radio/liquidsoap.liq" "$STAGE/liquidsoap.liq"
install -o root -g root -m 0644 "$REL/deploy/systemd/vanilla-dream-radio.slice" "$STAGE/vanilla-dream-radio.slice"
for unit in api icecast backup provision; do
  install -o root -g root -m 0644 "$REL/deploy/systemd/vanilla-dream-radio-$unit.service" "$STAGE/vanilla-dream-radio-$unit.service"
done
install -o root -g root -m 0644 "$REL/deploy/systemd/vanilla-dream-radio-station@.service" "$STAGE/vanilla-dream-radio-station@.service"
install -o root -g root -m 0644 "$REL/deploy/systemd/vanilla-dream-radio-liquidsoap@.service" "$STAGE/vanilla-dream-radio-liquidsoap@.service"
install -o root -g root -m 0644 "$REL/deploy/systemd/vanilla-dream-radio-platform-recovery@.service" "$STAGE/vanilla-dream-radio-platform-recovery@.service"
install -o root -g root -m 0644 "$REL/deploy/systemd/vanilla-dream-radio-backup.timer" "$STAGE/vanilla-dream-radio-backup.timer"
install -o root -g root -m 0440 "$REL/deploy/sudoers/vanilla-dream-radio" "$STAGE/sudoers"
install -o root -g root -m 0755 "$REL/deploy/stationctl.sh" "$STAGE/stationctl"
install -o root -g root -m 0644 "$REL/deploy/logrotate/vanilla-dream-radio" "$STAGE/logrotate"
install -o root -g root -m 0644 "$REL/deploy/tmpfiles/vanilla-dream-radio.conf" "$STAGE/tmpfiles"

# Render the shared Icecast template with per-station mounts (unique mount and
# credentials). No legacy single-station root mount is installed.
python3 -IB "$REL/deploy/icecast_config.py" render \
  --template "$REL/deploy/icecast.xml.template" \
  --env-file "$STAGE/env" \
  --stations-dir "$ETC_DIR/stations" \
  --etc-dir "$ETC_DIR" \
  --output "$STAGE/icecast.xml" || die 'Check the Icecast configuration.'
python3 -IB "$REL/deploy/icecast_config.py" validate --xml "$STAGE/icecast.xml" \
  || die 'Invalid Icecast XML in release'

NEW_LIQ_SHA="$(sha256sum "$STAGE/liquidsoap.liq" | cut -d' ' -f1)"
SCRIPT_CHANGED=0
[[ -n "$OLD_LIQ_SHA" && "$OLD_LIQ_SHA" != "$NEW_LIQ_SHA" ]] && SCRIPT_CHANGED=1
# Old single-engine comparison is kept for rollback compatibility tests; the
# 2.0.0 template units are compared separately below.
NEW_UNIT_SHA="$(sha256sum "$STAGE/vanilla-dream-radio-liquidsoap@.service" | cut -d' ' -f1)"
UNIT_CHANGED=0
[[ -n "$OLD_ENGINE_TEMPLATE_SHA" && "$OLD_ENGINE_TEMPLATE_SHA" != "$NEW_UNIT_SHA" ]] && UNIT_CHANGED=1
NEW_STATION_UNIT_SHA="$(sha256sum "$STAGE/vanilla-dream-radio-station@.service" | cut -d' ' -f1)"
STATION_UNIT_CHANGED=0
[[ -n "$OLD_STATION_UNIT_SHA" && "$OLD_STATION_UNIT_SHA" != "$NEW_STATION_UNIT_SHA" ]] && STATION_UNIT_CHANGED=1
LEGACY_ENGINE_UNIT_FILE=/etc/systemd/system/vanilla-dream-radio-liquidsoap.service
OLD_LEGACY_ENGINE_UNIT_SHA="$(sha256sum "$LEGACY_ENGINE_UNIT_FILE" 2>/dev/null | cut -d' ' -f1 || true)"
NEW_LEGACY_ENGINE_UNIT_SHA="$(sha256sum "$STAGE/vanilla-dream-radio-liquidsoap@.service" | cut -d' ' -f1)"

sudo -u "$RADIO_USER" /usr/bin/liquidsoap --check "$STAGE/liquidsoap.liq" || die "invalid liquidsoap configuration"
visudo -cf "$STAGE/sudoers" >/dev/null || die "invalid sudoers file in release"
if command -v systemd-analyze >/dev/null 2>&1; then
  systemd-analyze verify "$STAGE"/*.service "$STAGE"/*.timer "$STAGE"/*.slice || die "invalid systemd unit in release"
fi

log "Backup before migration"
BACKUP_DIR=/var/backups/vanilla-dream-radio/pre-deploy
install -d -o "$RADIO_USER" -g "$RADIO_USER" -m 0750 /var/backups/vanilla-dream-radio
install -d -o "$RADIO_USER" -g "$RADIO_USER" -m 0750 "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
MIGRATION_BACKUP_DIR=/var/backups/vanilla-dream-radio
MIGRATION_MANIFEST="$MIGRATION_BACKUP_DIR/v2-migration/$STAMP/manifest.json"
sudo -u "$RADIO_USER" /opt/vanilla-dream-radio/venv/bin/python - "$BACKUP_DIR" "$STAMP" "$SCRIPT_DIR" <<'PY' || die "pre-deploy backup failed"
import sqlite3, sys, pathlib
sys.path.insert(0, sys.argv[3])
from sqlite_snapshot import snapshot_connection
dest_dir = pathlib.Path(sys.argv[1]); stamp = sys.argv[2]
src = pathlib.Path('/var/lib/vanilla-dream-radio/app.db')
if not src.exists():
    print('no database yet, nothing to back up')
    raise SystemExit(0)
dst = dest_dir / f'app-{stamp}.db'
s = snapshot_connection(src, timeout=10.0, prefix=".vd-update-backup-")
o = sqlite3.connect(dst)
try:
    with o:
        s.backup(o)
finally:
    o.close()
    s.close()
if not dst.exists() or dst.stat().st_size <= 0:
    raise SystemExit('backup file is missing or empty')
print('backup', dst, dst.stat().st_size)
PY
BACKUP_FILE="$BACKUP_DIR/app-$STAMP.db"
if [[ -f "$BACKUP_FILE" ]]; then
  chmod 0600 "$BACKUP_FILE" || die "could not secure pre-deploy backup permissions"
  PYTHON_BIN="$APP_DIR/venv/bin/python" sqlite_integrity_ok "$BACKUP_FILE" \
    || die "pre-deploy backup failed integrity check"
fi
ls -1dt "$BACKUP_DIR"/app-*.db 2>/dev/null | tail -n +8 | xargs -r rm -f --
find "$BACKUP_DIR" -maxdepth 1 -type f -name 'app-*.db' -exec chmod 0600 {} + 2>/dev/null || true
find /var/backups/vanilla-dream-radio -maxdepth 1 -type f -name 'app-*.db' -exec chmod 0600 {} + 2>/dev/null || true
# Compact platform/station registry backups before an update (no music/covers).
if [[ -f "$PLATFORM_DB" ]]; then
  /opt/vanilla-dream-radio/venv/bin/python -IB "$REL/deploy/backup_v2.py" \
    --platform-db "$PLATFORM_DB" --station-root "$STATION_ROOT" \
    --dest "$BACKUP_DIR" || die "pre-deploy platform backup failed"
  find /var/backups/vanilla-dream-radio -maxdepth 2 -type f -name '*.db' -exec chmod 0600 {} + 2>/dev/null || true
fi

log "Preparing release virtualenv"
install -d -o root -g root -m 0755 "$VENV_ROOT"
VENV_CREATED=0
if [[ -e "$RELEASE_VENV" && ! -x "$RELEASE_VENV/bin/python" ]]; then
  rm -rf "$RELEASE_VENV"
fi
if [[ ! -x "$RELEASE_VENV/bin/python" ]]; then
  venv_disk_ok "$VENV_ROOT" "${VD_VENV_MIN_FREE_KB:-1048576}" \
    || die "not enough free disk for a release virtualenv"
  VENV_CREATED=1
  python3 -m venv "$RELEASE_VENV" || { rm -rf "$RELEASE_VENV"; die "could not create release virtualenv"; }
fi
"$RELEASE_VENV/bin/python" -V >/dev/null 2>&1 || {
  [[ "$VENV_CREATED" == "1" ]] && rm -rf "$RELEASE_VENV"
  die "release virtualenv is not executable"
}
if venv_requires_install "$APP_DIR" "$RELEASE_VENV"; then
  venv_disk_ok "$VENV_ROOT" "${VD_VENV_MIN_FREE_KB:-1048576}" || {
    [[ "$VENV_CREATED" == "1" ]] && rm -rf "$RELEASE_VENV"
    die "not enough free disk to install release dependencies"
  }
  touch "$RELEASE_VENV/.deploy-incomplete"
  if ! "$RELEASE_VENV/bin/pip" install --quiet --upgrade pip wheel \
    || ! "$RELEASE_VENV/bin/pip" install --quiet -r "$REL/backend/requirements.txt"; then
    [[ "$VENV_CREATED" == "1" ]] && rm -rf "$RELEASE_VENV"
    die "could not prepare release dependencies"
  fi
else
  log "Release virtualenv is already active for $SHA; dependency install skipped"
fi
vdr_harden_tree "$RELEASE_VENV" || die "could not harden release virtualenv permissions"

radio_render_site "$REL" "$STAGE/env" >/dev/null || die 'Invalid radio origins.'
log "Applying validated configuration"
install -d -o root -g root -m 0755 /srv/vanilla-dream-radio "$STATION_ROOT"
install -d -o root -g root -m 0755 "$ETC_DIR/stations"
install -d -o root -g root -m 0755 /usr/local/sbin
install -d -o "$RADIO_USER" -g "$RADIO_USER" -m 0755 /srv/vanilla-dream-radio/covers/playlists
install -d -o "$RADIO_USER" -g "$RADIO_USER" -m 0750 /srv/vanilla-dream-radio/music/.pending
install -d -o "$RADIO_USER" -g "$RADIO_USER" -m 0750 /var/lib/vanilla-dream-radio
install -d -o "$RADIO_USER" -g "$RADIO_USER" -m 0750 /var/lib/vanilla-dream-radio/exports
install -d -o "$RADIO_USER" -g "$RADIO_USER" -m 0750 /var/lib/vanilla-dream-radio/backups
install -d -o root -g "$RADIO_GROUP" -m 0750 /run/vanilla-dream-radio
install -d -o "$RADIO_USER" -g "$RADIO_GROUP" -m 0750 /run/vanilla-dream-radio/icecast
# The settings/registry tables store the ANU API key and account hashes. Keep
# database files and WAL/SHM sidecars private to the service user; root keeps
# access for backups.
for db_file in /var/lib/vanilla-dream-radio/app.db /var/lib/vanilla-dream-radio/app.db-wal /var/lib/vanilla-dream-radio/app.db-shm "$PLATFORM_DB" "$PLATFORM_DB-wal" "$PLATFORM_DB-shm" "$(dirname "$PLATFORM_DB")/platform.secret"; do
  [[ -e "$db_file" ]] || continue
  chown "$RADIO_USER:$RADIO_USER" "$db_file" || die "could not secure database ownership: $db_file"
  chmod 0600 "$db_file" || die "could not secure database permissions: $db_file"
done
CONFIG_APPLIED=1
copy_dns_units "$STAGE" /etc/systemd/system
install -o root -g "$RADIO_USER" -m 0640 "$STAGE/env" "$ETC_DIR/env"
install -o root -g root -m 0644 "$STAGE/liquidsoap.liq" "$ETC_DIR/liquidsoap.liq"
ENGINE_SCRIPT_APPLIED=1
install -o root -g root -m 0644 "$STAGE/vanilla-dream-radio.slice" /etc/systemd/system/vanilla-dream-radio.slice
for unit in api icecast backup provision; do
  install -o root -g root -m 0644 "$STAGE/vanilla-dream-radio-$unit.service" "/etc/systemd/system/vanilla-dream-radio-$unit.service"
done
install -o root -g root -m 0644 "$STAGE/vanilla-dream-radio-station@.service" /etc/systemd/system/vanilla-dream-radio-station@.service
install -o root -g root -m 0644 "$STAGE/vanilla-dream-radio-liquidsoap@.service" /etc/systemd/system/vanilla-dream-radio-liquidsoap@.service
install -o root -g root -m 0644 "$STAGE/vanilla-dream-radio-platform-recovery@.service" /etc/systemd/system/vanilla-dream-radio-platform-recovery@.service
install -o root -g root -m 0644 "$STAGE/vanilla-dream-radio-backup.timer" /etc/systemd/system/vanilla-dream-radio-backup.timer
install -o root -g root -m 0440 "$STAGE/sudoers" /etc/sudoers.d/vanilla-dream-radio
install -o root -g root -m 0755 "$STAGE/stationctl" "$STATIONCTL"
install -o root -g root -m 0644 "$STAGE/logrotate" /etc/logrotate.d/vanilla-dream-radio
install -o root -g root -m 0644 "$STAGE/tmpfiles" /etc/tmpfiles.d/vanilla-dream-radio.conf
if [[ -f "$STAGE/icecast.xml" ]]; then
  before_ice="$(sha256sum "$ETC_DIR/icecast.xml" 2>/dev/null | cut -d' ' -f1 || true)"
  install -o root -g "$RADIO_GROUP" -m 0640 "$STAGE/icecast.xml" "$ETC_DIR/icecast.xml"
  for secret_file in "$ETC_DIR/icecast-source-password" "$ETC_DIR/icecast-relay-password"; do
    [[ -f "$secret_file" ]] || continue
    chown root:"$RADIO_GROUP" "$secret_file" || die "could not secure Icecast secret: $secret_file"
    chmod 0640 "$secret_file" || die "could not secure Icecast secret: $secret_file"
  done
  after_ice="$(sha256sum "$ETC_DIR/icecast.xml" | cut -d' ' -f1)"
  if systemctl is-active --quiet vanilla-dream-radio-icecast.service; then
    if ! systemctl kill -s HUP vanilla-dream-radio-icecast.service; then
      rollback_and_die "Icecast reload failed"
    fi
  fi
fi
systemd-tmpfiles --create /etc/tmpfiles.d/vanilla-dream-radio.conf \
  || rollback_and_die "tmpfiles apply failed"
systemctl daemon-reload

if [[ "$FRONTEND_REQUESTED" == "1" ]]; then
  log "Staging previous frontend build"
  FRONTEND_BACKUP="$(mktemp -d "$APP_DIR/.frontend-backup.XXXXXX")"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a "$APP_DIR/frontend-dist"/ "$FRONTEND_BACKUP"/
  else
    cp -a "$APP_DIR/frontend-dist"/. "$FRONTEND_BACKUP"/
  fi
  FRONTEND_BACKUP_READY=1
fi

# Stop the old API before the shared venv path changes. This guarantees no
# running process can observe a moved venv or old code with new dependencies.
log "Stopping API for coherent release switch"
if ! systemctl stop vanilla-dream-radio-api.service; then
  rollback_and_die "could not stop API for release switch"
fi
API_STOPPED=1

log "Switching release virtualenv"
if [[ -e "$APP_DIR/venv" && -z "$(readlink "$APP_DIR/venv" 2>/dev/null || true)" ]]; then
  PREV_VENV_DIR="$APP_DIR/venv.previous.$STAMP"
fi
VENV_TOUCHED=1
switch_venv_link "$APP_DIR" "$RELEASE_VENV" "$PREV_VENV_DIR" || {
  rollback_release "release virtualenv switch failed"
  die "release virtualenv switch failed"
}

log "Switching release"
ln -sfn "$REL" "$APP_DIR/current.tmp"
mv -Tf "$APP_DIR/current.tmp" "$APP_DIR/current"
SWITCHED=1

if [[ "$FRONTEND_REQUESTED" == "1" ]]; then
  log "Updating frontend build"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --checksum --delete "$FRONTEND_ROOT"/ "$APP_DIR/frontend-dist"/
  else
    find "$APP_DIR/frontend-dist" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
    cp -a "$FRONTEND_ROOT"/. "$APP_DIR/frontend-dist"/
  fi
  # rsync -a / cp -a would carry any hostile archive mode from the artifact.
  vdr_harden_tree "$APP_DIR/frontend-dist" \
    || rollback_and_die "could not normalize frontend permissions"
fi

log "Restarting provision worker"
if ! systemctl enable vanilla-dream-radio-provision.service >/dev/null 2>&1 \
  || ! systemctl restart vanilla-dream-radio-provision.service; then
  rollback_and_die "provision worker did not restart"
fi
worker_ok=0
for _ in $(seq 1 40); do
  if [[ -S /run/vanilla-dream-radio/provision.sock ]]; then worker_ok=1; break; fi
  sleep 0.25
done
if [[ $worker_ok -ne 1 ]]; then
  rollback_and_die "provision worker socket did not appear"
fi

log "Migrating station data and preparing platform runtime"
# Stop the legacy single-engine unit before moving media/DB. Its old config is
# preserved in the rollback snapshot.
if [[ -f "$LEGACY_ENGINE_UNIT_FILE" ]]; then
  if systemctl is-active --quiet vanilla-dream-radio-liquidsoap.service; then
    if ! systemctl stop vanilla-dream-radio-liquidsoap.service; then
      rollback_and_die "could not stop legacy engine before migration"
    fi
    ENGINE_PROCESS_UPDATED=1
  fi
  systemctl disable vanilla-dream-radio-liquidsoap.service >/dev/null 2>&1 || true
  rm -f "$LEGACY_ENGINE_UNIT_FILE"
  systemctl daemon-reload >/dev/null 2>&1 || true
fi
BEFORE_MIGRATION_ICE_SHA="$(sha256sum "$ETC_DIR/icecast.xml" 2>/dev/null | cut -d' ' -f1 || true)"
if [[ -f "$STATE_DIR/app.db" && ! -L "$STATE_DIR/app.db" ]]; then
  MIGRATION_OUT="$(mktemp)"
  if ! "$RELEASE_VENV/bin/python" -IB "$REL/deploy/migrate_v2.py" migrate \
      --manifest-path "$MIGRATION_MANIFEST" > "$MIGRATION_OUT"; then
    cat "$MIGRATION_OUT" >&2 || true
    if [[ -f "$MIGRATION_MANIFEST" ]]; then
      "$RELEASE_VENV/bin/python" -IB "$REL/deploy/migrate_v2.py" \
        rollback-manifest "$MIGRATION_MANIFEST" --force >/dev/null 2>&1 || true
    fi
    rm -f "$MIGRATION_OUT"
    rollback_and_die "station migration failed"
  fi
  cat "$MIGRATION_OUT"
  MIGRATION_STATION_ID="$(platform_migration_result_field "$MIGRATION_OUT" station_id)"
  MIGRATION_MANIFEST="$(platform_migration_result_field "$MIGRATION_OUT" manifest)"
  if [[ -z "$MIGRATION_MANIFEST" ]]; then
    MIGRATION_MANIFEST="$MIGRATION_BACKUP_DIR/v2-migration/$STAMP/manifest.json"
  fi
  MIGRATION_DESIRED="$(platform_migration_result_field "$MIGRATION_OUT" desired_state)"
  MIGRATION_STATION_PORT="$(platform_migration_result_field "$MIGRATION_OUT" port)"
  rm -f "$MIGRATION_OUT"
  if [[ -n "$MIGRATION_STATION_ID" ]]; then
    MIGRATION_APPLIED=1
  fi
elif [[ ! -f "$PLATFORM_DB" ]]; then
  "$RELEASE_VENV/bin/python" -IB "$REL/deploy/migrate_v2.py" init-fresh \
    --platform-db "$PLATFORM_DB" --owner-username "${VD_PLATFORM_OWNER_USERNAME:-Henry-Case-dev}" \
    || rollback_and_die "platform database initialisation failed"
fi

# Refresh per-station Liquidsoap/env configs from the new release and restart
# only active station backends/engines that actually changed. Stopped stations
# and Icecast/Adminbot/BIND are not restarted.
STATION_IDS=()
while IFS= read -r sid; do
  [[ -n "$sid" ]] && STATION_IDS+=("$sid")
done < <(station_unit_ids "$ETC_DIR/stations")
ENGINE_RESTART_IDS=()
for sid in "${STATION_IDS[@]}"; do
  station_etc="$ETC_DIR/stations/$sid"
  station_env_file="$station_etc/env"
  if [[ ! -f "$station_env_file" ]]; then continue; fi
  station_was_active=0
  if systemctl is-active --quiet "vanilla-dream-radio-station@$sid.service"; then
    station_was_active=1
  fi
  engine_was_active=0
  if systemctl is-active --quiet "vanilla-dream-radio-liquidsoap@$sid.service"; then
    engine_was_active=1
  fi
  old_station_liq_sha="$(sha256sum "$station_etc/liquidsoap.liq" 2>/dev/null | cut -d' ' -f1 || true)"
  old_station_liq_env_sha="$(sha256sum "$station_etc/liquidsoap.env.liq" 2>/dev/null | cut -d' ' -f1 || true)"
  old_station_env_sha="$(sha256sum "$station_env_file" 2>/dev/null | cut -d' ' -f1 || true)"
  if [[ -f "$station_env_file" ]]; then
    "$RELEASE_VENV/bin/python" -IB "$REL/deploy/station_provision.py" refresh \
      --id "$sid" --etc-dir "$ETC_DIR" --station-root "$STATION_ROOT" \
      --env-file "$ETC_DIR/env" \
      --liquidsoap-source "$REL/radio/liquidsoap.liq" \
      --template "$REL/deploy/icecast.xml.template" \
      --no-systemctl \
      || rollback_and_die "station $sid configuration refresh failed"
  fi
  new_station_liq_sha="$(sha256sum "$station_etc/liquidsoap.liq" 2>/dev/null | cut -d' ' -f1 || true)"
  new_station_liq_env_sha="$(sha256sum "$station_etc/liquidsoap.env.liq" 2>/dev/null | cut -d' ' -f1 || true)"
  new_station_env_sha="$(sha256sum "$station_env_file" 2>/dev/null | cut -d' ' -f1 || true)"
  if [[ "$station_was_active" == "1" && -z "$MIGRATION_STATION_ID" ]]; then
    if [[ "$BACKEND_CHANGED" == "1" || "$STATION_UNIT_CHANGED" == "1" || "$old_station_liq_sha" != "$new_station_liq_sha" || "$old_station_env_sha" != "$new_station_env_sha" ]]; then
      if ! systemctl restart "vanilla-dream-radio-station@$sid.service"; then
        rollback_and_die "station $sid backend did not restart"
      fi
    else
      log "Station $sid unchanged — backend keeps running"
    fi
  fi
  if [[ "$engine_was_active" == "1" && ( "$old_station_liq_sha" != "$new_station_liq_sha" || "$old_station_liq_env_sha" != "$new_station_liq_env_sha" || "$old_station_env_sha" != "$new_station_env_sha" || "$UNIT_CHANGED" == "1" ) ]]; then
    ENGINE_RESTART_IDS+=("$sid")
  fi
done
# Normalize every ready station's existing data tree in place (owned by the
# station user, group vdradio, dirs 2770/setgid, files 0660 including app.db and
# WAL/SHM sidecars). This does not replace/open databases or restart services,
# so running broadcasts are not interrupted; it also repairs trees whose
# per-station config directory is missing so gateway preview/backup stays
# readable after the backend permission fix.
"$RELEASE_VENV/bin/python" -IB "$REL/deploy/station_provision.py" normalize-existing \
  --station-root "$STATION_ROOT" --platform-db "$PLATFORM_DB" \
  || rollback_and_die "station data permission normalization failed"
AFTER_MIGRATION_ICE_SHA="$(sha256sum "$ETC_DIR/icecast.xml" 2>/dev/null | cut -d' ' -f1 || true)"
if ! reload_icecast_if_active; then
  rollback_and_die "Icecast reload failed"
fi
if [[ -n "$MIGRATION_STATION_ID" ]]; then
  log "Starting migrated station $MIGRATION_STATION_ID"
  systemctl enable "vanilla-dream-radio-station@$MIGRATION_STATION_ID.service" >/dev/null
  if ! systemctl restart "vanilla-dream-radio-station@$MIGRATION_STATION_ID.service"; then
    rollback_and_die "migrated station backend did not start"
  fi
  MIGRATED_STATION_STARTED=1
fi

log "Starting API"
systemctl start vanilla-dream-radio-api.service
API_STARTED=1
ok=0
for _ in $(seq 1 40); do
  if api_gateway_healthy; then ok=1; break; fi
  sleep 0.5
done
if [[ $ok -ne 1 ]]; then
  journalctl -u vanilla-dream-radio-api.service -n 40 --no-pager || true
  rollback_release "API/migration health check failed"
  die "New release failed its API check. See rollback status above."
fi

# Legacy single-engine restart branch (kept for rollback compatibility tests;
# in 2.0.0 the legacy unit was removed above and stations use templates).
ENGINE_RESTARTED=0
if [[ -f "$LEGACY_ENGINE_UNIT_FILE" ]] && engine_restart_needed "$ENGINE_WAS_ACTIVE" "$SCRIPT_CHANGED" "$UNIT_CHANGED"; then
  log "Restarting the engine (script/unit changed)"
  ENGINE_PROCESS_UPDATED=1
  if ! systemctl restart vanilla-dream-radio-liquidsoap.service; then
    rollback_release "engine did not restart with the new configuration"
    die "Engine restart failed. See rollback status above."
  fi
  engine_ok=0
  for _ in $(seq 1 20); do
    if systemctl is-active --quiet vanilla-dream-radio-liquidsoap.service; then
      engine_ok=1; break
    fi
    sleep 0.5
  done
  [[ $engine_ok -eq 1 ]] || { rollback_release "engine unit is not active"; die "engine not active"; }
elif [[ "$ENGINE_WAS_ACTIVE" == "1" ]]; then
  log "Engine script/unit unchanged — engine keeps playing"
else
  log "Station was stopped — engine remains stopped"
fi

if [[ -n "$MIGRATION_STATION_ID" ]]; then
  if [[ -n "$MIGRATION_STATION_PORT" ]]; then
    station_ok=0
    for _ in $(seq 1 40); do
      if curl -fsS --max-time 2 "http://127.0.0.1:$MIGRATION_STATION_PORT/api/internal/health" >/dev/null 2>&1; then station_ok=1; break; fi
      sleep 0.5
    done
    [[ $station_ok -eq 1 ]] || { rollback_and_die "migrated station backend health check failed"; }
  fi
  if [[ "$LEGACY_ENGINE_WAS_ACTIVE" == "1" || "$MIGRATION_DESIRED" == "playing" ]]; then
    systemctl enable "vanilla-dream-radio-liquidsoap@$MIGRATION_STATION_ID.service" >/dev/null
    if ! systemctl restart "vanilla-dream-radio-liquidsoap@$MIGRATION_STATION_ID.service"; then
      rollback_and_die "migrated station engine did not restart"
    fi
    MIGRATED_STATION_ENGINE_STARTED=1
  fi
fi
for sid in "${ENGINE_RESTART_IDS[@]}"; do
  if ! systemctl restart "vanilla-dream-radio-liquidsoap@$sid.service"; then
    rollback_and_die "station $sid engine did not restart"
  fi
done

# The legacy runtime probe only applies to a 1.5.1 previous engine that was
# left installed; 2.0.0 has no legacy root stream/mount.
if [[ -f "$LEGACY_ENGINE_UNIT_FILE" && "$ENGINE_WAS_ACTIVE" == "1" ]]; then
  if ! EXPECTS_STREAM="$(runtime_expects_stream)"; then
    rollback_and_die "runtime program probe failed"
  fi
  if [[ "$EXPECTS_STREAM" == "1" ]]; then
    mount_ok=0
    for _ in $(seq 1 30); do
      if icecast_mount_present; then mount_ok=1; break; fi
      sleep 1
    done
    if [[ $mount_ok -ne 1 ]]; then
      rollback_release "Icecast mount is missing"
      die "Stream mount missing. See rollback status above."
    fi
    audio_state="$(stream_audio_state)"
    log "Audio probe: $audio_state"
    if [[ "$audio_state" == "no" ]]; then
      rollback_release "mounted stream carries digital silence"
      die "Stream is silent. See rollback status above."
    fi
  fi
fi

log "Checking Caddy, Adminbot, Icecast and backup"
systemctl is-active --quiet vanilla-dream-radio-icecast.service || {
  rollback_release "Icecast is not active"
  die "Icecast is inactive. See rollback status above."
}

ADMINBOT_HEALTHY_AFTER=0
if curl -fsS --max-time 5 http://127.0.0.1:8000/healthz >/dev/null 2>&1; then
  ADMINBOT_HEALTHY_AFTER=1
fi
case "$(adminbot_compare_states "$ADMINBOT_HEALTHY_BEFORE" "$ADMINBOT_HEALTHY_AFTER")" in
  regressed) rollback_and_die "Adminbot regressed during this deploy" ;;
  preexisting) log "WARNING: Adminbot was already unhealthy before deploy; radio rollback not triggered" ;;
  recovered) log "Adminbot recovered during deploy" ;;
esac
if ! systemctl enable --now vanilla-dream-radio-backup.timer >/dev/null 2>&1 \
  || ! backup_timer_ok; then
  rollback_and_die "backup timer is not active"
fi

DNS_TIMERS_TOUCHED=1
activate_dns_timers || rollback_and_die 'Check radio DNS timers.'

# Last fallible step. The site transaction restores its own file before the
# application rollback (even when schema compatibility prevents that rollback).
radio_apply_site /etc/caddy "$REL" "$STAGE/env" update \
  || {
    if [[ $? == 2 ]]; then SITE_ROLLBACK_FAILED=1; fi
    rollback_and_die 'Radio site validation, reload or health check failed.'
  }
trap - ERR

# Cleanup is non-fatal after a successful health check. Keep venvs tied to
# the release dirs that remain, plus current/previous/live-process venvs.
if [[ -n "${RELEASE_VENV:-}" ]]; then
  rm -f "$RELEASE_VENV/.deploy-incomplete" || log "WARNING: could not clear venv marker"
fi
ls -1dt "$APP_DIR"/releases/* 2>/dev/null | tail -n +4 | while read -r old; do
  if [[ "$(readlink -f "$APP_DIR/current")" != "$(readlink -f "$old")" ]]; then
    rm -rf "$old" || log "WARNING: could not remove old release $old"
  fi
done || log 'WARNING: could not list old releases'
RETAINED_RELEASES=()
while IFS= read -r release; do
  RETAINED_RELEASES+=("$(basename "$release")")
done < <(ls -1dt "$APP_DIR"/releases/* 2>/dev/null || true)
RELEASE_VENV_TARGET="$(readlink -f "$APP_DIR/venv" 2>/dev/null || true)"
PREV_VENV_TARGET="$(readlink -f "$PREV_VENV_LINK" 2>/dev/null || true)"
cleanup_old_venvs "$VENV_ROOT" "$RELEASE_VENV_TARGET" "$PREV_VENV_TARGET" \
  "${RETAINED_RELEASES[@]}" || log "WARNING: could not clean old release venvs"
cleanup_old_legacy_venvs "$APP_DIR" "$PREV_VENV_DIR" \
  || log "WARNING: could not clean old legacy venvs"

if [[ -n "$FRONTEND_BACKUP" ]]; then
  rm -rf "$FRONTEND_BACKUP" || log "WARNING: could not remove frontend backup"
fi
if [[ -n "$FRONTEND_STAGE" ]]; then
  rm -rf "$FRONTEND_STAGE" || log "WARNING: could not remove frontend stage"
fi
if [[ -n "$STAGE" ]]; then
  rm -rf "$STAGE" || log "WARNING: could not remove config stage"
fi
if [[ -n "$ROLLBACK_DIR" ]]; then
  rm -rf "$ROLLBACK_DIR" || log "WARNING: could not remove rollback snapshot"
fi

log "Deployed $SHA"
printf '  current -> %s\n  adminbot: %s\n' "$(readlink -f "$APP_DIR/current")" "$(curl -s --max-time 5 http://127.0.0.1:8000/healthz)"
printf '  gateway: %s\n' "$(curl -s --max-time 5 http://127.0.0.1:8100/api/public/stations >/dev/null 2>&1 && echo healthy || echo unavailable)"
# Production permission check (the registry/settings tables contain secrets):
#   stat -c '%a %U:%G %n' /var/lib/vanilla-dream-radio /var/lib/vanilla-dream-radio/platform.db
printf '  database permissions: %s\n' \
  "$(stat -c '%a %U:%G' /var/lib/vanilla-dream-radio/app.db 2>/dev/null || echo unavailable)"
printf '  platform db permissions: %s\n' \
  "$(stat -c '%a %U:%G' "$PLATFORM_DB" 2>/dev/null || echo unavailable)"
