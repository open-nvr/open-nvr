#!/usr/bin/env bash
# The WINDOWS installer's admin login, release-notices and install-count
# prompts, driving the real PowerShell functions from scripts/install.ps1.
#
# Same rules as test_installer_notices.sh: nothing asked of a script,
# nothing sent unless a person typed an address (or "same"), "no" works the
# first time and is remembered, the count has no default. Plus the one that
# is sharp on Windows: on redirected, exhausted input Read-Host returns ""
# forever, so every loop here must end when the input does.
set -u

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO_ROOT" || exit 1

PWSH_RUN=""
if command -v pwsh >/dev/null 2>&1; then
    PWSH_RUN="pwsh"
elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    PWSH_RUN="docker run --rm -i -v ${REPO_ROOT}:/repo -w /repo mcr.microsoft.com/powershell:7.4-ubuntu-22.04 pwsh"
else
    echo "SKIP: neither pwsh nor docker is available to run the PowerShell notices tests."
    exit 0
fi

echo "Running installer notices tests (PowerShell)"
echo ""

HARNESS_DIR="$REPO_ROOT/tests/host-hardening/.notices-ps1.$$"
mkdir -p "$HARNESS_DIR"
trap 'rm -rf "$HARNESS_DIR"' EXIT
cat > "$HARNESS_DIR/harness.ps1" <<'PSEOF'
$ErrorActionPreference = 'Stop'
$lines = Get-Content 'scripts/install.ps1'
$s = $lines.IndexOf(($lines | Where-Object { $_ -match '^# -- The admin login, release notices and the install count' } | Select-Object -First 1))
$e = $lines.IndexOf(($lines | Where-Object { $_ -match '^# -- end of the admin login, release notices and the install count --' } | Select-Object -First 1))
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
# The two edges are replaced after the real block is loaded: what a person
# types, and what would have gone to the service.
$script:RealRead = ${function:Read-PromptLine}
function Read-PromptLine([string]$Prompt) {
    $script:Asked += "|$Prompt"
    if ($script:AI -ge $script:Answers.Count) { return $null }       # the input ran dry
    $a = $script:Answers[$script:AI]; $script:AI++
    if ($a -eq 'ENTER') { return '' }
    return $a
}
function Send-NoticesAddress([string]$Email) { $script:Sent += "|$Email"; return $script:SendResult }

function Reset([bool]$Fresh, [hashtable]$Env = @{}, [string]$Answers = '', [string]$Interactive = '1') {
    $script:FreshEnv = $Fresh; $script:Env = $Env
    $script:Answers = @(); if ($Answers) { $script:Answers = $Answers -split ',' }
    $script:AI = 0; $script:Asked = ''; $script:Said = ''; $script:Sent = ''; $script:Legacy = ''; $script:SendResult = 0
    $env:OPENNVR_INSTALLER_INTERACTIVE = $Interactive
    $env:OPENNVR_NOTIFY_EMAIL = $null; $env:OPENNVR_INSTALL_COUNT = $null
}

# -- the address check --
$bad = @()
foreach ($good in 'a@b.co', 'first.last+tag@sub.example.org', 'USER_1@host-name.example') { if (-not (Test-LooksLikeEmail $good)) { $bad += "refused:$good" } }
foreach ($junk in '', 'no', 'admin', 'a@b', 'a b@c.com', 'a@b..com', 'a@b.c', 'a"@b.com', 'a@b.com,x@y.com', "a@b.com`nx") { if (Test-LooksLikeEmail $junk) { $bad += "accepted:[$junk]" } }
Check 'Test-LooksLikeEmail accepts addresses and refuses everything else' ($bad.Count -eq 0) ($bad -join ' ')

