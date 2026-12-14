#!/usr/bin/env bash
# Install, upgrade or restore the Vanilla Dream Radio hidden DNS primary.
#
# Operational tooling only: deploy/install.sh and deploy/update.sh never call
# this script, so an ordinary application release never starts or restarts BIND.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  install_primary.sh --stage DIR --zone ZONE --serial N --primary IP --origin IP
                     --rname MAIL [--mname NAME] [--previous ZONE_FILE]
                     [--peer NS XFR_SOURCE_IP NOTIFY_IP TSIG_NAME_OR_DASH]...
  install_primary.sh --restore ARCHIVE [--from-version NAME] [--restore-state]

Optional:
  --check-only         stage and validate only; do not switch `current` or touch systemd
  --stop-system-named  allow disabling the distribution named.service that owns port 53
  --self-test          after activation query the local daemon for SOA, apex A and a
                       refused unkeyed AXFR (needs dig)
  --prefix DIR         use DIR as the filesystem root (isolated verification only)
  -h, --help           show this help

The generated configuration contains absolute paths, so a version keeps the
directory it was generated for. Deploy a change in a new version directory.
EOF
}

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
log() { printf '%s\n' "$*"; }

PREFIX=
stage=
archive=
check_only=0
stop_system_named=0
want_self_test=0
restore_state=0
from_version=
gen_args=()

