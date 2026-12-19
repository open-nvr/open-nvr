#!/usr/bin/env bash
# `.\start.ps1 --main` and `--ref`: the Windows side of test_start_main.sh, driving the
# real start.ps1 and scripts/install.ps1.
#
# Same rules: nothing in the folder changes until both images are known to
# be on GHCR; a folder behind origin/main is checked out at it and main's
# own start.ps1 carries on, handing the installer OPENNVR_INSTALL_CORE_TAG;
# it refuses a folder already set up, changed tracked files, a local main
# with commits origin's lacks, and extra arguments; the installer writes
# only a well-formed sha-<7> tag, and only into a .env it has just created.
#
# The repository is a local bare "origin". GHCR is faked by swapping
# Test-GhcrTag in the copy of start.ps1 the fake origin carries (its real
# body is only an HTTPS request). Runs under pwsh, or Windows PowerShell
# when this runs from Git Bash or WSL on Windows; git is needed in either.
set -u

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO_ROOT" || exit 1

PS_RUN=""
if command -v pwsh >/dev/null 2>&1; then
    PS_RUN="pwsh"
elif command -v powershell.exe >/dev/null 2>&1; then
    PS_RUN="powershell.exe"
else
    echo "SKIP: no PowerShell (pwsh or powershell.exe) to run the start.ps1 --main tests."
    exit 0
fi
command -v git >/dev/null 2>&1 || { echo "SKIP: git is not installed."; exit 0; }

echo "Running start.ps1 --main tests ($PS_RUN)"
echo ""

HARNESS_DIR="$REPO_ROOT/tests/host-hardening/.start-main-ps1.$$"
mkdir -p "$HARNESS_DIR" || exit 1
trap 'rm -rf "$HARNESS_DIR"' EXIT
cat > "$HARNESS_DIR/harness.ps1" <<'PSEOF'
param([string]$RepoRoot, [string]$Work)
$ErrorActionPreference = 'Stop'
$script:Run = 0; $script:Failed = 0
function Check([string]$Name, [bool]$Ok, [string]$Detail) {
    $script:Run++
    if ($Ok) { Write-Output ("  [{0,2}] {1} ... PASS" -f $script:Run, $Name) }
    else { $script:Failed++; Write-Output ("  [{0,2}] {1} ... FAIL`n      {2}" -f $script:Run, $Name, $Detail) }
}
function G { & git @args; if ($LASTEXITCODE -ne 0) { throw "git $args failed" } }
$env:GIT_AUTHOR_NAME = 't'; $env:GIT_AUTHOR_EMAIL = 't@example.invalid'
$env:GIT_COMMITTER_NAME = 't'; $env:GIT_COMMITTER_EMAIL = 't@example.invalid'
$utf8 = New-Object Text.UTF8Encoding($true)
$psExe = (Get-Process -Id $PID).Path

# ── The fake origin ───────────────────────────────────────
$src = Join-Path $Work 'src'
New-Item -ItemType Directory -Force (Join-Path $src 'scripts') | Out-Null
$start = [IO.File]::ReadAllText((Join-Path $RepoRoot 'start.ps1'))
$stub = @'
function Test-GhcrTag([string]$Repo, [string]$Tag) {
    Add-Content -Path $env:FAKE_GHCR_LOG -Value "$Repo $Tag"
    return $env:FAKE_GHCR
}
'@
$swapped = [regex]::Replace($start, '(?s)function Test-GhcrTag\(.*?(?=\r?\nfunction Initialize-RefInstall)', $stub.Replace('$', '$$'))
if ($swapped -eq $start) { Write-Output 'EXTRACT-FAILED: Test-GhcrTag'; exit 1 }
[IO.File]::WriteAllText((Join-Path $src 'start.ps1'), $swapped, $utf8)
[IO.File]::WriteAllText((Join-Path $src 'scripts/install.ps1'),
    "Write-Output ""INSTALLER CORE_TAG=`$(if (`$env:OPENNVR_INSTALL_CORE_TAG) { `$env:OPENNVR_INSTALL_CORE_TAG } else { 'unset' }) HEAD=`$((git rev-parse HEAD).Trim())""`n", $utf8)
