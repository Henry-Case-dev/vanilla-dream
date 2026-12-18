#!/usr/bin/env bash
# Narrow privileged helper for the Vanilla Dream Radio station runtime.
#
# Installed root-owned as /usr/local/sbin/vd-stationctl. In production the
# root provision worker (deploy/provision_worker.py, separate systemd unit
# outside the gateway mount namespace) calls this helper with a fixed argv;
# the gateway itself does not run it. Manual/recovery operators may also call
# it as root. It accepts a fixed vocabulary, validates station IDs with
# ^st_[a-f0-9]+$, constructs systemd unit names itself and never evaluates
# caller-provided shell/systemctl arguments or arbitrary paths.
#
# Unit operations:
#   vd-stationctl start|stop|restart|status station <station_id>
#   vd-stationctl start|stop|restart|status engine  <station_id>
#   (the two positional arguments kind/id may also be supplied as id/kind)
#
# Provisioning operations (called by the platform gateway for station lifecycle):
#   vd-stationctl provision <station_id> <slug> <port> <name>
#   vd-stationctl deprovision <station_id>
#   vd-stationctl fix-ownership <station_id>
#   vd-stationctl sync-icecast
#   vd-stationctl platform-recovery <operation_id>  (queues fixed oneshot only)
#
# fix-ownership repairs only /srv/vanilla-dream-radio/stations/<id> after a
# platform restore: recursive chown -R station_uid:vdradio_gid (without
# following symlinks), dirs 2770, files group rw with other=0; /etc config is
# not touched.
#
# VDR_PREFIX/VDR_SYSTEMCTL are honored only for isolated verification; sudo
# resets the environment in production.
set -Eeuo pipefail

STATION_ID_RE='^st_[a-f0-9]+$'
SLUG_RE='^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$'
ACTION_RE='^(start|stop|restart|status)$'
OPERATION_ID_RE='^op_[a-f0-9]{16}$'

