# OpenNVR interactive installer for Windows (also detects PowerShell on Linux/macOS).
# Mode: 'install' (fresh; fill missing, keep existing) or 'reconfigure'
# (re-prompt values with the current value as default).
param([string]$Mode = 'install')
$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$BaseCompose = 'docker-compose.yml'
Set-Location $ProjectRoot

function Info([string]$Message) { Write-Host "  $Message" }
function Ok([string]$Message) { Write-Host "  ✓ $Message" -ForegroundColor Green }
function Warn([string]$Message) { Write-Host "  ⚠ $Message" -ForegroundColor Yellow }
function Fail([string]$Message) { Write-Host "  X $Message" -ForegroundColor Red; exit 1 }
function Show-Logo {
    $c = 'Cyan'
    Write-Host ''
    Write-Host '   ___                   _   ___     ______ ' -ForegroundColor $c
    Write-Host '  / _ \ _ __   ___ _ __ | \ | \ \   / /  _ \' -ForegroundColor $c
    Write-Host " | | | | '_ \ / _ \ '_ \|  \| |\ \ / /| |_) |" -ForegroundColor $c
    Write-Host ' | |_| | |_) |  __/ | | | |\  | \ V / |  _ < ' -ForegroundColor $c
    Write-Host '  \___/| .__/ \___|_| |_|_| \_|  \_/  |_| \_\' -ForegroundColor $c
    Write-Host '       |_|                                   ' -ForegroundColor $c
    Write-Host '  Self-hosted NVR — the cameras are yours.' -ForegroundColor DarkGray
    Write-Host ''
}
function Ask-YesNo([string]$Prompt, [bool]$Default = $false) {
    $hint = if ($Default) { 'Y/n' } else { 'y/N' }
    $answer = Read-Host "  $Prompt [$hint]"
    if ([string]::IsNullOrWhiteSpace($answer)) { return $Default }
    return $answer -match '^[Yy]'
}
function Ask-Value([string]$Prompt, [string]$Default) {
    $answer = Read-Host "  $Prompt [$Default]"
    if ([string]::IsNullOrWhiteSpace($answer)) { return $Default }
    return $answer
}
function Ask-Secret([string]$Prompt) {
    $secure = Read-Host "  $Prompt" -AsSecureString
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}
function Explain([string]$What, [string]$Required, [string]$Default, [string]$Where = '') {
    Write-Host "  $What"
    Write-Host ("    required: {0,-4}  default: {1}" -f $Required, $Default)
    if ($Where) { Write-Host "    note: $Where" }
}
# Curated, ALWAYS-prompted value with an explanation. Enter keeps the current
# .env value (or the given default on a fresh install); typing overrides it.
function Configure-Value([string]$Key, [string]$Label, [string]$Default, [string]$What, [string]$Required, [string]$Where = '') {
    $current = Get-EnvValue $Key
    if (-not [string]::IsNullOrWhiteSpace($current)) { $Default = $current }
    Write-Host ''
    Explain $What $Required $Default $Where
    Set-EnvValue $Key (Ask-Value $Label $Default)
}

# -- The admin login, release notices and the install count ---------------
# docs/WHAT_OPENNVR_SENDS.md is the promise these functions keep: nothing
# leaves this machine unless a person typed an address or answered y, and a
# script is never asked.

# A person is at the keyboard. OPENNVR_INSTALLER_INTERACTIVE=1/0 overrides
# the console test (the tests drive the prompts through a pipe).
function Test-InstallerInteractive {
    if ($env:OPENNVR_INSTALLER_INTERACTIVE -eq '1') { return $true }
    if ($env:OPENNVR_INSTALLER_INTERACTIVE -eq '0') { return $false }
    try { return -not ([Console]::IsInputRedirected -or [Console]::IsOutputRedirected) } catch { return $false }
}
# One line from the person, or $null when the input has ended. On redirected,
# exhausted input Read-Host returns "" forever without throwing, so a loop
# that re-asks on an empty answer must be told the input is gone.
function Read-PromptLine([string]$Prompt) {
    try {
        if ([Console]::IsInputRedirected) {
            Write-Host "  ${Prompt}: " -NoNewline
            $line = [Console]::In.ReadLine()
            Write-Host ''
            return $line
        }
    } catch { return $null }
    try { return (Read-Host "  $Prompt") } catch { return $null }
}
# Shape only; whether the address is real is what the confirmation mail is for.
function Test-LooksLikeEmail([string]$Value) {
    if ([string]::IsNullOrEmpty($Value) -or $Value.Length -gt 254) { return $false }
    return $Value -cmatch '^[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}$'
}

# The first admin account. On a fresh install with a person present, their
# email address is the login name; it is stored on this machine only.
function Configure-AdminAccount {
    # An existing installation keeps its admin: the account is already in
    # the database under that name. A script gets the two questions it
    # always got, with the same defaults.
    if (-not $script:FreshEnv -or -not (Test-InstallerInteractive)) {
        Configure-Value DEFAULT_ADMIN_USERNAME 'Administrator username' 'admin' `
            'Login name for the first OpenNVR admin account.' 'yes' `
            'You pick this yourself - no external account involved.'
        Configure-Value DEFAULT_ADMIN_EMAIL 'Administrator email' 'admin@opennvr.local' `
            'Contact email tied to the admin account.' 'yes' `
            'Any address works; the placeholder is fine for an offline setup.'
        return
    }
    Write-Host ''
    Write-Host '  Your email address is the login name of the first OpenNVR admin account.'
    Write-Host '    It stays on this machine. Type "admin" for a plain admin login instead.'
    while ($true) {
        $answer = Read-PromptLine 'Administrator email (your login)'
        if ($null -eq $answer) { $answer = 'admin' }
        $answer = $answer.Trim().ToLowerInvariant()
        if ($answer -eq 'admin') {
            Set-EnvValue DEFAULT_ADMIN_USERNAME 'admin'
            Set-EnvValue DEFAULT_ADMIN_EMAIL 'admin@opennvr.local'
            Ok 'Admin login: admin'
            return
        }
        if (-not (Test-LooksLikeEmail $answer)) {
            Warn 'That is not an email address. Type one, or "admin".'
        } elseif ($answer.Length -gt 50) {
            Warn 'A login name can be at most 50 characters. Type a shorter address, or "admin".'
        } else {
            Set-EnvValue DEFAULT_ADMIN_USERNAME $answer
            Set-EnvValue DEFAULT_ADMIN_EMAIL $answer
            Ok "Admin login: $answer"
            return
        }
    }
}

