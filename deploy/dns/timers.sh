#!/usr/bin/env bash
# Application deploy/update units only. The hidden BIND primary is deliberately
# absent: an ordinary release must never start, restart or reconfigure it.
# Install or restore it with deploy/dns/install_primary.sh (docs/DNS.md).
DNS_UNITS=(dns-monitor.service dns-monitor.timer dnshe-renew.service dnshe-renew.timer)
DNS_TIMERS=(vanilla-dream-radio-dns-monitor.timer)
DNS_NEW_ENABLED=()
DNS_NEW_STARTED=()

prepare_registration_status() {
  # Use the worker's lock and change only the opened status inode. The worker
  # preserves existing modes across atomic writes, including a legacy 0600.
  sudo -u vdrenew -g vdradio python3 -IB - "$1" <<'PY'
import fcntl
import os
import stat
import sys

def open_regular(name, flags):
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
        raise ValueError
    return fd

try:
    os.chdir(sys.argv[1])
    lock = open_regular('registration.lock', os.O_CREAT | os.O_RDWR)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if os.path.lexists('registration.json'):
        status = open_regular('registration.json', os.O_RDONLY)
        os.fchown(status, -1, os.getegid())
        os.fchmod(status, 0o640)
except (OSError, ValueError):
    sys.exit('Check registration.json and its lock. Retry after DNSHE renewal finishes.')
PY
}

prepare_dns_timers() {
  local dir=/etc/vanilla-dream-dns state=/var/lib/vanilla-dream-dns
  if [[ -e "$dir/renew.env" || -L "$dir/renew.env" ]]; then
    [[ ! -L "$dir" && ! -L "$dir/renew.env" && -f "$dir/renew.env" &&
      "$(stat -c '%u:%a' "$dir")" == 0:700 && "$(stat -c '%u:%a' "$dir/renew.env")" == 0:600 ]] || return 1
    id -u vdrenew >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin vdrenew || return 1
    # The API can read status, but cannot replace the renewal state or lock.
    [[ ! -L "$state" ]] || return 1
    install -d -o vdrenew -g vdradio -m 2750 "$state" || return 1
    prepare_registration_status "$state" || return 1
    DNS_TIMERS+=(vanilla-dream-radio-dnshe-renew.timer)
  fi
}

copy_dns_units() {
  local unit
  for unit in "${DNS_UNITS[@]}"; do
    install -o root -g root -m 0644 "$1/vanilla-dream-radio-$unit" "$2/vanilla-dream-radio-$unit" || return 1
  done
}

activate_dns_timers() {
  local timer
  for timer in "${DNS_TIMERS[@]}"; do
    if ! systemctl is-enabled --quiet "$timer"; then
      DNS_NEW_ENABLED+=("$timer")
      systemctl enable "$timer" || return 1
    fi
    if ! systemctl is-active --quiet "$timer"; then
      DNS_NEW_STARTED+=("$timer")
      systemctl start "$timer" || return 1
    fi
    systemctl is-active --quiet "$timer" || return 1
  done
}

restore_dns_timers() {
  local timer errors=0
  for timer in "${DNS_NEW_STARTED[@]}"; do systemctl stop "$timer" || errors=1; done
  for timer in "${DNS_NEW_ENABLED[@]}"; do systemctl disable "$timer" || errors=1; done
  return "$errors"
}
