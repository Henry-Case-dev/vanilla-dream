#!/usr/bin/env bash
# Caddy helpers for the release-owned radio site. The shared Caddyfile and
# unrelated imported sites are read-only inputs to the radio transaction.

radio_site_boundary() {
  local root="$1" site="$1/sites/vanilla-dream.caddy"
  [[ -d "$root/sites" && ! -L "$root/sites" && -f "$root/Caddyfile" \
    && ! -L "$root/Caddyfile" && ! -L "$site" ]] || return 1
  grep -Eq '^[[:space:]]*import[[:space:]]+(/etc/caddy/)?sites/\*\.caddy([[:space:]]+#.*)?[[:space:]]*$' "$root/Caddyfile"
}

radio_load_origins() {
  local release="$1" env_file="$2" python_bin hosts
  python_bin="${RELEASE_VENV:-$APP_DIR/venv}/bin/python"
  [[ -x "$python_bin" && -d "$release/backend" && -f "$env_file" && ! -L "$env_file" ]] || return 1
  hosts="$("$python_bin" -IB - "$release/backend" "$env_file" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
from app.public_origins import DEFAULT_PUBLIC_ORIGINS, configured_origins, normalize_origin

sys.path.insert(0, sys.argv[1] + '/../deploy')
from radio_env import load
values = load(sys.argv[2])

base = values.get("VD_PUBLIC_BASE_URL", DEFAULT_PUBLIC_ORIGINS) or DEFAULT_PUBLIC_ORIGINS
primary = normalize_origin(base)
if primary is None:
    raise SystemExit("invalid VD_PUBLIC_BASE_URL")
try:
    # Without an explicit list the historical DuckDNS default plus the primary
    # seed is used; an explicit pool is authoritative and may omit DuckDNS.
    origins = configured_origins(values.get("VD_PUBLIC_ORIGINS"), primary)
except ValueError as exc:
    raise SystemExit(str(exc))
for origin in origins:
    print(origin.removeprefix("https://"))
PY
  )" || return 1
  mapfile -t RADIO_HOSTS <<< "$hosts"
  ((${#RADIO_HOSTS[@]} > 0))
}

radio_render_site() {
  local release="$1" env_file="$2" host https_hosts='' http_hosts=''
  local template="$release/deploy/caddy/vanilla-dream.caddy"
  local current_helper candidate_helper
  [[ -d "$release" && ! -L "$release" && -f "$template" && ! -L "$template" ]] || return 1
  current_helper="$(readlink -f "${BASH_SOURCE[0]}")" || return 1
  candidate_helper="$(readlink -f "$release/deploy/caddy/site.sh")" || return 1
  [[ "$current_helper" == "$candidate_helper" ]] || {
    echo "ERROR: Caddy helper does not belong to release $release" >&2
    return 1
  }
  radio_load_origins "$release" "$env_file" || return 1
  grep -Fxq '__HTTPS_HOSTS__ {' "$template" && grep -Fxq '__HTTP_HOSTS__ {' "$template" || return 1
  # Guard against a stale 1.5.1 template being rendered into the new release.
  grep -Fq '@station_stream path_regexp' "$template" || return 1
  grep -Fq 'respond @legacy_audio 404' "$template" || return 1
  for host in "${RADIO_HOSTS[@]}"; do
    [[ "$host" =~ ^[a-z0-9.-]+[a-z]$ ]] || return 1
    https_hosts+="${https_hosts:+, }$host"
    http_hosts+="${http_hosts:+, }http://$host"
  done
  sed -e "s/__HTTPS_HOSTS__/$https_hosts/" -e "s|__HTTP_HOSTS__|$http_hosts|" "$template"
}

# curl does not follow redirects and validates the certificate by default.
# --resolve keeps the probe local while still exercising the requested Host/SNI.
radio_caddy_http_raw() {
  local url="$1" host="$2"
  curl -q --silent --show-error --noproxy '*' --max-redirs 0 --max-time 8 \
    --write-out $'\n%{http_code}' --resolve "$host:443:127.0.0.1" \
    --resolve "$host:80:127.0.0.1" "$url" 2>/dev/null
}

radio_caddy_http_body() {
  local url="$1" host="$2" result
  result="$(radio_caddy_http_raw "$url" "$host")" || return 1
  [[ "${result##*$'\n'}" == 200 ]] || return 1
  printf '%s' "${result%$'\n'*}"
}

radio_caddy_http_status() {
  local url="$1" host="$2"
  curl -q --silent --show-error --noproxy '*' --max-redirs 0 --max-time 8 \
    --output /dev/null --write-out '%{http_code}' \
    --resolve "$host:443:127.0.0.1" --resolve "$host:80:127.0.0.1" "$url" 2>/dev/null
}

radio_gateway_json_ok() {
  local release="$1" body="$2" python_bin
  python_bin="${RELEASE_VENV:-$APP_DIR/venv}/bin/python"
  [[ -n "$body" ]] || return 1
  printf '%s' "$body" | "$python_bin" -I -c '
import json, sys
try:
    data = json.load(sys.stdin)
except Exception:
    raise SystemExit(1)
if not isinstance(data, (dict, list)):
    raise SystemExit(1)
' 2>/dev/null
}

radio_public_asset_ok() {
  local host="$1" index matches asset response mime bundle
  index="$(radio_caddy_http_body "https://$host/" "$host")" || return 1
  matches="$(printf '%s' "$index" | grep -oE '<script[^>]*[[:space:]]src="/assets/[A-Za-z0-9_.-]+\.js"' || true)"
  asset="$(head -n1 <<<"$matches")"
  [[ -n "$asset" ]] || return 1
  asset=${asset##*src=\"}; asset=${asset%\"}
  [[ -s "$APP_DIR/frontend-dist$asset" && ! -L "$APP_DIR/frontend-dist$asset" ]] || return 1
  bundle="$(mktemp)" || return 1
  response="$(curl -q --silent --show-error --noproxy '*' --max-time 8 \
    --output "$bundle" --write-out '%{http_code} %{content_type}' --resolve "$host:443:127.0.0.1" \
    "https://$host$asset")" || { rm -f "$bundle"; return 1; }
  mime=${response%%;*}
  if [[ "$mime" != '200 application/javascript' && "$mime" != '200 text/javascript' ]] ||
    ! cmp -s "$bundle" "$APP_DIR/frontend-dist$asset" || grep -Eiq '^[[:space:]]*<(!doctype|html|head|body)' "$bundle"; then
    rm -f "$bundle"
    return 1
  fi
  rm -f "$bundle"
}

# Parse the public station list from the gateway. Prints one slug per line;
# an empty list (zero stations) is a valid state and prints nothing.
radio_public_slugs() {
  local body="$1" python_bin
  python_bin="${RELEASE_VENV:-$APP_DIR/venv}/bin/python"
  printf '%s' "$body" | "$python_bin" -I -c '
import json, re, sys
try:
    data = json.load(sys.stdin)
except Exception:
    raise SystemExit(1)
if isinstance(data, dict):
    items = data.get("stations")
    if items is None:
        items = data.get("items")
else:
    items = data
if not isinstance(items, list):
    raise SystemExit(1)
for item in items:
    slug = item.get("slug") if isinstance(item, dict) else None
    if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?", slug):
        raise SystemExit(1)
    print(slug)
'
}

radio_check_origins() {
  local action="$1" host scheme body status expected primary observed ext slug

  # The gateway must answer locally even with zero stations.
  body="$(radio_caddy_http_body http://127.0.0.1:8100/api/public/stations 127.0.0.1)" || return 1
  radio_gateway_json_ok "$1" "$body" || return 1
  if ! radio_public_slugs "$body" >/dev/null; then return 1; fi

  for host in "${RADIO_HOSTS[@]}"; do
    body="$(radio_caddy_http_body "https://$host/api/public/stations" "$host")" || return 1
    radio_gateway_json_ok "$1" "$body" || return 1
    slugs_text="$(radio_public_slugs "$body")" || return 1
    mapfile -t slugs <<<"$slugs_text"
    # Legacy single-station root routes must be honest 404s, never audio/HTML.
    for ext in mp3 m3u pls; do
      status="$(radio_caddy_http_status "https://$host/radio.$ext" "$host")" || return 1
      [[ "$status" == 404 ]] || return 1
      status="$(radio_caddy_http_status "http://$host/radio.$ext" "$host")" || return 1
      [[ "$status" == 404 ]] || return 1
    done
    # Internal API paths are never exposed through Caddy.
    status="$(radio_caddy_http_status "https://$host/api/internal/health" "$host")" || return 1
    [[ "$status" == 404 ]] || return 1
    # Canonical station-scoped playlists when stations exist.
    for slug in "${slugs[@]}"; do
      [[ -n "$slug" ]] || continue
      body="$(radio_caddy_http_body "https://$host/$slug/radio.m3u" "$host")" || return 1
      grep -Fxq "#EXTM3U" <<<"$body" || return 1
      grep -Fq "https://$host/$slug/radio.mp3" <<<"$body" || return 1
      body="$(radio_caddy_http_body "https://$host/$slug/radio.pls" "$host")" || return 1
      grep -Fq "File1=https://$host/$slug/radio.mp3" <<<"$body" || return 1
    done
    if [[ "$action" == update || -f "$APP_DIR/frontend-dist/index.html" ]]; then radio_public_asset_ok "$host" || return 1; fi
  done
}

radio_adminbot_health_ok() {
  radio_caddy_http_body http://127.0.0.1:8000/healthz 127.0.0.1 >/dev/null
}

radio_restored_site_ok() (
  local site="$1" action="$2" header host body
  local -a previous=()
  header="$(awk '/^[[:alnum:]]/ && /\{$/ {print; exit}' "$site")" || return 1
  header=${header%\{}; header=${header//,/ }
  read -ra previous <<< "$header"
  ((${#previous[@]})) || return 1
  # Restore exactly the hosts the previous fragment served. Older releases
  # always listed DuckDNS, so no implicit host is added here; an explicit
  # pool may legitimately omit it.
  RADIO_HOSTS=()
  for host in "${previous[@]}"; do
    host=${host#https://}
    [[ "$host" =~ ^[a-z0-9.-]+[a-z]$ ]] || return 1
    [[ " ${RADIO_HOSTS[*]} " == *" $host "* ]] || RADIO_HOSTS+=("$host")
  done
  ((${#RADIO_HOSTS[@]})) || return 1
  local failed=0 body
  for host in "${RADIO_HOSTS[@]}"; do
    # Either the 1.5.1 or the 2.0.0 API endpoint must be healthy after a
    # rollback; the station list may simply be empty.
    if ! body="$(radio_caddy_http_body "https://$host/api/public/stations" "$host")"; then
      if ! body="$(radio_caddy_http_body "https://$host/api/public/now-playing" "$host")"; then
        failed=1
      fi
    fi
    [[ $failed -eq 0 ]] && radio_gateway_json_ok "restore" "$body" || failed=1
    if [[ "$action" == update || -f "$APP_DIR/frontend-dist/index.html" ]]; then
      radio_public_asset_ok "$host" || failed=1
    fi
  done
  return "$failed"
)

# Stable caller API: (Caddy root, release root, env file, install|update).
# This transaction snapshots/restores only the radio site, never Caddyfile.
radio_apply_site() (
  set -o pipefail
  local root="$1" release="$2" env_file="$3" action="$4"
  local site="$root/sites/vanilla-dream.caddy" config="$root/Caddyfile"
  local work changed=0 reload=0 absent=0 code
  [[ "$action" == install || "$action" == update ]] || return 1
  radio_site_boundary "$root" || {
    echo 'Caddy must already import sites/*.caddy; shared configuration was not modified.' >&2
    return 1
  }
  # Serialize this radio-file update against another deploy.
  exec 9<"$root/sites" && flock -n 9 || return 1
  work="$(mktemp -d "$root/sites/.vdradio.XXXXXX")" || return 1
  rollback_radio_site() {
    code=$?
    trap - EXIT INT TERM HUP
    if ((code != 0 && changed)); then
      if ((absent)); then
        rm -f "$site" || { echo 'ERROR: Caddy rollback incomplete. Remove the failed radio fragment.' >&2; exit 2; }
      elif [[ -f "$work/previous" ]]; then
        mv -Tf "$work/previous" "$site" || { echo "ERROR: Caddy rollback incomplete. Restore $work/previous" >&2; exit 2; }
      else
        echo 'ERROR: Caddy rollback incomplete. The previous radio fragment is missing.' >&2
        exit 2
      fi
      if ((reload)); then
        caddy validate --config "$config" >/dev/null 2>&1 && systemctl reload caddy || code=2
        radio_adminbot_health_ok || code=2
        ((absent)) || radio_restored_site_ok "$site" "$action" || code=2
        if ((code == 2)); then
          echo 'ERROR: Caddy rollback incomplete. Check Adminbot and the previous HTTPS radio hosts including DuckDNS.' >&2
        fi
      fi
    fi
    rm -f "$work/next" "$work/previous"
    rmdir "$work"
    exit "$code"
  }
  trap rollback_radio_site EXIT
  trap 'exit 1' INT TERM HUP

  radio_render_site "$release" "$env_file" > "$work/next" || return 1
  if [[ -e "$site" || -L "$site" ]]; then
    [[ -f "$site" && ! -L "$site" ]] || return 1
    if ! cmp -s "$site" "$work/next"; then
      cp -p "$site" "$work/previous" || return 1
      changed=1
    fi
  else
    absent=1
    changed=1
  fi
  if ((changed)); then
    chmod 0644 "$work/next" || return 1
    mv -Tf "$work/next" "$site" || return 1
  fi
  caddy validate --config "$config" >/dev/null 2>&1 || return 1
  if ((changed)); then
    reload=1
    systemctl reload caddy || return 1
  fi
  systemctl is-active --quiet caddy || return 1
  if ((reload)); then radio_adminbot_health_ok || exit 1; fi
  local attempt
  for attempt in {1..10}; do
    if radio_check_origins "$action"; then changed=0; exit 0; fi
    (( reload && attempt < 10 )) || break
    sleep 2
  done
  echo 'Check TLS, radio metadata, playlists and assets on each configured host.' >&2
  exit 1
)
