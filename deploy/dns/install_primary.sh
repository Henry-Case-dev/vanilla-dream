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
  --check-only         stage and validate only; do not switch `current`, touch state
                       files or call systemd
  --stop-system-named  disable the distribution named.service that owns port 53
  --self-test          after activation query the local daemon for SOA, apex A and a
                       refused unkeyed AXFR (needs dig)
  --prefix DIR         use DIR as the filesystem root (isolated verification only;
                       systemd is never called and nothing outside DIR is touched)
  -h, --help           show this help

A restore requires ARCHIVE.sha256 next to the archive. The generated
configuration contains absolute paths, so a version keeps the directory it was
generated for. Deploy a change in a new version directory.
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

version_name() {
  [[ $1 =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || return 1
  [[ $1 != current && $1 != . && $1 != .. ]]
}

safe_relative() {
  local value=$1 part
  local -a parts=()
  [[ -n $value && $value != /* && $value != *\\* ]] || return 1
  local IFS=/
  read -r -a parts <<<"$value"
  ((${#parts[@]})) || return 1
  for part in "${parts[@]}"; do
    [[ -n $part && $part != . && $part != .. ]] || return 1
  done
  [[ $value != */ && $value != *//* ]]
}

zone_of() {
  # shellcheck disable=SC2016  # the sed program, not the shell, reads $ORIGIN
  sed -n '1s/^\$ORIGIN \(.*\)\.$/\1/p' "$1"
}
serial_of() { sed -n 's/.*( \([0-9]\{1,10\}\) .*/\1/p' "$1"; }

# The generated options listen on exactly one address family: fall back to the
# IPv6 directive when the IPv4 one is disabled.
listen_address() {
  local dir=$1 ip
  ip=$(sed -n 's/^listen-on port 53 { \([^;]*\); };$/\1/p' "$dir/primary.options.conf")
  if [[ -z $ip || $ip == none ]]; then
    ip=$(sed -n 's/^listen-on-v6 port 53 { \([^;]*\); };$/\1/p' "$dir/primary.options.conf")
  fi
  if [[ -n $ip && $ip != none ]]; then
    printf '%s' "$ip"
  fi
  return 0
}

# Refuse any symlinked or non-directory component of an absolute path. State
# files are restored as root, so a planted link must never redirect the write.
check_path_components() {
  local path=$1 rest part acc=
  rest=${path#/}
  while [[ -n $rest ]]; do
    part=${rest%%/*}
    if [[ $rest == */* ]]; then rest=${rest#*/}; else rest=; fi
    [[ $part == . || $part == .. ]] && die "refusing an unsafe path component: $path"
    acc+=/$part
    [[ -L $acc ]] && die "refusing a symlinked path component: $acc"
    [[ -e $acc && ! -d $acc ]] && die "$acc is not a directory"
  done
  return 0
}

ensure_real_dir() { # dir mode owner
  local dir=$1 mode=$2 owner=$3
  check_path_components "$(dirname -- "$dir")"
  [[ -L $dir ]] && die "refusing to use a symlinked directory: $dir"
  [[ -e $dir && ! -d $dir ]] && die "$dir is not a directory"
  install -d -m "$mode" -- "$dir"
  own "$dir" "$owner"
}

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

# An enabled-but-inactive named.service would take port 53 after a reboot, so it
# is a refusal too, not a warning. A check-only run never touches systemd.
stop_stock_named() {
  [[ -n $PREFIX || $check_only == 1 ]] && return 0
  command -v systemctl >/dev/null 2>&1 || die 'systemctl is required to manage the hidden primary'
  local active=0 enabled=0
  systemctl is-active --quiet named.service 2>/dev/null && active=1
  systemctl is-enabled --quiet named.service 2>/dev/null && enabled=1
  if [[ $active == 0 && $enabled == 0 ]]; then
    return 0
  fi
  [[ $stop_system_named == 1 ]] \
    || die 'named.service (distribution default) is active or enabled on port 53; re-run with --stop-system-named'
  if [[ $active == 1 ]]; then
    log 'Disabling the distribution named.service; port 53 stays with the hidden primary'
    systemctl disable --now named.service
  else
    log 'Disabling the enabled distribution named.service so it cannot take port 53 after a reboot'
    systemctl disable named.service
  fi
}

ensure_groups() {
  [[ -n $PREFIX ]] && return 0
  getent group "$GROUP" >/dev/null 2>&1 || die "group $GROUP is missing; install bind9 first"
  getent passwd bind >/dev/null 2>&1 || die 'user bind is missing; install bind9 first'
}

ensure_base() {
  [[ -L $BASE ]] && die "$BASE must not be a symlink"
  [[ -d $BASE ]] || install -d -m 2755 "$BASE"
  [[ ! -L $BASE && -d $BASE ]] || die "$BASE is not a plain directory"
  own "$BASE" "root:$GROUP"
  chmod 2755 "$BASE"
}

ensure_cache_dir() {
  [[ -L $CACHE_DIR ]] && die "refusing a symlinked cache directory: $CACHE_DIR"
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
  [[ -L $dir ]] && die "refusing to normalize a symlinked directory: $dir"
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
    [[ -L $dir/keys ]] && die "refusing a symlinked keys directory: $dir/keys"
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
  if [[ -n $cache && -d $cache && ! -L $cache ]]; then
    named-checkconf -z "$dir/primary.conf"
  elif [[ -n $PREFIX ]]; then
    log "Isolated prefix: skipped named-checkconf for a missing cache directory $cache"
  else
    die "the cache directory $cache from primary.conf is missing"
  fi
}

switch_current() {
  local target=$1
  [[ -L $LINK.tmp ]] && rm -f -- "$LINK.tmp"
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
  local reload=$1 unit_changed=0 unit_dir
  if [[ ! -f $UNIT_PATH ]] || ! cmp -s "$UNIT_SOURCE" "$UNIT_PATH"; then
    unit_dir=$(dirname -- "$UNIT_PATH")
    check_path_components "$unit_dir"
    [[ -L $unit_dir ]] && die "refusing a symlinked unit directory: $unit_dir"
    [[ -e $unit_dir && ! -d $unit_dir ]] && die "$unit_dir is not a directory"
    [[ -d $unit_dir ]] || { install -d -m 0755 -- "$unit_dir"; own "$unit_dir" root:root; }
    [[ -L $UNIT_PATH ]] && die "refusing a symlinked unit file: $UNIT_PATH"
    install -m 0644 "$UNIT_SOURCE" "$UNIT_PATH"
    own "$UNIT_PATH" root:root
    unit_changed=1
  fi
  if [[ -n $PREFIX ]]; then
    log 'Isolated prefix: unit file installed, systemd is not called'
    return 0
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
    if [[ -n $PREFIX ]]; then
      die "activation failed; current points at $previous again (isolated prefix, systemd not called)"
    fi
    systemctl restart "$UNIT" || true
    wait_active || die "rollback incomplete: $UNIT is not active with $previous"
    die "activation failed; the previous configuration is active again at $previous"
  fi
  rm -f -- "$LINK"
  if [[ -n $PREFIX ]]; then
    die 'activation failed; no previous version existed (isolated prefix, systemd not called)'
  fi
  systemctl disable --now "$UNIT" >/dev/null 2>&1 || true
  die 'activation failed and no previous version existed; the unit is stopped and disabled'
}

verify_live() {
  local dir=$1 zone ip serial answer
  zone=$(zone_of "$dir/radio.zone")
  serial=$(serial_of "$dir/radio.zone")
  ip=$(listen_address "$dir")
  [[ -n $ip ]] || return 0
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

# Returns non-zero on any failed expectation so the caller can roll back.
self_test_live() {
  local dir=$1 zone ip apex answer
  zone=$(zone_of "$dir/radio.zone")
  apex=$(sed -n 's/^@ IN A \(.*\)$/\1/p' "$dir/radio.zone")
  ip=$(listen_address "$dir")
  [[ -n $ip ]] || return 0
  if ! command -v dig >/dev/null 2>&1; then
    log '--self-test needs dig'
    return 1
  fi
  answer=$(dig +time=2 +tries=1 "@$ip" "$zone" SOA 2>&1 || true)
  if ! grep -q 'flags: qr aa' <<<"$answer"; then
    log "the zone $zone is not answered authoritatively by $ip"
    return 1
  fi
  answer=$(dig +short +time=2 +tries=1 "@$ip" "$zone" A) || answer=
  if [[ $answer != "$apex" ]]; then
    log "apex A is '$answer', expected '$apex'"
    return 1
  fi
  answer=$(dig +time=3 +tries=1 AXFR "@$ip" "$zone" 2>&1 || true)
  if grep -qiE 'Transfer failed|status: REFUSED|xfr failure' <<<"$answer"; then
    log 'Unkeyed AXFR is refused as configured'
    return 0
  fi
  log 'AXFR from this host without a key did not fail; investigate allow-transfer immediately'
  return 1
}

manifest_value() {
  sed -n "s/^$1=//p" "$2" | head -n 1
}

# The archive is read by this parser, not by tar: only regular files and
# directories inside the expected layout are accepted, then every path listed in
# MANIFEST.sha256 is validated against the same allowlist before anything is
# copied. State files are restored with O_NOFOLLOW and fd-based permissions, so a
# planted symlink or a crafted manifest line can never redirect a root write.
restore_helper() {
  local mode=$1
  shift
  "$PYTHON" -B - "$mode" "$@" <<'PY'
import grp
import os
import pwd
import re
import shutil
import stat
import sys
import tarfile

NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')
EXACT = {
    'MANIFEST.txt',
    'MANIFEST.sha256',
    'etc/systemd/system/vanilla-dream-radio-dns-primary.service',
    'etc/vanilla-dream-radio/env',
    'etc/vanilla-dream-dns/renew.env',
    'var/lib/vanilla-dream-dns/registration.json',
}
FILES = {
    'primary.conf',
    'primary.options.conf',
    'primary.zones.conf',
    'radio.zone',
}
CHECK = re.compile(r'^check-[A-Za-z0-9._:-]+\.conf$')
SECONDARY = re.compile(r'^secondary-[A-Za-z0-9._:-]+\.conf$')
KEYFILE = re.compile(r'^[A-Za-z0-9._-]+\.conf$')
DIRS = {
    'etc',
    'etc/bind',
    'etc/bind/vanilla-dream',
    'etc/systemd',
    'etc/systemd/system',
    'etc/vanilla-dream-radio',
    'etc/vanilla-dream-dns',
    'var',
    'var/lib',
    'var/lib/vanilla-dream-dns',
}
STATE = (
    ('etc/vanilla-dream-dns/renew.env', 'etc/vanilla-dream-dns', 'renew.env', 0o600, 0o700, 'root', 'root'),
    ('etc/vanilla-dream-radio/env', 'etc/vanilla-dream-radio', 'env', 0o640, 0o750, 'root', 'vdradio'),
    ('var/lib/vanilla-dream-dns/registration.json', 'var/lib/vanilla-dream-dns',
     'registration.json', 0o640, 0o2750, 'vrenew', 'vdradio'),
)


def fail(message):
    sys.exit('ERROR: ' + message)


def allowed(name, is_dir):
    if name in DIRS:
        return is_dir
    if name in EXACT:
        return not is_dir
    parts = name.split('/')
    if len(parts) < 4 or parts[:3] != ['etc', 'bind', 'vanilla-dream']:
        return False
    version = parts[3]
    if version == 'current' or not NAME.match(version):
        return False
    if len(parts) == 4:
        return is_dir
    if len(parts) == 5:
        if is_dir:
            return parts[4] == 'keys'
        filename = parts[4]
        return filename in FILES or bool(CHECK.match(filename)) or bool(SECONDARY.match(filename))
    return len(parts) == 6 and parts[4] == 'keys' and not is_dir and bool(KEYFILE.match(parts[5]))


def safe(name):
    if not name or name.startswith('/') or '\\' in name:
        return False
    return all(part not in ('', '.', '..') for part in name.split('/'))


def directory(path):
    if os.path.islink(path):
        fail('refusing a symlinked directory: %s' % path)
    if os.path.lexists(path) and not os.path.isdir(path):
        fail('not a directory: %s' % path)
    os.makedirs(path, mode=0o750, exist_ok=True)


def extract(archive, dest):
    entries = []
    seen = set()
    with tarfile.open(archive, 'r:gz') as source:
        for member in source:
            name = member.name.rstrip('/')
            if not safe(name):
                fail('unsafe archive member: %r' % member.name)
            if name in seen:
                fail('duplicate archive member: %r' % member.name)
            seen.add(name)
            if member.isdir():
                if not allowed(name, True):
                    fail('unexpected archive member: %r' % member.name)
                entries.append(('dir', name))
            elif member.isfile():
                if not allowed(name, False):
                    fail('unexpected archive member: %r' % member.name)
                entries.append(('file', name))
            else:
                fail('unsupported archive member type: %r' % member.name)
    if 'MANIFEST.sha256' not in seen or 'MANIFEST.txt' not in seen:
        fail('the archive has no manifest')
    for kind, name in entries:
        target = os.path.join(dest, name)
        directory(os.path.dirname(target))
        if kind == 'dir':
            directory(target)
    with tarfile.open(archive, 'r:gz') as source:
        for kind, name in entries:
            if kind != 'file':
                continue
            target = os.path.join(dest, name)
            extracted = source.extractfile(name)
            if extracted is None:
                fail('cannot read archive member: %r' % name)
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, 'wb') as output:
                shutil.copyfileobj(extracted, output)


def validate_manifest(tree, mapfile):
    manifest = os.path.join(tree, 'MANIFEST.sha256')
    info = os.lstat(manifest) if os.path.lexists(manifest) else None
    if info is None or not stat.S_ISREG(info.st_mode):
        fail('the archive has no MANIFEST.sha256')
    listed = {}
    with open(manifest, 'r', encoding='ascii') as handle:
        for number, line in enumerate(handle, 1):
            line = line.rstrip('\n')
            if not line or '  ' not in line:
                fail('malformed MANIFEST.sha256 line %d' % number)
            digest, name = line.split('  ', 1)
            if not re.fullmatch(r'[0-9a-f]{64}', digest):
                fail('malformed MANIFEST.sha256 line %d' % number)
            if not safe(name) or name.endswith('/'):
                fail('unsafe path in MANIFEST.sha256: %r' % name)
            if not allowed(name, False):
                fail('path in MANIFEST.sha256 is not allowed: %r' % name)
            if name in listed:
                fail('duplicate path in MANIFEST.sha256: %r' % name)
            listed[name] = digest
    if 'MANIFEST.txt' not in listed:
        fail('MANIFEST.txt is not covered by MANIFEST.sha256')
    actual = set()
    for dirpath, dirnames, filenames in os.walk(tree):
        for entry in dirnames:
            full = os.path.join(dirpath, entry)
            if os.path.islink(full):
                fail('refusing a symlinked directory: %s' % full)
        for entry in filenames:
            full = os.path.join(dirpath, entry)
            mode = os.lstat(full).st_mode
            if stat.S_ISLNK(mode):
                fail('refusing a symlinked archive file: %s' % full)
            if not stat.S_ISREG(mode):
                fail('archive member is not a regular file: %s' % full)
            rel = os.path.relpath(full, tree).replace(os.sep, '/')
            if rel == 'MANIFEST.sha256':
                continue
            actual.add(rel)
    unlisted = sorted(actual - set(listed))
    if unlisted:
        fail('archive file is not covered by MANIFEST.sha256: %s' % unlisted[0])
    missing = sorted(set(listed) - actual)
    if missing:
        fail('MANIFEST.sha256 lists a missing file: %s' % missing[0])
    with open(mapfile, 'w', encoding='ascii') as output:
        for name in sorted(listed):
            output.write('%s\t%s\n' % (name, listed[name]))


def read_fd(fd):
    chunks = []
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        chunks.append(chunk)
    return b''.join(chunks)


def open_nofollow(path, flags, mode=0o600):
    try:
        return os.open(path, flags | os.O_NOFOLLOW, mode)
    except OSError as error:
        fail('cannot open %s safely: %s' % (path, error.strerror))


def read_nofollow(path):
    descriptor = open_nofollow(path, os.O_RDONLY)
    try:
        return read_fd(descriptor)
    finally:
        os.close(descriptor)


def lookup_user(name):
    try:
        return pwd.getpwnam(name).pw_uid
    except KeyError:
        return None


def lookup_group(name):
    try:
        return grp.getgrnam(name).gr_gid
    except KeyError:
        return None


def owners(user, group, label):
    uid = lookup_user(user)
    gid = lookup_group(group)
    if uid is None or gid is None:
        sys.stderr.write('WARNING: user %s or group %s is missing; restoring %s as root\n' % (user, group, label))
        return 0, 0
    return uid, gid


def apply_owner(fd, uid, gid):
    if os.geteuid() == 0:
        os.fchown(fd, uid, gid)


def check_chain(prefix, path):
    prefix = os.path.abspath(prefix)
    info = os.lstat(prefix) if os.path.lexists(prefix) else None
    if info is None or stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        fail('the restore prefix is not a plain directory: %s' % prefix)
    path = os.path.abspath(path)
    rel = os.path.relpath(path, prefix)
    if rel == '.':
        return
    if rel.startswith('..'):
        fail('refusing a state path outside the prefix: %s' % path)
    current = prefix
    for part in rel.split(os.sep):
        if not safe(part):
            fail('unsafe state path component: %s' % path)
        current = os.path.join(current, part)
        if os.path.lexists(current):
            mode = os.lstat(current).st_mode
            if stat.S_ISLNK(mode):
                fail('refusing a symlinked path component: %s' % current)
            if not stat.S_ISDIR(mode):
                fail('%s is not a directory' % current)


def ensure_dir(prefix, path, leaf_mode, uid, gid):
    prefix = os.path.abspath(prefix)
    rel = os.path.relpath(os.path.abspath(path), prefix)
    current = prefix
    parts = [] if rel == '.' else rel.split(os.sep)
    for index, part in enumerate(parts):
        current = os.path.join(current, part)
        if os.path.lexists(current):
            mode = os.lstat(current).st_mode
            if stat.S_ISLNK(mode):
                fail('refusing a symlinked path component: %s' % current)
            if not stat.S_ISDIR(mode):
                fail('%s is not a directory' % current)
        else:
            os.mkdir(current, 0o755)
        if index == len(parts) - 1:
            descriptor = os.open(current, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
                    fail('%s is not a directory' % current)
                os.fchmod(descriptor, leaf_mode)
                apply_owner(descriptor, uid, gid)
            finally:
                os.close(descriptor)


def restore_state(tree, prefix):
    plans = []
    for source_rel, dir_rel, name, file_mode, dir_mode, user, group in STATE:
        source = os.path.join(tree, source_rel)
        if not os.path.lexists(source):
            continue
        info = os.lstat(source)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            fail('archive state file is not a regular file: %s' % source_rel)
        data = read_nofollow(source)
        dir_path = os.path.abspath(os.path.join(prefix, dir_rel))
        target = os.path.join(dir_path, name)
        uid, gid = owners(user, group, target)
        check_chain(prefix, dir_path)
        action = 'create'
        if os.path.lexists(target):
            mode = os.lstat(target).st_mode
            if stat.S_ISLNK(mode):
                fail('refusing to restore over the symlink %s; remove it by hand' % target)
            if not stat.S_ISREG(mode):
                fail('%s is not a regular file' % target)
            descriptor = open_nofollow(target, os.O_RDONLY)
            try:
                stat_info = os.fstat(descriptor)
                if not stat.S_ISREG(stat_info.st_mode):
                    fail('%s is not a regular file' % target)
                if stat_info.st_nlink != 1:
                    fail('%s has multiple hard links; resolve it by hand' % target)
                existing = read_fd(descriptor)
            finally:
                os.close(descriptor)
            if existing != data:
                fail('the existing %s differs from the archive; compare it and merge by hand (docs/DNS.md)' % target)
            action = 'normalise'
        plans.append({
            'dir': dir_path, 'target': target, 'data': data, 'action': action,
            'file_mode': file_mode, 'dir_mode': dir_mode, 'uid': uid, 'gid': gid, 'name': name,
        })

    staged = []
    try:
        for plan in plans:
            ensure_dir(prefix, plan['dir'], plan['dir_mode'], plan['uid'], plan['gid'])
        for plan in plans:
            if plan['action'] != 'create':
                continue
            temporary = os.path.join(plan['dir'], '.%s.vdstate.%d' % (plan['name'], os.getpid()))
            descriptor = open_nofollow(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            try:
                view = memoryview(plan['data'])
                while view:
                    written = os.write(descriptor, view)
                    view = view[written:]
                os.fchmod(descriptor, plan['file_mode'])
                apply_owner(descriptor, plan['uid'], plan['gid'])
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            staged.append((temporary, plan))
        for temporary, plan in staged:
            if os.path.lexists(plan['target']):
                fail('refusing to overwrite %s created during the restore' % plan['target'])
            os.rename(temporary, plan['target'])
            print('Restored %s (%04o)' % (plan['target'], plan['file_mode']))
        staged = []
        for plan in plans:
            if plan['action'] != 'normalise':
                continue
            descriptor = open_nofollow(plan['target'], os.O_RDONLY)
            try:
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    fail('refusing to normalise %s: it is no longer a single regular file' % plan['target'])
                if read_fd(descriptor) != plan['data']:
                    fail('the existing %s changed during the restore; resolve it by hand' % plan['target'])
                os.fchmod(descriptor, plan['file_mode'])
                apply_owner(descriptor, plan['uid'], plan['gid'])
            finally:
                os.close(descriptor)
            print('Checked %s (%04o)' % (plan['target'], plan['file_mode']))
    finally:
        for temporary, _ in staged:
            try:
                os.unlink(temporary)
            except OSError:
                pass


if len(sys.argv) < 2:
    fail('missing helper mode')
command = sys.argv[1]
if command == 'extract' and len(sys.argv) == 4:
    extract(sys.argv[2], sys.argv[3])
elif command == 'manifest' and len(sys.argv) == 4:
    validate_manifest(sys.argv[2], sys.argv[3])
elif command == 'state' and len(sys.argv) == 4:
    restore_state(sys.argv[2], sys.argv[3])
else:
    fail('invalid helper invocation')
PY
}

restore_files() {
  local dir=$1 version=$2 root=$3 rel name target
  local prefix=etc/bind/vanilla-dream/$version/
  [[ -L $dir ]] && die "refusing a symlinked version directory: $dir"
  install -d -m 0750 "$dir"
  own "$dir" "root:$GROUP"
  for rel in "${!MANIFEST[@]}"; do
    [[ $rel == "$prefix"* ]] || continue
    name=${rel#"$prefix"}
    safe_relative "$name" || die "unsafe manifest path: $rel"
    target=$dir/$name
    if [[ $name == */* ]]; then
      ensure_real_dir "$dir/${name%/*}" 0750 "root:$GROUP"
    fi
    [[ -L $target ]] && die "refusing a symlinked file in the target: $target"
    if [[ -e $target ]]; then
      cmp -s "$root/$rel" "$target" || die "existing $target differs from the archive; use a new version directory"
      continue
    fi
    [[ -f $root/$rel && ! -L $root/$rel ]] || die "archive member is not a regular file: $rel"
    cp -- "$root/$rel" "$target"
  done
}

restore() {
  local version root sidecar expected actual
  local -a versions=()
  [[ -f $archive && ! -L $archive ]] || die "archive not found or a symlink: $archive"
  [[ -n $(find "$archive" -maxdepth 0 -perm /077 -print) ]] \
    && die 'the archive must not be group/world accessible; chmod 600 it first'
  sidecar=$archive.sha256
  [[ -f $sidecar && ! -L $sidecar ]] \
    || die "missing $sidecar; a restore requires the checksum written by backup_primary.sh"
  [[ -n $(find "$sidecar" -maxdepth 0 -perm /077 -print) ]] \
    && die 'the checksum file must not be group/world accessible'
  expected=$(basename -- "$archive")
  actual=$(awk 'NF == 2 {print $2}' "$sidecar")
  [[ $actual == "$expected" ]] \
    || die "the checksum file names '$actual', expected '$expected'"
  (cd "$(dirname -- "$archive")" && sha256sum --check --strict --status "$(basename -- "$sidecar")") \
    || die 'archive checksum mismatch'

  RESTORE_TMP=$(mktemp -d "${TMPDIR:-/tmp}/vd-dns-restore.XXXXXX")
  restore_helper extract "$archive" "$RESTORE_TMP"
  [[ -z $(find "$RESTORE_TMP" -type l -print -quit) ]] \
    || die 'the archive extracted a symlink'
  [[ -f $RESTORE_TMP/MANIFEST.sha256 ]] || die 'the archive has no MANIFEST.sha256'
  # Paths and coverage are validated before any hash is read or any path used.
  restore_helper manifest "$RESTORE_TMP" "$RESTORE_TMP/.restore.map"
  (cd "$RESTORE_TMP" && sha256sum --check --strict --quiet MANIFEST.sha256) \
    || die 'archive manifest mismatch'

  declare -gA MANIFEST=()
  local hash path
  while IFS=$'\t' read -r path hash; do
    [[ -n $path && $hash =~ ^[0-9a-f]{64}$ ]] || die 'malformed restore map'
    safe_relative "$path" || die "unsafe manifest path: $path"
    MANIFEST[$path]=$hash
  done < "$RESTORE_TMP/.restore.map"

  root=$RESTORE_TMP/etc/bind/vanilla-dream
  [[ -d $root && ! -L $root ]] || die 'the archive has no etc/bind/vanilla-dream'
  # MANIFEST.txt is covered by the verified manifest, so current is trusted.
  version=${from_version:-$(manifest_value current "$RESTORE_TMP/MANIFEST.txt")}
  if [[ -z $version ]]; then
    mapfile -t versions < <(find "$root" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort)
    ((${#versions[@]} == 1)) || die 'several versions in the archive; pass --from-version'
    version=${versions[0]}
  fi
  version_name "$version" || die "invalid version name in the archive: '$version'"
  [[ -d $root/$version && ! -L $root/$version ]] \
    || die "the archive has no plain version directory '$version'"
  [[ -n ${MANIFEST[etc/bind/vanilla-dream/$version/primary.conf]+x} ]] \
    || die 'the archive has no primary.conf for the selected version'

  stage=$BASE/$version
  [[ $stage == "$BASE"/* ]] || die "the version directory must be inside $BASE"
  restore_files "$stage" "$version" "$RESTORE_TMP"
  normalize_stage "$stage"
  log "Restored version $version into $stage"
}

generate() {
  local name
  [[ -n $stage ]] || die '--stage needs a version directory'
  [[ $stage == "$BASE"/* ]] || die "the stage directory must be inside $BASE"
  name=${stage#"$BASE"/}
  version_name "$name" || die "use a plain version name under $BASE (not 'current', '.', '..')"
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
if [[ $check_only == 0 ]]; then
  ensure_groups
  stop_stock_named
fi
ensure_base
ensure_cache_dir

if [[ -n $archive ]]; then
  restore
else
  generate
fi
validate_stage "$stage"

if [[ $check_only == 1 ]]; then
  log "Check-only: $stage is valid; 'current', the unit, systemd and state files were not changed"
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
    self_test_live "$stage" || rollback "$previous"
  fi
fi

log "Active version: $stage"
log "Symlink: $LINK -> $(readlink -- "$LINK")"

# State files are restored only after the configuration is validated and
# active; a failure here is reported without rolling back the working service.
if [[ $restore_state == 1 ]]; then
  restore_helper state "$RESTORE_TMP" "${PREFIX:-/}"
fi

if [[ -n $PREFIX ]]; then
  log "Unit installed at $UNIT_PATH (isolated prefix; systemd not called)"
else
  log "Unit: $UNIT $(systemctl is-enabled "$UNIT" 2>/dev/null || echo disabled), $(systemctl is-active "$UNIT" 2>/dev/null || echo unknown)"
fi
log 'Firewall, delegation and provider notification are separate steps (see docs/DNS.md)'
