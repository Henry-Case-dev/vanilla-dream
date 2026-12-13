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
DB_PATH="${VDR_DB_PATH:-/var/lib/vanilla-dream-radio/app.db}"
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
  "$python_bin" - "$db" <<'PY'
import sqlite3, sys
try:
    conn = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    result = conn.execute("PRAGMA integrity_check").fetchone()[0]
    if result != "ok":
        raise SystemExit(1)
    conn.execute("SELECT COUNT(*) FROM settings").fetchone()
except Exception:
    raise SystemExit(1)
finally:
    try:
        conn.close()
    except Exception:
        pass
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
  "$python_bin" - "$db" <<'PY'
import sqlite3
import sys

try:
    conn = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    value = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
except Exception:
    raise SystemExit(1)
finally:
    try:
        conn.close()
    except Exception:
        pass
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

caddy_public_asset_ok() {
  local base="${1:-}" authority sni index asset matches
  [[ -n "$base" ]] || return 1
  authority="${base#*://}"
  authority="${authority%%/*}"
  [[ -n "$authority" ]] || return 1
  sni="${authority%%:*}"
  index="$(curl -qfsSL --max-redirs 0 --noproxy '*' --max-time 8 --resolve "${sni}:443:127.0.0.1" \
    "https://${authority}/" 2>/dev/null)" || return 1
  # Capture the complete match list first; piping grep into head would make
  # grep receive SIGPIPE when an index has many asset references (pipefail).
  matches="$(printf '%s' "$index" | grep -oE '/assets/[^"[:space:]]+\.(js|css)' || true)"
  asset="$(head -n1 <<<"$matches")"
  [[ -n "$asset" ]] || return 1
  curl -qfsSL --max-redirs 0 --noproxy '*' --max-time 8 --resolve "${sni}:443:127.0.0.1" \
    "https://${authority}${asset}" >/dev/null 2>&1
}