# POST one address to the notices service. 0 = accepted (a confirmation
# mail is on its way), 1 = refused as not an address, 2 = not reachable.
function Send-NoticesAddress([string]$Email) {
    $base = if ($env:OPENNVR_NOTIFY_URL) { $env:OPENNVR_NOTIFY_URL } else { 'https://updates.opennvr.org' }
    $body = @{ email = $Email; source = 'installer' } | ConvertTo-Json -Compress
    try {
        Invoke-WebRequest -Uri "$($base.TrimEnd('/'))/v1/subscribe" -Method Post -Body $body `
            -ContentType 'application/json' -TimeoutSec 10 -UseBasicParsing | Out-Null
        return 0
    } catch {
        $status = 0
        try { $status = [int]$_.Exception.Response.StatusCode } catch { $status = 0 }
        if ($status -eq 400) { return 1 }
        return 2
    }
}
function Request-ReleaseNotices([string]$Email) {
    switch (Send-NoticesAddress $Email) {
        0 { Set-EnvValue RELEASE_NOTICES 'subscribed'
            Ok "Check $Email for a confirmation link from OpenNVR. Nothing is sent until you use it." }
        1 { Warn "OpenNVR did not accept $Email as an email address. Nothing was stored. Sign up any time at https://opennvr.org/notify/" }
        default { Warn 'Could not reach OpenNVR from here, so nothing was sent. Sign up any time at https://opennvr.org/notify/' }
    }
}

# Release notices by email. Asked once; typing an address is the consent.
# The admin login is offered but never used unless the person says so.
function Configure-ReleaseNotices {
    # A script says what it wants in the environment and is never asked.
    if (-not [string]::IsNullOrWhiteSpace($env:OPENNVR_NOTIFY_EMAIL)) {
        $wanted = $env:OPENNVR_NOTIFY_EMAIL.Trim().ToLowerInvariant()
        if ($wanted -in @('no', 'off', 'false', '0')) { Set-EnvValue RELEASE_NOTICES 'declined' }
        elseif (Test-LooksLikeEmail $wanted) { Request-ReleaseNotices $wanted }
        else { Warn 'OPENNVR_NOTIFY_EMAIL is not an email address; no release notices were requested.' }
        return
    }
    if (-not [string]::IsNullOrWhiteSpace((Get-EnvValue RELEASE_NOTICES))) { return }   # answered on an earlier run
    if (-not (Test-InstallerInteractive)) { return }

    $adminEmail = Get-EnvValue DEFAULT_ADMIN_EMAIL
    $sameHint = ''
    if ((Test-LooksLikeEmail $adminEmail) -and -not $adminEmail.EndsWith('.local')) {
        $sameHint = ", `"same`" for $adminEmail"
    } else {
        $adminEmail = ''
    }
    Write-Host ''
    Write-Host '  ----------------------------------------------------------------'
    Write-Host '   Get more out of this box'
    Write-Host ''
    Write-Host '   OpenNVR is moving fast. One short mail per release tells you'
    Write-Host '   what your installation can do next.'
    Write-Host ''
    Write-Host '     + Security fixes, the day they ship'
    Write-Host '     + New releases and what they add'
    Write-Host '     + New apps, new camera and hardware support'
    Write-Host '     + Performance gains you get by updating'
    Write-Host ''
    Write-Host '   About 2 mails a month. Unsubscribe in one click.'
    Write-Host '   Your email goes to OpenNVR only and is never shared or sold.'
    Write-Host '  ----------------------------------------------------------------'
    while ($true) {
        $answer = Read-PromptLine "Email (or type `"no`" to skip$sameHint)"
        if ($null -eq $answer) { $answer = 'no' }
        $answer = $answer.Trim().ToLowerInvariant()
        if ($answer -in @('no', 'n', 'skip')) {
            Set-EnvValue RELEASE_NOTICES 'declined'
            Info 'Skipped. You can sign up any time at https://opennvr.org/notify/'
            return
        }
        if ($answer -in @('same', 'y', 'yes')) {
            if ($adminEmail) { $answer = $adminEmail }
            else { Warn 'Type the address itself, or "no" to skip.'; continue }
        }
        if (Test-LooksLikeEmail $answer) { Request-ReleaseNotices $answer; return }
        Warn 'That is not an email address. Type one, or "no" to skip.'
    }
}

# The install count: a random ID, the version and the platform, once a day
# with the update check (server/updater/ping.py). Asked once, no default.
function Configure-InstallCount {
    $wanted = if ($env:OPENNVR_INSTALL_COUNT) { $env:OPENNVR_INSTALL_COUNT.Trim().ToLowerInvariant() } else { '' }
    if ($wanted -in @('on', 'yes', 'true', '1')) { Set-EnvValue INSTALL_COUNT 'on'; Ok 'Install count: on (OPENNVR_INSTALL_COUNT)'; return }
    if ($wanted -in @('off', 'no', 'false', '0')) { Set-EnvValue INSTALL_COUNT 'off'; return }
    if (-not [string]::IsNullOrWhiteSpace((Get-EnvValue INSTALL_COUNT))) { return }     # answered on an earlier run
    if (-not (Test-InstallerInteractive)) { return }
    Write-Host ''
    Write-Host '  May we count this installation?'
    Write-Host '    It tells us how many OpenNVR boxes are running, on which versions and'
    Write-Host '    hardware, which decides where the work goes.'
    Write-Host '    Sends once a day: a random install ID, the version, the platform'
    Write-Host '    (for example linux/arm64). No email, no camera data, and the IP'
    Write-Host '    address is not stored.'
    while ($true) {
        $answer = Read-PromptLine 'Count this installation? (y/n)'
        if ($null -eq $answer) { $answer = 'n' }
        $answer = $answer.Trim().ToLowerInvariant()
        if ($answer -in @('y', 'yes')) {
            Set-EnvValue INSTALL_COUNT 'on'
            Ok 'Counted from the next update check. Turn it off any time: INSTALL_COUNT=off in .env'
            return
        }
        if ($answer -in @('n', 'no')) { Set-EnvValue INSTALL_COUNT 'off'; Info 'Not counted.'; return }
        Info 'Please type y or n.'
    }
}
# -- end of the admin login, release notices and the install count --

# Docker's platform vocabulary ('amd64'/'arm64'), not .NET's. Returns an
# empty string for anything unrecognised, which disables the preflight
# rather than guessing a platform string and rejecting a valid install.
function Get-HostArch {
    $a = ''
    # RuntimeInformation is the portable source; PROCESSOR_ARCHITECTURE is
    # the Windows PowerShell 5.1 fallback, where that type is unavailable.
    try { $a = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString() }
    catch { $a = $env:PROCESSOR_ARCHITECTURE }
    switch -Regex ($a) {
        '^(X64|AMD64)$'   { return 'amd64' }
        '^(Arm64|ARM64)$' { return 'arm64' }
        '^(Arm|ARM)$'     { return 'arm' }
        default           { return '' }
    }
}

function Detect-Platform {
    if ($IsLinux) { $script:Platform = 'Linux'; $script:DefaultRecordings = '/var/lib/opennvr/recordings' }
    elseif ($IsMacOS) { $script:Platform = 'macOS'; $script:DefaultRecordings = '/Users/Shared/opennvr-recordings' }
    else { $script:Platform = 'Windows'; $script:DefaultRecordings = 'C:/opennvr/recordings' }
    $script:HostArch = Get-HostArch
    $shown = if ($script:HostArch) { $script:HostArch } else { 'unknown-arch' }
    Ok "Detected $script:Platform/$shown (Docker bridge mode)"
}

# Does this image's manifest list carry an entry for the host architecture?
#   0 - yes
#   1 - the image resolves, but has no build for this architecture
#   2 - undeterminable (no buildx, private image, registry hiccup, or a
#       single-arch manifest with no platform metadata). Never a reason to
#       block an install: a false 'unsupported' is worse than the raw daemon
#       error this preflight exists to replace.
function Test-ImageArch([string]$Image) {
    $prevEAP = $ErrorActionPreference
    $ErrorActionPreference = 'SilentlyContinue'
    $raw = (docker buildx imagetools inspect --raw $Image 2>$null | Out-String)
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prevEAP
    if ($code -ne 0 -or -not $raw) { return 2 }
    # A bare image manifest (schema 2, single platform) has no 'manifests'
    # key and therefore no platform metadata to check.
    if ($raw -notmatch '"manifests"') { return 2 }
    # Buildx attestation entries sit alongside the real ones with
    # "architecture":"unknown", so matching the host arch specifically is
    # what distinguishes a usable build from provenance metadata.
    $flat = $raw -replace '\s', ''
    if ($flat -match ('"architecture":"' + [regex]::Escape($script:HostArch) + '"')) { return 0 }
    return 1
}

# Preflight: name the images that cannot run here, before the pull starts.
# `docker compose pull` resolves every image's manifest list against
# linux/$HostArch, and when one has no matching entry the daemon aborts the
# whole pull with a bare 'no matching manifest for linux/arm64/v8' - no image
# name, no explanation, several services in. Only meaningful off amd64; every
# image in the stack publishes amd64.
function Check-ImageArchitectures {
    if (-not $script:HostArch -or $script:HostArch -eq 'amd64') { return }

    $prevEAP = $ErrorActionPreference
    $ErrorActionPreference = 'SilentlyContinue'
    docker buildx version 2>$null | Out-Null
    $buildxOk = ($LASTEXITCODE -eq 0)
    $images = @()
    if ($buildxOk) { $images = @(docker compose -f $BaseCompose config --images 2>$null) }
    $ErrorActionPreference = $prevEAP
    if (-not $buildxOk -or $images.Count -eq 0) { return }

    Info "Checking that the pinned images publish a linux/$script:HostArch build..."
    $unsupported = @()
    foreach ($image in $images) {
        if (-not $image) { continue }
        if ((Test-ImageArch $image) -eq 1) { $unsupported += $image }
    }
    if ($unsupported.Count -eq 0) {
        Ok "Every core image has a linux/$script:HostArch build"
        return
    }

    Write-Host ''
    Warn "This machine is $script:Platform/$script:HostArch. These images publish no linux/$script:HostArch build:"
    foreach ($image in $unsupported) { Write-Host "      $image" }
    Write-Host ''

    if ($env:OPENNVR_ALLOW_EMULATION -eq '1') {
        # Set on the process environment, not a local: the installer hands off
        # to start.ps1 / start.sh, and every later `docker compose` call has to
        # resolve the same way or the stack comes up half-emulated.
        $env:DOCKER_DEFAULT_PLATFORM = 'linux/amd64'
        Warn 'OPENNVR_ALLOW_EMULATION=1 - pulling the linux/amd64 builds and running'
        Warn 'them under emulation. Detection latency will be several times worse.'
        Warn 'In Docker Desktop, enable Settings -> General -> "Use Rosetta for'
        Warn 'x86_64/amd64 emulation" first, or containers may fail to start at all.'
        Write-Host ''
        return
    }

    Write-Host '  Nothing has been downloaded. Left alone, the pull fails partway through'
    Write-Host "  with `"no matching manifest for linux/$script:HostArch/v8`" and no indication"
    Write-Host '  of which image caused it.'
    Write-Host ''
    Write-Host '  Options:'
    Write-Host '    1. Install on an amd64 host.'
    Write-Host '    2. Run the amd64 builds under emulation - slower, but functional.'
    Write-Host '       In Docker Desktop enable Settings -> General -> "Use Rosetta for'
    Write-Host '       x86_64/amd64 emulation", then re-run:'
    Write-Host '         $env:OPENNVR_ALLOW_EMULATION = "1"; .\scripts\install.ps1'
    Write-Host '    3. Build the images above from source for this architecture.'
    Write-Host ''
    Fail "Aborting: $($unsupported.Count) image(s) have no linux/$script:HostArch build."
}

# CLDR windowsZones primary (territory 001) mapping. Windows PowerShell 5.1
# has no TryConvertWindowsIdToIanaId, so Detect-Timezone falls back to this.
$script:WindowsToIana = @{
    'Dateline Standard Time' = 'Etc/GMT+12'; 'UTC-11' = 'Etc/GMT+11'
    'Aleutian Standard Time' = 'America/Adak'; 'Hawaiian Standard Time' = 'Pacific/Honolulu'
    'Marquesas Standard Time' = 'Pacific/Marquesas'; 'Alaskan Standard Time' = 'America/Anchorage'
    'UTC-09' = 'Etc/GMT+9'; 'Pacific Standard Time (Mexico)' = 'America/Tijuana'
    'UTC-08' = 'Etc/GMT+8'; 'Pacific Standard Time' = 'America/Los_Angeles'
    'US Mountain Standard Time' = 'America/Phoenix'; 'Mountain Standard Time (Mexico)' = 'America/Mazatlan'
    'Mountain Standard Time' = 'America/Denver'; 'Yukon Standard Time' = 'America/Whitehorse'
    'Central America Standard Time' = 'America/Guatemala'; 'Central Standard Time' = 'America/Chicago'
    'Easter Island Standard Time' = 'Pacific/Easter'; 'Central Standard Time (Mexico)' = 'America/Mexico_City'
    'Canada Central Standard Time' = 'America/Regina'; 'SA Pacific Standard Time' = 'America/Bogota'
    'Eastern Standard Time (Mexico)' = 'America/Cancun'; 'Eastern Standard Time' = 'America/New_York'
    'Haiti Standard Time' = 'America/Port-au-Prince'; 'Cuba Standard Time' = 'America/Havana'
    'US Eastern Standard Time' = 'America/Indiana/Indianapolis'; 'Turks And Caicos Standard Time' = 'America/Grand_Turk'
    'Paraguay Standard Time' = 'America/Asuncion'; 'Atlantic Standard Time' = 'America/Halifax'
    'Venezuela Standard Time' = 'America/Caracas'; 'Central Brazilian Standard Time' = 'America/Cuiaba'
    'SA Western Standard Time' = 'America/La_Paz'; 'Pacific SA Standard Time' = 'America/Santiago'
    'Newfoundland Standard Time' = 'America/St_Johns'; 'Tocantins Standard Time' = 'America/Araguaina'
    'E. South America Standard Time' = 'America/Sao_Paulo'; 'SA Eastern Standard Time' = 'America/Cayenne'
    'Argentina Standard Time' = 'America/Argentina/Buenos_Aires'; 'Montevideo Standard Time' = 'America/Montevideo'
    'Magallanes Standard Time' = 'America/Punta_Arenas'; 'Saint Pierre Standard Time' = 'America/Miquelon'
    'Bahia Standard Time' = 'America/Bahia'; 'UTC-02' = 'Etc/GMT+2'
    'Greenland Standard Time' = 'America/Nuuk'; 'Azores Standard Time' = 'Atlantic/Azores'
    'Cape Verde Standard Time' = 'Atlantic/Cape_Verde'; 'UTC' = 'Etc/UTC'
    'GMT Standard Time' = 'Europe/London'; 'Greenwich Standard Time' = 'Atlantic/Reykjavik'
    'Sao Tome Standard Time' = 'Africa/Sao_Tome'; 'Morocco Standard Time' = 'Africa/Casablanca'
    'W. Europe Standard Time' = 'Europe/Berlin'; 'Central Europe Standard Time' = 'Europe/Budapest'
    'Romance Standard Time' = 'Europe/Paris'; 'Central European Standard Time' = 'Europe/Warsaw'
    'W. Central Africa Standard Time' = 'Africa/Lagos'; 'Jordan Standard Time' = 'Asia/Amman'
    'GTB Standard Time' = 'Europe/Bucharest'; 'Middle East Standard Time' = 'Asia/Beirut'
    'Egypt Standard Time' = 'Africa/Cairo'; 'E. Europe Standard Time' = 'Europe/Chisinau'
    'Syria Standard Time' = 'Asia/Damascus'; 'West Bank Standard Time' = 'Asia/Hebron'
    'South Africa Standard Time' = 'Africa/Johannesburg'; 'FLE Standard Time' = 'Europe/Kyiv'
    'Israel Standard Time' = 'Asia/Jerusalem'; 'South Sudan Standard Time' = 'Africa/Juba'
    'Kaliningrad Standard Time' = 'Europe/Kaliningrad'; 'Sudan Standard Time' = 'Africa/Khartoum'
    'Libya Standard Time' = 'Africa/Tripoli'; 'Namibia Standard Time' = 'Africa/Windhoek'
    'Arabic Standard Time' = 'Asia/Baghdad'; 'Turkey Standard Time' = 'Europe/Istanbul'
    'Arab Standard Time' = 'Asia/Riyadh'; 'Belarus Standard Time' = 'Europe/Minsk'
    'Russian Standard Time' = 'Europe/Moscow'; 'E. Africa Standard Time' = 'Africa/Nairobi'
    'Volgograd Standard Time' = 'Europe/Volgograd'; 'Iran Standard Time' = 'Asia/Tehran'
    'Arabian Standard Time' = 'Asia/Dubai'; 'Astrakhan Standard Time' = 'Europe/Astrakhan'
    'Azerbaijan Standard Time' = 'Asia/Baku'; 'Russia Time Zone 3' = 'Europe/Samara'
    'Mauritius Standard Time' = 'Indian/Mauritius'; 'Saratov Standard Time' = 'Europe/Saratov'
    'Georgian Standard Time' = 'Asia/Tbilisi'; 'Caucasus Standard Time' = 'Asia/Yerevan'
    'Afghanistan Standard Time' = 'Asia/Kabul'; 'West Asia Standard Time' = 'Asia/Tashkent'
    'Ekaterinburg Standard Time' = 'Asia/Yekaterinburg'; 'Pakistan Standard Time' = 'Asia/Karachi'
    'Qyzylorda Standard Time' = 'Asia/Qyzylorda'; 'India Standard Time' = 'Asia/Kolkata'
    'Sri Lanka Standard Time' = 'Asia/Colombo'; 'Nepal Standard Time' = 'Asia/Kathmandu'
    'Central Asia Standard Time' = 'Asia/Bishkek'; 'Bangladesh Standard Time' = 'Asia/Dhaka'
    'Omsk Standard Time' = 'Asia/Omsk'; 'Myanmar Standard Time' = 'Asia/Yangon'
    'SE Asia Standard Time' = 'Asia/Bangkok'; 'Altai Standard Time' = 'Asia/Barnaul'
    'W. Mongolia Standard Time' = 'Asia/Hovd'; 'North Asia Standard Time' = 'Asia/Krasnoyarsk'
    'N. Central Asia Standard Time' = 'Asia/Novosibirsk'; 'Tomsk Standard Time' = 'Asia/Tomsk'
    'China Standard Time' = 'Asia/Shanghai'; 'North Asia East Standard Time' = 'Asia/Irkutsk'
    'Singapore Standard Time' = 'Asia/Singapore'; 'W. Australia Standard Time' = 'Australia/Perth'
    'Taipei Standard Time' = 'Asia/Taipei'; 'Ulaanbaatar Standard Time' = 'Asia/Ulaanbaatar'
    'Aus Central W. Standard Time' = 'Australia/Eucla'; 'Transbaikal Standard Time' = 'Asia/Chita'
    'Tokyo Standard Time' = 'Asia/Tokyo'; 'North Korea Standard Time' = 'Asia/Pyongyang'
    'Korea Standard Time' = 'Asia/Seoul'; 'Yakutsk Standard Time' = 'Asia/Yakutsk'
    'Cen. Australia Standard Time' = 'Australia/Adelaide'; 'AUS Central Standard Time' = 'Australia/Darwin'
    'E. Australia Standard Time' = 'Australia/Brisbane'; 'AUS Eastern Standard Time' = 'Australia/Sydney'
    'West Pacific Standard Time' = 'Pacific/Port_Moresby'; 'Tasmania Standard Time' = 'Australia/Hobart'
    'Vladivostok Standard Time' = 'Asia/Vladivostok'; 'Lord Howe Standard Time' = 'Australia/Lord_Howe'
    'Bougainville Standard Time' = 'Pacific/Bougainville'; 'Russia Time Zone 10' = 'Asia/Srednekolymsk'
    'Magadan Standard Time' = 'Asia/Magadan'; 'Norfolk Standard Time' = 'Pacific/Norfolk'
    'Sakhalin Standard Time' = 'Asia/Sakhalin'; 'Central Pacific Standard Time' = 'Pacific/Guadalcanal'
    'Russia Time Zone 11' = 'Asia/Kamchatka'; 'New Zealand Standard Time' = 'Pacific/Auckland'
    'UTC+12' = 'Etc/GMT-12'; 'Fiji Standard Time' = 'Pacific/Fiji'
    'Chatham Islands Standard Time' = 'Pacific/Chatham'; 'UTC+13' = 'Etc/GMT-13'
    'Tonga Standard Time' = 'Pacific/Tongatapu'; 'Samoa Standard Time' = 'Pacific/Apia'
    'Line Islands Standard Time' = 'Pacific/Kiritimati'
}

# Best-effort IANA timezone of this host, used as the default for the TZ
# prompt. Containers never inherit the host's zone on their own, so whatever
# the operator confirms here must be written to .env explicitly.
function Detect-Timezone {
    if ($IsLinux -or $IsMacOS) {
        try {
            if (Get-Command timedatectl -ErrorAction SilentlyContinue) {
                $tz = timedatectl show -p Timezone --value 2>$null
                if ($tz) { return "$tz".Trim() }
            }
            if (Test-Path '/etc/timezone') {
                $tz = (Get-Content '/etc/timezone' -TotalCount 1).Trim()
                if ($tz) { return $tz }
            }
            $link = Get-Item '/etc/localtime' -ErrorAction SilentlyContinue
            if ($link -and "$($link.Target)" -match 'zoneinfo/(.+)$') { return $Matches[1] }
        } catch {}
        return 'UTC'
    }
    $winId = (Get-TimeZone).Id
    # PowerShell 7+/.NET 6 converts directly; 5.1 lands in the catch and uses
    # the CLDR table above.
    try {
        $iana = $null
        if ([TimeZoneInfo]::TryConvertWindowsIdToIanaId($winId, [ref]$iana) -and $iana) { return $iana }
    } catch {}
    if ($script:WindowsToIana.ContainsKey($winId)) { return $script:WindowsToIana[$winId] }
    return 'UTC'
}
function Check-Prerequisites {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Fail 'Docker is not installed. Install Docker Desktop, then re-run.'
    }
    # Native commands (docker) write to stderr when the daemon is down. Under
    # $ErrorActionPreference='Stop' that stderr becomes a NativeCommandError
    # that prints an ugly stack trace and aborts before our friendly message.
    # Silence the policy + stderr around the probes and judge by exit code only.
    $prevEAP = $ErrorActionPreference
    $ErrorActionPreference = 'SilentlyContinue'
    docker compose version 2>$null | Out-Null; $composeOk = ($LASTEXITCODE -eq 0)
    docker info 2>$null | Out-Null;            $dockerOk  = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = $prevEAP
    if (-not $composeOk) { Fail 'Docker Compose v2 is required. Update Docker Desktop and re-run.' }
    if (-not $dockerOk)  { Fail 'Docker is not running. Start Docker Desktop, wait until it is ready, then re-run.' }
    if (-not (Test-Path $BaseCompose)) { Fail "$BaseCompose was not found in $ProjectRoot" }
}