# -- the admin login --
Reset $true @{} '  Asha@Example.COM '
Configure-AdminAccount
Check 'fresh install: the email typed is the login, lower-cased, and is not sent' `
    ($script:Env.DEFAULT_ADMIN_USERNAME -eq 'asha@example.com' -and $script:Env.DEFAULT_ADMIN_EMAIL -eq 'asha@example.com' -and $script:Sent -eq '') "$($script:Env | ConvertTo-Json -Compress) sent=$($script:Sent)"

Reset $true @{} "ENTER,not-an-email,$('x' * 60)@example.com,admin"
Configure-AdminAccount
Check 'fresh install: junk and Enter are asked again; "admin" gives the plain login' `
    ($script:Env.DEFAULT_ADMIN_USERNAME -eq 'admin' -and $script:Env.DEFAULT_ADMIN_EMAIL -eq 'admin@opennvr.local' -and $script:Said -match 'not an email address' -and $script:Said -match 'at most 50') $script:Said

Reset $true @{} ''
Configure-AdminAccount
Check 'fresh install: input ending mid-prompt falls back to admin instead of looping' ($script:Env.DEFAULT_ADMIN_USERNAME -eq 'admin') ''

Reset $true @{} 'asha@example.com' '0'
Configure-AdminAccount
Check 'a script (no console) gets the two questions it always got, same defaults' `
    ($script:Legacy -eq '|DEFAULT_ADMIN_USERNAME|DEFAULT_ADMIN_EMAIL' -and $script:Env.DEFAULT_ADMIN_USERNAME -eq 'admin' -and $script:Asked -eq '') "$($script:Legacy) asked=$($script:Asked)"

Reset $false @{ DEFAULT_ADMIN_USERNAME = 'operator'; DEFAULT_ADMIN_EMAIL = 'op@site.example' } 'asha@example.com'
Configure-AdminAccount
Check 'an existing installation keeps its admin name on reconfigure' ($script:Env.DEFAULT_ADMIN_USERNAME -eq 'operator' -and $script:Asked -eq '') ''

# -- release notices --
Reset $true @{} 'Asha@Example.com'
Configure-ReleaseNotices
Check 'a typed address is sent once and recorded' `
    ($script:Sent -eq '|asha@example.com' -and $script:Env.RELEASE_NOTICES -eq 'subscribed' -and $script:Said -match 'confirmation link') "sent=$($script:Sent) $($script:Said)"

Reset $true @{ DEFAULT_ADMIN_EMAIL = 'asha@example.com' } 'ENTER,ENTER,junk,no'
Configure-ReleaseNotices
Check 'Enter alone subscribes nobody: it asks again, and "no" ends it' ($script:Sent -eq '' -and $script:Env.RELEASE_NOTICES -eq 'declined') "sent=$($script:Sent)"

Reset $true @{ DEFAULT_ADMIN_EMAIL = 'asha@example.com' } 'same'
Configure-ReleaseNotices
$first = $script:Sent
Reset $true @{ DEFAULT_ADMIN_EMAIL = 'admin@opennvr.local' } 'same,no'
Configure-ReleaseNotices
Check '"same" uses the admin email, and only when there is a real one' `
    ($first -eq '|asha@example.com' -and $script:Sent -eq '' -and $script:Asked -notmatch 'opennvr\.local') "first=$first sent=$($script:Sent)"

Reset $true @{ DEFAULT_ADMIN_EMAIL = 'asha@example.com' } 'no'
Configure-ReleaseNotices
Check 'the admin email is never sent without being asked for' ($script:Sent -eq '') $script:Sent

Reset $false @{ RELEASE_NOTICES = 'declined' } 'asha@example.com'
Configure-ReleaseNotices
Check 'an answer is remembered: no second question on a later run' ($script:Sent -eq '' -and $script:Asked -eq '') $script:Asked

Reset $true @{ DEFAULT_ADMIN_EMAIL = 'asha@example.com' } 'asha@example.com,y' '0'
Configure-ReleaseNotices; Configure-InstallCount
Check 'no console: nothing asked, nothing sent, nothing recorded' `
    ($script:Sent -eq '' -and $script:Asked -eq '' -and -not $script:Env.RELEASE_NOTICES -and -not $script:Env.INSTALL_COUNT) "asked=$($script:Asked)"

