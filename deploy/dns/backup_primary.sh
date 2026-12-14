#!/usr/bin/env bash
# Create a private, checksummed archive of the hidden DNS primary state.
#
# Runs on the BIND host (as root) or through `ssh host 'bash -s -- --stdout'`.
# The archive contains the TSIG secret, the DNSHE API credentials, the renewal
# state and the radio environment (monitor settings), so it is written 0600 and
# never printed. Keep it in the owner's protected storage; see docs/DNS.md.
set -euo pipefail
umask 077

usage() {
  cat <<'EOF'
Usage:
  backup_primary.sh --output FILE [--force]
  backup_primary.sh --stdout
  backup_primary.sh --output FILE --base DIR --unit FILE --radio-env FILE
                     --renew-env FILE --state FILE

Options:
  --output FILE       write the archive here (0600) plus FILE.sha256
  --force             replace an existing archive and checksum; without it an
                      existing file is a hard error
  --stdout            write the archive to standard output; messages go to stderr
  --base DIR          versioned configuration root (default /etc/bind/vanilla-dream)
  --unit FILE         systemd unit of the hidden primary
  --radio-env FILE    radio environment with the DNS/HTTPS monitor settings
  --renew-env FILE    root-only DNSHE renewal environment
  --state FILE        renewal registration snapshot
  --root-prefix DIR   strip DIR from archived paths (a relocated or isolated root)
  -h, --help
EOF
}

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
log() { printf '%s\n' "$*" >&2; }

BASE=/etc/bind/vanilla-dream
UNIT=/etc/systemd/system/vanilla-dream-radio-dns-primary.service
RADIO_ENV=/etc/vanilla-dream-radio/env
RENEW_ENV=/etc/vanilla-dream-dns/renew.env
STATE=/var/lib/vanilla-dream-dns/registration.json
ROOT_PREFIX=
output=
to_stdout=0
force=0