# CRITICAL: read AND write .env with the SAME explicit encoding (UTF-8, no BOM).
# Windows PowerShell 5.1's Get-Content defaults to ANSI (Windows-1252) while we
# write UTF-8 — so any non-ASCII byte in the file (an em-dash in a comment, an
# accented value) is re-decoded wrong and re-encoded larger on every rewrite.
# Across the ~13 Set-EnvValue calls per install that compounds into a multi-MB
# .env of mojibake. Pinning both sides to UTF-8 makes the round trip byte-stable.
$script:Utf8NoBom = New-Object Text.UTF8Encoding($false)
function Read-EnvLines {
    $p = Join-Path $ProjectRoot '.env'
    if (-not (Test-Path $p)) { return @() }
    return [IO.File]::ReadAllLines($p, $script:Utf8NoBom)
}
function Get-EnvValue([string]$Key) {
    $line = Read-EnvLines | Where-Object { $_ -match ('^' + [regex]::Escape($Key) + '=') } | Select-Object -Last 1
    if (-not $line) { return '' }
    $value = ($line -split '=', 2)[1] -replace '\s+#.*$', ''
    return $value.Trim().Trim('"').Trim("'")
}
function Set-EnvValue([string]$Key, [string]$Value) {
    $lines = [Collections.Generic.List[string]](Read-EnvLines)
    $pattern = '^' + [regex]::Escape($Key) + '='
    $output = [Collections.Generic.List[string]]::new(); $written = $false
    foreach ($line in $lines) {
        if ($line -match $pattern) {
            if (-not $written) { $output.Add("$Key=$Value"); $written = $true }
        } else { $output.Add($line) }
    }
    if (-not $written) { $output.Add(''); $output.Add("$Key=$Value") }
    [IO.File]::WriteAllLines((Join-Path $ProjectRoot '.env'), $output, $script:Utf8NoBom)
}
function Test-MissingOrPlaceholder([string]$Value) {
    return [string]::IsNullOrWhiteSpace($Value) -or $Value -match '^(dev_|insecure_|change_me|your_|changeme|placeholder|dummy|CKLghtP4rWz8J9vN2xQ5mT7yU8kF6bD3eH1aG4cS0wE=)'
}
function New-RandomBytes([int]$Count) { $b = New-Object byte[] $Count; $rng = [Security.Cryptography.RandomNumberGenerator]::Create(); try { $rng.GetBytes($b) } finally { $rng.Dispose() }; return $b }
function New-Hex([int]$Bytes) { return ((New-RandomBytes $Bytes) | ForEach-Object { $_.ToString('x2') }) -join '' }
function New-Password { return [Convert]::ToBase64String((New-RandomBytes 36)).Replace('+','').Replace('/','').Replace('=','').Substring(0,32) }
function New-FernetKey { return [Convert]::ToBase64String((New-RandomBytes 32)).Replace('+','-').Replace('/','_') }
function Ensure-PlainValue([string]$Key, [string]$Label, [string]$Default) {
    $current = Get-EnvValue $Key
    if (-not [string]::IsNullOrWhiteSpace($current)) {
        # Fresh install: keep existing, don't nag. Reconfigure: offer current as default.
        if ($script:Mode -ne 'reconfigure') { return }
        $Default = $current
    }
    Set-EnvValue $Key (Ask-Value $Label $Default)
}
function Ensure-SecretValue([string]$Key, [string]$Label, [string]$Generated) {
    $current = Get-EnvValue $Key
    if (-not (Test-MissingOrPlaceholder $current)) { Ok "$Label already configured"; return }
    if (Ask-YesNo "$Label is missing or insecure. Use a newly generated value?" $true) { $value = $Generated }
    else { $value = Ask-Secret "Enter $Label"; if ([string]::IsNullOrWhiteSpace($value)) { Fail "$Label cannot be empty" } }
    Set-EnvValue $Key $value; Ok "$Label configured"
}
function Prepare-Environment {
    if (-not (Test-Path '.env')) {
        if (-not (Test-Path '.env.example')) { Fail '.env.example is missing' }
        Copy-Item '.env.example' '.env'; Ok 'Created .env from .env.example'
        # Everything in .env is now the example's default, not an answer.
        $script:FreshEnv = $true
    } else {
        Ok 'Using existing .env; secrets are preserved, and you can update values below'
        $script:FreshEnv = $false
    }
    # Until the last question is answered (just before start up): if this
    # run stops part-way, .\start.ps1 knows and offers to finish it (#1098).
    Set-EnvValue SETUP_STATE 'in_progress'

    # Secrets — generated automatically; prompted only if still a placeholder.
    Ensure-SecretValue POSTGRES_PASSWORD 'PostgreSQL password' (New-Password)
    Ensure-SecretValue SECRET_KEY 'JWT signing key' (New-Hex 32)
    Ensure-SecretValue CREDENTIAL_ENCRYPTION_KEY 'credential encryption key' (New-FernetKey)
    Ensure-SecretValue INTERNAL_API_KEY 'internal API key' (New-Password)
    Ensure-SecretValue MEDIAMTX_SECRET 'MediaMTX webhook secret' (New-Hex 32)

    # Rarely-changed identifiers — filled only if missing.
    Ensure-PlainValue POSTGRES_USER 'PostgreSQL user' 'opennvr_user'
    Ensure-PlainValue POSTGRES_DB 'PostgreSQL database' 'opennvr_db'

    # Curated, explained settings. Enter keeps the [default]; all local.
    Write-Host ''
    Write-Host '  -- Basic settings -------------------------------------'
    Configure-AdminAccount
    Configure-Value RECORDINGS_PATH 'Recordings folder on this machine' $script:DefaultRecordings `
        'Host directory where recorded video segments are written.' 'yes' `
        'Created automatically if it does not exist yet.'
    Configure-Value TZ 'Timezone (IANA name)' (Detect-Timezone) `
        'Timezone used to name recording folders and align the playback timeline.' 'yes' `
        'Auto-detected from this machine; the recorder and backend containers both use it.'
    $tzValue = Get-EnvValue TZ
    if ($tzValue -ne 'UTC' -and $tzValue -notmatch '/') {
        Warn "'$tzValue' does not look like an IANA timezone (e.g. Asia/Kolkata); the containers will fall back to UTC if it is invalid"
    }

    $recordings = Get-EnvValue RECORDINGS_PATH
    if (-not (Test-Path $recordings)) { try { New-Item -ItemType Directory -Force -Path $recordings | Out-Null } catch { Warn 'Could not create recordings directory; Docker will try' } }

    # The only two things that can leave this machine for the project, each
    # asked once and each skipped for a script (docs/WHAT_OPENNVR_SENDS.md).
    Configure-ReleaseNotices
    Configure-InstallCount
}