Reset $true @{} ''
Configure-ReleaseNotices; Configure-InstallCount
Check 'input ending mid-prompt counts as no for both questions' `
    ($script:Sent -eq '' -and $script:Env.RELEASE_NOTICES -eq 'declined' -and $script:Env.INSTALL_COUNT -eq 'off') ($script:Env | ConvertTo-Json -Compress)

Reset $true @{} 'asha@example.com'; $script:SendResult = 2
Configure-ReleaseNotices
Check 'an unreachable service is said plainly and the install carries on' `
    (-not $script:Env.RELEASE_NOTICES -and $script:Said -match 'nothing was sent' -and $script:Said -match 'opennvr\.org/notify') $script:Said

Reset $true @{} '' '0'; $env:OPENNVR_NOTIFY_EMAIL = 'Ops@Example.org'
Configure-ReleaseNotices
$first = $script:Sent; $state = $script:Env.RELEASE_NOTICES
Reset $true @{} '' '0'; $env:OPENNVR_NOTIFY_EMAIL = 'no'
Configure-ReleaseNotices
Check 'a script can ask for notices, or refuse them, in the environment' `
    ($first -eq '|ops@example.org' -and $state -eq 'subscribed' -and $script:Sent -eq '' -and $script:Env.RELEASE_NOTICES -eq 'declined') "first=$first"
$env:OPENNVR_NOTIFY_EMAIL = $null

# -- the install count --
Reset $true @{} 'ENTER,maybe,Y'
Configure-InstallCount
$on = $script:Env.INSTALL_COUNT
Reset $true @{} 'n'
Configure-InstallCount
Check 'the count has no default: Enter and junk are asked again, y turns it on' ($on -eq 'on' -and $script:Env.INSTALL_COUNT -eq 'off' -and $script:Sent -eq '') "on=$on"

Reset $false @{ INSTALL_COUNT = 'off' } 'y'
Configure-InstallCount
$kept = $script:Env.INSTALL_COUNT; $asked = $script:Asked
Reset $true @{} '' '0'; $env:OPENNVR_INSTALL_COUNT = 'on'
Configure-InstallCount
Check "the count's answer is remembered, and a script can set it" ($kept -eq 'off' -and $asked -eq '' -and $script:Env.INSTALL_COUNT -eq 'on') "kept=$kept"
$env:OPENNVR_INSTALL_COUNT = $null

# -- the real reader on input that has ended (this harness runs with no stdin) --
${function:Read-PromptLine} = $script:RealRead
Reset $true @{} ''
Configure-ReleaseNotices *> $null; Configure-InstallCount *> $null
Check 'the real prompt reader ends both loops when the input is exhausted' `
    ($script:Env.RELEASE_NOTICES -eq 'declined' -and $script:Env.INSTALL_COUNT -eq 'off' -and $script:Sent -eq '') ($script:Env | ConvertTo-Json -Compress)

# -- the whole script still parses, and Prepare-Environment asks all three --
$errors = $null
[System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path 'scripts/install.ps1'), [ref]$null, [ref]$errors) | Out-Null
$text = $lines -join "`n"
Check 'install.ps1 parses and Prepare-Environment asks all three' `
    ($errors.Count -eq 0 -and $text -match '(?m)^    Configure-AdminAccount$' -and $text -match '(?m)^    Configure-ReleaseNotices$' -and $text -match '(?m)^    Configure-InstallCount$') "parse errors: $($errors.Count)"

Write-Output ''
Write-Output "Ran $($script:Run) tests, $($script:Failed) failed"
if ($script:Failed -gt 0) { exit 1 }
PSEOF

REL="tests/host-hardening/.notices-ps1.$$/harness.ps1"
# No stdin on purpose: the last behaviour test needs the input to be at its end.
$PWSH_RUN -NoProfile -NonInteractive -File "$REL" </dev/null