while (($#)); do
  case $1 in
    --stage)
      (($# >= 2)) || die '--stage needs a path'
      stage=${2%/}
      [[ -n $stage ]] || die '--stage must name a version directory'
      shift 2 ;;
    --restore)
      (($# >= 2)) || die '--restore needs an archive path'
      archive=$2; shift 2 ;;
    --prefix)
      (($# >= 2)) || die '--prefix needs a path'
      [[ $2 == /* ]] || die '--prefix must be an absolute path'
      PREFIX=${2%/}
      shift 2 ;;
    --check-only) check_only=1; shift ;;
    --stop-system-named) stop_system_named=1; shift ;;
    --self-test) want_self_test=1; shift ;;
    --restore-state) restore_state=1; shift ;;
    --from-version)
      (($# >= 2)) || die '--from-version needs a name'
      from_version=$2; shift 2 ;;
    --zone|--serial|--primary|--origin|--mname|--rname|--previous)
      (($# >= 2)) || die "$1 needs a value"
      gen_args+=("$1" "$2"); shift 2 ;;
    --peer)
      (($# >= 5)) || die '--peer needs NS, transfer source, NOTIFY target and TSIG name (or -)'
      gen_args+=("$1" "$2" "$3" "$4" "$5"); shift 5 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; die "unknown option: $1" ;;
  esac
done

[[ -n $stage || -n $archive ]] || { usage >&2; exit 2; }
[[ -z $stage || -z $archive ]] || die 'use either --stage or --restore, not both'
[[ -z $from_version || -n $archive ]] || die '--from-version only applies to --restore'
[[ $restore_state == 0 || -n $archive ]] || die '--restore-state only applies to --restore'
if [[ -z $PREFIX && $EUID -ne 0 ]]; then
  die 'run as root; use --prefix for isolated verification'
fi

BASE=${PREFIX}/etc/bind/vanilla-dream
LINK=$BASE/current
RESTORE_TMP=
trap 'if [[ -n ${RESTORE_TMP:-} ]]; then rm -rf -- "$RESTORE_TMP"; fi' EXIT
CACHE_DIR=${PREFIX}/var/cache/bind
UNIT=vanilla-dream-radio-dns-primary.service
UNIT_PATH=${PREFIX}/etc/systemd/system/$UNIT
GROUP=${VD_DNS_GROUP:-bind}
HERE=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
PREPARE=$HERE/prepare.py
UNIT_SOURCE=$HERE/../systemd/$UNIT
PYTHON=${PYTHON:-python3}

# Ownership only means something on the real host: an isolated prefix is
# usually built by a non-root user for verification.
own() {
  local path=$1 spec=$2
  [[ -n $PREFIX ]] || chown -- "$spec" "$path"
}

zone_of() {
  # shellcheck disable=SC2016  # the sed program, not the shell, reads $ORIGIN
  sed -n '1s/^\$ORIGIN \(.*\)\.$/\1/p' "$1"
}
serial_of() { sed -n 's/.*( \([0-9]\{1,10\}\) .*/\1/p' "$1"; }

ensure_bind() {
  if command -v named-checkconf >/dev/null 2>&1 && command -v named-checkzone >/dev/null 2>&1; then
    return 0
  fi
  [[ -z $PREFIX ]] || die 'named-checkconf/named-checkzone are missing; install bind9-utils for an isolated check'
  command -v apt-get >/dev/null 2>&1 || die 'install the bind9 utilities (named-checkconf, named-checkzone) first'
  log 'Installing bind9 and its utilities; the package also provides named-checkconf'
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    bind9 bind9-utils bind9-dnsutils
  command -v named-checkconf >/dev/null 2>&1 || die 'named-checkconf is still missing after installing bind9'
}

stop_stock_named() {
  [[ -n $PREFIX ]] && return 0
  command -v systemctl >/dev/null 2>&1 || return 0
  if systemctl is-active --quiet named.service 2>/dev/null; then
    [[ $stop_system_named == 1 ]] \
      || die 'named.service (distribution default) is active on port 53; re-run with --stop-system-named'
    log 'Disabling the distribution named.service; port 53 stays with the hidden primary'
    systemctl disable --now named.service
  elif systemctl is-enabled --quiet named.service 2>/dev/null; then
    log 'WARNING: named.service is enabled but inactive; it would take port 53 after a reboot'
  fi
}

ensure_groups() {
  [[ -n $PREFIX ]] && return 0
  getent group "$GROUP" >/dev/null 2>&1 || die "group $GROUP is missing; install bind9 first"
  getent passwd bind >/dev/null 2>&1 || die 'user bind is missing; install bind9 first'
}

ensure_base() {
  [[ -d $BASE ]] || install -d -m 2755 "$BASE"
  own "$BASE" "root:$GROUP"
  chmod 2755 "$BASE"
}

ensure_cache_dir() {
  [[ -d $CACHE_DIR ]] && return 0
  log "Creating the BIND cache directory $CACHE_DIR"
  install -d -m 0775 "$CACHE_DIR"
  own "$CACHE_DIR" "root:$GROUP"
}

key_names() {
  local index
  for ((index = 0; index < ${#gen_args[@]}; index++)); do
    if [[ ${gen_args[index]} == --peer ]]; then
      printf '%s\n' "${gen_args[index + 4]}"
    fi
  done | sed '/^-$/d'
}

require_keys() {
  local dir=$1 name file
  while IFS= read -r name; do
    [[ -n $name ]] || continue
    file=$dir/keys/$name.conf
    [[ -f $file && ! -L $file ]] \
      || die "missing TSIG include $file; restore keys/$name.conf from the private backup (docs/DNS.md)"
  done < <(key_names)
}

normalize_stage() {
  local dir=$1 file
  own "$dir" "root:$GROUP"
  chmod 2750 "$dir"
  for file in "$dir"/*.conf "$dir"/radio.zone; do
    [[ -f $file && ! -L $file ]] || continue
    own "$file" "root:$GROUP"
    chmod 0644 "$file"
  done
  for file in "$dir"/check-*.conf; do
    [[ -f $file && ! -L $file ]] || continue
    chmod 0600 "$file"
  done
  if [[ -d $dir/keys ]]; then
    own "$dir/keys" "root:$GROUP"
    chmod 2750 "$dir/keys"
    for file in "$dir"/keys/*.conf; do
      [[ -f $file && ! -L $file ]] || continue
      own "$file" "root:$GROUP"
      chmod 0640 "$file"
    done
  fi
}

validate_stage() {
  local dir=$1 zone cache
  zone=$(zone_of "$dir/radio.zone")
  [[ -n $zone ]] || die "$dir/radio.zone has no ORIGIN line"
  named-checkzone "$zone" "$dir/radio.zone"
  cache=$(sed -n 's/^    directory "\(.*\)";$/\1/p' "$dir/primary.conf")
  if [[ -n $cache && -d $cache ]]; then
    named-checkconf -z "$dir/primary.conf"
  elif [[ -n $PREFIX ]]; then
    log "Isolated prefix: skipped named-checkconf for a missing cache directory $cache"
  else
    die "the cache directory $cache from primary.conf is missing"
  fi
}

switch_current() {
  local target=$1
  ln -sfn "$target" "$LINK.tmp"
  mv -Tf "$LINK.tmp" "$LINK"
}

wait_active() {
  local _
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    if systemctl is-active --quiet "$UNIT"; then
      return 0
    fi
    sleep 0.5
  done
  return 1
}

activate() {
  local reload=$1 unit_changed=0
  if [[ ! -f $UNIT_PATH ]] || ! cmp -s "$UNIT_SOURCE" "$UNIT_PATH"; then
    install -D -m 0644 "$UNIT_SOURCE" "$UNIT_PATH"
    own "$UNIT_PATH" root:root
    unit_changed=1
  fi
  systemctl daemon-reload || return 1
  systemctl enable "$UNIT" || return 1
  if [[ $reload == 1 || $unit_changed == 1 ]]; then
    systemctl restart "$UNIT" || return 1
  elif ! systemctl is-active --quiet "$UNIT"; then
    systemctl start "$UNIT" || return 1
  fi
  wait_active
}

rollback() {
  local previous=$1
  if [[ $previous == "$stage" ]]; then
    die "the active configuration $stage failed verification; it was not changed"
  fi
  if [[ -n $previous ]]; then
    log "Restoring the previous configuration $previous"
    switch_current "$previous" || die "could not restore $previous"
    systemctl restart "$UNIT" || true
    wait_active || die "rollback incomplete: $UNIT is not active with $previous"
    die "activation failed; the previous configuration is active again at $previous"
  fi
  rm -f -- "$LINK"
  systemctl disable --now "$UNIT" >/dev/null 2>&1 || true
  die 'activation failed and no previous version existed; the unit is stopped and disabled'
}

verify_live() {
  local dir=$1 zone ip serial answer
  zone=$(zone_of "$dir/radio.zone")
  serial=$(serial_of "$dir/radio.zone")
  ip=$(sed -n 's/^listen-on port 53 { \([^;]*\); };$/\1/p' "$dir/primary.options.conf")
  [[ -n $ip && $ip != none ]] || return 0
  if ! command -v dig >/dev/null 2>&1; then
    log 'dig is missing: skipped the live SOA check'
    return 0
  fi
  local _
  for _ in 1 2 3 4 5; do
    answer=$(dig +short +time=2 +tries=1 "@$ip" "$zone" SOA 2>/dev/null | awk 'NR==1 {print $3}') || answer=
    if [[ $answer == "$serial" ]]; then
      log "Live SOA serial $serial confirmed on $ip"
      return 0
    fi
    sleep 1
  done
  log "the daemon does not serve $zone SOA serial $serial on $ip (got '${answer:-nothing}')"
  return 1
}

self_test_live() {
  local dir=$1 zone ip apex answer
  zone=$(zone_of "$dir/radio.zone")
  apex=$(sed -n 's/^@ IN A \(.*\)$/\1/p' "$dir/radio.zone")
  ip=$(sed -n 's/^listen-on port 53 { \([^;]*\); };$/\1/p' "$dir/primary.options.conf")
  [[ -n $ip && $ip != none ]] || return 0
  command -v dig >/dev/null 2>&1 || die '--self-test needs dig'
  answer=$(dig +time=2 +tries=1 "@$ip" "$zone" SOA 2>&1 || true)
  if ! grep -q 'flags: qr aa' <<<"$answer"; then
    die "the zone $zone is not answered authoritatively by $ip"
  fi
  answer=$(dig +short +time=2 +tries=1 "@$ip" "$zone" A) || answer=
  [[ $answer == "$apex" ]] || die "apex A is '$answer', expected '$apex'"
  answer=$(dig +time=3 +tries=1 AXFR "@$ip" "$zone" 2>&1 || true)
  if grep -qiE 'Transfer failed|status: REFUSED|xfr failure' <<<"$answer"; then
    log 'Unkeyed AXFR is refused as configured'
  else
    die 'AXFR from this host without a key did not fail; investigate allow-transfer immediately'
  fi
}

manifest_value() {
  sed -n "s/^$1=//p" "$2" | head -n 1
}

restore_files() {
  local dir=$1 version=$2 source=$3 file rel
  source=$source/$version
  install -d -m 0750 "$dir"
  own "$dir" "root:$GROUP"
  while IFS= read -r -d '' file; do
    rel=${file#"$source"/}
    if [[ -e $dir/$rel || -L $dir/$rel ]]; then
      cmp -s "$file" "$dir/$rel" || die "existing $dir/$rel differs from the archive; use a new version directory"
      continue
    fi
    install -d -m 0750 -- "$(dirname -- "$dir/$rel")"
    own "$(dirname -- "$dir/$rel")" "root:$GROUP"
    cp -- "$file" "$dir/$rel"
  done < <(find "$source" -type f -print0 | sort -z)
}

restore_state_files() {
  local root=$1 owner=root:root env_owner=root:root
  local renew=$root/etc/vanilla-dream-dns/renew.env state=$root/var/lib/vanilla-dream-dns/registration.json
  local radio_env=$root/etc/vanilla-dream-radio/env
  if [[ -f $renew ]]; then
    install -d -m 0700 "${PREFIX}/etc/vanilla-dream-dns"
    own "${PREFIX}/etc/vanilla-dream-dns" root:root
    if [[ -e ${PREFIX}/etc/vanilla-dream-dns/renew.env ]]; then
      cmp -s "$renew" "${PREFIX}/etc/vanilla-dream-dns/renew.env" \
        || die 'the existing renew.env differs from the archive; resolve it by hand'
    else
      install -m 0600 "$renew" "${PREFIX}/etc/vanilla-dream-dns/renew.env"
      own "${PREFIX}/etc/vanilla-dream-dns/renew.env" root:root
      log 'Restored /etc/vanilla-dream-dns/renew.env (0600)'
    fi
  fi
  if [[ -f $radio_env ]]; then
    if [[ -L ${PREFIX}/etc/vanilla-dream-radio/env ]]; then
      die 'the existing radio env is a symlink; resolve it by hand before restoring'
    fi
    if getent group vdradio >/dev/null 2>&1; then
      env_owner=root:vdradio
    else
      log 'WARNING: group vdradio is missing; restoring the radio env as root:root'
    fi
    install -d -m 0750 "${PREFIX}/etc/vanilla-dream-radio"
    own "${PREFIX}/etc/vanilla-dream-radio" "$env_owner"
    if [[ -e ${PREFIX}/etc/vanilla-dream-radio/env ]]; then
      cmp -s "$radio_env" "${PREFIX}/etc/vanilla-dream-radio/env" \
        || die 'the existing /etc/vanilla-dream-radio/env differs from the archive; compare the DNS monitor settings by hand and merge them (docs/DNS.md)'
    else
      install -m 0640 "$radio_env" "${PREFIX}/etc/vanilla-dream-radio/env"
      own "${PREFIX}/etc/vanilla-dream-radio/env" "$env_owner"
      log 'Restored /etc/vanilla-dream-radio/env (0640)'
    fi
  fi
  [[ -f $state ]] || return 0
  if id -u vdrenew >/dev/null 2>&1 && getent group vdradio >/dev/null 2>&1; then
    owner=vdrenew:vdradio
  else
    log 'WARNING: user vdrenew or group vdradio is missing; restoring registration.json as root'
  fi
  install -d -m 2750 "${PREFIX}/var/lib/vanilla-dream-dns"
  own "${PREFIX}/var/lib/vanilla-dream-dns" "$owner"
  if [[ -e ${PREFIX}/var/lib/vanilla-dream-dns/registration.json ]]; then
    cmp -s "$state" "${PREFIX}/var/lib/vanilla-dream-dns/registration.json" \
      || die 'the existing registration.json differs from the archive; resolve it by hand'
  else
    install -m 0640 "$state" "${PREFIX}/var/lib/vanilla-dream-dns/registration.json"
    own "${PREFIX}/var/lib/vanilla-dream-dns/registration.json" "$owner"
    log 'Restored /var/lib/vanilla-dream-dns/registration.json'
  fi
}

restore() {
  local version root tmp
  local -a versions=()
  [[ -f $archive && ! -L $archive ]] || die "archive not found or a symlink: $archive"
  if [[ -n $(find "$archive" -maxdepth 0 -perm /077 -print) ]]; then
    die 'the archive must not be group/world accessible; chmod 600 it first'
  fi
  if [[ -f $archive.sha256 ]]; then
    (cd "$(dirname -- "$archive")" && sha256sum --check --strict --status "$(basename -- "$archive").sha256") \
      || die 'archive checksum mismatch'
  else
    log 'No .sha256 sidecar next to the archive; using its embedded manifest'
  fi
  RESTORE_TMP=$(mktemp -d "${TMPDIR:-/tmp}/vd-dns-restore.XXXXXX")
  tmp=$RESTORE_TMP
  tar -tzf "$archive" > "$tmp/members"
  if grep -Eq '(^/|(^|/)\.\.(/|$))' "$tmp/members"; then
    die 'the archive contains an absolute or parent path'
  fi
  tar -xzf "$archive" -C "$tmp" --no-same-owner --no-same-permissions
  [[ -f $tmp/MANIFEST.sha256 ]] || die 'the archive has no MANIFEST.sha256'
  (cd "$tmp" && sha256sum --check --strict --quiet MANIFEST.sha256) || die 'archive manifest mismatch'
  root=$tmp/etc/bind/vanilla-dream
  [[ -d $root ]] || die 'the archive has no etc/bind/vanilla-dream'
  version=${from_version:-$(manifest_value current "$tmp/MANIFEST.txt")}
  if [[ -z $version ]]; then
    mapfile -t versions < <(find "$root" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort)
    ((${#versions[@]} == 1)) || die 'several versions in the archive; pass --from-version'
    version=${versions[0]}
  fi
  [[ $version != current && $version != */* && -d $root/$version ]] \
    || die "the archive has no version directory '$version'"
  stage=$BASE/$version
  restore_files "$stage" "$version" "$root"
  normalize_stage "$stage"
  if [[ $restore_state == 1 ]]; then
    restore_state_files "$tmp"
  fi
  log "Restored version $version into $stage"
}

generate() {
  local name
  [[ -n $stage ]] || die '--stage needs a version directory'
  [[ $stage == "$BASE"/* ]] || die "the stage directory must be inside $BASE"
  name=${stage#"$BASE"/}
  [[ $name != */* && $name != current && $name =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] \
    || die "use a plain version name under $BASE (not 'current')"
  [[ ! -L $stage ]] || die "$stage must not be a symlink"
  [[ ! -e $stage || -d $stage ]] || die "$stage is not a directory"
  ((${#gen_args[@]})) || { usage >&2; die 'generate mode needs --zone, --serial, --primary, --origin, --rname and --peer'; }
  [[ -f $PREPARE ]] || die "missing $PREPARE"
  install -d -m 0750 "$stage"
  own "$stage" "root:$GROUP"
  require_keys "$stage"
  "$PYTHON" -B "$PREPARE" "$stage" "${gen_args[@]}" --cache-directory "$CACHE_DIR" --check
  normalize_stage "$stage"
  log "Staged version $name in $stage"
}

ensure_bind
ensure_groups
stop_stock_named
ensure_base
ensure_cache_dir

if [[ -n $archive ]]; then
  restore
else
  generate
fi
validate_stage "$stage"

if [[ $check_only == 1 ]]; then
  log "Check-only: $stage is valid; 'current', the unit and the service were not changed"
  exit 0
fi

previous=
if [[ -L $LINK ]]; then
  previous=$(readlink -f -- "$LINK" 2>/dev/null || true)
  [[ -d $previous ]] || previous=
fi
reload=0
if [[ $previous != "$stage" ]]; then
  switch_current "$stage"
  reload=1
fi
if ! activate "$reload"; then
  rollback "$previous"
fi
if [[ -z $PREFIX ]]; then
  verify_live "$stage" || rollback "$previous"
  if [[ $want_self_test == 1 ]]; then
    self_test_live "$stage"
  fi
fi

log "Active version: $stage"
log "Symlink: $LINK -> $(readlink -- "$LINK")"
log "Unit: $UNIT $(systemctl is-enabled "$UNIT" 2>/dev/null || echo disabled), $(systemctl is-active "$UNIT" 2>/dev/null || echo unknown)"
log 'Firewall, delegation and provider notification are separate steps (see docs/DNS.md)'