function Find-ExampleCompose([string]$Name) {
    $candidates = @("docker-compose.$Name.yml", "docker-compose.$Name.yaml", "examples/$Name/docker-compose.yml", "examples/$Name/docker-compose.yaml", "examples/$Name/compose.yml", "examples/$Name/compose.yaml")
    foreach ($candidate in $candidates) { if (Test-Path $candidate) { return $candidate } }
    return $null
}
# The App Catalog as the installer sees it: every server/config/apps_index.yml
# entry whose id is a service in docker-compose.apps.yml (the rule
# scripts/validate_apps_index.py enforces). Mirrors catalog_apps in install.sh.
function Get-CatalogApps {
    $index = 'server/config/apps_index.yml'; $overlay = 'docker-compose.apps.yml'
    if (-not (Test-Path $index) -or -not (Test-Path $overlay)) { return @() }
    $services = @{}
    foreach ($line in Get-Content $overlay) {
        if ($line -match '^  ([a-z0-9-]+):$') { $services[$Matches[1]] = $true }
    }
    $apps = @(); $id = ''; $name = ''; $summary = ''; $folded = $false
    $flush = {
        if ($id -and $services.ContainsKey($id)) {
            $s = $summary -replace '^["'']|["'']$', ''
            if ($s.Length -gt 72) { $s = $s.Substring(0, 71) + '…' }
            $script:__apps += ,@{ Id = $id; Name = $name; Summary = $s }
        }
    }
    $script:__apps = @()
    foreach ($line in Get-Content $index) {
        if ($folded) { $summary = $line.Trim(); $folded = $false; continue }
        if ($line -match '^- id: (\S+)') { & $flush; $id = $Matches[1]; $name = ''; $summary = ''; continue }
        if ($line -match '^  name: (.*)$') { $name = $Matches[1]; continue }
        if ($line -match '^  summary: (.*)$') {
            $summary = $Matches[1]
            if ($summary -in @('>-', '>', '|')) { $folded = $true }
            continue
        }
    }
    & $flush
    return $script:__apps
}
function Prompt-OverlayDefaults([string]$File) {
    $text = [IO.File]::ReadAllText((Resolve-Path $File))
    $seen = @{}
    foreach ($match in [regex]::Matches($text, '\$\{([A-Z][A-Z0-9_]*):-([^}]+)\}')) {
        $key = $match.Groups[1].Value; $default = $match.Groups[2].Value
        if ($seen[$key]) { continue }; $seen[$key] = $true
        if ([string]::IsNullOrWhiteSpace((Get-EnvValue $key))) { Set-EnvValue $key (Ask-Value $key $default) }
    }
}
# Catalog-driven model menu — renders examples/camera-agent/model_catalog.txt
# (kind|model|min_ram_gb|tested|speed|summary) annotated for the detected
# hardware, suggestion preselected; returns the chosen model name. Falls
# back to a plain prompt when the catalog is missing.
function Pick-ModelFromCatalog([string]$Kind, [string]$Suggest, [string]$Label, [int]$RamGb) {
    $catalog = 'examples/camera-agent/model_catalog.txt'
    if (-not (Test-Path $catalog)) { return (Ask-Value $Label $Suggest) }
    $rows = @(Get-Content $catalog | Where-Object { $_ -and -not $_.StartsWith('#') } |
        ForEach-Object { $f = $_ -split '\|'; if ($f[0] -eq $Kind) { ,$f } })  # ,$f: emit the ARRAY as one object — a bare $f is unrolled into the pipeline and $rows would flatten to strings
    if ($rows.Count -eq 0) { return (Ask-Value $Label $Suggest) }
    Write-Host ''
    Write-Host "  $Label - pick a number, or type any Ollama model name:"
    $defaultIdx = ''
    for ($i = 0; $i -lt $rows.Count; $i++) {
        $f = $rows[$i]
        $mark = ''
        if ($f[1] -eq $Suggest) { $mark = '  <- suggested'; $defaultIdx = [string]($i + 1) }
        $fit = ''
        # Against the BUDGET, not total RAM: a 4 GB model on an 8 GB box
        # "fits" only if you ignore the stack and the other model.
        if ($RamGb -gt 0 -and [int]$f[2] -gt $RamGb) { $fit = "  [needs ~$($f[2]) GB - only ~$RamGb GB free for models]" }
        $tested = if ($f[3] -eq 'yes') { 'tested' } else { 'untested' }
        Write-Host ('   {0}. {1,-16} ~{2}GB  {3,-8} {4,-8} {5}{6}{7}' -f ($i + 1), $f[1], $f[2], $f[4], $tested, $f[5], $fit, $mark)
    }
    # No suggestion matched a row (or none was given): default to the
    # first entry rather than show "[]" and accept an empty answer.
    if (-not $defaultIdx -and [string]::IsNullOrWhiteSpace($Suggest)) { $defaultIdx = '1' }
    $answer = Read-Host "  $Label [$(if ($defaultIdx) { $defaultIdx } else { $Suggest })]"
    if ([string]::IsNullOrWhiteSpace($answer)) { $answer = if ($defaultIdx) { $defaultIdx } else { $Suggest } }
    $n = 0
    if ([int]::TryParse($answer, [ref]$n) -and $n -ge 1 -and $n -le $rows.Count) { return $rows[$n - 1][1] }
    return $answer
}

# --- ollama runtime helpers (keep in sync with install.sh) ---
# ONLY A LIVE ENDPOINT COUNTS. Get-Command ollama answers 'should we
# offer to install it', never 'is it working' - an earlier version of
# this gate accepted the binary as a runtime and shipped exactly the
# dead-endpoint install it exists to prevent, with a louder warning
# attached.
# NEVER probe 'localhost' here. Windows resolves it to ::1 first and
# Ollama listens on 127.0.0.1 ONLY, so the v6 attempt is dropped (not
# refused) and the probe burns its whole timeout - a running Ollama then
# reads as 'installed but not answering on :11434'. Try the v4 loopback
# first, and [::1] after it for the rare v6-only bind.
function Test-OllamaUp {
    foreach ($h in @('127.0.0.1', '[::1]')) {
        try {
            $null = Invoke-WebRequest -Uri "http://${h}:11434/api/version" -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop
            return $true
        } catch {}
    }
    return $false
}

# Wait-ForOllama - poll with visible progress. A silent wait is
# indistinguishable from a hung installer.
function Wait-ForOllama([int]$Seconds = 60) {
    if (Test-OllamaUp) { return $true }
    Write-Host -NoNewline "  Waiting for Ollama to answer on :11434 (up to ${Seconds}s)"
    $waited = 0
    while ($waited -lt $Seconds) {
        Start-Sleep -Seconds 2
        $waited += 2
        Write-Host -NoNewline '.'
        if (Test-OllamaUp) { Write-Host " up after ${waited}s"; return $true }
    }
    Write-Host ' still silent'
    return $false
}