rollback_release() {
  local reason="$1" restore_errors=0 api_stop_failed=0
  trap - ERR
  log "Rolling back release: $reason"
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
  # Never start a release that cannot handle the actual database schema. The
  # pre-deploy backup is kept; restoring it stays an explicit operator decision.
  local schema_detail="" schema_python
  schema_python="$APP_DIR/venv/bin/python"
  [[ -x "$schema_python" ]] || schema_python="${PYTHON_BIN:-python3}"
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
  if [[ "${DNS_TIMERS_TOUCHED:-0}" == 1 ]]; then restore_dns_timers || restore_errors=1; fi
  restore_config || restore_errors=1
  if [[ -n "$PREV" && -d "$PREV" ]]; then
    ln -sfn "$PREV" "$APP_DIR/current.tmp" || restore_errors=1
    mv -Tf "$APP_DIR/current.tmp" "$APP_DIR/current" || restore_errors=1
  fi
  systemctl daemon-reload || restore_errors=1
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

api_healthy() {
  curl -fsS --max-time 2 http://127.0.0.1:8100/api/public/now-playing >/dev/null 2>&1
}

icecast_mount_present() {
  local body
  body="$(curl -fsS --max-time 3 http://127.0.0.1:8101/status-json.xsl 2>/dev/null)" || return 1
  printf '%s' "$body" | "${APP_DIR}/venv/bin/python" -c '
import json, sys
try:
    data = json.load(sys.stdin)
except Exception:
    raise SystemExit(1)
stats = data.get("icestats", data)
source = stats.get("source")
items = source if isinstance(source, list) else [source] if isinstance(source, dict) else []
for item in items:
    mount = str(item.get("listenurl") or item.get("mount") or "")
    if mount.endswith("/radio.mp3"):
        raise SystemExit(0)
raise SystemExit(1)
'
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
  command -v ffmpeg >/dev/null 2>&1 || { echo unknown; return 0; }
  local output
  output="$(ffmpeg -hide_banner -v info -t 1 -i http://127.0.0.1:8101/radio.mp3 \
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

PREV="$(readlink -f "$APP_DIR/current" || true)"
REL="$APP_DIR/releases/$SHA"
ENGINE_UNIT_FILE=/etc/systemd/system/vanilla-dream-radio-liquidsoap.service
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

CONFIG_NAMES=(
  liquidsoap.liq env icecast.xml slice api.service liquidsoap.service
  icecast.service backup.service backup.timer sudoers logrotate tmpfiles
)
CONFIG_PATHS=(
  "$ETC_DIR/liquidsoap.liq" "$ETC_DIR/env" "$ETC_DIR/icecast.xml"
  /etc/systemd/system/vanilla-dream-radio.slice
  /etc/systemd/system/vanilla-dream-radio-api.service
  /etc/systemd/system/vanilla-dream-radio-liquidsoap.service
  /etc/systemd/system/vanilla-dream-radio-icecast.service
  /etc/systemd/system/vanilla-dream-radio-backup.service
  /etc/systemd/system/vanilla-dream-radio-backup.timer
  /etc/sudoers.d/vanilla-dream-radio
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
git -C "$REL" diff --quiet "$SHA" -- deploy/caddy deploy/dns deploy/systemd || die 'Modified deployment files.'
. "$REL/deploy/caddy/site.sh"
. "$REL/deploy/dns/timers.sh"
prepare_dns_timers || die 'Check DNSHE renewal configuration permissions.'
for unit in "${DNS_UNITS[@]}"; do
  CONFIG_NAMES+=("$unit")
  CONFIG_PATHS+=("/etc/systemd/system/vanilla-dream-radio-$unit")
done
snapshot_config || die "could not snapshot current configuration"
radio_site_boundary /etc/caddy || die 'Check the existing Caddy sites/*.caddy import and radio site path.'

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
if ! grep -q '^VD_PLAYLIST_COVER_DIR=' "$STAGE/env"; then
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
bash -c 'set -a; . "$1"; set +a' _ "$STAGE/env" || die "invalid environment file in release"
install -o root -g root -m 0644 "$REL/radio/liquidsoap.liq" "$STAGE/liquidsoap.liq"
install -o root -g root -m 0644 "$REL/deploy/systemd/vanilla-dream-radio.slice" "$STAGE/vanilla-dream-radio.slice"
for unit in api liquidsoap icecast backup; do
  install -o root -g root -m 0644 "$REL/deploy/systemd/vanilla-dream-radio-$unit.service" "$STAGE/vanilla-dream-radio-$unit.service"
done
install -o root -g root -m 0644 "$REL/deploy/systemd/vanilla-dream-radio-backup.timer" "$STAGE/vanilla-dream-radio-backup.timer"
install -o root -g root -m 0440 "$REL/deploy/sudoers/vanilla-dream-radio" "$STAGE/sudoers"
install -o root -g root -m 0644 "$REL/deploy/logrotate/vanilla-dream-radio" "$STAGE/logrotate"
install -o root -g root -m 0644 "$REL/deploy/tmpfiles/vanilla-dream-radio.conf" "$STAGE/tmpfiles"

if [[ -f "$ETC_DIR/icecast.xml" ]]; then
  cp -a "$ETC_DIR/icecast.xml" "$STAGE/icecast.xml"
  if [[ -f /var/lib/vanilla-dream-radio/app.db ]]; then
    "$APP_DIR/venv/bin/python" - /var/lib/vanilla-dream-radio/app.db "$STAGE/icecast.xml" <<'PY'
import re
import sqlite3
import sys

db_path, cfg_path = sys.argv[1], sys.argv[2]
conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)


def setting(key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row and row[0] is not None else default


values = {
    "stream-name": setting("station_name", "Vanilla Dream Radio"),
    "stream-description": setting("station_description", ""),
    "stream-url": setting("public_base_url", ""),
    "genre": setting("station_genre", ""),
}


def escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


with open(cfg_path, encoding="utf-8") as fh:
    text = fh.read()
for tag, value in values.items():
    text = re.sub(rf"<{tag}>.*?</{tag}>", f"<{tag}>{escape(value)}</{tag}>", text, count=1, flags=re.S)
with open(cfg_path, "w", encoding="utf-8") as fh:
    fh.write(text)
print("icecast metadata:", values["stream-name"])
PY
    "$APP_DIR/venv/bin/python" - "$STAGE/icecast.xml" <<'PY'
import sys, xml.etree.ElementTree as ET
ET.parse(sys.argv[1])
PY
  fi
fi

NEW_LIQ_SHA="$(sha256sum "$STAGE/liquidsoap.liq" | cut -d' ' -f1)"
SCRIPT_CHANGED=0
[[ -n "$OLD_LIQ_SHA" && "$OLD_LIQ_SHA" != "$NEW_LIQ_SHA" ]] && SCRIPT_CHANGED=1
NEW_UNIT_SHA="$(sha256sum "$STAGE/vanilla-dream-radio-liquidsoap.service" | cut -d' ' -f1)"
UNIT_CHANGED=0
[[ -n "$OLD_UNIT_SHA" && "$OLD_UNIT_SHA" != "$NEW_UNIT_SHA" ]] && UNIT_CHANGED=1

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
sudo -u "$RADIO_USER" /opt/vanilla-dream-radio/venv/bin/python - "$BACKUP_DIR" "$STAMP" <<'PY' || die "pre-deploy backup failed"
import sqlite3, sys, pathlib
dest_dir = pathlib.Path(sys.argv[1]); stamp = sys.argv[2]
src = pathlib.Path('/var/lib/vanilla-dream-radio/app.db')
if not src.exists():
    print('no database yet, nothing to back up')
    raise SystemExit(0)
dst = dest_dir / f'app-{stamp}.db'
s = sqlite3.connect(f'file:{src}?mode=ro', uri=True)
o = sqlite3.connect(dst)
with o:
    s.backup(o)
o.close(); s.close()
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
install -d -o "$RADIO_USER" -g "$RADIO_USER" -m 0755 /srv/vanilla-dream-radio/covers/playlists
install -d -o "$RADIO_USER" -g "$RADIO_USER" -m 0750 /srv/vanilla-dream-radio/music/.pending
install -d -o "$RADIO_USER" -g "$RADIO_USER" -m 0750 /var/lib/vanilla-dream-radio
install -d -o "$RADIO_USER" -g "$RADIO_USER" -m 0750 /var/lib/vanilla-dream-radio/exports
# The settings table stores the ANU API key. Keep the database and its WAL/SHM
# sidecars private to the service user; root keeps access for backups.
for db_file in /var/lib/vanilla-dream-radio/app.db /var/lib/vanilla-dream-radio/app.db-wal /var/lib/vanilla-dream-radio/app.db-shm; do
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
for unit in api liquidsoap icecast backup; do
  install -o root -g root -m 0644 "$STAGE/vanilla-dream-radio-$unit.service" "/etc/systemd/system/vanilla-dream-radio-$unit.service"
done
install -o root -g root -m 0644 "$STAGE/vanilla-dream-radio-backup.timer" /etc/systemd/system/vanilla-dream-radio-backup.timer
install -o root -g root -m 0440 "$STAGE/sudoers" /etc/sudoers.d/vanilla-dream-radio
install -o root -g root -m 0644 "$STAGE/logrotate" /etc/logrotate.d/vanilla-dream-radio
install -o root -g root -m 0644 "$STAGE/tmpfiles" /etc/tmpfiles.d/vanilla-dream-radio.conf
if [[ -f "$STAGE/icecast.xml" ]]; then
  before_ice="$(sha256sum "$ETC_DIR/icecast.xml" 2>/dev/null | cut -d' ' -f1 || true)"
  install -o "$RADIO_USER" -g "$RADIO_USER" -m 0640 "$STAGE/icecast.xml" "$ETC_DIR/icecast.xml"
  after_ice="$(sha256sum "$ETC_DIR/icecast.xml" | cut -d' ' -f1)"
  if [[ "$before_ice" != "$after_ice" ]] && systemctl is-active --quiet vanilla-dream-radio-icecast.service; then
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

log "Starting API"
systemctl start vanilla-dream-radio-api.service
API_STARTED=1
ok=0
for _ in $(seq 1 40); do
  if api_healthy; then ok=1; break; fi
  sleep 0.5
done
if [[ $ok -ne 1 ]]; then
  journalctl -u vanilla-dream-radio-api.service -n 40 --no-pager || true
  rollback_release "API/migration health check failed"
  die "new release is not healthy — previous backend and frontend restored"
fi

# The engine only restarts when it was running before this deploy and the
# engine script/unit actually changed. A stopped station stays stopped.
ENGINE_RESTARTED=0
if engine_restart_needed "$ENGINE_WAS_ACTIVE" "$SCRIPT_CHANGED" "$UNIT_CHANGED"; then
  log "Restarting the engine (script/unit changed)"
  ENGINE_PROCESS_UPDATED=1
  if ! systemctl restart vanilla-dream-radio-liquidsoap.service; then
    rollback_release "engine did not restart with the new configuration"
    die "engine restart failed — previous release restored"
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

# Verify the actual runtime, not only an HTTP 200. A backend-only or
# frontend-only release must still expose a live mount when the station is
# supposed to be playing with music.
if [[ "$ENGINE_WAS_ACTIVE" == "1" ]]; then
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
      rollback_release "Icecast mount /radio.mp3 is missing"
      die "stream mount is missing — previous release restored"
    fi
    audio_state="$(stream_audio_state)"
    log "Audio probe: $audio_state"
    if [[ "$audio_state" == "no" ]]; then
      rollback_release "mounted stream carries digital silence"
      die "stream is silent — previous release restored"
    fi
  fi
fi

log "Checking Caddy, Adminbot, Icecast and backup"
systemctl is-active --quiet vanilla-dream-radio-icecast.service || {
  rollback_release "Icecast is not active"
  die "Icecast is not active — previous release restored"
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
  || rollback_and_die 'Radio site validation, reload or health check failed.'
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
# Production permission check (the settings table contains the ANU key):
#   stat -c '%a %U:%G %n' /var/lib/vanilla-dream-radio /var/lib/vanilla-dream-radio/app.db*
printf '  database permissions: %s\n' \
  "$(stat -c '%a %U:%G' /var/lib/vanilla-dream-radio/app.db 2>/dev/null || echo unavailable)"