while (($#)); do
  case $1 in
    --output)
      (($# >= 2)) || die '--output needs a path'
      output=$2; shift 2 ;;
    --force) force=1; shift ;;
    --stdout) to_stdout=1; shift ;;
    --base)
      (($# >= 2)) || die '--base needs a path'
      BASE=$2; shift 2 ;;
    --unit)
      (($# >= 2)) || die '--unit needs a path'
      UNIT=$2; shift 2 ;;
    --radio-env)
      (($# >= 2)) || die '--radio-env needs a path'
      RADIO_ENV=$2; shift 2 ;;
    --renew-env)
      (($# >= 2)) || die '--renew-env needs a path'
      RENEW_ENV=$2; shift 2 ;;
    --state)
      (($# >= 2)) || die '--state needs a path'
      STATE=$2; shift 2 ;;
    --root-prefix)
      (($# >= 2)) || die '--root-prefix needs a path'
      ROOT_PREFIX=${2%/}; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; die "unknown option: $1" ;;
  esac
done

if [[ $to_stdout == 1 && -n $output ]]; then
  die 'use either --output or --stdout'
fi
if [[ $to_stdout == 0 && -z $output ]]; then
  usage >&2
  die 'choose --output FILE or --stdout'
fi

version_name() {
  [[ $1 =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || return 1
  [[ $1 != current && $1 != . && $1 != .. ]]
}

[[ -d $BASE && ! -L $BASE ]] || die "$BASE is missing or a symlink"
[[ -f $BASE/current/primary.conf ]] || die "$BASE/current/primary.conf is missing"
current=$(readlink -f -- "$BASE/current")
version=${current#"$BASE"/}
[[ $version != "$current" ]] || die "current does not point at a version directory below $BASE"
version_name "$version" || die "current points at an unexpected version name: '$version'"
# shellcheck disable=SC2016  # the sed program, not the shell, reads $ORIGIN
zone=$(sed -n '1s/^\$ORIGIN \(.*\)\.$/\1/p' "$BASE/current/radio.zone")
serial=$(sed -n 's/.*( \([0-9]\{1,10\}\) .*/\1/p' "$BASE/current/radio.zone")
primary=$(sed -n 's/^listen-on port 53 { \([^;]*\); };$/\1/p' "$BASE/current/primary.options.conf")
if [[ -z $primary || $primary == none ]]; then
  primary=$(sed -n 's/^listen-on-v6 port 53 { \([^;]*\); };$/\1/p' "$BASE/current/primary.options.conf")
fi
[[ -n $zone ]] || die 'the active zone has no ORIGIN line'

tmp=$(mktemp -d "${TMPDIR:-/tmp}/vd-dns-backup.XXXXXX")
archive=$tmp/archive.tar.gz
cleanup() { rm -rf -- "$tmp"; }
trap cleanup EXIT

# Archive paths are canonical ("etc/bind/..."), so a restore maps them below the
# filesystem root of the target host. --root-prefix keeps that true when the tree
# lives somewhere else, for example in an isolated verification root.
member() {
  local path=$1
  if [[ -n $ROOT_PREFIX ]]; then
    [[ $path == "$ROOT_PREFIX"/* ]] || die "$path is not below --root-prefix $ROOT_PREFIX"
    path=${path#"$ROOT_PREFIX"}
  fi
  printf '%s' "${path#/}"
}

members=()
while IFS= read -r -d '' file; do
  [[ -f $file && ! -L $file ]] || continue
  members+=("$(member "$file")")
done < <(find "$BASE" -type f -print0 | sort -z)
((${#members[@]})) || die "no configuration files below $BASE"
for optional in "$UNIT" "$RADIO_ENV" "$RENEW_ENV" "$STATE"; do
  if [[ -f $optional && ! -L $optional ]]; then
    members+=("$(member "$optional")")
  else
    log "WARNING: $optional is missing; it is not in the archive"
  fi
done

{
  echo 'format=1'
  printf 'created_at=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  printf 'hostname=%s\n' "$(hostname 2>/dev/null || echo unknown)"
  printf 'zone=%s\n' "$zone"
  printf 'serial=%s\n' "$serial"
  printf 'primary=%s\n' "$primary"
  printf 'current=%s\n' "$version"
  printf 'versions=%s\n' "$(find "$BASE" -mindepth 1 -maxdepth 1 -type d -printf '%f ' | sed 's/ $//')"
  printf 'bind=%s\n' "$(dpkg-query -W -f='${Version}' bind9 2>/dev/null || echo unknown)"
  printf 'unit_enabled=%s\n' "$(systemctl is-enabled vanilla-dream-radio-dns-primary.service 2>/dev/null || echo unknown)"
  printf 'unit_active=%s\n' "$(systemctl is-active vanilla-dream-radio-dns-primary.service 2>/dev/null || echo unknown)"
  printf 'radio_env=%s\n' "$([[ -f $RADIO_ENV && ! -L $RADIO_ENV ]] && echo present || echo missing)"
  printf 'renew_env=%s\n' "$([[ -f $RENEW_ENV && ! -L $RENEW_ENV ]] && echo present || echo missing)"
  printf 'registration=%s\n' "$([[ -f $STATE && ! -L $STATE ]] && echo present || echo missing)"
  printf 'files=%s\n' "${#members[@]}"
} > "$tmp/MANIFEST.txt"

# The manifest covers its own header as well, so a restore verifies every file
# it later reads, including MANIFEST.txt.
{
  (cd "${ROOT_PREFIX:-/}" && sha256sum -- "${members[@]}")
  (cd "$tmp" && sha256sum -- MANIFEST.txt)
} > "$tmp/MANIFEST.sha256"

tar --create --gzip --file "$archive" --owner=0 --group=0 --numeric-owner --sort=name \
  -C "${ROOT_PREFIX:-/}" "${members[@]}" -C "$tmp" MANIFEST.txt MANIFEST.sha256
chmod 0600 "$archive"
digest=$(sha256sum -- "$archive" | awk '{print $1}')

if [[ $to_stdout == 1 ]]; then
  log "Archive ready: ${#members[@]} files, zone $zone serial $serial, sha256 $digest"
  cat -- "$archive"
  exit 0
fi

[[ $output == /* ]] || die '--output must be an absolute path'
out_dir=$(dirname -- "$output")
[[ -d $out_dir && ! -L $out_dir ]] || die "the output directory is missing or a symlink: $out_dir"

# A previous copy is never replaced silently. Symlinks and dangling symlinks are
# refused as well, so the redirect cannot be followed by a write.
check_target() {
  local path=$1
  if [[ -L $path ]]; then
    die "$path is a symlink; remove it first, --force never follows links"
  elif [[ -e $path ]]; then
    [[ -f $path ]] || die "$path exists and is not a regular file"
    [[ $force == 1 ]] || die "$path already exists; pass --force to overwrite"
  fi
}

# Write through a fresh file in the same directory and rename it into place:
# the target path itself is never opened for writing, so a planted symlink is
# replaced rather than followed.
write_file() {
  local source=$1 target=$2 staging
  staging=$(mktemp "$out_dir/.vd-dns-backup.XXXXXX")
  chmod 0600 "$staging"
  if [[ $source == - ]]; then
    cat > "$staging"
  else
    cp -- "$source" "$staging"
  fi
  chmod 0600 "$staging"
  mv -Tf -- "$staging" "$target"
}

check_target "$output"
check_target "$output.sha256"
write_file "$archive" "$output"
printf '%s  %s\n' "$digest" "$(basename -- "$output")" | write_file - "$output.sha256"

log "Wrote $output (0600, ${#members[@]} files, zone $zone serial $serial)"
log "Checksum: $output.sha256 ($digest)"
log 'Keep the archive outside Git and off the BIND host; see docs/DNS.md'
