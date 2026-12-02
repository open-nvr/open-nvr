#!/usr/bin/env bash
# The WINDOWS installer's admin login and install count, driving the real
# PowerShell functions from scripts/install.ps1.
#
# Same rules as test_installer_notices.sh: Enter at the login is "admin", no
# email is asked for or sent, the count is on for a new installation without
# a question, an older install that was never asked stays uncounted, and an
# air-gapped one is never counted. Plus the one that is sharp on Windows: on
# redirected, exhausted input Read-Host returns "" forever, so the login loop
# must end when the input does.
set -u

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO_ROOT" || exit 1

PWSH_RUN=""
if command -v pwsh >/dev/null 2>&1; then
    PWSH_RUN="pwsh"
elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    PWSH_RUN="docker run --rm -i -v ${REPO_ROOT}:/repo -w /repo mcr.microsoft.com/powershell:7.4-ubuntu-22.04 pwsh"
else
    echo "SKIP: neither pwsh nor docker is available to run the PowerShell tests."
    exit 0
fi

echo "Running installer admin login and install count tests (PowerShell)"
echo ""

HARNESS_DIR="$REPO_ROOT/tests/host-hardening/.notices-ps1.$$"
mkdir -p "$HARNESS_DIR"
trap 'rm -rf "$HARNESS_DIR"' EXIT
cat > "$HARNESS_DIR/harness.ps1" <<'PSEOF'
$ErrorActionPreference = 'Stop'
$lines = Get-Content 'scripts/install.ps1'
$s = $lines.IndexOf(($lines | Where-Object { $_ -match '^# -- The admin login and the install count' } | Select-Object -First 1))
$e = $lines.IndexOf(($lines | Where-Object { $_ -match '^# -- end of the admin login and the install count --' } | Select-Object -First 1))
if ($s -lt 0 -or $e -lt 0) { Write-Output 'EXTRACT-FAILED'; exit 1 }
$block = ($lines[$s..$e] -join "`n")

$script:Run = 0; $script:Failed = 0
function Check([string]$Name, [bool]$Okay, [string]$Detail = '') {
    $script:Run++
    if ($Okay) { Write-Output ("  [{0,2}] {1} ... PASS" -f $script:Run, $Name) }
    else { $script:Failed++; Write-Output ("  [{0,2}] {1} ... FAIL" -f $script:Run, $Name); Write-Output "      $Detail" }
}

# The prompts' own text is not what is under test; keep the report readable.
function Write-Host { }
function Ok([string]$m) { $script:Said += "|ok:$m" }
function Warn([string]$m) { $script:Said += "|warn:$m" }
function Info([string]$m) { $script:Said += "|info:$m" }
function Get-EnvValue([string]$k) { $script:Env[$k] }
function Set-EnvValue([string]$k, [string]$v) { $script:Env[$k] = $v }
function Configure-Value([string]$Key, [string]$Label, [string]$Default) {
    $script:Legacy += "|$Key"
    if (-not $script:Env[$Key]) { $script:Env[$Key] = $Default }
}
. ([scriptblock]::Create($block))
# What a person types is replaced after the real block is loaded.
$script:RealRead = ${function:Read-PromptLine}
function Read-PromptLine([string]$Prompt) {
    $script:Asked += "|$Prompt"
    if ($script:AI -ge $script:Answers.Count) { return $null }       # the input ran dry
    $a = $script:Answers[$script:AI]; $script:AI++
    if ($a -eq 'ENTER') { return '' }
    return $a
}

function Reset([string]$Kind, [hashtable]$Env = @{}, [string]$Answers = '', [string]$Interactive = '1') {
    $script:FreshEnv = ($Kind -eq 'fresh'); $script:PriorSetupState = ''
    if ($Kind -eq 'resumed') { $script:PriorSetupState = 'in_progress' }
    $script:Env = $Env
    $script:Answers = @(); if ($Answers) { $script:Answers = $Answers -split ',' }
    $script:AI = 0; $script:Asked = ''; $script:Said = ''; $script:Legacy = ''
    $env:OPENNVR_INSTALLER_INTERACTIVE = $Interactive
    $env:OPENNVR_INSTALL_COUNT = $null; $env:OPENNVR_AIR_GAPPED = $null
}