Set-Content -Path (Join-Path $src '.env.example') -Value 'CORE_TAG=0.1.13'
Push-Location $src
G init -q
G checkout -q -b main
G add -A; G commit -q -m release; G tag v0.1.13
Add-Content -Path .env.example -Value '# newer'
G add -A; G commit -q -m newer
# A feature branch off main, and a branch whose installer predates
# OPENNVR_INSTALL_CORE_TAG.
G checkout -q -b feature/x
Add-Content -Path .env.example -Value '# feature'
G add -A; G commit -q -m feature
G checkout -q -b old-branch v0.1.13
[IO.File]::WriteAllText((Join-Path $src 'scripts/install.ps1'), "Write-Output 'OLD INSTALLER'`n", $utf8)
G add -A; G commit -q -m old
G checkout -q main
Pop-Location
$origin = Join-Path $Work 'origin.git'
G clone -q --bare $src $origin
$mainHead = (git -C $origin rev-parse main).Trim()
$mainTag = "sha-$($mainHead.Substring(0, 7))"
$featHead = (git -C $origin rev-parse feature/x).Trim()
$featTag = "sha-$($featHead.Substring(0, 7))"
$site = Join-Path $Work 'site'
$ghcrLog = Join-Path $Work 'ghcr.log'

function New-Site {
    # Windows may hold the last run's start.ps1 open for a moment.
    for ($i = 0; (Test-Path $site) -and $i -lt 20; $i++) {
        try { Remove-Item -Recurse -Force $site -ErrorAction Stop } catch { Start-Sleep -Milliseconds 250 }
    }
    G clone -q $origin $site
    G -C $site checkout -q --detach v0.1.13
}
function Invoke-Main([string[]]$Extra = @()) { Invoke-Start (@('--main') + $Extra) }
function Invoke-Start([string[]]$Arguments) {
    Set-Content -Path $ghcrLog -Value ''
    $env:FAKE_GHCR_LOG = $ghcrLog
    $env:OPENNVR_LOG_FILE = 'harness'     # no transcript
    Push-Location $site
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    $script:out = (& $psExe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $site 'start.ps1') @Arguments *>&1 | Out-String)
    $script:rc = $LASTEXITCODE
    $ErrorActionPreference = $prev
    Pop-Location
}
function Head { (git -C $site rev-parse HEAD).Trim() }
$tagCommit = (git -C $origin rev-parse 'v0.1.13^{commit}').Trim()

# ── 1. Not on GHCR yet ────────────────────────────────────
New-Site
$env:FAKE_GHCR = 'no'
Invoke-Main
Check 'an unpublished sha-<7> stops it before the checkout moves' `
    ($rc -ne 0 -and (Head) -eq $tagCommit -and $out -match "core:$mainTag is not published yet" -and -not (Test-Path (Join-Path $site '.env'))) "rc=$rc out: $out"
$env:FAKE_GHCR = 'yes'

# ── 2. The normal path ────────────────────────────────────
New-Site
Invoke-Main
$branch = (git -C $site symbolic-ref -q --short HEAD)
Check 'a folder behind main is checked out at origin/main' `
    ($rc -eq 0 -and (Head) -eq $mainHead -and $branch -eq 'main') "rc=$rc head=$(Head) branch=$branch out: $out"
Check "main's own start.ps1 hands the installer CORE_TAG=sha-<7> of that commit" `
    ($out -match "INSTALLER CORE_TAG=$mainTag HEAD=$mainHead") "out: $out"
$lookups = Get-Content $ghcrLog -Raw
Check 'both core and detect-pipeline were looked up under that tag' `
    ($lookups -match "open-nvr/core $mainTag" -and $lookups -match "open-nvr/detect-pipeline $mainTag") "lookups: $lookups"
Invoke-Main
Check 'a folder already at main goes straight to the installer' `
    ($rc -eq 0 -and $out -match "INSTALLER CORE_TAG=$mainTag" -and $out -notmatch 'Checked out main') "rc=$rc out: $out"

# ── 3. Refusals ───────────────────────────────────────────
New-Site
Set-Content -Path (Join-Path $site '.env') -Value 'CORE_TAG=0.1.13'
Invoke-Main
Check 'a folder already set up (.env) is pointed at update --ref' `
    ($rc -ne 0 -and $out -match 'update --ref main --unsigned' -and (Head) -eq $tagCommit) "rc=$rc out: $out"