# Start-OllamaHost - actually start it rather than printing a hint and
# hoping. On Windows that is the server itself, not a systemd unit.
function Start-OllamaHost {
    $exe = Get-Command ollama -ErrorAction SilentlyContinue
    if (-not $exe) { return $false }
    if (-not (Ask-YesNo 'Ollama is not answering. Start it now?' $true)) { return $false }
    try {
        Start-Process -FilePath $exe.Source -ArgumentList 'serve' -WindowStyle Hidden
        return $true
    } catch {
        Warn 'Could not start Ollama - launch the Ollama app by hand.'
        return $false
    }
}

function Choose-Example {
    $script:ExampleName = ''; $script:ExampleCompose = ''; $script:ExampleProfile = ''
    Set-EnvValue OPENNVR_EXAMPLE ''; Set-EnvValue OPENNVR_EXAMPLE_COMPOSE ''; Set-EnvValue OPENNVR_EXAMPLE_PROFILE ''
    Write-Host ''
    Write-Host '  -- Apps -----------------------------------------------'
    Info 'Apps add AI on top of the core NVR. Two run on every install already --'
    Info 'occupancy-counting and footage-search (opt out: OPENNVR_DEFAULT_APPS=off).'
    Info 'The Camera Agent lets you ask your cameras questions out loud or by chat.'
    Info 'Everything listed here can also be installed later from Settings -> App Catalog.'
    if (-not (Ask-YesNo 'Pick apps to run from the first start?' $false)) { return }
    # The menu IS the App Catalog, not a directory listing (see the note in
    # install.sh's choose_example): the Camera Agent with its own overlay,
    # then every catalog app, all sharing docker-compose.apps.yml with one
    # profile per app id.
    $apps = @()
    $agentCompose = Find-ExampleCompose 'camera-agent'
    if ($agentCompose) {
        $apps += ,@{ Id = 'camera-agent'; Name = 'Camera Agent'; Summary = 'Ask your cameras questions -- voice or chat, on a local LLM.'; Compose = $agentCompose }
    }
    foreach ($a in Get-CatalogApps) { $apps += ,@{ Id = $a.Id; Name = $a.Name; Summary = $a.Summary; Compose = 'docker-compose.apps.yml' } }
    if ($apps.Count -eq 0) { Warn 'No installable apps were found'; return }
    # Default to the Camera Agent: the mode, LLM-runtime and model prompts
    # below all exist to serve it, and a default of 0 made Enter decline the
    # very thing this section had just finished pitching.
    $defaultChoice = 0
    if ($apps[0].Id -eq 'camera-agent') { $defaultChoice = 1 }
    Write-Host ''; Info 'Available apps:'
    for ($i=0; $i -lt $apps.Count; $i++) {
        $mark = ''
        if (($i + 1) -eq $defaultChoice) { $mark = '  <- default' }
        if ($apps[$i].Id -in @('occupancy-counting', 'footage-search')) { $mark = '  [on by default]' }
        Write-Host ('  {0,2}. {1,-27} {2}{3}' -f ($i+1), $apps[$i].Id, $apps[$i].Name, $mark)
        Write-Host ('      {0,-27} {1}' -f '', $apps[$i].Summary)
    }
    Write-Host '   0. Core stack and the default apps only'; Write-Host ''
    $choiceRaw = Read-Host "  Select apps, comma-separated [$defaultChoice]"; if ([string]::IsNullOrWhiteSpace($choiceRaw)) { $choiceRaw = "$defaultChoice" }
    $choiceRaw = $choiceRaw -replace '\s', ''
    if ($choiceRaw -notmatch '^[0-9]+(,[0-9]+)*$') { Fail 'Invalid selection' }
    # Several apps may be picked at once; persisted the way start.ps1 reads
    # them back -- comma-separated compose files (deduplicated) and profiles.
    $names = @(); $profiles = @(); $composes = @()
    foreach ($nRaw in ($choiceRaw -split ',')) {
        $n = [int]$nRaw
        if ($n -eq 0) { continue }
        if ($n -lt 1 -or $n -gt $apps.Count) { Fail "Selection out of range: $n" }
        $a = $apps[$n-1]
        if ($names -contains $a.Id) { continue }
        $names += $a.Id; $profiles += $a.Id
        if ($composes -notcontains $a.Compose) { $composes += $a.Compose }
    }
    if ($names.Count -eq 0) { return }
    # The Camera Agent is the one app with prompts of its own below.
    $name = if ($names -contains 'camera-agent') { 'camera-agent' } else { '' }
    $manifest = $composes -join ','
    # $prof, not $profile — $PROFILE is an automatic PowerShell variable.
    $prof = $profiles -join ','
    if ($name -eq 'camera-agent') {
        Write-Host ''
        Explain 'Camera Agent runs in VOICE mode (speak, hear spoken answers) or CHAT mode (type, read answers). Voice adds Whisper speech-to-text and Piper text-to-speech; chat is lighter.' 'pick one' '1 (voice)'
        $mode = Ask-Value 'Camera Agent mode: 1=voice, 2=chat' '1'
        # $prof, not $profile - $PROFILE is an automatic PowerShell variable.
        if ($mode -eq '2') { $prof = $prof -replace 'camera-agent', 'camera-agent-chat' }

        Write-Host ''
        # LLM runtime FIRST: where the LLM runs decides which hardware the
        # model suggestion below is sized for (host GPU/RAM vs the Docker
        # VM's CPU-only allowance). The host is the default on EVERY
        # platform: container VMs have no GPU access on Windows/macOS,
        # and on Linux the bundled container still costs a 3.2 GB image
        # and a second model store beside the host's own Ollama. The
        # gate below installs and starts Ollama when it is missing.
        $hostOllama = Test-OllamaUp
        $llmDefault = '2'
        Explain 'Where should the LLM run? Ollama running ON this machine uses the real GPU (Metal on Apple Silicon, CUDA on Linux) and skips a 3.2 GB image - the installer offers to set it up if you do not have it. In Docker on Windows/macOS the container CANNOT use the GPU at all: answers take minutes of pure CPU. Pick the bundled container only if you want the LLM compose-managed with everything else.' 'pick one' "$llmDefault (Ollama on this machine)"
        if ($hostOllama) { Ok 'Found Ollama already running on this machine (:11434)' }
        $llmMode = Ask-Value 'LLM runtime: 1=bundled container, 2=Ollama on this machine / external URL' $llmDefault
        $llmWhere = 'container'
        $ollamaCmd = Get-Command ollama -ErrorAction SilentlyContinue
        if ($llmMode -eq '2') {
            $llmWhere = 'host'
            Configure-Value OLLAMA_EXTERNAL_URL 'External LLM endpoint' 'http://host.docker.internal:11434' `
                'Ollama-compatible endpoint the agent calls for the LLM. host.docker.internal reaches this machine from inside Docker.' 'yes' `
                'Native Ollama: http://host.docker.internal:11434 | LAN box: http://<ip>:11434'
            # Prompt for the re-check loop. $null means the input is GONE —
            # deterministically (redirected stdin with nothing left to read),
            # or a host where Read-Host throws. An empty string is a real
            # Enter. The distinction matters: on redirected-but-exhausted
            # stdin Read-Host returns "" forever WITHOUT throwing, so a
            # catch-only guard loops an unattended run to infinity.
            function Read-GateResponse([string]$Prompt) {
                try {
                    if ([Console]::IsInputRedirected -and [Console]::In.Peek() -lt 0) {
                        return $null
                    }
                } catch {}
                try { return (Read-Host $Prompt) } catch { return $null }
            }
            # --- ollama-availability gate (tested: test_installer_ollama_gate_ps1.sh) ---
            # Warning-and-proceeding is not enough: seen in the field, the
            # installer printed the download URL, carried on, and produced a
            # finished install whose agent pointed at :11434 with nothing
            # listening. Keep in sync with install.sh.
            if (-not $hostOllama) {
                $extUrl = Get-EnvValue OLLAMA_EXTERNAL_URL
                $targetsHere = (-not $extUrl) -or ($extUrl -match 'host\.docker\.internal|localhost|127\.0\.0\.1')
                if (-not $targetsHere) {
                    # A remote endpoint (another box on the LAN): a local
                    # Ollama is irrelevant - just check the endpoint answers.
                    try {
                        $null = Invoke-WebRequest -Uri ($extUrl.TrimEnd('/') + '/api/version') -TimeoutSec 3 -UseBasicParsing -ErrorAction Stop
                    } catch {
                        Warn "Remote LLM endpoint $extUrl is not answering right now - make sure it is up (and reachable from Docker) before first use."
                    }
                } else {
                    $ollamaReady = $false
                    if ($ollamaCmd) {
                        Warn 'Ollama is installed but not answering on :11434.'
                        if ((Start-OllamaHost) -and (Wait-ForOllama 60)) {
                            Ok 'Ollama is answering on :11434.'
                            $ollamaReady = $true
                        } else {
                            Warn 'Ollama will not answer on :11434 - launch the Ollama app, then re-check below.'
                        }
                    } elseif (Get-Command winget -ErrorAction SilentlyContinue) {
                        if (Ask-YesNo 'Ollama is not installed. Install it now with winget?' $true) {
                            winget install --id Ollama.Ollama -e --accept-source-agreements --accept-package-agreements
                            if ($LASTEXITCODE -eq 0) {
                                $ollamaCmd = Get-Command ollama -ErrorAction SilentlyContinue
                                if ((Wait-ForOllama 60) -or ((Start-OllamaHost) -and (Wait-ForOllama 60))) {
                                    Ok 'Ollama installed and answering on :11434.'
                                    $ollamaReady = $true
                                } else {
                                    Warn 'Ollama installed but nothing answers on :11434 yet - launch the Ollama app.'
                                }
                            } else { Warn 'Install failed - get it from https://ollama.com/download' }
                            $ollamaCmd = Get-Command ollama -ErrorAction SilentlyContinue
                        }
                    }
                    if (-not $ollamaReady) {
                        # Proceeding as-is ships an agent wired to a dead
                        # endpoint - the honest default is the runtime that works.
                        if (Ask-YesNo 'Without Ollama on this machine that endpoint answers nothing. Use the bundled ollama container instead?' $true) {
                            $llmWhere = 'container'
                            Set-EnvValue OLLAMA_EXTERNAL_URL ''
                            Ok 'Switched to the bundled ollama container.'
                        }
                    }
                    # The installer does NOT proceed without a working LLM
                    # runtime. The only ways past this point are a verified
                    # Ollama here or an explicit switch to the bundled
                    # container. Keep in sync with install.sh.
                    while ($llmWhere -eq 'host' -and -not $ollamaReady) {
                        $resp = Read-GateResponse "  Install Ollama (https://ollama.com/download) in another window, then press Enter to re-check - or type 'container' to use the bundled runtime"
                        if ($null -eq $resp) {
                            # Stdin ran dry (unattended run): hanging forever
                            # helps no one - take the runtime that works.
                            Warn 'No interactive input - using the bundled ollama container.'
                            $resp = 'container'
                        }
                        if ($resp -in @('container', 'c', 'C')) {
                            $llmWhere = 'container'
                            Set-EnvValue OLLAMA_EXTERNAL_URL ''
                            Ok 'Switched to the bundled ollama container.'
                        } else {
                            if (Test-OllamaUp) {
                                Ok 'Ollama is answering on :11434.'
                                $ollamaReady = $true
                            } elseif (Get-Command ollama -ErrorAction SilentlyContinue) {
                                # Installed but silent: try to START it. The old
                                # branch called this ready and walked out of the
                                # loop with a dead endpoint.
                                Warn 'Ollama is installed but still not answering on :11434.'
                                if ((Start-OllamaHost) -and (Wait-ForOllama 60)) {
                                    Ok 'Ollama is answering on :11434.'
                                    $ollamaReady = $true
                                } else {
                                    Warn 'Still nothing on :11434 - launch the Ollama app.'
                                }
                            } else {
                                Warn 'Ollama is still not installed.'
                            }
                        }
                    }
                }
            }
            # --- end ollama-availability gate ---
        }
        if ($llmWhere -eq 'host') {
            Info 'The bundled ollama container will be skipped entirely.'
        } else {
            Set-EnvValue OLLAMA_EXTERNAL_URL ''
        }

        # Hardware-aware suggestion, sized for where the LLM will run.
        # Tiers mirror examples/camera-agent/MODELS_AND_LATENCY.md (and
        # suggest_llm_model in install.sh) - keep the three in sync.
        $ramGb = 0; $cores = [int]($env:NUMBER_OF_PROCESSORS); $accel = 'cpu'
        try { $ramGb = [int]([math]::Floor((Get-CimInstance Win32_ComputerSystem -ErrorAction Stop).TotalPhysicalMemory / 1GB)) } catch {}
        # NVIDIA counts either way — in-container (nvidia runtime) or on
        # the host — exactly as install.sh's detect_llm_hardware says.
        # Gating this on the host-Ollama choice classed every RTX box
        # that picked the bundled container as CPU-only.
        if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
            try { & nvidia-smi -L *> $null; if ($LASTEXITCODE -eq 0) { $accel = 'cuda' } } catch {}
        }
        # Both Ollama models are RESIDENT AT ONCE (the shipped compose sets
        # OLLAMA_KEEP_ALIVE=-1), and they share the box with the OpenNVR
        # stack. What has to fit is the SUM, not either model alone - sizing
        # them independently is what put a 4 GB vision model on 8 GB machines.
        # Measured on a running install: the 13 stack containers hold ~2 GB,
        # and Docker Desktop adds its VM overhead on top. Keep-in-sync with
        # compute_model_budget / suggest_models in install.sh.
        $stackGb = 3; $osHeadroomGb = 2
        $budgetGb = [math]::Max(0, $ramGb - $stackGb - $osHeadroomGb)

        # Ceiling = the tested envelope; never suggest past what this agent
        # has been exercised with. Speed ceiling too: a model that fits can
        # still be unusable, so CPU-only boxes are tiered by cores.
        $capLlm = if ($accel -ne 'cpu') { 4 } elseif ($cores -ge 4) { 3 } else { 1 }   # 4+ cores: granite4:micro (measured; see install.sh)
        if ($capLlm -gt $budgetGb) { $capLlm = $budgetGb }

        # The catalog's speed column is editorial prose; this is the only
        # place that turns it into an ordering. Keep in sync with speed_rank
        # in install.sh.
        function Get-SpeedRank([string]$Speed) {
            switch ($Speed) {
                'fastest' { 0 } 'fast' { 1 } 'medium' { 2 }
                'slower'  { 3 } 'slowest' { 4 } default { 2 }
            }
        }
        function Pick-FromCatalog([string]$Kind, [int]$Cap, [int]$SpeedCap = 9) {
            $catalog = 'examples/camera-agent/model_catalog.txt'
            if (-not (Test-Path $catalog)) { return $null }
            $best = $null; $bestRam = -1
            foreach ($line in (Get-Content $catalog | Where-Object { $_ -and -not $_.StartsWith('#') })) {
                $f = $line -split '\|'
                if ($f[0] -ne $Kind -or $f[3] -ne 'yes') { continue }
                $r = [int]$f[2]
                if ($r -gt $Cap) { continue }
                if ((Get-SpeedRank $f[4]) -gt $SpeedCap) { continue }
                if ($r -gt $bestRam) { $best = $f[1]; $bestRam = $r }
            }
            # ,@(...): PowerShell unrolls a returned array into the output
            # stream; the comma operator keeps it as ONE object so [0]/[1] hold.
            if ($best) { return ,@($best, $bestRam) } else { return $null }
        }

        $pick = Pick-FromCatalog 'llm' $capLlm
        if ($pick) { $llmSuggest = $pick[0]; $llmRam = $pick[1] }
        else { $llmSuggest = 'qwen2.5:0.5b'; $llmRam = 1 }

        # Whatever the LLM did not take. A vision model the machine cannot
        # hold is worse than a smaller one: it evicts the LLM every question.
        $remaining = [math]::Max(0, $budgetGb - $llmRam)
        # What to preselect if the operator picks ollamavlm against the
        # advice: the largest tested vision model the leftover budget
        # holds, else the tested low-RAM pick. Mirrors install.sh; without
        # it the vision menu opened with a blank default and Enter wrote
        # an empty OLLAMA_VLM_MODEL.
        $ifChosen = Pick-FromCatalog 'vlm' $remaining 9
        $vlmIfChosen = if ($ifChosen) { $ifChosen[0] } else { 'moondream' }
        if ($accel -eq 'cpu' -and $cores -lt 4) { $remaining = 0 }
        # Vision gets a SPEED ceiling too, not just a RAM one - the same rule
        # the LLM got. Without it every machine with room landed on the same
        # 4B model: it fits, so it wins, even CPU-only where a caption costs
        # ~25 s against ~1-2 s on a GPU.
        $vlmSpeedCap = if ($accel -eq 'cpu') { 1 } else { 9 }
        $pick = Pick-FromCatalog 'vlm' $remaining $vlmSpeedCap
        # Vision through Ollama is a GPU path, full stop: Ollama's 1.8B
        # moondream takes 30 s+ a frame on CPU and core's enrichers give
        # up at 15-20 s, so every visit burnt two cores and saved nothing
        # (#583). The in-container 0.5B moondream adapter answers the same
        # questions ~10x faster on the same cores. Mirrors install.sh.
        if ($accel -eq 'cuda' -and $pick) {
            $vlmSuggest = $pick[0]; $captionSuggest = 'ollamavlm'
            $captionReason = 'an NVIDIA GPU serves vision through Ollama at ~1-2 s a frame'
        } elseif ($accel -eq 'cuda') {
            $vlmSuggest = ''; $captionSuggest = 'moondream'
            $captionReason = 'too little RAM left for an Ollama vision model beside the LLM'
        } else {
            $vlmSuggest = ''; $captionSuggest = 'moondream'
            $captionReason = "no CUDA GPU: the in-container 0.5B moondream answers in seconds where Ollama's 1.8B takes 30 s+ a frame on CPU"
        }
        # Background visit descriptions stay on when the RESOLVED captioner
        # runs on a GPU (ollamavlm on a CUDA Ollama) and are asked about
        # otherwise, where they cannot keep up with a busy camera. Decided
        # below, after CAPTION_ADAPTER is known.

        # Transcription is on the voice critical path, so weak machines get
        # the fast tier and strong ones the accurate one.
        $whisperSuggest = if ($cores -ge 8 -and $ramGb -ge 16) { 'small.en' } elseif ($cores -ge 4) { 'base.en' } else { 'tiny.en' }

        Ok "Detected: $hwDesc -> ~$budgetGb GB for models after the stack"
        if ($vlmSuggest) {
            Ok "Suggesting $llmSuggest + $vlmSuggest (both stay resident)"
        } else {
            Ok "Suggesting $llmSuggest; scene description via the in-container moondream adapter - $captionReason"
        }

        Write-Host ''
        Write-Host '  -- Camera Agent models (all local, no API keys) -------'
        Explain "The local chat model that answers your questions; must support tool calling. The suggestion is sized for this machine ($hwDesc), capped at the largest model this agent is tested with - 'untested' entries are known-good models nobody has validated with THIS agent yet." 'yes' $llmSuggest
        Set-EnvValue OLLAMA_MODEL (Pick-ModelFromCatalog 'llm' $llmSuggest 'Local LLM model (Ollama)' $budgetGb)
        # Pull offer AFTER the model choice, so it pulls what was chosen.
        if ($llmWhere -eq 'host') {
            $extModel = Get-EnvValue OLLAMA_MODEL; if (-not $extModel) { $extModel = $llmSuggest }
            if ($ollamaCmd) {
                $have = (& ollama list 2>$null | Select-Object -Skip 1 | ForEach-Object { ($_ -split '\s+')[0] }) -contains $extModel
                if ($have) {
                    Ok "Model $extModel is already available on this machine."
                } elseif (Ask-YesNo "Pull the model now (ollama pull $extModel)?" $true) {
                    & ollama pull $extModel
                    if ($LASTEXITCODE -ne 0) { Warn "Pull failed - run 'ollama pull $extModel' manually before first use." }
                } else {
                    Warn "Before first use:  ollama pull $extModel"
                }
            } else {
                Warn "Before first use, pull the model ON THE HOST:  ollama pull $extModel"
            }
        }
        if ($prof -eq 'camera-agent') {
            Configure-Value WHISPER_MODEL_SIZE 'Whisper speech-to-text model' $whisperSuggest `
                'Transcribes your spoken questions (voice mode only). Sized for this machine - transcription is on the voice critical path, so weak boxes get the fast tier.' 'yes' `
                'tiny.en (fastest) | base.en (balanced) | small.en (most accurate).'
        }
        # When the LLM already runs on the host Ollama, the VLM belongs there
        # too: the ollamavlm adapter proxies scene questions to the same
        # GPU-fast Ollama (a caption costs ~1-2 s vs ~25 s of VM CPU with
        # the in-container weights). Same adapter contract, same audited
        # KAI-C path - only where the weights execute changes. On the
        # bundled-container path the in-VM moondream stays the default.
        # ...but only if there is RAM for it. Both Ollama models stay
        # resident, so proxying vision to Ollama on a machine that cannot
        # hold both means every scene question evicts the chat model.
        $captionDefault = 'moondream'
        if ($llmWhere -eq 'host' -and $captionSuggest -eq 'ollamavlm') { $captionDefault = 'ollamavlm' }
        Configure-Value CAPTION_ADAPTER 'Scene-description model' $captionDefault `
            "Describes what a camera sees. moondream runs inside Docker (0.5B, answers questions, the right pick without a CUDA GPU - on CPU it is ~10x faster than Ollama's 1.8B moondream); blip runs inside Docker (plain captions only, fastest); ollamavlm proxies to your Ollama (only worth it on an NVIDIA GPU; needs an adapter tag newer than 0.1.3)." 'yes' `
            'moondream | blip | ollamavlm - all local.'
        if ((Get-EnvValue CAPTION_ADAPTER) -eq 'ollamavlm') {
            if ([string]::IsNullOrWhiteSpace($vlmSuggest)) { $vlmSuggest = $vlmIfChosen }
            Explain 'Multimodal Ollama model the ollamavlm adapter uses for scene questions; the adapter auto-pulls it. qwen3-vl:2b-instruct (measured: no false yeses, the best counter) is suggested on an accelerator; moondream is the tested CPU pick.' 'yes' $vlmSuggest
            Set-EnvValue OLLAMA_VLM_MODEL (Pick-ModelFromCatalog 'vlm' $vlmSuggest 'Vision model (Ollama)' $budgetGb)
        }

        # Describing every recorded visit: on for a GPU, asked on CPU. Same
        # rule and wording as install.sh's configure_enrichment_flags; an
        # existing .env keeps the operator's last answer.
        $captionAdapter = Get-EnvValue CAPTION_ADAPTER
        $enrichSuggest = if ($accel -eq 'cuda' -and $captionAdapter -eq 'ollamavlm') { 'true' } else { 'false' }
        $enrichCurrent = Get-EnvValue EVENTS_CAPTION_ENRICHMENT
        $enrichCurrentD = Get-EnvValue EVENTS_DESCRIPTOR_ENRICHMENT
        # A fresh .env holds .env.example's defaults, not an answer.
        if ($script:FreshEnv) { $enrichCurrent = ''; $enrichCurrentD = '' }
        if ($enrichCurrent -and $enrichCurrentD -and $enrichCurrent -ne $enrichCurrentD) {
            Ok "Keeping your split setting: captions=$enrichCurrent, descriptors=$enrichCurrentD (edit .env to change)"
        } elseif ($enrichSuggest -eq 'true' -and -not $enrichCurrent) {
            Set-EnvValue EVENTS_CAPTION_ENRICHMENT 'true'
            Set-EnvValue EVENTS_DESCRIPTOR_ENRICHMENT 'true'
            $captionWhere = if ($captionAdapter -eq "litertlm") { "NPU" } else { "GPU" }
            Ok "Visit descriptions (captions + colour/type) ON - $captionAdapter on the $captionWhere keeps up with the visit rate"
        } else {
            $enrichDefault = if ($enrichCurrent) { $enrichCurrent -eq 'true' } else { $enrichSuggest -eq 'true' }
            Write-Host ''
            Explain "Describe every recorded visit in the background (a caption plus colour/type questions per visit) so search matches words like 'white van'. Here the captioner ($captionAdapter) runs on the CPU: it takes seconds per image and a busy camera outruns it, so the work burns CPU the detector and recorder need and saves nothing. Leave it off unless traffic is light. Anything recorded meanwhile can be described later: set both flags to true together with EVENTS_ENRICHMENT_BACKFILL=true." `
                'no' $(if ($enrichDefault) { 'y' } else { 'n' }) `
                "Hardware detected: $accel, captioner: $captionAdapter. Turn on later by setting EVENTS_CAPTION_ENRICHMENT=true and EVENTS_DESCRIPTOR_ENRICHMENT=true in .env."
            if (Ask-YesNo 'Describe every recorded visit in the background?' $enrichDefault) {
                Set-EnvValue EVENTS_CAPTION_ENRICHMENT 'true'
                Set-EnvValue EVENTS_DESCRIPTOR_ENRICHMENT 'true'
            } else {
                Set-EnvValue EVENTS_CAPTION_ENRICHMENT 'false'
                Set-EnvValue EVENTS_DESCRIPTOR_ENRICHMENT 'false'
            }
        }
        $script:EnrichmentAsked = $true
    }
    if (($names -join ',') -ne 'camera-agent') {
        # Catalog apps are not prompted here: their knobs live in the App
        # Catalog's config form after start (see install.sh).
        Info 'Catalog apps take their cameras, zones and thresholds from'
        Info 'Settings -> App Catalog once the stack is up.'
    }
    $name = $names -join ','
    $script:ExampleName=$name; $script:ExampleCompose=$manifest; $script:ExampleProfile=$prof
    Set-EnvValue OPENNVR_EXAMPLE $name; Set-EnvValue OPENNVR_EXAMPLE_COMPOSE $manifest; Set-EnvValue OPENNVR_EXAMPLE_PROFILE $prof
    Ok "Selected $name ($prof)"
    if ($names -contains 'camera-agent') {
        Info 'The local LLM model downloads on first start - usually the slowest step.'
    }
}
# Docker VM allowance check — Windows twin of check_docker_vm_allowance in
# install.sh. On Docker Desktop the WSL2/Hyper-V VM's CPU/RAM allowance is a
# Docker Desktop / .wslconfig setting we cannot change from here; detect an
# undersized allowance for what was selected and say exactly what to change.
function Check-DockerVmAllowance {
    $vmMemGb = 0; $vmCpus = 0
    try {
        $vmMemGb = [int]([math]::Floor([long](docker info --format '{{.MemTotal}}' 2>$null) / 1GB))
        $vmCpus  = [int](docker info --format '{{.NCPU}}' 2>$null)
    } catch {}
    if ($vmMemGb -le 0 -or $vmCpus -le 0) { return }
    $hostMemGb = 0
    try { $hostMemGb = [int]([math]::Floor((Get-CimInstance Win32_ComputerSystem -ErrorAction Stop).TotalPhysicalMemory / 1GB)) } catch {}
    $needMem = 6
    if ((($script:ExampleName -split ',') -contains 'camera-agent') -and -not (Get-EnvValue OLLAMA_EXTERNAL_URL)) { $needMem = 8 }
    Info "Docker VM allowance: $vmCpus CPUs / $vmMemGb GB (this machine has $hostMemGb GB)."
    if ($vmMemGb -lt $needMem -or $vmCpus -lt 4) {
        Warn "That is on the small side for what you selected (recommended: >=4 CPUs, >=$needMem GB)."
        Warn 'OpenNVR cannot change this itself - raise it in Docker Desktop:'
        Warn '  Settings -> Resources (WSL2 backend: edit %UserProfile%\.wslconfig,'
        Warn '  e.g. [wsl2] / memory=8GB / processors=4, then wsl --shutdown),'
        Warn 'then re-run .\start.ps1 up. detect-pipeline and the vision model'
        Warn 'are the main consumers of this shared allowance.'
    }
}

