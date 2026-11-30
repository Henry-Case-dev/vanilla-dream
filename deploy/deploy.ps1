<#
.SYNOPSIS
  Deploy Vanilla Dream Radio to the production VPS.

.DESCRIPTION
  Builds the frontend locally, pushes the current main branch, uploads the static
  build, stages the exact commit on the server and runs that release's own
  deploy/update.sh (never the previously installed script).

  The server pulls code from GitHub, so the commit must be pushed first.

.EXAMPLE
  pwsh deploy/deploy.ps1
  pwsh deploy/deploy.ps1 -SkipPush
#>
param(
  [string]$SshHost = "root@192.255.209.205",
  [string]$SshKey = "$env:USERPROFILE\.ssh\adminbot_vps",
  [switch]$SkipPush,
  [switch]$SkipBuild
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
  $sha = (git rev-parse HEAD).Trim()
  $branch = (git rev-parse --abbrev-ref HEAD).Trim()
  if ($branch -ne "main") { throw "Deploy is allowed only from main (current: $branch)" }

  if (-not $SkipPush) {
    git push origin main
    if ($LASTEXITCODE -ne 0) { throw "git push failed" }
  }

  if (-not $SkipBuild) {
    Push-Location (Join-Path $root "frontend")
    try {
      npm ci --no-audit --no-fund
      if ($LASTEXITCODE -ne 0) { throw "npm ci failed" }
      npm run build
      if ($LASTEXITCODE -ne 0) { throw "npm run build failed" }
    } finally { Pop-Location }
  }

  $tar = Join-Path ([IO.Path]::GetTempPath()) "vdr-dist-$sha.tar.gz"
  if (Test-Path $tar) { Remove-Item $tar -Force }
  tar -czf $tar -C (Join-Path $root "frontend") dist

  $remoteTar = "/tmp/vdr-dist-$sha.tar.gz"
  scp -i $SshKey -q $tar "${SshHost}:$remoteTar"
  if ($LASTEXITCODE -ne 0) { throw "scp failed" }

  # Run the deploy/update.sh that belongs to the fetched release, not the one
  # currently installed under /opt/vanilla-dream-radio/current. On the first
  # 1.4.0 deploy "current" is still the previous release and its script must
  # not drive the new release. The staged SHA is verified before execution.
  $remoteScript = @'
set -Eeuo pipefail
SHA="__SHA__"
FRONTEND="__FRONTEND__"
APP="${VDR_APP_DIR:-/opt/vanilla-dream-radio}"
REPO="${VDR_REPO_URL:-https://github.com/Henry-Case-dev/vanilla-dream.git}"
REL="$APP/releases/$SHA"
if [[ ! -d "$REL/.git" ]]; then
  tmp="$(mktemp -d)"
  git clone --quiet --no-checkout "$REPO" "$tmp/repo"
  git -C "$tmp/repo" fetch --quiet origin "$SHA" 2>/dev/null || true
  git -C "$tmp/repo" checkout --quiet "$SHA"
  mkdir -p "$APP/releases"
  mv "$tmp/repo" "$REL"
  rm -rf "$tmp"
fi
actual="$(git -C "$REL" rev-parse HEAD 2>/dev/null || true)"
if [[ "$actual" != "$SHA" ]]; then
  echo "ERROR: staged release $REL is '${actual:-missing}', expected '$SHA'" >&2
  exit 3
fi
if [[ ! -f "$REL/deploy/update.sh" ]]; then
  echo "ERROR: staged release $REL has no deploy/update.sh" >&2
  exit 4
fi
exec bash "$REL/deploy/update.sh" --sha "$SHA" --frontend "$FRONTEND"
'@
  $remoteScript = $remoteScript.Replace("__SHA__", $sha).Replace("__FRONTEND__", $remoteTar)
  # The here-string may carry CRLF from a Windows checkout; bash needs LF.
  $remoteScript = $remoteScript.Replace("`r`n", "`n")
  ssh -i $SshKey $SshHost $remoteScript
  if ($LASTEXITCODE -ne 0) { throw "remote update failed for staged release $sha" }

  Remove-Item $tar -Force
  Write-Host "Deployed $sha"
} finally {
  Pop-Location
}