New-Site
Add-Content -Path (Join-Path $site '.env.example') -Value '# mine'
Invoke-Main
Check 'changed tracked files are listed and left alone' `
    ($rc -ne 0 -and $out -match '\.env\.example' -and (Get-Content (Join-Path $site '.env.example') -Raw) -match '# mine') "rc=$rc out: $out"

New-Site
G -C $site checkout -q main
Add-Content -Path (Join-Path $site '.env.example') -Value '# local work'
G -C $site commit -qam 'local work'
$localMain = (git -C $site rev-parse main).Trim()
G -C $site checkout -q --detach v0.1.13
Invoke-Main
Check "a local main with commits origin's lacks is not reset" `
    ($rc -ne 0 -and $out -match 'local branch main has commits' -and (git -C $site rev-parse main).Trim() -eq $localMain) "rc=$rc out: $out"

New-Site
Invoke-Main @('up')
Check '--main takes no other arguments' ($rc -ne 0 -and $out -match '--main goes alone') "rc=$rc out: $out"

# ── 4. --ref: any branch, tag or commit ───────────────────
New-Site
Invoke-Start @('--ref', 'feature/x')
$branch = (git -C $site symbolic-ref -q --short HEAD)
$upstream = (git -C $site rev-parse -q --abbrev-ref '@{upstream}')
$lookups = Get-Content $ghcrLog -Raw
Check "--ref <branch> checks the branch out, tracking origin's" `
    ($rc -eq 0 -and (Head) -eq $featHead -and $branch -eq 'feature/x' -and $upstream -eq 'origin/feature/x' `
     -and $out -match "INSTALLER CORE_TAG=$featTag HEAD=$featHead" -and $lookups -match "open-nvr/detect-pipeline $featTag") `
    "rc=$rc head=$(Head) branch=$branch upstream=$upstream out: $out"

New-Site
Invoke-Start @('--ref', 'origin/feature/x')
$a = "$rc $(Head)"
New-Site
Invoke-Start @('--ref=feature/x')
$b = "$rc $(Head)"
Check '--ref origin/<branch> and --ref=<branch> mean the same' ($a -eq "0 $featHead" -and $b -eq "0 $featHead") "a=$a b=$b"

New-Site
Invoke-Start @('--ref', $mainHead.Substring(0, 9))
$branch = (git -C $site symbolic-ref -q --short HEAD)
Check '--ref <short sha> checks that commit out detached' `
    ($rc -eq 0 -and (Head) -eq $mainHead -and -not $branch -and $out -match "INSTALLER CORE_TAG=$mainTag HEAD=$mainHead") "rc=$rc branch=$branch out: $out"

New-Site
Invoke-Start @('--ref', 'v0.1.13')
Check '--ref <tag> already checked out goes straight to the installer' `
    ($rc -eq 0 -and $out -match "INSTALLER CORE_TAG=sha-$($tagCommit.Substring(0, 7)) HEAD=$tagCommit" -and $out -notmatch 'Checked out') "rc=$rc out: $out"

New-Site
Invoke-Start @('--ref', 'old-branch')
Check 'a commit whose installer predates the tag hand-over is refused, unmoved' `
    ($rc -ne 0 -and $out -match 'older than installing a commit directly' -and $out -match 'update --ref old-branch --unsigned' -and (Head) -eq $tagCommit) "rc=$rc out: $out"

New-Site
Invoke-Start @('--ref', 'no-such-branch')
Check 'an unknown name is refused' ($rc -ne 0 -and $out -match 'no branch or tag called no-such-branch') "rc=$rc out: $out"

New-Site
$env:FAKE_GHCR = 'no'
Invoke-Start @('--ref', 'feature/x')
$env:FAKE_GHCR = 'yes'
Check 'an unpublished branch commit stops before the checkout moves' `
    ($rc -ne 0 -and $out -match "core:$featTag is not published yet" -and (Head) -eq $tagCommit) "rc=$rc out: $out"

New-Site
G -C $site checkout -q -b feature/x $featHead
Add-Content -Path (Join-Path $site '.env.example') -Value '# local work'
G -C $site commit -qam 'local work'
$localFeat = (git -C $site rev-parse feature/x).Trim()
G -C $site checkout -q --detach v0.1.13
Invoke-Start @('--ref', 'feature/x')
Check "a local branch with commits origin's lacks is not reset" `
    ($rc -ne 0 -and $out -match 'local branch feature/x has commits' -and (git -C $site rev-parse feature/x).Trim() -eq $localFeat) "rc=$rc out: $out"

New-Site
$bad = @()
# (Through -File a bare word after the name binds to $Command instead, as
# `update --ref main` must: a console's `.\start.ps1 --ref main up` is refused.)
foreach ($set in @(@('--ref'), @('--ref', '-x'), @('--ref', 'main..x'), @('--ref', 'main', '--x'))) {
    Invoke-Start $set
    if ($rc -eq 0 -or $out -notmatch '--ref takes one branch, tag or commit') { $bad += "[$($set -join ' ')]" }
}
Check '--ref needs exactly one plain name' ($bad.Count -eq 0 -and (Head) -eq $tagCommit) "accepted: $bad"