prefix="${VDR_PREFIX:-}"
if [[ -n "$prefix" ]]; then
  [[ "$prefix" == /* && ! -L "$prefix" ]] || { echo "invalid test prefix" >&2; exit 2; }
  ETC_DIR="$prefix/etc/vanilla-dream-radio"
  STATION_ROOT="$prefix/srv/vanilla-dream-radio/stations"
  APP_DIR="$prefix/opt/vanilla-dream-radio"
  RELEASE_DIR="${VDR_RELEASE_DIR:-$APP_DIR/current}"
  SYSTEMCTL_BIN="${VDR_SYSTEMCTL:-/usr/bin/systemctl}"
  PYTHON_BIN="${VDR_PYTHON:-python3}"
  PLATFORM_SECRET="${VDR_PLATFORM_SECRET:-$prefix/var/lib/vanilla-dream-radio/platform.secret}"
else
  ETC_DIR=/etc/vanilla-dream-radio
  STATION_ROOT=/srv/vanilla-dream-radio/stations
  APP_DIR=/opt/vanilla-dream-radio
  RELEASE_DIR="$APP_DIR/current"
  SYSTEMCTL_BIN=/usr/bin/systemctl
  PYTHON_BIN=/usr/bin/python3
  PLATFORM_SECRET=/var/lib/vanilla-dream-radio/platform.secret
fi

die() { printf 'vd-stationctl: %s\n' "$*" >&2; exit 2; }

require_root() {
  if [[ -z "$prefix" && $EUID -ne 0 ]]; then
    die "must be run as root"
  fi
}

validate_id() {
  local id="$1"
  [[ "$id" =~ $STATION_ID_RE ]] || die "invalid station id"
  ((${#id} <= 24)) || die "station id is too long"
  [[ "$id" != *$'\n'* && "$id" != *$'\r'* ]] || die "invalid station id"
}

validate_slug() {
  [[ "$1" =~ $SLUG_RE ]] || die "invalid station slug"
}

validate_port() {
  [[ "$1" =~ ^[0-9]+$ ]] || die "invalid station port"
  ((10#$1 >= 8201 && 10#$1 <= 8999)) || die "station port out of range"
}

validate_name() {
  local name="$1"
  ((${#name} <= 200)) || die "station name is too long"
  [[ "$name" != *$'\n'* && "$name" != *$'\r'* && "$name" != *'"'* && "$name" != *'\'* && "$name" != *'#{'* ]] \
    || die "invalid station name"
}

unit_for() {
  local kind="$1" id="$2"
  case "$kind" in
    station) printf 'vanilla-dream-radio-station@%s.service' "$id" ;;
    engine) printf 'vanilla-dream-radio-liquidsoap@%s.service' "$id" ;;
    *) die "invalid unit kind" ;;
  esac
}

run_systemctl() {
  [[ -x "$SYSTEMCTL_BIN" ]] || die "systemctl is unavailable"
  "$SYSTEMCTL_BIN" "$@"
}

provision_python() {
  local script="$RELEASE_DIR/deploy/station_provision.py"
  [[ -f "$script" && ! -L "$script" ]] || die "station provision helper is missing"
  "$PYTHON_BIN" -IB "$script" "$@"
}

ensure_fpcalc_available() {
  command -v fpcalc >/dev/null 2>&1 && return 0
  [[ -z "$prefix" ]] || return 0
  command -v apt-get >/dev/null 2>&1 || return 0
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends libchromaprint-tools >/dev/null 2>&1 || true
}

if (($# < 1)); then
  die "usage: vd-stationctl <start|stop|restart|status|provision|deprovision|fix-ownership|sync-icecast> ..."
fi

action="$1"
shift

station_deleting() {
  local id="$1" db="${prefix}/var/lib/vanilla-dream-radio/platform.db"
  [[ -f "$db" ]] || return 1
  "$PYTHON_BIN" - "$db" "$id" "$RELEASE_DIR/deploy" <<'PY'
import sys
from pathlib import Path
try:
    sys.path.insert(0, sys.argv[3])
    from sqlite_snapshot import snapshot_connection
    conn = snapshot_connection(Path(sys.argv[1]), timeout=3.0, prefix=".vd-stationctl-")
    try:
        row = conn.execute(
            "SELECT deleting FROM stations WHERE id = ?", (sys.argv[2],)
        ).fetchone()
    finally:
        conn.close()
    ok = bool(row and int(row[0] or 0) == 1)
except Exception:
    ok = False
raise SystemExit(0 if ok else 1)
PY
}

auto_provision() {
  local id="$1" env_path="$ETC_DIR/stations/$1/env"
  if [[ ! -f "$env_path" ]]; then
    ensure_fpcalc_available
    provision_python ensure-from-platform \
      --id "$id" --etc-dir "$ETC_DIR" --station-root "$STATION_ROOT" \
      --env-file "$ETC_DIR/env" --platform-secret "$PLATFORM_SECRET"
  fi
}

fix_ownership() {
  local id="$1"
  local -a extra=()
  if [[ -n "$prefix" ]]; then extra+=(--no-create-user); fi
  provision_python fix-ownership --id "$id" --station-root "$STATION_ROOT" "${extra[@]}"
}

station_state_snapshot() {
  local id="$1" db="$STATION_ROOT/$1/app.db"
  if [[ ! -f "$db" ]]; then
    printf '%s\n' 'e30='
    return 0
  fi
  "$PYTHON_BIN" - "$db" <<'PY'
import base64, json, sqlite3, sys
MANAGED_KEYS = (
    "desired_state",
    "_stopping",
    "_engine_suspect_since",
    "_engine_recovery_blocked",
    "_engine_recovery_attempts",
    "_last_engine_recovery",
    "_engine_failures",
    "engine_last_error",
    "_engine_last_error_id",
    "_engine_last_error_correlation_id",
    "_engine_sync_error",
    "_platform_bitrate_restart_required",
    "_engine_start_at",
    "_engine_start_synced",
    "_engine_audio_state",
    "_engine_audio_checked_at",
    "_sync_warned",
    "_last_auto_start",
    "_engine_active_since",
)
snapshot = {}
try:
    conn = sqlite3.connect(sys.argv[1], timeout=5)
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        placeholders = ",".join("?" for _ in MANAGED_KEYS)
        rows = conn.execute(
            f"SELECT key, value FROM settings WHERE key IN ({placeholders})",
            MANAGED_KEYS,
        ).fetchall()
        snapshot = {str(key): value for key, value in rows}
    finally:
        conn.close()
except Exception:
    snapshot = {}
payload = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
print(base64.b64encode(payload.encode("utf-8")).decode("ascii"))
PY
}

station_mark_desired() {
  local id="$1" desired="$2" db="$STATION_ROOT/$1/app.db"
  if [[ ! -f "$db" && -z "$prefix" ]]; then
    # A freshly started station backend creates app.db during startup.
    for _ in $(seq 1 50); do
      [[ -f "$db" ]] && break
      sleep 0.1
    done
  fi
  [[ -f "$db" ]] || return 0
  "$PYTHON_BIN" - "$db" "$desired" <<'PY'
import sqlite3, sys
PLAYING_CLEAR = (
    "_engine_suspect_since",
    "_engine_recovery_blocked",
    "_engine_recovery_attempts",
    "_last_engine_recovery",
    "_engine_failures",
    "engine_last_error",
    "_engine_last_error_id",
    "_engine_last_error_correlation_id",
    "_engine_sync_error",
    "_platform_bitrate_restart_required",
    "_stopping",
    "_engine_start_at",
    "_engine_start_synced",
    "_engine_audio_state",
    "_engine_audio_checked_at",
    "_sync_warned",
    "_last_auto_start",
    "_engine_active_since",
)
STOPPED_CLEAR = (
    "_engine_active_since",
    "_engine_start_at",
    "_engine_start_synced",
    "_engine_sync_error",
    "_platform_bitrate_restart_required",
    "_engine_suspect_since",
    "_engine_recovery_blocked",
    "_engine_recovery_attempts",
    "_last_engine_recovery",
    "_engine_failures",
    "_engine_audio_state",
    "_engine_audio_checked_at",
    "_sync_warned",
    "_last_auto_start",
)
import time
last_error_type = None
for attempt in range(5):
    try:
        conn = sqlite3.connect(sys.argv[1], timeout=10)
        try:
            conn.execute("PRAGMA busy_timeout = 10000")
            desired = sys.argv[2]
            with conn:
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES('desired_state', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (desired,),
                )
                keys = PLAYING_CLEAR if desired == "playing" else STOPPED_CLEAR
                conn.execute(
                    "DELETE FROM settings WHERE key IN (%s)" % ",".join("?" for _ in keys),
                    keys,
                )
                if desired == "stopped":
                    conn.execute(
                        "INSERT INTO settings(key, value) VALUES('_stopping', '1') "
                        "ON CONFLICT(key) DO UPDATE SET value = '1'"
                    )
        finally:
            conn.close()
        last_error_type = None
        break
    except Exception as exc:
        last_error_type = type(exc).__name__
        time.sleep(0.2)
if last_error_type is not None:
    # Never report a successful lifecycle transition if the station DB could
    # not be marked; the platform fails/restores instead of leaving a stale
    # desired_state=playing behind.
    print(f"station state update failed: {last_error_type}", file=sys.stderr)
    raise SystemExit(1)
PY
}

station_restore_state() {
  local id="$1" snapshot="${2:-}" db="$STATION_ROOT/$1/app.db"
  [[ -f "$db" ]] || return 0
  "$PYTHON_BIN" - "$db" "$snapshot" <<'PY'
import base64, json, sqlite3, sys
MANAGED_KEYS = (
    "desired_state",
    "_stopping",
    "_engine_suspect_since",
    "_engine_recovery_blocked",
    "_engine_recovery_attempts",
    "_last_engine_recovery",
    "_engine_failures",
    "engine_last_error",
    "_engine_last_error_id",
    "_engine_last_error_correlation_id",
    "_engine_sync_error",
    "_platform_bitrate_restart_required",
    "_engine_start_at",
    "_engine_start_synced",
    "_engine_audio_state",
    "_engine_audio_checked_at",
    "_sync_warned",
    "_last_auto_start",
    "_engine_active_since",
)
try:
    raw = base64.b64decode(sys.argv[2].strip().encode("ascii"), validate=True)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("invalid snapshot")
except Exception:
    raise SystemExit(0)
managed = set(MANAGED_KEYS)
snapshot = {
    str(key): value for key, value in data.items() if str(key) in managed
}
try:
    conn = sqlite3.connect(sys.argv[1], timeout=5)
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        with conn:
            placeholders = ",".join("?" for _ in MANAGED_KEYS)
            conn.execute(
                f"DELETE FROM settings WHERE key IN ({placeholders})",
                MANAGED_KEYS,
            )
            for key, value in snapshot.items():
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?)",
                    (key, value),
                )
    finally:
        conn.close()
except Exception:
    pass
PY
}

stop_engine_unit_or_ok() {
  local unit="$1"
  if run_systemctl disable --now "$unit" >/dev/null 2>&1; then
    return 0
  fi
  local state=""
  state="$("$SYSTEMCTL_BIN" is-active "$unit" 2>/dev/null || true)"
  state="${state%%$'\n'*}"
  [[ "$state" == "inactive" || "$state" == "failed" ]]
}

case "$action" in
  start|stop|restart|status)
    # Platform runtime contract: vd-stationctl start|stop|restart <station_id>.
    # Explicit per-unit form is kept for deploy/recovery:
    #   vd-stationctl start|stop|restart|status station|engine <station_id>
    if (($# == 1)); then
      id="$1"
      validate_id "$id"
      require_root
      if [[ "$action" == status ]]; then
        exec "$SYSTEMCTL_BIN" is-active "vanilla-dream-radio-station@$id.service"
      fi
      snapshot="$(station_state_snapshot "$id")"
      if [[ "$action" == start || "$action" == restart ]]; then
        auto_provision "$id"
        fix_ownership "$id" >/dev/null
        run_systemctl enable "vanilla-dream-radio-station@$id.service" >/dev/null 2>&1 || true
        run_systemctl "$action" "vanilla-dream-radio-station@$id.service"
        # Mark playing only after the backend exists/started; the lifecycle
        # `start` action is for on-air playback, whereas explicit
        # `start station <id>` / platform `start_backend` never starts engine.
        station_mark_desired "$id" playing
        run_systemctl enable "vanilla-dream-radio-liquidsoap@$id.service" >/dev/null 2>&1 || true
        if [[ "$action" == start ]]; then
          if ! run_systemctl start "vanilla-dream-radio-liquidsoap@$id.service"; then
            station_restore_state "$id" "$snapshot"
            die "engine start failed"
          fi
        else
          if ! run_systemctl restart "vanilla-dream-radio-liquidsoap@$id.service"; then
            station_restore_state "$id" "$snapshot"
            die "engine restart failed"
          fi
        fi
        exit 0
      fi
      # stop: stop only the encoder/stream so management stays available;
      # a station being deleted also stops its backend and removes only its
      # own isolated runtime data/config/mount through the provisioning helper.
      # Mark desired stopped before stopping the engine so the scheduler can
      # never auto-start it back while the stop is in flight.
      station_mark_desired "$id" stopped
      if ! stop_engine_unit_or_ok "vanilla-dream-radio-liquidsoap@$id.service"; then
        station_restore_state "$id" "$snapshot"
        die "engine stop failed"
      fi
      if station_deleting "$id"; then
        run_systemctl stop "vanilla-dream-radio-station@$id.service" >/dev/null 2>&1 || true
        run_systemctl disable "vanilla-dream-radio-station@$id.service" >/dev/null 2>&1 || true
        # Removal failure must propagate so the platform keeps the tombstone
        # repairable instead of claiming deletion success.
        provision_python remove \
          --id "$id" --etc-dir "$ETC_DIR" --station-root "$STATION_ROOT" \
          --env-file "$ETC_DIR/env"
        exit 0
      fi
      exit 0
    fi
    (($# == 2)) || die "usage: vd-stationctl $action <station|engine> <station_id>"
    a="$1"; b="$2"
    if [[ "$a" == station || "$a" == engine ]]; then
      kind="$a"; id="$b"
    elif [[ "$b" == station || "$b" == engine ]]; then
      kind="$b"; id="$a"
    else
      die "invalid unit kind"
    fi
    validate_id "$id"
    require_root
    unit="$(unit_for "$kind" "$id")"
    if [[ "$action" == status ]]; then
      exec "$SYSTEMCTL_BIN" is-active "$unit"
    fi
    exec "$SYSTEMCTL_BIN" "$action" "$unit"
    ;;
  provision)
    (($# == 4)) || die "usage: vd-stationctl provision <station_id> <slug> <port> <name>"
    id="$1"; slug="$2"; port="$3"; name="$4"
    validate_id "$id"; validate_slug "$slug"; validate_port "$port"; validate_name "$name"
    require_root
    ensure_fpcalc_available
    # Provisioning creates dirs/user/env/config and enables the station unit
    # only; it never starts the station backend or the encoder/engine.
    provision_python ensure \
      --id "$id" --slug "$slug" --port "$port" --name "$name" \
      --etc-dir "$ETC_DIR" --station-root "$STATION_ROOT" \
      --env-file "$ETC_DIR/env" --platform-secret "$PLATFORM_SECRET"
    if [[ -n "$prefix" ]]; then
      run_systemctl enable "vanilla-dream-radio-station@$id.service" >/dev/null 2>&1 || true
    else
      run_systemctl enable "vanilla-dream-radio-station@$id.service" >/dev/null
    fi
    ;;
  deprovision)
    (($# == 1)) || die "usage: vd-stationctl deprovision <station_id>"
    id="$1"
    validate_id "$id"
    require_root
    run_systemctl stop "vanilla-dream-radio-liquidsoap@$id.service" >/dev/null 2>&1 || true
    run_systemctl stop "vanilla-dream-radio-station@$id.service" >/dev/null 2>&1 || true
    run_systemctl disable "vanilla-dream-radio-station@$id.service" >/dev/null 2>&1 || true
    run_systemctl disable "vanilla-dream-radio-liquidsoap@$id.service" >/dev/null 2>&1 || true
    # The root deprovision path must refresh icecast.xml and SIGHUP the
    # active shared Icecast (never restart it), so do not pass
    # --no-systemctl here.
    provision_python remove \
      --id "$id" --etc-dir "$ETC_DIR" --station-root "$STATION_ROOT" \
      --env-file "$ETC_DIR/env"
    ;;
  fix-ownership)
    (($# == 1)) || die "usage: vd-stationctl fix-ownership <station_id>"
    id="$1"
    validate_id "$id"
    require_root
    fix_ownership "$id"
    ;;
  platform-recovery)
    (($# == 1)) || die "usage: vd-stationctl platform-recovery <operation_id>"
    op="$1"
    [[ "$op" =~ $OPERATION_ID_RE ]] || die "invalid operation id"
    require_root
    run_systemctl start --no-block "vanilla-dream-radio-platform-recovery@$op.service"
    ;;
  sync-icecast)
    (($# == 0)) || die "usage: vd-stationctl sync-icecast"
    require_root
    script="$RELEASE_DIR/deploy/icecast_config.py"
    template="$RELEASE_DIR/deploy/icecast.xml.template"
    [[ -f "$script" && ! -L "$script" && -f "$template" && ! -L "$template" ]] \
      || die "Icecast configuration helper is missing"
    "$PYTHON_BIN" -IB "$script" render \
      --template "$template" --env-file "$ETC_DIR/env" \
      --stations-dir "$ETC_DIR/stations" --etc-dir "$ETC_DIR" \
      --output "$ETC_DIR/icecast.xml"
    if [[ -x "$SYSTEMCTL_BIN" ]] && "$SYSTEMCTL_BIN" is-active --quiet vanilla-dream-radio-icecast.service; then
      "$SYSTEMCTL_BIN" kill -s HUP vanilla-dream-radio-icecast.service
    fi
    ;;
  *)
    die "action not allowed"
    ;;
esac