# Visit descriptions and search by meaning are core features: the captioner
# and the embedders run from docker-compose.apps.yml, which every stock
# install carries, so they are asked on EVERY install, not only with the
# Camera Agent (whose block above asks the description question with its
# own sizing). Mirrors configure_descriptions_and_search in install.sh.
$script:EnrichmentAsked = $false
function Configure-DescriptionsAndSearch {
    if (-not $script:EnrichmentAsked) {
        # The in-container moondream is the captioner without a CUDA GPU;
        # a fresh .env carries .env.example's value, not an answer.
        if ($script:FreshEnv -or [string]::IsNullOrWhiteSpace((Get-EnvValue CAPTION_ADAPTER))) {
            Set-EnvValue CAPTION_ADAPTER 'moondream'
        }
        $cur = Get-EnvValue EVENTS_CAPTION_ENRICHMENT
        if ($script:FreshEnv) { $cur = '' }
        $default = ($cur -eq 'true')
        Write-Host ''
        Explain "Describe every recorded visit in the background (a caption plus colour/type questions per visit) so search matches words like 'white van'. Here the captioner (moondream) runs on the CPU: it takes seconds per image and a busy camera outruns it, so the work burns CPU the detector and recorder need and saves nothing. Leave it off unless traffic is light. Anything recorded meanwhile can be described later: set both flags to true together with EVENTS_ENRICHMENT_BACKFILL=true." `
            'no' $(if ($default) { 'y' } else { 'n' }) `
            'Turn on later by setting EVENTS_CAPTION_ENRICHMENT=true and EVENTS_DESCRIPTOR_ENRICHMENT=true in .env.'
        if (Ask-YesNo 'Describe every recorded visit in the background?' $default) {
            Set-EnvValue EVENTS_CAPTION_ENRICHMENT 'true'
            Set-EnvValue EVENTS_DESCRIPTOR_ENRICHMENT 'true'
            Configure-Value CAPTION_ADAPTER 'Scene-description model' (Get-EnvValue CAPTION_ADAPTER) `
                "Describes what a camera sees. moondream runs inside Docker (0.5B, answers questions, the right pick without a CUDA GPU); blip runs inside Docker (plain captions only, fastest); ollamavlm proxies to your Ollama (only worth it on an NVIDIA GPU; needs OLLAMA_EXTERNAL_URL without the Camera Agent)." 'yes' `
                'moondream | blip | ollamavlm - all local.'
        } else {
            Set-EnvValue EVENTS_CAPTION_ENRICHMENT 'false'
            Set-EnvValue EVENTS_DESCRIPTOR_ENRICHMENT 'false'
        }
        $script:EnrichmentAsked = $true
    }
    # Search by meaning: one picture vector per visit; the embedder runs in
    # its own container whenever EVENTS_EMBED_ENRICHMENT is true. On the CPU
    # it is a model call per visit beside detection and recording.
    $curE = Get-EnvValue EVENTS_EMBED_ENRICHMENT
    if ($script:FreshEnv) { $curE = '' }
    $defaultE = ($curE -eq 'true')
    Write-Host ''
    Explain "Search by meaning: one picture vector per visit, so Footage Search finds 'a person by the gate at night' from the frame itself, not only from labels and plates. The embedder runs in its own container, here on the CPU, a model call per visit beside detection and recording - leave it off unless traffic is light. Visits recorded while it is off can be embedded later from Footage Search > Configure > Backfill history." `
        'no' $(if ($defaultE) { 'y' } else { 'n' }) `
        'Turn on later: EVENTS_EMBED_ENRICHMENT=true in .env, then .\start.ps1 up. Cameras are picked in Footage Search > Configure > Cameras.'
    if (Ask-YesNo 'Search by meaning (frame embeddings)?' $defaultE) {
        Set-EnvValue EVENTS_EMBED_ENRICHMENT 'true'; Ok 'Search by meaning: on (pick the cameras in Footage Search > Configure > Cameras)'
    } else {
        Set-EnvValue EVENTS_EMBED_ENRICHMENT 'false'; Info 'Search by meaning: off (later: EVENTS_EMBED_ENRICHMENT=true in .env, then .\start.ps1 up)'
    }
    # Voice search: the speech adapter (docker-compose.apps.yml, profile
    # `voice`) starts when VOICE_SEARCH=on; the voice agent carries it
    # already. Mirrors configure_voice_search in install.sh.
    if (@($script:ExampleProfile -split ',') -contains 'camera-agent') {
        Set-EnvValue VOICE_SEARCH 'on'; Ok "Voice search: on (the Camera Agent's speech adapter serves the search page too)"
        return
    }
    $curV = Get-EnvValue VOICE_SEARCH
    if ($script:FreshEnv) { $curV = '' }
    $defaultV = ($curV -eq 'on')
    Write-Host ''
    Explain 'Voice search: speak a search into the search page instead of typing it; the clip is transcribed on this box and nothing leaves it. The speech adapter runs in its own container, here a speech model on the CPU, loaded all the time for the odd spoken search - leave it off on a small box.' `
        'no' $(if ($defaultV) { 'y' } else { 'n' }) `
        'Turn on later: VOICE_SEARCH=on in .env, then .\start.ps1 up.'
    if (Ask-YesNo 'Voice search (speak your searches)?' $defaultV) {
        Set-EnvValue VOICE_SEARCH 'on'; Ok 'Voice search: on'
    } else {
        Set-EnvValue VOICE_SEARCH 'off'; Info 'Voice search: off (later: VOICE_SEARCH=on in .env, then .\start.ps1 up)'
    }
}