# ── 5. The installer's side: the real Prepare-Environment ─
$inst = [IO.File]::ReadAllText((Join-Path $RepoRoot 'scripts/install.ps1'))
$fns = foreach ($n in 'Read-EnvLines', 'Get-EnvValue', 'Set-EnvValue', 'Prepare-Environment') {
    $m = [regex]::Match($inst, "(?ms)^function $n\b.*?^\}")
    if (-not $m.Success) { Write-Output "EXTRACT-FAILED: $n"; exit 1 }
    $m.Value
}
function Get-InstallerEnv([string]$Tag, [string]$Before) {
    $dir = Join-Path $Work 'inst'
    Set-Location $Work
    if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
    New-Item -ItemType Directory $dir | Out-Null
    Set-Content -Path (Join-Path $dir '.env.example') -Value @('CORE_TAG=0.1.13', 'ADAPTER_TAG=0.1.13', "RECORDINGS_PATH=$dir/recordings")
    if ($Before) { Set-Content -Path (Join-Path $dir '.env') -Value @($Before, "RECORDINGS_PATH=$dir/recordings") }
    if ($Tag) { $env:OPENNVR_INSTALL_CORE_TAG = $Tag } else { Remove-Item Env:OPENNVR_INSTALL_CORE_TAG -ErrorAction SilentlyContinue }
    $body = @"
`$ProjectRoot = '$dir'
`$script:Utf8NoBom = New-Object Text.UTF8Encoding(`$false)
`$script:DefaultRecordings = Join-Path '$dir' 'recordings'
function Ok { }; function Warn { }; function Fail { throw `$args[0] }
function Ensure-SecretValue { }; function Show-SecretsReport { }; function Ensure-PlainValue { }
function Configure-AdminAccount { }; function Configure-Value { }; function Detect-Timezone { 'UTC' }
function Configure-InstallCount { }
function New-Password { 'x' }; function New-Hex { 'x' }; function New-FernetKey { 'x' }
$($fns -join "`n")
Set-Location '$dir'
Prepare-Environment *> `$null
"@
    & ([scriptblock]::Create($body))
    $lines = [IO.File]::ReadAllLines((Join-Path $dir '.env')) | Where-Object { $_ -match '^(CORE_TAG|ADAPTER_TAG)=' }
    return ($lines -join ' ')
}
$here = Get-Location
$got = Get-InstallerEnv 'sha-1a2b3c4' ''
Check 'the installer writes sha-<7> into the .env it creates; adapters keep the release' ($got -eq 'CORE_TAG=sha-1a2b3c4 ADAPTER_TAG=0.1.13') "got: $got"
$got = Get-InstallerEnv '' ''
Check 'without --main the release pin stays' ($got -eq 'CORE_TAG=0.1.13 ADAPTER_TAG=0.1.13') "got: $got"
$got = Get-InstallerEnv 'main;touch pwned' ''
Check 'a tag that is not sha-<7 hex> is ignored' ($got -eq 'CORE_TAG=0.1.13 ADAPTER_TAG=0.1.13') "got: $got"
$got = Get-InstallerEnv 'sha-1a2b3c4' 'CORE_TAG=0.1.12'
Check 'an existing .env is never re-pinned' ($got -eq 'CORE_TAG=0.1.12') "got: $got"
Set-Location $here

Write-Output ''
Write-Output "  $($script:Run) run, $($script:Failed) failed"
if ($script:Failed -gt 0) { exit 1 }
PSEOF

to_ps_path() {   # a path powershell.exe can read, from Git Bash or WSL
    if [ "$PS_RUN" = "powershell.exe" ]; then
        if command -v wslpath >/dev/null 2>&1; then wslpath -w "$1"
        elif command -v cygpath >/dev/null 2>&1; then cygpath -w "$1"
        else echo "$1"; fi
    else echo "$1"; fi
}
mkdir -p "$HARNESS_DIR/work"
MSYS_NO_PATHCONV=1 $PS_RUN -NoProfile -ExecutionPolicy Bypass -File "$(to_ps_path "$HARNESS_DIR/harness.ps1")" \
    -RepoRoot "$(to_ps_path "$REPO_ROOT")" -Work "$(to_ps_path "$HARNESS_DIR/work")"
