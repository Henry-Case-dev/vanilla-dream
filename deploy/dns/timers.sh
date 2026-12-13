#!/usr/bin/env bash
DNS_UNITS=(dns-monitor.service dns-monitor.timer dnshe-renew.service dnshe-renew.timer)
DNS_TIMERS=(vanilla-dream-radio-dns-monitor.timer)
DNS_NEW_ENABLED=()
DNS_NEW_STARTED=()

prepare_dns_timers() {
  local dir=/etc/vanilla-dream-dns
  if [[ -e "$dir/renew.env" || -L "$dir/renew.env" ]]; then
    [[ ! -L "$dir" && ! -L "$dir/renew.env" && -f "$dir/renew.env" &&
      "$(stat -c '%u:%a' "$dir")" == 0:700 && "$(stat -c '%u:%a' "$dir/renew.env")" == 0:600 ]] || return 1
    id -u vdrenew >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin vdrenew || return 1
    # The API can read status, but cannot replace the renewal state or lock.
    install -d -o vdrenew -g vdradio -m 2750 /var/lib/vanilla-dream-dns || return 1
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