# -- the address check --
$bad = @()
foreach ($good in 'a@b.co', 'first.last+tag@sub.example.org', 'USER_1@host-name.example') { if (-not (Test-LooksLikeEmail $good)) { $bad += "refused:$good" } }
foreach ($junk in '', 'no', 'admin', 'a@b', 'a b@c.com', 'a@b..com', 'a@b.c', 'a"@b.com', 'a@b.com,x@y.com', "a@b.com`nx") { if (Test-LooksLikeEmail $junk) { $bad += "accepted:[$junk]" } }
Check 'Test-LooksLikeEmail accepts addresses and refuses everything else' ($bad.Count -eq 0) ($bad -join ' ')

# -- the admin login --
Reset 'fresh' @{} 'ENTER'
Configure-AdminAccount
Check 'fresh install: Enter at the admin login is "admin"' `
    ($script:Env.DEFAULT_ADMIN_USERNAME -eq 'admin' -and $script:Env.DEFAULT_ADMIN_EMAIL -eq 'admin@opennvr.local' -and $script:Asked -eq '|Administrator login [admin]' -and $script:Said -notmatch 'not an email address') "asked=$($script:Asked) said=$($script:Said)"

Reset 'fresh' @{} '  Asha@Example.COM '
Configure-AdminAccount
Check 'fresh install: the email typed is the login, lower-cased' `
    ($script:Env.DEFAULT_ADMIN_USERNAME -eq 'asha@example.com' -and $script:Env.DEFAULT_ADMIN_EMAIL -eq 'asha@example.com') ($script:Env | ConvertTo-Json -Compress)

Reset 'fresh' @{} "not-an-email,$('x' * 60)@example.com,ENTER"
Configure-AdminAccount
Check 'fresh install: junk is asked again, then Enter gives the plain login' `
    ($script:Env.DEFAULT_ADMIN_USERNAME -eq 'admin' -and $script:Env.DEFAULT_ADMIN_EMAIL -eq 'admin@opennvr.local' -and $script:Said -match 'not an email address' -and $script:Said -match 'at most 50') $script:Said

Reset 'fresh' @{} ''
Configure-AdminAccount
Check 'fresh install: input ending mid-prompt falls back to admin instead of looping' ($script:Env.DEFAULT_ADMIN_USERNAME -eq 'admin') ''

Reset 'fresh' @{} 'asha@example.com' '0'
Configure-AdminAccount
Check 'a script (no console) gets the two questions it always got, same defaults' `
    ($script:Legacy -eq '|DEFAULT_ADMIN_USERNAME|DEFAULT_ADMIN_EMAIL' -and $script:Env.DEFAULT_ADMIN_USERNAME -eq 'admin' -and $script:Asked -eq '') "$($script:Legacy) asked=$($script:Asked)"

Reset 'existing' @{ DEFAULT_ADMIN_USERNAME = 'operator'; DEFAULT_ADMIN_EMAIL = 'op@site.example' } 'asha@example.com'
Configure-AdminAccount
Check 'an existing installation keeps its admin name on reconfigure' ($script:Env.DEFAULT_ADMIN_USERNAME -eq 'operator' -and $script:Asked -eq '') ''