# -- When a step fails: what failed and what to do -----------------------
# Installation review (2026-12-02), P0-5: a failed pull or build ended with
# Docker's raw error and nothing else. Windows PowerShell 5.1 transcripts do
# not hold docker's own output, so the cause is not guessed here; the report
# says which step, where the log is, and that running it again continues.
function Show-FailureReport([string]$Step, [int]$Code) {
    Write-Host ''
    Write-Host "  X OpenNVR did not finish: `"$Step`" failed (exit $Code)." -ForegroundColor Red
    Write-Host '    Check the network and free disk space; the lines above show what Docker said.'
    if ($env:OPENNVR_LOG_FILE) { Write-Host "    This run's log: $env:OPENNVR_LOG_FILE" }
    Write-Host '    Run the same command again: it continues where it stopped and keeps what was downloaded.'
}

# Network steps (image pulls, builds that fetch base images, `compose up`)
# are tried again: one DNS blip or one dropped connection used to end the
# whole install with Docker's raw error. Docker keeps what was already
# downloaded, so another attempt continues where the last one stopped.
# OPENNVR_RETRY_DELAYS: seconds before each further attempt. Leaves
# $LASTEXITCODE as the last attempt's, so callers check it as before.
function Invoke-WithRetry([string]$What, [scriptblock]$Command) {
    $delaysText = if ($env:OPENNVR_RETRY_DELAYS) { $env:OPENNVR_RETRY_DELAYS } else { '10 30' }
    $delays = @($delaysText -split '\s+' | Where-Object { $_ } | ForEach-Object { [int]$_ })
    $total = $delays.Count + 1
    for ($attempt = 1; ; $attempt++) {
        & $Command
        $rc = $LASTEXITCODE
        if ($rc -eq 0) { return }
        if ($attempt -ge $total) {
            Write-Host "  ✗ $What failed $total times (exit $rc)." -ForegroundColor Red
            $global:LASTEXITCODE = $rc
            return
        }
        $wait = $delays[$attempt - 1]
        Write-Host "  ⚠ $What failed (attempt $attempt of $total). Trying again in ${wait}s; what was already downloaded is kept." -ForegroundColor Yellow
        Start-Sleep -Seconds $wait
    }
}

function Pull-AndBuild {
    Write-Host ''
    Info 'First-time setup downloads several container images (and, for the'
    Info 'Camera Agent, a local LLM model of ~1 GB). Depending on your network'
    Info 'this can take 8-15 minutes. Later starts are much faster - everything'
    Info 'is cached, so you only pay this cost once.'
    Check-ImageArchitectures
    Write-Host ''
    Info 'Pulling the OpenNVR core stack...'
    Invoke-WithRetry 'Downloading the OpenNVR images' { docker compose -f $BaseCompose pull --ignore-buildable }
    if ($LASTEXITCODE -ne 0) { Show-FailureReport 'Downloading the OpenNVR images' $LASTEXITCODE; exit 1 }
    Choose-Example
    Configure-DescriptionsAndSearch
    Check-DockerVmAllowance
    $script:ComposeArgs = @('-f', $BaseCompose)
    if ($script:ExampleCompose) {
        foreach ($f in @($script:ExampleCompose -split ',' | Where-Object { $_ })) { $script:ComposeArgs += @('-f', $f) }
        # External-LLM overlay, same condition as Get-ComposeArgs in start.ps1.
        # Without it the bundled ollama/ollama-model-pull services are still
        # in an ACTIVE profile here, so `pull` downloads the 3.7 GB
        # ollama/ollama image for containers the launcher then never starts.
        if ((Get-EnvValue OLLAMA_EXTERNAL_URL) -and $script:ExampleCompose -like '*camera-agent.yml*') {
            $script:ComposeArgs += @('-f', 'docker-compose.camera-agent.external-llm.yml')
        }
        # The agent depends on the captioner, defined in the apps file (same
        # rule as Get-ComposeArgs in start.ps1).
        if (($script:ExampleCompose -like '*camera-agent.yml*') -and ($script:ExampleCompose -notlike '*docker-compose.apps.yml*')) {
            $script:ComposeArgs += @('-f', 'docker-compose.apps.yml')
        }
        foreach ($p in @($script:ExampleProfile -split ',' | Where-Object { $_ })) { $script:ComposeArgs += @('--profile', $p) }
        Info "Pulling images for $script:ExampleName..."
        Invoke-WithRetry "Downloading the images for $script:ExampleName" { docker compose @script:ComposeArgs pull --ignore-buildable }
        if ($LASTEXITCODE -ne 0) { Show-FailureReport "Downloading the images for $script:ExampleName" $LASTEXITCODE; exit 1 }
    }
    Info 'Building services that do not publish a pre-built image...'
    Invoke-WithRetry 'Building the services that have no published image' { docker compose @script:ComposeArgs build }
    if ($LASTEXITCODE -ne 0) { Show-FailureReport 'Building the services that have no published image' $LASTEXITCODE; exit 1 }
}

# -- A log of every install and start -----------------------------------
# Installation review (2026-12-02), P0-4: after a failed install the user
# had only the console's scrollback. Every install and start now keeps a
# transcript in data\logs\<command>-<time>.log (the newest 20 kept) and
# says where at the start. The first script of a run starts it; the ones it
# hands over to find OPENNVR_LOG_FILE set and add to the same transcript.
# Only the script that started it stops it (Stop-RunLog in a finally block,
# which PowerShell runs on `exit` too). Windows PowerShell 5.1 transcripts
# hold OpenNVR's own messages and prompts, not the output of docker itself.
function Start-RunLog([string]$Kind) {
    if ($env:OPENNVR_LOG_FILE) { return }
    try {
        $dir = Join-Path (Get-Location) 'data\logs'
        New-Item -ItemType Directory -Force $dir | Out-Null
        $log = Join-Path $dir ('{0}-{1}.log' -f $Kind, (Get-Date -Format 'yyyyMMdd-HHmmss'))
        Start-Transcript -Path $log -Append | Out-Null
        $env:OPENNVR_LOG_FILE = $log
        $script:StartedRunLog = $true
        Write-Host "  Log of this run: $log"
        Get-ChildItem $dir -Filter '*.log' | Sort-Object LastWriteTime -Descending |
            Select-Object -Skip 20 | Remove-Item -Force -ErrorAction SilentlyContinue
    } catch { }   # cannot log: carry on without
}
function Stop-RunLog {
    if (-not $script:StartedRunLog) { return }
    try { Stop-Transcript | Out-Null } catch { }
    $env:OPENNVR_LOG_FILE = $null
    $script:StartedRunLog = $false
}

Start-RunLog install
try {
Show-Logo
Write-Host '  OpenNVR interactive installer'; Write-Host ''
Detect-Platform
Check-Prerequisites
Prepare-Environment
Pull-AndBuild
# One-click app install/removal from Settings > App Catalog (docs\APPS_INSTALL.md):
# a small helper container, the app-installer, holds the Docker socket and
# applies what an administrator clicks, for catalog apps only. Off, the
# catalog shows the command to run. Mirrors ask_one_click_apps in install.sh.
Write-Host ''
Info 'Apps can be installed and removed with one click from Settings > App Catalog.'
Info 'That runs a small helper container with access to Docker; it applies only apps from the curated catalog.'
$ocDefault = (Get-EnvValue 'APP_INSTALLER') -ne 'off'
if (Ask-YesNo 'Install and remove apps with one click?' $ocDefault) {
    Set-EnvValue 'APP_INSTALLER' 'on'; Set-EnvValue 'APPS_INSTALL_ENABLED' 'true'
    Ok 'One-click apps: on (the app-installer starts with OpenNVR)'
} else {
    Set-EnvValue 'APP_INSTALLER' 'off'; Set-EnvValue 'APPS_INSTALL_ENABLED' 'false'
    Info 'One-click apps: off (later: APP_INSTALLER=on and APPS_INSTALL_ENABLED=true in .env, then .\start.ps1 up)'
}
# The host agent (docs\HOST_AGENT.md): USB webcams on this machine and its own
# CPU/memory/disk readings. `up` installs it when HOST_AGENT=on.
$haDefault = (Get-EnvValue 'HOST_AGENT') -ne 'off'
if (Ask-YesNo 'Install the OpenNVR host agent (USB webcams on this PC, its real CPU/memory/disk readings)?' $haDefault) {
    Set-EnvValue 'HOST_AGENT' 'on'; Ok 'Host agent: installed when OpenNVR starts'
} else {
    Set-EnvValue 'HOST_AGENT' 'off'; Info 'Host agent: off (later: .\start.ps1 host-agent install)'
}
# The runner behind OpenNVR Updates in the app: `up` installs it. The policy
# starts as automatic: releases install by themselves at night, with a
# backup and rollback; the app can change that.
if ((Get-EnvValue 'UPDATE_RUNNER') -eq 'off') {
    Info 'Update runner: off (later: .\start.ps1 auto-update enable)'
} else {
    Set-EnvValue 'UPDATE_RUNNER' 'on'
    if ($script:Platform -eq 'Windows') {
        Ok 'Update runner: installed when OpenNVR starts (needs an administrator PowerShell); releases install by themselves at night (change this in Configuration > OpenNVR Updates)'
    } else {
        Ok 'Update runner: installed when OpenNVR starts; releases install by themselves at night (change this in Configuration > OpenNVR Updates)'
    }
}
# Every question is answered (#1098): from here on the setup is complete.
Set-EnvValue SETUP_STATE 'done'
Write-Host ''; Info 'Configuration and images are ready. Starting OpenNVR...'; Write-Host ''
if ($script:Platform -eq 'Windows') { & (Join-Path $ProjectRoot 'start.ps1') up; exit $LASTEXITCODE }
& bash (Join-Path $ProjectRoot 'start.sh') up
exit $LASTEXITCODE
} finally { Stop-RunLog }