# -- the install count --
Reset 'fresh' @{} ''
Configure-InstallCount
Check 'a new installation is counted, without a question, and is told so' `
    ($script:Env.INSTALL_COUNT -eq 'on' -and $script:Asked -eq '' -and $script:Said -match 'install count: on' -and $script:Said -match 'INSTALL_COUNT=off') "asked=$($script:Asked) said=$($script:Said)"

Reset 'fresh' @{} '' '0'
Configure-InstallCount
Check 'a scripted new installation is counted too' ($script:Env.INSTALL_COUNT -eq 'on') ($script:Env | ConvertTo-Json -Compress)

Reset 'resumed' @{} ''
Configure-InstallCount
Check 'an install whose first run stopped part-way is still new, and counted' ($script:Env.INSTALL_COUNT -eq 'on') ''

Reset 'existing' @{ SETUP_STATE = 'done' } ''
Configure-InstallCount
Check 'an installation from before this default, never asked, stays uncounted' (-not $script:Env.INSTALL_COUNT -and $script:Said -eq '') $script:Said

Reset 'fresh' @{ INSTALL_COUNT = 'off' } ''
Configure-InstallCount
Check 'an earlier answer is kept: off stays off' ($script:Env.INSTALL_COUNT -eq 'off' -and $script:Said -eq '') $script:Said

Reset 'fresh' @{} ''; $env:OPENNVR_INSTALL_COUNT = 'off'
Configure-InstallCount
$off = $script:Env.INSTALL_COUNT
Reset 'existing' @{} ''; $env:OPENNVR_INSTALL_COUNT = 'on'
Configure-InstallCount
Check 'a script can say off, or on, in the environment' ($off -eq 'off' -and $script:Env.INSTALL_COUNT -eq 'on') "off=$off on=$($script:Env.INSTALL_COUNT)"

Reset 'fresh' @{ AIR_GAPPED = 'on'; INSTALL_COUNT = 'on' } ''
Configure-InstallCount
Check 'air-gapped in .env: never counted, even if the count was on' ($script:Env.INSTALL_COUNT -eq 'off' -and $script:Said -match 'Air-gapped') $script:Said

Reset 'fresh' @{} ''; $env:OPENNVR_AIR_GAPPED = 'on'; $env:OPENNVR_INSTALL_COUNT = 'on'
Configure-InstallCount
Check 'OPENNVR_AIR_GAPPED=on is kept in .env and wins over OPENNVR_INSTALL_COUNT=on' `
    ($script:Env.AIR_GAPPED -eq 'on' -and $script:Env.INSTALL_COUNT -eq 'off') ($script:Env | ConvertTo-Json -Compress)
$env:OPENNVR_AIR_GAPPED = $null; $env:OPENNVR_INSTALL_COUNT = $null

# -- the real reader on input that has ended (this harness runs with no stdin) --
${function:Read-PromptLine} = $script:RealRead
Reset 'fresh' @{} ''
Configure-AdminAccount *> $null
Check 'the real prompt reader ends the login loop when the input is exhausted' ($script:Env.DEFAULT_ADMIN_USERNAME -eq 'admin') ($script:Env | ConvertTo-Json -Compress)

# -- the whole script still parses; Prepare-Environment asks the login, sets the count, asks no email --
$errors = $null
[System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path 'scripts/install.ps1'), [ref]$null, [ref]$errors) | Out-Null
$text = $lines -join "`n"
Check 'install.ps1 parses, and Prepare-Environment asks the login and sets the count, no email' `
    ($errors.Count -eq 0 -and $text -match '(?m)^    Configure-AdminAccount$' -and $text -match '(?m)^    Configure-InstallCount$' `
     -and $text -notmatch 'Configure-ReleaseNotices|Send-NoticesAddress|/v1/subscribe|OPENNVR_NOTIFY_EMAIL') "parse errors: $($errors.Count)"

Write-Output ''
Write-Output "Ran $($script:Run) tests, $($script:Failed) failed"
if ($script:Failed -gt 0) { exit 1 }
PSEOF

REL="tests/host-hardening/.notices-ps1.$$/harness.ps1"
# No stdin on purpose: the last behaviour test needs the input to be at its end.
$PWSH_RUN -NoProfile -NonInteractive -File "$REL" </dev/null
