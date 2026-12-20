# ============================================================
# OpenNVR - Smart Launcher (Windows PowerShell)
# ============================================================
# One command does it all: run .\start.ps1 with no arguments. On a fresh
# checkout it launches the interactive installer (creates and configures .env,
# builds, and starts). On later runs it asks whether to start as-is or
# reconfigure. The sub-commands below are for scripted / power use.
#
# Usage:
#   .\start.ps1              # smart start: install on first run, else start/reconfigure
#   .\start.ps1 --main       # first install of main's newest commit, not the last release
#   .\start.ps1 --ref REF    # first install of a branch, tag or commit (CI-built images)
#   .\start.ps1 up           # start now using the existing .env (no prompt)
#   .\start.ps1 build        # rebuild images and start
#   .\start.ps1 install      # re-run the interactive installer (reconfigure)
#   .\start.ps1 reconfigure  # alias for install
#   .\start.ps1 down         # stop all services
#   .\start.ps1 logs         # tail logs
#   .\start.ps1 status       # show container status
#   .\start.ps1 validate     # run pre-flight checks only
#   .\start.ps1 token        # re-print the first-time setup token
#   .\start.ps1 update       # update to the latest release (scripts\update-host.ps1)
#   .\start.ps1 auto-update enable|disable|status   # the runner for in-app updates
#   .\start.ps1 host-agent install|uninstall|status|logs   # USB webcams + host monitoring
#   .\start.ps1 uninstall    # remove OpenNVR, apps, data and footage (typed confirmation; --dry-run first)
# ============================================================

param(
    [string]$Command = "start",
    # The options of `update` (--to, --bundle, --dry-run, ...).
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Rest = @()
)

$ComposeFile = "docker-compose.yml"
$OsLabel     = "Windows (bridge network mode)"

function Write-Color($Text, $Color = "White") {
    Write-Host $Text -ForegroundColor $Color
}

# ── Read a value from .env ─────────────────────────────────
function Get-EnvVar {
    param([string]$Key)
    if (-not (Test-Path ".env")) { return $null }
    # Read as UTF-8 explicitly — Windows PowerShell 5.1's Get-Content defaults to
    # ANSI, which mis-decodes any non-ASCII the installer wrote as UTF-8.
    $lines = [IO.File]::ReadAllLines((Resolve-Path ".env"), (New-Object Text.UTF8Encoding($false)))
    $line = $lines | Where-Object { $_ -match "^${Key}=" } | Select-Object -First 1
    if ($line) { return ($line -split '=', 2)[1].Trim('"').Trim("'") }
    return $null
}

# ── Write a value to .env (mirrors write_env_var in start.sh) ──
# Updates ^KEY= in place, else uncomments a ^#KEY= placeholder, else
# appends. Keeps the file's line endings and writes UTF-8 without a BOM.
function Set-EnvVar {
    param([string]$Key, [string]$Value)
    $enc = New-Object Text.UTF8Encoding($false)
    if (-not (Test-Path ".env")) {
        [IO.File]::WriteAllText((Join-Path (Get-Location).Path ".env"), "${Key}=${Value}`r`n", $enc)
        return
    }
    $path = (Resolve-Path ".env").Path
    $text = [IO.File]::ReadAllText($path, $enc)
    $nl = if ($text -match "`r`n") { "`r`n" } else { "`n" }
    $lines = [Collections.Generic.List[string]]@($text -split "`r?`n")
    $escaped = [regex]::Escape($Key)
    $at = -1
    for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i] -match "^${escaped}=") { $at = $i; break } }
    if ($at -lt 0) {
        for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i] -match "^#\s*${escaped}=") { $at = $i; break } }
    }
    if ($at -ge 0) {
        $lines[$at] = "${Key}=${Value}"
    } elseif ($lines.Count -gt 0 -and $lines[$lines.Count - 1] -eq "") {
        $lines.Insert($lines.Count - 1, "${Key}=${Value}")
    } else {
        $lines.Add("${Key}=${Value}")
    }
    [IO.File]::WriteAllText($path, ($lines -join $nl), $enc)
}

# The compose file set and profiles this run resolved, written where every
# `docker compose` in this directory reads them (Compose takes COMPOSE_FILE /
# COMPOSE_PROFILES / COMPOSE_PATH_SEPARATOR from .env) — including the one
# the app installer runs inside its container, which otherwise sees only
# the plain base file and no app service. Mirrors persist_compose_set in
# start.sh.
function Save-ComposeSet {
    param([string[]]$ComposeArgs)
    $files = @(); $profiles = @(); $prev = ""
    foreach ($tok in $ComposeArgs) {
        if ($prev -eq "-f") { $files += $tok } elseif ($prev -eq "--profile") { $profiles += $tok }
        $prev = $tok
    }
    Set-EnvVar "COMPOSE_PATH_SEPARATOR" ":"
    Set-EnvVar "COMPOSE_FILE" ($files -join ":")
    Set-EnvVar "COMPOSE_PROFILES" ($profiles -join ",")
}

# ── Build Compose profile args ─────────────────────────────
function Get-ComposeArgs {
    $args = @("-f", $ComposeFile)
    $exampleCompose = Get-EnvVar "OPENNVR_EXAMPLE_COMPOSE"
    $exampleProfile = Get-EnvVar "OPENNVR_EXAMPLE_PROFILE"
    # Both OPENNVR_EXAMPLE_* values are comma-separated lists (several apps
    # picked at install time); a single value is a list of one. Mirrors
    # compose_args in start.sh.
    $exampleComposeFiles = @($exampleCompose -split "," | Where-Object { $_ })
    foreach ($f in $exampleComposeFiles) {
        if (-not (Test-Path $f)) {
            if ($f -like "*camera-agent-lite*") {
                Write-Color "camera-agent-lite was removed - the camera-agent example (with OLLAMA_EXTERNAL_URL for host Ollama) replaces it." Yellow
                Write-Color "Fix: re-run scripts\install.ps1 reconfigure, or clear the OPENNVR_EXAMPLE* lines in .env." Yellow
            }
            throw "Configured example Compose file not found: $f"
        }
        $args += @("-f", $f)
    }
    if ($exampleCompose) {
        # External LLM runtime (.env OLLAMA_EXTERNAL_URL): overlay that skips
        # the bundled ollama container and points the agent at the operator's
        # endpoint — the GPU path on macOS/Windows, where the in-VM container
        # is CPU-only. Mirrors compose_args in start.sh.
        $externalLlm = Get-EnvVar "OLLAMA_EXTERNAL_URL"
        if ($externalLlm -and $exampleCompose -like "*camera-agent.yml*") {
            $args += @("-f", "docker-compose.camera-agent.external-llm.yml")
        }
    }
    foreach ($p in @($exampleProfile -split "," | Where-Object { $_ })) { $args += @("--profile", $p) }
    # Default-on apps: occupancy-counting + footage-search ride the always-on
    # Tier-0 stream and need no extra adapter, model, or GPU, so a stock
    # install runs them (profile default-apps in docker-compose.apps.yml).
    # Opt out with OPENNVR_DEFAULT_APPS=off in .env. Mirrors compose_args
    # in start.sh.
    $defaultApps = Get-EnvVar "OPENNVR_DEFAULT_APPS"
    if (@("off", "false", "0", "no") -notcontains "$defaultApps".ToLower()) {
        if ($exampleComposeFiles -notcontains "docker-compose.apps.yml") {
            $args += @("-f", "docker-compose.apps.yml")
        }
        $args += @("--profile", "default-apps")
    }
    # The camera agent depends on the captioner, which docker-compose.apps.yml
    # defines: the agent's file always brings the apps file. Mirrors
    # compose_args in start.sh.
    if (($exampleComposeFiles -contains "docker-compose.camera-agent.yml") -and ($args -notcontains "docker-compose.apps.yml")) {
        $args += @("-f", "docker-compose.apps.yml")
    }
    # Visit descriptions need the captioner running: when either flag is
    # true and no profile already starts it, enable `descriptions` (the
    # captioner and its registration job). Mirrors compose_args in start.sh.
    if ($args -contains "docker-compose.apps.yml") {
        $wantCaptions = ((Get-EnvVar "EVENTS_CAPTION_ENRICHMENT") -eq "true") -or ((Get-EnvVar "EVENTS_DESCRIPTOR_ENRICHMENT") -eq "true")
        $profiles = @($exampleProfile -split "," | Where-Object { $_ })
        foreach ($p in @("camera-agent", "camera-agent-chat", "enrichment", "descriptions")) { if ($profiles -contains $p) { $wantCaptions = $false } }
        if ($wantCaptions) { $args += @("--profile", "descriptions") }
        # Search by meaning: the embedders run whenever EVENTS_EMBED_ENRICHMENT
        # is true. Mirrors compose_args in start.sh.
        $wantEmbeddings = (Get-EnvVar "EVENTS_EMBED_ENRICHMENT") -eq "true"
        foreach ($p in @("embeddings", "enrichment")) { if ($profiles -contains $p) { $wantEmbeddings = $false } }
        if ($wantEmbeddings) { $args += @("--profile", "embeddings") }
        # Voice search: VOICE_SEARCH=on starts the speech adapter unless the
        # voice agent, which carries it, is picked. Mirrors compose_args.
        if (((Get-EnvVar "VOICE_SEARCH") -eq "on") -and -not ($profiles -contains "camera-agent") -and -not ($profiles -contains "voice")) {
            $args += @("--profile", "voice")
        }
    }
    # One-click app install/removal from the App Catalog (docs/APPS_INSTALL.md):
    # the app-installer overlay, the one container that holds the Docker
    # socket. APP_INSTALLER=on in .env is the installer's answer. The overlay
    # mounts the checkout at ${PWD}, a variable PowerShell does not export —
    # set it for Compose. Mirrors compose_args in start.sh.
    if ((Get-EnvVar "APP_INSTALLER") -eq "on") {
        if (Test-Path "docker-compose.installer.yml") {
            $env:PWD = (Get-Location).Path
            # Under Docker Desktop on Windows the daemon runs in a VM that
            # sees D:\x\open-nvr as /run/desktop/mnt/host/d/x/open-nvr. The
            # installer's own `docker compose` must work from THAT path for
            # the daemon to mount what it resolves (see the overlay).
            if (-not $IsLinux -and -not $IsMacOS -and $env:PWD -match '^([A-Za-z]):\\(.*)$') {
                $env:INSTALLER_REPO_PATH = "/run/desktop/mnt/host/" + $Matches[1].ToLower() + "/" + ($Matches[2] -replace '\\', '/')
            }
            $args += @("-f", "docker-compose.installer.yml", "--profile", "app-installer")
        } else {
            Write-Color "APP_INSTALLER=on but docker-compose.installer.yml is missing" Yellow
        }
    }
    # Built-in Let's Encrypt (docker-compose.yml `acme`): on by itself for a
    # site with a public DNS name, unless ACME_DISABLE says otherwise.
    # Mirrors compose_args in start.sh.
    if (-not [string]::IsNullOrWhiteSpace((Get-EnvVar "PUBLIC_HOSTNAME"))) {
        if (@("1", "true", "yes", "on") -notcontains "$(Get-EnvVar "ACME_DISABLE")".ToLower()) {
            $args += @("--profile", "acme")
        }
    }
    # Opt-in host-side debug ports for mediamtx. Off by default because
    # Docker's publishing is all-or-nothing per container — see the header
    # of docker-compose.debug-ports.yml and #298. Mirrors compose_args
    # in start.sh.
    $debugPorts = Get-EnvVar "OPENNVR_DEBUG_PORTS"
    if (@("1", "true", "on", "yes") -contains "$debugPorts".ToLower()) {
        $args += @("-f", "docker-compose.debug-ports.yml")
    }
    return $args
}

# ── Port conflict check ────────────────────────────────────
function Test-PortInUse {
    param([int]$Port)
    $listeners = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    return ($listeners | Where-Object { $_.Port -eq $Port }).Count -gt 0
}

# ── WebRTC ICE port selection ──────────────────────────────
# "Is anything listening on this port" is NOT the question that matters
# here. Windows WinNAT/Hyper-V reserves port ranges (see
# `netsh interface ipv4 show excludedportrange`) that are re-rolled at
# every boot; a port inside one is unbindable while appearing completely
# free to Test-PortInUse. Docker then fails to publish it — and because a
# single failed binding aborts EVERY port publication for that container,
# one reserved ICE port silently takes MediaMTX's entire port set down.
# The stack still reports healthy and only WebRTC dies, with WHEP sessions
# timing out as "deadline exceeded while waiting connection".
#
# So probe by actually binding, on BOTH protocols: the ranges are tracked
# separately per protocol, and we publish the ICE port as TCP and UDP.
# $Protocol must match what compose actually publishes: probing UDP for a
# TCP-only publication would reject a perfectly good port whose UDP twin
# happens to be reserved.
function Test-PortBindable {
    param([int]$Port, [ValidateSet('tcp','udp','both')][string]$Protocol = 'both')
    $tcp = $null
    $udp = $null
    try {
        if ($Protocol -ne 'udp') {
            # ExclusiveAddressUse defaults to true, which is what we want:
            # a shared bind would report success on a port already in use.
            $tcp = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Any, $Port)
            $tcp.Start()
        }
        if ($Protocol -ne 'tcp') {
            $udp = New-Object System.Net.Sockets.UdpClient($Port)
        }
        return $true
    } catch {
        return $false
    } finally {
        if ($tcp) { try { $tcp.Stop() } catch {} }
        if ($udp) { try { $udp.Close() } catch {} }
    }
}

# A port held by our OWN MediaMTX container is not a conflict — the stack is
# simply already running, and Docker releases the port when the container is
# recreated. Without this, re-running the launcher against a live stack would
# either refuse to start (explicit port) or silently drift to the next
# candidate and move the ICE port on every single restart.
function Test-PortOwnedByStack {
    param([int]$Port)
    try {
        $names = & docker ps --filter "publish=$Port" --format "{{.Names}}" 2>$null
        if (-not $names) { return $false }
        return [bool](@($names) -match '^opennvr_')
    } catch {
        # No docker on PATH / daemon down: fall back to "not ours".
        return $false
    }
}

function Test-PortHasListener {
    param([int]$Port)
    $props = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties()
    if ($props.GetActiveTcpListeners() | Where-Object { $_.Port -eq $Port }) { return $true }
    if ($props.GetActiveUdpListeners() | Where-Object { $_.Port -eq $Port }) { return $true }
    return $false
}

function Test-PortUsable {
    param([int]$Port, [ValidateSet('tcp','udp','both')][string]$Protocol = 'both', [int]$WaitSeconds = 6)
    if (Test-PortBindable -Port $Port -Protocol $Protocol) { return $true }
    if (Test-PortOwnedByStack -Port $Port) { return $true }

    # The bind failed. Which reason matters:
    #   nothing listening  -> the port is RESERVED (WinNAT). Waiting cannot
    #                         help, so answer immediately.
    #   something listening -> may be a container teardown still in flight.
    #                         Docker frees published ports asynchronously, so
    #                         `down` immediately followed by `up` races: the
    #                         container is already gone from `docker ps` (so
    #                         it is not "ours") while the proxy still holds
    #                         the socket. Without this wait, a routine
    #                         stop/start would hard-fail on an explicit port
    #                         or silently drift to the next candidate.
    if (-not (Test-PortHasListener -Port $Port)) { return $false }

    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 400
        if (Test-PortBindable -Port $Port -Protocol $Protocol) { return $true }
    }
    return $false
}

# Pre-flight every port the resolved compose config will publish.
#
# The ICE port probe only protects one port, but Docker's publishing is
# all-or-nothing per container: a single unbindable port aborts every
# publication for that service, so a reserved 8322 would take the
# carefully-chosen ICE port down with it. These ports are referenced in
# docs and dev config, so they are deliberately NOT auto-moved — the goal
# is to replace an opaque daemon error
#     "ports are not available: ... bind: An attempt was made to access a
#      socket in a way forbidden by its access permissions."
# with a message naming the port and telling the operator what to do.
#
# Reads the resolved config so overlays and profiles are included and this
# stays correct as compose changes. Any failure to read or parse it is
# non-fatal — a missing pre-flight must never block a working start.
function Invoke-PreflightPublishedPorts {
    param([string[]]$ComposeArgs)

    $json = & docker compose @ComposeArgs config --format json 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $json) { return $true }
    try { $cfg = ($json | Out-String | ConvertFrom-Json) } catch { return $true }
    if (-not $cfg.services) { return $true }

    $seen = @{}
    $blocked = @()
    foreach ($svc in $cfg.services.PSObject.Properties) {
        foreach ($p in @($svc.Value.ports)) {
            if (-not $p -or -not $p.published) { continue }
            $pub = "$($p.published)"
            # Ranges ("8888-8889") are not worth expanding here; compose
            # normalises our entries to single ports anyway.
            if ($pub -notmatch '^\d+$') { continue }
            $proto = if ($p.protocol) { "$($p.protocol)" } else { 'tcp' }
            $key = "$pub/$proto"
            if ($seen.ContainsKey($key)) { continue }
            $seen[$key] = $true
            if (-not (Test-PortUsable -Port ([int]$pub) -Protocol $proto)) { $blocked += $key }
        }
    }

    if ($blocked.Count -eq 0) { return $true }

    Write-Color "  These published ports cannot be bound on this host:" Red
    Write-Color "      $($blocked -join ', ')" Red
    Write-Color "    Docker publishing is all-or-nothing per container, so the" DarkGray
    Write-Color "    affected service would fail to publish ANY of its ports." DarkGray
    Write-Color "    A port can be unbindable while nothing is listening on it:" DarkGray
    Write-Color "    WinNAT reserves ranges that are re-rolled at every boot," DarkGray
    Write-Color "    loopback publications included. Inspect them with:" DarkGray
    Write-Color "      netsh interface ipv4 show excludedportrange protocol=tcp" DarkGray
    Write-Color "      netsh interface ipv4 show excludedportrange protocol=udp" DarkGray
    Write-Color "    Free the port, or reserve it permanently (admin):" DarkGray
    Write-Color "      netsh int ipv4 add excludedportrange protocol=tcp startport=<port> numberofports=1 store=persistent" DarkGray
    return $false
}

# Chooses the WebRTC ICE media port and exports WEBRTC_ICE_PORT for the
# compose interpolation in docker-compose.yml. Returns $false if no usable
# port could be found, so the caller can fail with a clear message instead
# of letting `docker compose up` die on an opaque daemon error.
function Set-WebRtcIcePort {
    # Fixed, ordered candidate list rather than a random free port: the set
    # of ports an operator may need to allow through a firewall has to stay
    # small and documentable. Spread far apart because the reserved ranges
    # are allocated as runs of contiguous 100-port blocks.
    $candidates = @(8189, 18189, 28189, 38189)
    $preferred = $candidates[0]

    # An explicit operator choice is never silently overridden — it is
    # usually mirrored by a firewall rule or router port-forward, so moving
    # off it would break remote viewing in a way that is very hard to trace.
    $explicit = $env:WEBRTC_ICE_PORT
    if ([string]::IsNullOrWhiteSpace($explicit)) { $explicit = Get-EnvVar "WEBRTC_ICE_PORT" }

    if (-not [string]::IsNullOrWhiteSpace($explicit)) {
        $port = 0
        if (-not [int]::TryParse($explicit.Trim(), [ref]$port) -or $port -lt 1024 -or $port -gt 65535) {
            Write-Color "  WEBRTC_ICE_PORT='$($explicit.Trim())' is not a valid port (1024-65535)." Red
            return $false
        }
        if (-not (Test-PortUsable -Port $port -Protocol both)) {
            Write-Color "  WEBRTC_ICE_PORT=$port cannot be bound on this host." Red
            Write-Color "    MediaMTX would fail to publish ALL of its ports, not just this one." DarkGray
            Write-Color "    Reserved ranges (a port inside one is unbindable even when idle):" DarkGray
            Write-Color "      netsh interface ipv4 show excludedportrange protocol=tcp" DarkGray
            Write-Color "      netsh interface ipv4 show excludedportrange protocol=udp" DarkGray
            Write-Color "    Either pick a free port, or reserve this one permanently (admin):" DarkGray
            Write-Color "      netsh int ipv4 add excludedportrange protocol=tcp startport=$port numberofports=1 store=persistent" DarkGray
            Write-Color "      netsh int ipv4 add excludedportrange protocol=udp startport=$port numberofports=1 store=persistent" DarkGray
            return $false
        }
        $env:WEBRTC_ICE_PORT = "$port"
        return $true
    }

    foreach ($port in $candidates) {
        if (-not (Test-PortUsable -Port $port -Protocol both)) { continue }
        $env:WEBRTC_ICE_PORT = "$port"
        if ($port -ne $preferred) {
            # Loud on purpose: a silently drifting port is how this turns
            # into an unexplainable firewall problem weeks later.
            Write-Color "  WebRTC ICE port $preferred is unavailable — using $port for this run." Yellow
            Write-Color "    Usually a WinNAT/Hyper-V reserved range, which is re-rolled at every boot:" DarkGray
            Write-Color "      netsh interface ipv4 show excludedportrange protocol=tcp" DarkGray
            Write-Color "    For a port that stays put across reboots, set WEBRTC_ICE_PORT in .env and" DarkGray
            Write-Color "    reserve it (admin): netsh int ipv4 add excludedportrange protocol=tcp startport=$port numberofports=1 store=persistent" DarkGray
        }
        return $true
    }

    Write-Color "  No usable WebRTC ICE port found (tried: $($candidates -join ', '))." Red
    Write-Color "    Set WEBRTC_ICE_PORT in .env to a port outside every reserved range:" DarkGray
    Write-Color "      netsh interface ipv4 show excludedportrange protocol=tcp" DarkGray
    return $false
}

# ── Pre-flight validation ──────────────────────────────────
function Invoke-Validate {
    $errors = 0; $warnings = 0

    Write-Color "  Running pre-flight checks..." Cyan
    Write-Color ""

    # 1. Docker — probe with the error-action policy relaxed so the daemon's
    # stderr (when it's down) doesn't surface as a NativeCommandError stack trace.
    $prevEAP = $ErrorActionPreference; $ErrorActionPreference = 'SilentlyContinue'
    docker info 2>$null | Out-Null; $dockerUp = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = $prevEAP
    if (-not $dockerUp) {
        Write-Color "  ✗ Docker is not running" Red
        Write-Color "      → Start Docker Desktop and retry."
        $errors++
    } else {
        Write-Color "  ✓ Docker is running" Green
    }

    # 2. Compose file
    if (-not (Test-Path $ComposeFile)) {
        Write-Color "  ✗ Compose file not found: $ComposeFile" Red
        $errors++
    } else {
        Write-Color "  ✓ Compose file: $ComposeFile" Green
    }

    # 3. .env
    if (-not (Test-Path ".env")) {
        Write-Color "  ✗ No .env file — run installer first: .\start.ps1 install" Red
        $errors++
    } else {
        Write-Color "  ✓ .env file found" Green

        # 4. Default secrets
        $insecureKeys = @()
        foreach ($key in @('SECRET_KEY','CREDENTIAL_ENCRYPTION_KEY','INTERNAL_API_KEY','MEDIAMTX_SECRET','POSTGRES_PASSWORD')) {
            $val = Get-EnvVar $key
            if ($val -match '^(dev_|insecure_|change_me|your_|changeme|placeholder|dummy)') {
                $insecureKeys += $key
            }
        }
        if ($insecureKeys.Count -gt 0) {
            Write-Color "  ⚠ Default dev secrets detected (not safe for production):" Yellow
            foreach ($k in $insecureKeys) { Write-Color "      - $k" Gray }
            Write-Color "      → Run: .\scripts\generate-secrets.ps1 -Write" Cyan
            $warnings++
        } else {
            Write-Color "  ✓ Secrets look non-default" Green
        }

        # 5. (password managed via first-time setup page — no check needed)

        # 6. Recordings path
        $recPath = Get-EnvVar "RECORDINGS_PATH"
        if ($recPath -and $recPath -ne "./recordings" -and $recPath -ne ".\recordings" -and (-not (Test-Path $recPath))) {
            Write-Color "  ⚠ RECORDINGS_PATH does not exist: $recPath" Yellow
            Write-Color "      → Docker will attempt to create it."
            $warnings++
        } elseif ($recPath) {
            Write-Color "  ✓ RECORDINGS_PATH: $recPath" Green
        }
    }

    # 7. Port conflicts
    $busyPorts = @(8000, 8554, 8888, 8889, 9997) | Where-Object { Test-PortInUse $_ }
    if ($busyPorts) {
        Write-Color "  ⚠ Ports already in use: $($busyPorts -join ', ')" Yellow
        Write-Color "      → Check: netstat -ano | findstr LISTENING"
        $warnings++
    } else {
        Write-Color "  ✓ Required ports appear free" Green
    }

    Write-Color ""
    if ($errors -gt 0) {
        Write-Color "  ✗ $errors error(s) — cannot start." Red
        return $false
    } elseif ($warnings -gt 0) {
        Write-Color "  ⚠ $warnings warning(s) — review above before production." Yellow
    } else {
        Write-Color "  ✓ All checks passed." Green
    }
    Write-Color ""
    return $true
}

# What the database says about first-time setup (#1092). Core arms a setup
# token while any user still has no password, so "healthy and no token in
# the log" alone proves nothing: a core that never set up its database is
# healthy with no token too. Returns complete, pending, no_admin, no_schema
# or unknown (same meanings as classify_setup_state in start.sh).
function Get-SetupStateFromDb {
    param([array]$ComposeArgs)
    $query = 'SELECT (SELECT count(*) FROM users WHERE is_superuser AND is_active AND password_set), (SELECT count(*) FROM users WHERE NOT password_set), (SELECT count(*) FROM users)'
    # The query goes in on stdin, and the sh -c argument holds no double
    # quotes: Windows PowerShell 5.1 mangles double quotes inside an argument
    # to a native program, so psql ran with a broken command line, printed
    # nothing, and every install read "Could not ask the database whether
    # first-time setup is done" (seen 2026-12-02 on a stack whose setup was
    # complete). The two variables never hold spaces.
    $sh = 'psql -X -q -tA -v ON_ERROR_STOP=1 -U $POSTGRES_USER -d $POSTGRES_DB'
    try {
        $out = ($query | & docker compose @ComposeArgs exec -T db sh -c $sh 2>&1 | Out-String)
        $rc = $LASTEXITCODE
    } catch {
        return 'unknown'
    }
    if ($rc -ne 0) {
        if ($out -match 'relation "users" does not exist') { return 'no_schema' }
        return 'unknown'
    }
    $parts = ($out -replace '\s', '') -split '\|'
    if ($parts.Count -ne 3 -or ($parts | Where-Object { $_ -notmatch '^[0-9]+$' })) { return 'unknown' }
    $ready = [int]$parts[0]; $pending = [int]$parts[1]; $total = [int]$parts[2]
    if ($pending -gt 0) { return 'pending' }
    if ($ready -gt 0) { return 'complete' }
    if ($total -eq 0) { return 'no_admin' }
    return 'unknown'
}

# ── Banner ─────────────────────────────────────────────────
function Show-FirstTimeSetupToken {
    param([array]$ComposeArgs)
    # V-001 / M0 C-1 UX: surface the setup-token banner so the operator
    # can copy it from the wizard's terminal instead of grepping logs.
    #
    # ISSUE-5 fix: the previous version polled docker logs for 30s
    # after `compose up -d --remove-orphans`. But `up -d` returns when containers are
    # *scheduled*, not when they're *healthy*. Post-ISSUE-3 the
    # yolov8-weights-init container takes ~3 min on x86 / ~10-15 min
    # on a Pi 5 to export the ONNX model before opennvr-core even
    # starts. A 30-second poll always lost that race on slow hardware
    # and fell through to a misleading "either the admin is already
    # activated or the server is still starting" message.
    #
    # New strategy: wait for opennvr-core's Docker healthcheck to pass
    # first (with progress feedback so the operator isn't staring at a
    # silent terminal for 15 min), THEN extract the banner from the
    # logs. Once healthy, the banner is unambiguously present — its
    # absence then means the admin is already activated, which we
    # report as such.
    $container = "opennvr_core"          # container_name from compose
    # $env:OPENNVR_SETUP_TOKEN_MAX_WAIT_S exists so a future smoke-test
    # harness can short-circuit the 20-minute production timeout with
    # something testable, e.g. $env:OPENNVR_SETUP_TOKEN_MAX_WAIT_S=10.
    $maxWaitSeconds = 1200               # 20 min — covers Pi 5 + YOLO export
    if ($env:OPENNVR_SETUP_TOKEN_MAX_WAIT_S) {
        $maxWaitSeconds = [int]$env:OPENNVR_SETUP_TOKEN_MAX_WAIT_S
    }
    $pollIntervalSeconds = 2
    $elapsed = 0
    $lastHealth = ""
    $lastMessageAt = 0
    $banner = ""

    Write-Color ""
    Write-Color "  Waiting for opennvr-core to be healthy before showing the" DarkGray
    Write-Color "  first-time setup token. Init containers can take 10-15 min" DarkGray
    Write-Color "  on a Pi 5 the first time (YOLOv8 .pt -> ONNX export)." DarkGray

    while ($elapsed -lt $maxWaitSeconds) {
        # docker inspect returns empty if the container hasn't been
        # created yet (yolov8-weights-init still running). Treat that
        # as "waiting".
        $health = ""
        try {
            $health = (& docker inspect `
                --format='{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' `
                $container 2>$null).Trim()
        } catch {
            $health = "absent"
        }
        if (-not $health) { $health = "absent" }

        switch ($health) {
            "healthy" {
                Write-Color "  [OK] opennvr-core is healthy" Green
                break
            }
            "unhealthy" {
                Write-Color ""
                Write-Color "  opennvr-core reported unhealthy. Inspect:" Yellow
                Write-Color ("      docker compose " + ($ComposeArgs -join ' ') + " logs --tail 100 opennvr-core") DarkGray
                Write-Color ""
                $script:CoreReady = $false
                return
            }
            "none" {
                # Container running, no healthcheck defined (custom
                # image stripped it). No signal to wait on — fall
                # through to banner extraction immediately. The token
                # banner is printed early in lifespan, so if the
                # container exists it's almost certainly in the logs.
                Write-Color "  opennvr-core has no healthcheck; checking logs now" DarkGray
                break
            }
            default {
                # absent / starting — periodic progress message
                if (($health -ne $lastHealth) -or `
                    (($elapsed - $lastMessageAt) -ge 15)) {
                    if ($health -eq "absent") {
                        Write-Color ("  [${elapsed}s] opennvr-core not yet created (init containers running)...") DarkGray
                    } else {
                        Write-Color ("  [${elapsed}s] opennvr-core booting...") DarkGray
                    }
                    $lastMessageAt = $elapsed
                }
            }
        }
        if ($health -eq "healthy" -or $health -eq "none") { break }
        $lastHealth = $health
        Start-Sleep -Seconds $pollIntervalSeconds
        $elapsed += $pollIntervalSeconds
    }

    if ($elapsed -ge $maxWaitSeconds) {
        Write-Color ""
        Write-Color ("  Timed out after " + $maxWaitSeconds + "s waiting for opennvr-core") Yellow
        Write-Color "  to become healthy. Check init container progress:" Yellow
        Write-Color ("      docker compose " + ($ComposeArgs -join ' ') + " ps") DarkGray
        Write-Color ("      docker compose " + ($ComposeArgs -join ' ') + " logs --tail 100 opennvr-core") DarkGray
        Write-Color "  Once healthy, retrieve the token manually:" DarkGray
        Write-Color ("      docker compose " + ($ComposeArgs -join ' ') + " logs opennvr-core | Select-String 'first-time setup token' -Context 0,6") DarkGray
        Write-Color ""
        $script:CoreReady = $false
        return
    }

    # Healthy — the lifespan hook prints the banner very early in
    # boot, so it's definitely in the logs by now. --tail 5000 scoops
    # the early-boot region without a brittle --since time window.
    #
    # Iterating in reverse and taking the FIRST hit gives us the most
    # recent banner. If opennvr-core crash-looped during boot,
    # ``maybe_arm`` runs once per restart and prints a fresh banner
    # with a new token each time; earlier banners are stale (their
    # in-memory tokens died with the container) and would mislead the
    # operator into copy-pasting an invalidated value.
    try {
        $raw = & docker compose @ComposeArgs logs `
            --no-color --no-log-prefix --tail 5000 opennvr-core 2>$null
        if ($raw) {
            $lines = $raw -split "
"
            for ($i = $lines.Length - 1; $i -ge 0; $i--) {
                if ($lines[$i] -match "first-time setup token") {
                    $end = [Math]::Min($i + 6, $lines.Length - 1)
                    $banner = ($lines[$i..$end] -join "
")
                    break
                }
            }
        }
    } catch {
        # ignore — fall through to the "already activated" path
    }

    Write-Color ""
    # The code alone (core's banner prints it on its own line between two
    # dashed lines); it is shown at the end, next to the address.
    if ($banner) {
        foreach ($l in ($banner -split "`r?`n")) {
            # A letter or digit in it: not the dashed lines around the code.
            # (Captured first: a second -match would overwrite $Matches.)
            if ($l -match '^\s*([A-Za-z0-9_-]{20,})\s*$') {
                $candidate = $Matches[1]
                if ($candidate -match '[A-Za-z0-9]') { $script:SetupCode = $candidate; break }
            }
        }
    }
    if ($script:SetupCode) {
        Write-Color "  [OK] First-time setup code ready (shown at the end)." Green
    } elseif ($banner) {
        # A banner whose code could not be picked out: show it as it is.
        Write-Color ""
        foreach ($line in ($banner -split "
")) { Write-Color ("  " + $line) White }
        Write-Color ""
    } else {
        # Healthy and no banner. That is what an install whose setup is
        # done looks like, but also one whose core never set up its
        # database (#1092): ask the database which it is.
        $adminUser = "admin"
        try { $got = Get-EnvVar "DEFAULT_ADMIN_USERNAME"; if (-not [string]::IsNullOrWhiteSpace($got)) { $adminUser = $got } } catch { }
        $state = Get-SetupStateFromDb -ComposeArgs $ComposeArgs
        # The web UI is nginx's HTTPS; core's own port is plain HTTP.
        $url = "https://localhost/"
        switch ($state) {
            'complete' {
                Write-Color "  First-time setup is already complete." Green
                Write-Color ("  Log in at " + $url + " as " + $adminUser + ".") DarkGray
                Write-Color "  (To re-arm the setup token, wipe the database volume and restart.)" DarkGray
            }
            'pending' {
                Write-Color "  First-time setup is not done, and core's log no longer shows its token." Yellow
                Write-Color "  Run .\start.ps1 restart: core prints a fresh one." DarkGray
            }
            { $_ -in @('no_schema', 'no_admin') } {
                if ($state -eq 'no_schema') {
                    Write-Color "  opennvr-core is running but has not set up its database (it has no tables)," Yellow
                } else {
                    Write-Color "  opennvr-core is running but its database has no administrator yet," Yellow
                }
                Write-Color "  so there is no setup token and nobody can log in. See why:" Yellow
                Write-Color "      docker compose logs opennvr-core | Select-String -Pattern 'database|error' | Select-Object -Last 20" DarkGray
                Write-Color "  Then run .\start.ps1 restart: core sets the database up and prints the token." DarkGray
            }
            default {
                Write-Color "  Could not ask the database whether first-time setup is done." Yellow
                Write-Color ("  If you have set an admin password, log in at " + $url + " as " + $adminUser + ".") DarkGray
                Write-Color "  Otherwise run .\start.ps1 restart for a fresh setup token." DarkGray
            }
        }
        Write-Color ""
    }
}

function Show-Banner {
    Write-Color ""
    Write-Color "  ╔══════════════════════════════════════════════╗" Cyan
    Write-Color "  ║           OpenNVR - Smart Launcher           ║" Cyan
    Write-Color "  ╚══════════════════════════════════════════════╝" Cyan
    Write-Color ""
    Write-Color "  OS detected   : $OsLabel"     Green
    Write-Color "  Compose file  : $ComposeFile" Green
    Write-Color "  Command       : $Command"      Green
    Write-Color ""
}

# The last lines of up/build: where to open OpenNVR and, on a first start,
# the setup code next to it, in plain words (not core's API banner).
function Show-RunningInfo {
    $ip = $env:OPENNVR_HOST_IP
    if ([string]::IsNullOrWhiteSpace($ip)) { $ip = Get-EnvVar "OPENNVR_HOST_IP" }
    Write-Color ""
    Write-Host "    Open        " -NoNewline
    if (-not [string]::IsNullOrWhiteSpace($ip)) {
        Write-Host "https://$ip/" -NoNewline -ForegroundColor Cyan
        Write-Host "      (on this machine: https://localhost/)" -ForegroundColor DarkGray
    } else {
        Write-Host "https://localhost/" -NoNewline -ForegroundColor Cyan
        Write-Host "      (from another device: https://<this machine's address>/)" -ForegroundColor DarkGray
    }
    if ($script:SetupCode) {
        Write-Host "    Setup code  " -NoNewline
        Write-Host $script:SetupCode -ForegroundColor White
    }
    # An active agent example has its own page (sign in with your OpenNVR account).
    $exProfile = Get-EnvVar "OPENNVR_EXAMPLE_PROFILE"
    $example = Get-EnvVar "OPENNVR_EXAMPLE"
    if ($exProfile -in @('camera-agent', 'camera-agent-chat') -or $example -eq 'camera-agent') {
        $agentHost = if ([string]::IsNullOrWhiteSpace($ip)) { 'localhost' } else { $ip }
        Write-Color "    Camera Agent https://${agentHost}:9100/demo  (ask your cameras, by voice or chat)" Cyan
    }
    if ($script:SetupCode) {
        Write-Color ""
        Write-Color "    Paste the code on the first page to create your admin account; it works once."
        Write-Color "    The browser warns about the certificate the first time: click Advanced, then Accept the risk." DarkGray
        Write-Color "    Code refused? Run .\start.ps1 restart for a new one." DarkGray
    }
}

# -- The verdict: one honest line at the end of up/build -----------------
# Installation review (2026-12-02), P0-6: "OpenNVR is running!" was printed
# before core was healthy, and a container stuck in a crash loop was never
# mentioned. The last thing said is now the verdict: running only when core
# is healthy, with every container that is not well named.
# Lines of "name|status|health|exit code|restart count" (docker inspect).
function Get-StackProblemsFrom([string[]]$Lines) {
    $out = @()
    foreach ($line in $Lines) {
        if (-not $line) { continue }
        $f = $line.Trim().Split('|')
        if ($f.Count -lt 5) { continue }
        $name = $f[0].TrimStart('/'); $status = $f[1]; $health = $f[2]
        $code = $f[3]; $restarts = 0; [int]::TryParse($f[4], [ref]$restarts) | Out-Null
        switch ($status) {
            'restarting' { $out += "${name}: keeps crashing and restarting ($restarts restarts so far)" }
            'dead'       { $out += "${name}: dead" }
            'created'    { $out += "${name}: created but never started" }
            'exited'     { if ($code -ne '0') { $out += "${name}: stopped with an error (exit $code)" } }
            'running' {
                if ($health -eq 'unhealthy') { $out += "${name}: running but unhealthy" }
                elseif ($restarts -ge 3) { $out += "${name}: running, but has restarted $restarts times" }
            }
        }
    }
    return ,$out
}

function Get-StackProblems([array]$ComposeArgs) {
    # This run's services only: `ps -a` alone also lists the project's
    # containers this compose set no longer has, with their old exit codes.
    $services = @(& docker compose @ComposeArgs config --services 2>$null | Where-Object { $_ })
    $ids = @(& docker compose @ComposeArgs ps -aq @services 2>$null | Where-Object { $_ })
    if ($ids.Count -eq 0) { return ,@() }
    $lines = & docker inspect --format '{{.Name}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}|{{.State.ExitCode}}|{{.RestartCount}}' @ids 2>$null
    return ,(Get-StackProblemsFrom @($lines))
}

# Returns $false when opennvr-core did not become healthy.
function Show-Verdict([array]$ComposeArgs) {
    $problems = Get-StackProblems -ComposeArgs $ComposeArgs
    Write-Color ""
    if ($script:CoreReady -and $problems.Count -eq 0) {
        Write-Color "  ✓ OpenNVR is running." Green
        Show-RunningInfo
        return $true
    }
    if ($script:CoreReady) {
        Write-Color "  ⚠ OpenNVR is running, but not everything is well:" Yellow
    } else {
        Write-Color "  X OpenNVR is not ready: opennvr-core did not become healthy." Red
    }
    if ($problems.Count -gt 0) {
        foreach ($p in $problems) { Write-Color "      $p" }
        Write-Color "  See why: docker logs --tail 50 <name>" DarkGray
    }
    if ($script:CoreReady) { Show-RunningInfo; return $true }
    Write-Color "  Fix what the lines above point to, then run .\start.ps1 up again." DarkGray
    return $false
}

# Where to find other OpenNVR users. Printed last by `up` and `build` so it is
# the final thing on screen; `up` runs on every restart and update too, so keep
# it to these few lines. Static links only - nothing here contacts the network.
function Show-CommunityLinks {
    Write-Color ""
    Write-Color "  Community & help" Cyan
    Write-Color "  Discord        → https://opennvr.org/discord" Cyan
    Write-Color "  Discussions    → https://github.com/open-nvr/open-nvr/discussions" Cyan
    Write-Color "  Report a bug   → https://github.com/open-nvr/open-nvr/issues" Cyan
    Write-Color "  Release notices → https://opennvr.org/notify/  (one short mail per release, if you want it)" Cyan
    Write-Color "  Like OpenNVR? A star on GitHub helps others find it." DarkGray
    Write-Color ""
}

# ── Host LAN IP detection (OPENNVR_HOST_IP) ────────────────
# The core container runs on a Docker bridge and can't see the host's LAN, so
# ONVIF discovery (and the TLS cert SAN) needs the host's LAN IP passed in.
# Mirrors start.sh's route-aware detect_lan_ip: default-route NIC first, VPN
# tunnels skipped, and an operator-set OPENNVR_HOST_IP (.env or process env)
# always wins.
function Test-VpnAddress {
    param([string]$InterfaceAlias, [string]$Ip)
    if ($InterfaceAlias -match 'Tailscale|WireGuard|OpenVPN|ZeroTier|Nebula|TAP|Fortinet|FortiClient') { return $true }
    # CGNAT 100.64.0.0/10 — Tailscale-style overlay addresses.
    $parts = $Ip -split '\.'
    if ($parts.Count -eq 4 -and [int]$parts[0] -eq 100 -and [int]$parts[1] -ge 64 -and [int]$parts[1] -le 127) { return $true }
    return $false
}

function Test-PrivateIPv4 {
    param([string]$Ip)
    $parts = $Ip -split '\.'
    if ($parts.Count -ne 4) { return $false }
    $a = [int]$parts[0]; $b = [int]$parts[1]
    if ($a -eq 10) { return $true }
    if ($a -eq 172 -and $b -ge 16 -and $b -le 31) { return $true }
    if ($a -eq 192 -and $b -eq 168) { return $true }
    return $false
}

# Every private IPv4 on a physical, connected, non-VPN adapter — default-route
# NIC's address first. Physical-only skips Hyper-V/WSL vEthernet switches and
# WiFi-Direct pseudo-adapters, whose host-side IPs are never a camera LAN.
function Get-LanIPs {
    $found = New-Object System.Collections.Generic.List[string]
    try {
        $physUp = @(Get-NetAdapter -Physical -ErrorAction Stop | Where-Object { $_.Status -eq 'Up' })
        $defaultIfIndexes = @(
            try {
                Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction Stop |
                    Sort-Object -Property RouteMetric, InterfaceMetric |
                    Select-Object -ExpandProperty InterfaceIndex
            } catch { @() }
        )
        # Default-route adapter first, then the rest (e.g. a second NIC on a
        # dedicated camera network).
        $ordered = @($physUp | Where-Object { $defaultIfIndexes -contains $_.ifIndex }) +
                   @($physUp | Where-Object { $defaultIfIndexes -notcontains $_.ifIndex })
        foreach ($ad in $ordered) {
            $addrs = try { Get-NetIPAddress -InterfaceIndex $ad.ifIndex -AddressFamily IPv4 -ErrorAction Stop } catch { @() }
            foreach ($a in $addrs) {
                $ip = $a.IPAddress
                if ($ip -like '127.*' -or $ip -like '169.254.*') { continue }
                if (Test-VpnAddress $ad.InterfaceAlias $ip) { continue }
                if ((Test-PrivateIPv4 $ip) -and -not $found.Contains($ip)) { $found.Add($ip) }
            }
        }
    } catch {}
    if ($found.Count -eq 0) {
        try {
            # Fallback: any private IPv4 on a non-VPN interface.
            foreach ($a in (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop)) {
                $ip = $a.IPAddress
                if ($ip -like '127.*' -or $ip -like '169.254.*') { continue }
                if (Test-VpnAddress $a.InterfaceAlias $ip) { continue }
                if ((Test-PrivateIPv4 $ip) -and -not $found.Contains($ip)) { $found.Add($ip) }
            }
        } catch {}
    }
    # Callers MUST wrap this in @(): PowerShell unrolls the returned list, so
    # on a single-IP host the caller otherwise gets a bare [string] and
    # $lanIps[0] is the character "1" of "192.168.1.5".
    return $found
}

function Set-HostIpEnv {
    # The host's OS for core (docker-compose.yml OPENNVR_HOST_OS): Add Camera
    # → Webcam then names the right install command for THIS machine (#904).
    # $IsMacOS/$IsLinux exist only in PowerShell 7; on 5.1 they are $null.
    if ([string]::IsNullOrWhiteSpace((Get-EnvVar "OPENNVR_HOST_OS"))) {
        $env:OPENNVR_HOST_OS = if ($IsMacOS) { 'darwin' } elseif ($IsLinux) { 'linux' } else { 'windows' }
    }
    $hostIpSet = -not [string]::IsNullOrWhiteSpace($env:OPENNVR_HOST_IP) -or
                 -not [string]::IsNullOrWhiteSpace((Get-EnvVar "OPENNVR_HOST_IP"))
    $lanIpsSet = -not [string]::IsNullOrWhiteSpace($env:OPENNVR_LAN_IPS) -or
                 -not [string]::IsNullOrWhiteSpace((Get-EnvVar "OPENNVR_LAN_IPS"))
    $webrtcHostsSet = -not [string]::IsNullOrWhiteSpace($env:MEDIAMTX_WEBRTC_HOSTS) -or
                      -not [string]::IsNullOrWhiteSpace((Get-EnvVar "MEDIAMTX_WEBRTC_HOSTS"))
    if ($hostIpSet -and $lanIpsSet -and $webrtcHostsSet) { return }
    # @() so a single detected IP stays an array (see Get-LanIPs).
    $lanIps = @(Get-LanIPs)
    if ($lanIps.Count -eq 0) { return }
    # Process env feeds compose ${VAR:-} interpolation; operator .env wins.
    if (-not $hostIpSet) {
        # Single IP only — this one also lands in TLS cert SANs.
        $env:OPENNVR_HOST_IP = $lanIps[0]
        Write-Color "  Detected host LAN IP: $($lanIps[0]) (TLS cert SAN + camera discovery)" DarkGray
    }
    if (-not $lanIpsSet -and $lanIps.Count -gt 1) {
        $env:OPENNVR_LAN_IPS = ($lanIps -join ',')
        Write-Color "  Additional LAN NIC IP(s): $(($lanIps | Select-Object -Skip 1) -join ', ') (camera discovery scans these subnets too)" DarkGray
    }
    # The addresses MediaMTX advertises to browsers as WebRTC ICE host
    # candidates (MTX_WEBRTCADDITIONALHOSTS). MediaMTX no longer advertises
    # its own interfaces (mediamtx.docker.yml), so without this a LAN
    # browser gets no reachable candidate. Mirrors configure_nginx_bind_host
    # in start.sh; core re-pushes the list at runtime on every MediaMTX start.
    if (-not $webrtcHostsSet) {
        $env:MEDIAMTX_WEBRTC_HOSTS = ($lanIps -join ',')
        Write-Color "  WebRTC ICE host(s): $($lanIps -join ', ')" DarkGray
    }
}

# ── Host LAN IP hint file (./data/net-hints/host-ips) ──────
# The OPENNVR_HOST_IP/OPENNVR_LAN_IPS env vars are frozen into the core
# container at creation, so they go stale when the host moves to another
# subnet. This file is bind-mounted read-only into the container (see
# docker-compose.yml) and rewritten on every launcher run; the server's
# detect_local_subnets() reads it first, so ONVIF discovery follows the
# host's *current* networks without a container recreate.
function Write-NetHints {
    $hints = New-Object System.Collections.Generic.List[string]
    foreach ($candidate in @(
        $env:OPENNVR_HOST_IP, (Get-EnvVar "OPENNVR_HOST_IP"),
        $env:OPENNVR_LAN_IPS, (Get-EnvVar "OPENNVR_LAN_IPS"))) {
        if ([string]::IsNullOrWhiteSpace($candidate)) { continue }
        foreach ($token in ($candidate -split '[,\s]+')) {
            if ($token -and -not $hints.Contains($token)) { $hints.Add($token) }
        }
    }
    $file = Join-Path "data\net-hints" "host-ips"
    try {
        if ($hints.Count -gt 0) {
            New-Item -ItemType Directory -Force "data\net-hints" | Out-Null
            # ASCII avoids a BOM the container-side parser would choke on.
            Set-Content -Path $file -Value ($hints -join ' ') -Encoding Ascii
        } elseif (Test-Path $file) {
            Remove-Item -Force $file -Confirm:$false
        }
    } catch {}
    Write-AdvertiseHints $hints
}

# The addresses a viewer's browser may reach this server on, VPN tunnels
# included (WireGuard, Tailscale, FortiClient), written to
# ./data/net-hints/advertise-ips. Core advertises them as WebRTC ICE host
# candidates (webrtc_ice_host_service.py) and re-reads the file every
# minute. host-ips stays VPN-free: ONVIF discovery scans it as camera LANs.
# With nginx bound to one address (dual-NIC), only that address.
function Get-VpnIPs {
    $found = New-Object System.Collections.Generic.List[string]
    try {
        foreach ($a in (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop)) {
            $ip = $a.IPAddress
            if ($ip -like '127.*' -or $ip -like '169.254.*') { continue }
            if (-not (Test-VpnAddress $a.InterfaceAlias $ip)) { continue }
            $ad = try { Get-NetAdapter -InterfaceIndex $a.InterfaceIndex -ErrorAction Stop } catch { $null }
            if ($ad -and $ad.Status -ne 'Up') { continue }
            if (-not $found.Contains($ip)) { $found.Add($ip) }
        }
    } catch {}
    return $found
}

function Write-AdvertiseHints {
    param($LanHints)
    $adv = New-Object System.Collections.Generic.List[string]
    $bindHost = $env:NGINX_BIND_HOST
    if ([string]::IsNullOrWhiteSpace($bindHost)) { $bindHost = Get-EnvVar "NGINX_BIND_HOST" }
    if (-not [string]::IsNullOrWhiteSpace($bindHost) -and $bindHost -ne '0.0.0.0') {
        $adv.Add($bindHost.Trim())
    } else {
        foreach ($ip in @($LanHints) + @(Get-LanIPs) + @(Get-VpnIPs)) {
            if ($ip -and -not $adv.Contains($ip)) { $adv.Add($ip) }
        }
    }
    $file = Join-Path "data\net-hints" "advertise-ips"
    try {
        if ($adv.Count -gt 0) {
            New-Item -ItemType Directory -Force "data\net-hints" | Out-Null
            # ASCII avoids a BOM the container-side parser would choke on.
            Set-Content -Path $file -Value ($adv -join ' ') -Encoding Ascii
        } elseif (Test-Path $file) {
            Remove-Item -Force $file -Confirm:$false
        }
    } catch {}
}

# ── Front door reachability ────────────────────────────────
# nginx's own healthcheck runs INSIDE its container, so it stays "healthy"
# while the host cannot reach it at all. Docker Desktop's port forwarder
# for a container can go stale (seen after a Docker backend hiccup, across
# a stop/start): it still accepts on :443, then drops the connection before
# nginx ever sees it. Every page fails, nothing reaches any log, and it
# looks like nginx holding a stale address for opennvr-core - it is not;
# nginx re-resolves upstreams per request. Restarting nginx makes Docker
# rebuild the forward, so probe from the host the way a browser would and
# do that restart here instead of leaving the operator to find it.
function Test-EdgeHttps([string]$Url) {
    $code = (& curl.exe -sk -o NUL -w "%{http_code}" --max-time 5 $Url 2>$null)
    return ($code -eq "200")
}

function Test-EdgeReachable {
    $container = "opennvr_nginx"            # container_name from compose
    if (-not (Get-Command curl.exe -ErrorAction SilentlyContinue)) { return }
    $state = ""
    try { $state = (& docker inspect --format '{{.State.Status}}' $container 2>$null).Trim() } catch { }
    # Not running = opennvr-core never got healthy (nginx waits on it), which
    # Show-FirstTimeSetupToken has already reported. Nothing to probe.
    if ($state -ne "running") { return }

    $port = $env:NGINX_HOST_HTTPS_PORT
    if ([string]::IsNullOrWhiteSpace($port)) { $port = Get-EnvVar "NGINX_HOST_HTTPS_PORT" }
    if ([string]::IsNullOrWhiteSpace($port)) { $port = "443" }
    $bindHost = $env:NGINX_BIND_HOST
    if ([string]::IsNullOrWhiteSpace($bindHost)) { $bindHost = Get-EnvVar "NGINX_BIND_HOST" }
    if ([string]::IsNullOrWhiteSpace($bindHost) -or $bindHost -eq "0.0.0.0") { $bindHost = "127.0.0.1" }
    $url = "https://${bindHost}:${port}/healthz"

    # A few tries: nginx may have been started a moment ago.
    for ($i = 0; $i -lt 5; $i++) {
        if (Test-EdgeHttps $url) { return }
        Start-Sleep -Seconds 2
    }

    # Unreachable from here. Is nginx itself answering, inside Docker?
    & docker exec $container wget -q -O - --no-check-certificate https://localhost/healthz *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Color "  nginx is running but not answering its own health check. Inspect:" Yellow
        Write-Color "      docker logs --tail 50 $container" DarkGray
        return
    }

    Write-Color "  nginx is healthy but $url is unreachable from this host -" Yellow
    Write-Color "  Docker's port forward to it went stale. Restarting nginx ..." Yellow
    & docker restart $container *> $null
    for ($i = 0; $i -lt 10; $i++) {
        Start-Sleep -Seconds 2
        if (Test-EdgeHttps $url) {
            Write-Color "  [OK] Web UI reachable again at https://${bindHost}:${port}/" Green
            return
        }
    }
    Write-Color "  The Web UI is still unreachable from this host after restarting nginx." Red
    Write-Color "  Restart Docker Desktop, then run .\start.ps1 up again." DarkGray
}

# ── Raw start / build (no front-door prompt) ───────────────
# These assume .env exists — the smart Invoke-Start and the installer
# guarantee that before calling them. Kept separate so the installer can call
# `start.ps1 up` without re-triggering the front door (which would loop).
# Did the interactive installer stop before its last question (#1098)? It
# writes SETUP_STATE=in_progress when it opens .env and done at the end; an
# older .env has no SETUP_STATE and counts as done.
function Test-SetupUnfinished {
    return ((Get-EnvVar "SETUP_STATE") -eq "in_progress")
}

function Show-SetupUnfinishedWarning {
    Write-Color "  ⚠ Setup did not finish: the installer stopped before its last question," Yellow
    Write-Color "    so the settings it never asked about kept their defaults (one-click apps," Yellow
    Write-Color "    the host agent, the update runner, ...). Finish it: .\start.ps1" Yellow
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

# -- Missing images, downloaded before up --------------------------------
# Installation review (2026-12-02), P0-11: the overlays' images were pulled
# inside `up`, with no step of their own. The resolved set's missing images
# are downloaded first; `--policy missing` contacts no registry when every
# image is present. Services built from this folder are left to `up`.
function Invoke-PullMissingImages([array]$ComposeArgs) {
    $help = (& docker compose pull --help 2>$null) -join "`n"
    if ($help -notmatch '--policy') { return }
    Invoke-WithRetry 'Downloading the images' { docker compose @ComposeArgs pull --ignore-buildable --policy missing }
    if ($LASTEXITCODE -ne 0) { $rc = $LASTEXITCODE; Show-FailureReport 'Downloading the images' $rc; exit $rc }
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

# nginx copies its site config in when its container starts
# (nginx/15-opennvr-layout.sh). `compose up` leaves a running nginx alone
# when its image and mounts are unchanged, which is every update: a new
# nginx/opennvr.conf from a release or a `git pull` was never loaded until
# something restarted the container. Render it again in place and reload.
# If the new config fails `nginx -t`, nothing is reloaded and the running
# nginx keeps serving what it had. Never fatal: a running site stays up.
function Update-NginxConfig([string[]]$ComposeArgs) {
    $cid = @(docker compose @ComposeArgs ps -q nginx 2>$null) | Select-Object -First 1
    if (-not $cid) { return }
    if ((docker inspect -f '{{.State.Running}}' $cid 2>$null) -ne "true") { return }
    docker exec $cid sh /opt/opennvr-nginx/15-opennvr-layout.sh *> $null
    docker exec $cid nginx -t *> $null
    if ($LASTEXITCODE -eq 0) {
        docker exec $cid nginx -s reload *> $null
        if ($LASTEXITCODE -eq 0) { return }
    }
    Write-Color "  ! nginx did not take the new config (nginx -t or reload failed); it keeps the one it had." Yellow
    Write-Color "    docker compose restart nginx shows why." Gray
}

function Invoke-Up {
    if (-not (Test-Path ".env")) {
        Write-Color "  No .env found. Run .\start.ps1 (no arguments) to set up." Red
        exit 1
    }
    Show-Banner
    # Starting a half-configured install is allowed (the updater, scripts),
    # but never silently (#1098).
    if (Test-SetupUnfinished) { Show-SetupUnfinishedWarning; Write-Color "" }
    if (-not (Invoke-Validate)) { exit 1 }
    Set-HostIpEnv
    if (-not (Set-WebRtcIcePort)) { exit 1 }
    Write-NetHints
    $ca = Get-ComposeArgs
    Save-ComposeSet $ca
    if (-not (Invoke-PreflightPublishedPorts -ComposeArgs $ca)) { exit 1 }
    Write-Color "  Starting all services ..." Green
    # The updater (scripts\update-host.ps1) runs `up` with KEEP_ORPHANS=1
    # (containers from overlays this run was not told about are not
    # removed) and UP_BUILD=1 (images the release builds are rebuilt).
    # The updater's hand-off folders, bind-mounted into core.
    New-Item -ItemType Directory -Force "data\updates", "data\update-requests" | Out-Null
    Invoke-PullMissingImages -ComposeArgs $ca
    $upFlags = @()
    if ($env:KEEP_ORPHANS -ne "1") { $upFlags += "--remove-orphans" }
    if ($env:UP_BUILD -eq "1") { $upFlags += "--build" }
    Invoke-WithRetry 'Starting OpenNVR' { docker compose @ca up -d @upFlags }
    if ($LASTEXITCODE -ne 0) { $rc = $LASTEXITCODE; Show-FailureReport 'Starting OpenNVR' $rc; exit $rc }
    Update-NginxConfig -ComposeArgs $ca
    $script:CoreReady = $true
    Show-FirstTimeSetupToken -ComposeArgs $ca
    if ($script:CoreReady) { Test-EdgeReachable }
    # An installed host agent follows the core it talks to (scripts\host-agent.ps1).
    . (Join-Path $PSScriptRoot "scripts\host-agent.ps1")
    Update-HostAgent
    # The runner behind OpenNVR Updates in the app (scripts\update-host.ps1).
    . (Join-Path $PSScriptRoot "scripts\update-host.ps1")
    Update-UpdateRunner
    $ok = Show-Verdict -ComposeArgs $ca
    Show-CommunityLinks
    if (-not $ok) { exit 1 }
}

function Invoke-Build {
    if (-not (Test-Path ".env")) {
        Write-Color "  No .env found. Run .\start.ps1 (no arguments) to set up." Red
        exit 1
    }
    Show-Banner
    if (-not (Invoke-Validate)) { exit 1 }
    Set-HostIpEnv
    if (-not (Set-WebRtcIcePort)) { exit 1 }
    Write-NetHints
    $ca = Get-ComposeArgs
    Save-ComposeSet $ca
    if (-not (Invoke-PreflightPublishedPorts -ComposeArgs $ca)) { exit 1 }
    Write-Color "  Building images and starting all services ..." Green
    Invoke-PullMissingImages -ComposeArgs $ca
    Invoke-WithRetry 'Building images' { docker compose @ca build }
    Invoke-WithRetry 'Starting OpenNVR' { docker compose @ca up -d --remove-orphans }
    Update-NginxConfig -ComposeArgs $ca
    $script:CoreReady = $true
    Show-FirstTimeSetupToken -ComposeArgs $ca
    if ($script:CoreReady) { Test-EdgeReachable }
    $ok = Show-Verdict -ComposeArgs $ca
    Show-CommunityLinks
    if (-not $ok) { exit 1 }
}

# ── Smart front door (bare .\start.ps1) ────────────────────
# No .env yet          → run the installer (creates/configures .env, builds, starts).
# .env exists + console → ask start-as-is vs reconfigure.
# .env exists, no TTY   → just start (CI / piped input: never block).
function Invoke-Start {
    $installer = Join-Path $PSScriptRoot "scripts\install.ps1"
    if (-not (Test-Path ".env")) {
        Write-Color "  First run — launching the OpenNVR installer ..." Green
        & $installer
        exit $LASTEXITCODE
    }
    $interactive = [Environment]::UserInteractive -and -not [Console]::IsInputRedirected
    if ($interactive -and (Test-SetupUnfinished)) {
        # The installer stopped part-way (#1098): continue it. On an existing
        # .env it asks every question again with the answers so far as
        # defaults, then starts OpenNVR. No menu: every question takes Enter,
        # and `.\start.ps1 up` (the updater, scripts) still starts as is.
        Write-Color ""
        Write-Color "  Setup was not finished last time. Continuing it: the questions you" Yellow
        Write-Color "  already answered show your answers; press Enter to keep each one." Yellow
        Write-Color ""
        & $installer; exit $LASTEXITCODE
    }
    if ($interactive) {
        Write-Color ""
        Write-Color "  An existing OpenNVR configuration (.env) was found." White
        Write-Color "    1) Start with the current configuration" Gray
        Write-Color "    2) Reconfigure (change settings / example), then start" Gray
        Write-Color "    3) Quit" Gray
        Write-Color ""
        $choice = Read-Host "  Your choice [1]"
        if ([string]::IsNullOrWhiteSpace($choice)) { $choice = "1" }
        switch ($choice) {
            "1" { Invoke-Up }
            "2" { & $installer reconfigure; exit $LASTEXITCODE }
            "3" { Write-Color "  Nothing started." Gray; exit 0 }
            default { Write-Color "  Invalid choice: $choice" Red; exit 1 }
        }
    } else {
        Invoke-Up
    }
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

# ── .\start.ps1 --main / --ref: a fresh install of a commit ─
# The Windows side of start.sh's prepare_ref_install (read its comment):
# a fresh clone installs the last release, because .env.example pins
# CORE_TAG. --main checks the folder out at origin/main (--ref at a branch,
# tag or commit), makes sure CI published that commit's images (sha-<7>),
# and hands the installer OPENNVR_INSTALL_CORE_TAG, which it writes into the
# new .env. For test sites: not a signed release, so the updater calls the
# site off-release.
$MainInstallImages = @('open-nvr/core', 'open-nvr/detect-pipeline')

# Is $Repo:$Tag on GHCR? Asked anonymously over HTTPS, before Docker need
# be running. 'yes', 'no', or 'unknown'.
function Test-GhcrTag([string]$Repo, [string]$Tag) {
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        $token = (Invoke-RestMethod -UseBasicParsing -TimeoutSec 15 "https://ghcr.io/token?scope=repository:${Repo}:pull").token
        if (-not $token) { return 'unknown' }
    } catch { return 'unknown' }
    $accept = 'application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json'
    try {
        Invoke-WebRequest -UseBasicParsing -Method Head -TimeoutSec 15 `
            -Headers @{ Authorization = "Bearer $token"; Accept = $accept } `
            "https://ghcr.io/v2/$Repo/manifests/$Tag" | Out-Null
        return 'yes'
    } catch {
        $code = 0
        try { $code = [int]$_.Exception.Response.StatusCode } catch { }
        if ($code -eq 404) { return 'no' }
        return 'unknown'
    }
}

function Initialize-RefInstall([string]$Ref, [string]$Flag) {
    if (Test-Path '.env') {
        Write-Color "$Flag is for a first install; this folder is already set up (.env exists)." Red
        Write-Color "  To move this site onto $Ref (with a backup first): .\start.ps1 update --ref $Ref --unsigned" Gray
        exit 1
    }
    git rev-parse --git-dir *> $null
    if ($LASTEXITCODE -ne 0) { Write-Color "$Flag needs this folder to be a git clone of OpenNVR." Red; exit 1 }
    $changed = git status --porcelain --untracked-files=no
    if ($changed) {
        Write-Color "$Flag checks out $Ref, but these files were changed here:" Red
        $changed | ForEach-Object { Write-Host "    $_" }
        Write-Color "  Save and undo them first (git stash, or git checkout -- <file>)." Gray
        exit 1
    }

    # A branch on origin, else a tag on origin, else a commit id.
    Write-Color "  Installing ${Ref}: finding its commit ..." Cyan
    $kind = ''; $commit = ''
    git fetch -q origin "+refs/heads/${Ref}:refs/remotes/origin/${Ref}" *> $null
    if ($LASTEXITCODE -eq 0) {
        $kind = 'branch'; $commit = (git rev-parse "refs/remotes/origin/${Ref}").Trim()
    } else {
        git fetch -q origin "refs/tags/${Ref}:refs/tags/${Ref}" *> $null
        if ($LASTEXITCODE -eq 0) {
            $kind = 'tag'; $commit = (git rev-parse "refs/tags/${Ref}^{commit}").Trim()
        } elseif ($Ref -cmatch '^[0-9a-f]{7,40}$') {
            $kind = 'commit'
            $commit = git rev-parse -q --verify "${Ref}^{commit}" 2>$null
            if (-not $commit) {
                git fetch -q origin *> $null
                if ($Ref.Length -eq 40) { git fetch -q origin $Ref *> $null }
                $commit = git rev-parse -q --verify "${Ref}^{commit}" 2>$null
            }
            if ($commit) { $commit = "$commit".Trim() }
        }
    }
    if (-not $commit) {
        Write-Color "origin has no branch or tag called $Ref, and no commit $Ref was found." Red
        Write-Color "  Check the name (and this machine's internet connection)." Gray
        exit 1
    }
    $short = $commit.Substring(0, 12)
    $tag = "sha-$($commit.Substring(0, 7))"

    # A commit from before installs could be pinned to a commit: its own
    # installer would quietly install the release images instead.
    $installer = (git show "${commit}:scripts/install.ps1" 2>$null) -join "`n"
    if ($installer -notmatch 'OPENNVR_INSTALL_CORE_TAG') {
        Write-Color "$Ref ($short) is older than installing a commit directly; its installer would install the release." Red
        Write-Color "  Install the release or main first, then move it: .\start.ps1 update --ref $Ref --unsigned" Gray
        exit 1
    }

    # The images: nothing in the folder has changed yet.
    foreach ($repo in $MainInstallImages) {
        switch (Test-GhcrTag $repo $tag) {
            'no' {
                $age = (git log -1 --format=%cr $commit)
                Write-Color "ghcr.io/${repo}:$tag is not published yet." Red
                Write-Color "  ${Ref}'s commit ($short, $age) has no images." Gray
                Write-Color "  CI builds every push to open-nvr/open-nvr: if it is still building, wait and run .\start.ps1 $Flag again." Gray
                Write-Color "  A branch from a fork never gets images." Gray
                exit 1
            }
            'unknown' { Write-Color "  ! Could not ask GHCR whether ghcr.io/${repo}:$tag exists; going on (the download will tell)." Yellow }
        }
    }

    $moved = $false
    if ((git rev-parse HEAD).Trim() -ne $commit) {
        if ($kind -eq 'branch') {
            # A local branch that origin's does not contain holds someone's work.
            git show-ref -q --verify "refs/heads/${Ref}"
            if ($LASTEXITCODE -eq 0) {
                git merge-base --is-ancestor "refs/heads/${Ref}" $commit
                if ($LASTEXITCODE -ne 0) {
                    Write-Color "The local branch $Ref has commits origin's $Ref does not; $Flag would drop them." Red
                    Write-Color "  Rename it first: git branch -m $Ref my-$Ref" Gray
                    exit 1
                }
            }
            git checkout -q -B $Ref $commit
            if ($LASTEXITCODE -ne 0) { Write-Color "Could not check out $Ref ($short)." Red; exit 1 }
            # So a later `git pull` knows where from.
            git branch -q "--set-upstream-to=origin/${Ref}" $Ref *> $null
        } else {
            git checkout -q --detach $commit
            if ($LASTEXITCODE -ne 0) { Write-Color "Could not check out $Ref ($short)." Red; exit 1 }
        }
        Write-Color "  ✓ Checked out $Ref at $short." Green
        $moved = $true
    }

    Write-Color "  ✓ $Ref at $short; its images are $tag." Green
    $env:OPENNVR_INSTALL_CORE_TAG = $tag
    if ($moved) {
        # Go on with that commit's own start.ps1 (read from disk again), in
        # this session so the run log carries on. Plain: it may be older than
        # --ref, and the tag rides in the environment.
        & $PSCommandPath
        exit $LASTEXITCODE
    }
}

# `.\start.ps1 --main` / `.\start.ps1 --ref <branch|tag|sha>`. In a console
# the flag binds to $Command; through `powershell -File start.ps1 --main` it
# arrives in $Rest instead.
$InstallRef = ''
$InstallFlag = ''
$flagArgs = $null
if ($Command -like '--*') { $flagArgs = @($Command) + @($Rest) }
elseif ($Command -eq 'start' -and $Rest.Count -gt 0 -and "$($Rest[0])" -like '--*') { $flagArgs = @($Rest) }
if ($null -ne $flagArgs) {
    $flag = "$($flagArgs[0])"
    $more = @($flagArgs | Select-Object -Skip 1)
    if ($flag -eq '--main') {
        if ($more.Count -gt 0) { Write-Color "--main goes alone: .\start.ps1 --main" Red; exit 1 }
        $InstallRef = 'main'; $InstallFlag = '--main'
    } elseif ($flag -eq '--ref' -or $flag -like '--ref=*') {
        if ($flag -eq '--ref') {
            $name = if ($more.Count -gt 0) { "$($more[0])" } else { '' }
            $more = @($more | Select-Object -Skip 1)
        } else { $name = $flag.Substring(6) }
        if ($name.StartsWith('origin/')) { $name = $name.Substring(7) }
        # It is handed to git: nothing git could read as an option or a range.
        if ($more.Count -gt 0 -or $name -cnotmatch '^[A-Za-z0-9_][A-Za-z0-9._/-]*$' -or $name -like '*..*') {
            Write-Color "--ref takes one branch, tag or commit: .\start.ps1 --ref <branch|tag|sha>" Red; exit 1
        }
        $InstallRef = $name; $InstallFlag = "--ref $name"
    }
    if ($InstallRef) { $Command = 'start'; $Rest = @() }
}

# ── Run command ────────────────────────────────────────────
if ($Command -in @('start', 'up', 'build', 'install', 'reconfigure')) { Start-RunLog $Command }
try {
switch ($Command) {

    "start" {
        if ($InstallRef) { Initialize-RefInstall $InstallRef $InstallFlag }
        Invoke-Start
    }

    "install"     { & (Join-Path $PSScriptRoot "scripts\install.ps1") reconfigure; exit $LASTEXITCODE }
    "reconfigure" { & (Join-Path $PSScriptRoot "scripts\install.ps1") reconfigure; exit $LASTEXITCODE }

    "up"    { Invoke-Up }
    "build" { Invoke-Build }

    "restart" {
        # Deliberately not `docker compose restart` / `docker restart`: those
        # replay the port bindings frozen into the container at creation time
        # and never re-run the ICE probe or the port pre-flight. That matters
        # most after a reboot, which is exactly when WinNAT re-rolls its
        # reserved ranges - the one moment the chosen port may need to change
        # is the one moment those commands cannot change it.
        #
        # Stopping first also frees the ports, so the probe can return to the
        # preferred ICE port when a previous run had to fall back.
        if (-not (Test-Path ".env")) {
            Write-Color "  No .env found. Run .\start.ps1 (no arguments) to set up." Red
            exit 1
        }
        $ca = Get-ComposeArgs
        Write-Color "  Stopping all services ..." Yellow
        docker compose @ca stop
        Invoke-Up
    }

    "down" {
        Show-Banner
        $ca = if (Test-Path ".env") { Get-ComposeArgs } else { @("-f", $ComposeFile) }
        Write-Color "  Stopping all services ..." Yellow
        docker compose @ca down
        Write-Color "  ✓ All services stopped." Green
    }

    "logs" {
        Show-Banner
        $ca = if (Test-Path ".env") { Get-ComposeArgs } else { @("-f", $ComposeFile) }
        Write-Color "  Tailing logs (Ctrl+C to exit) ..." Green
        docker compose @ca logs -f
    }

    "status" {
        $ca = if (Test-Path ".env") { Get-ComposeArgs } else { @("-f", $ComposeFile) }
        docker compose @ca ps
    }

    "validate" {
        Show-Banner
        Invoke-Validate | Out-Null
    }

    "token" {
        # Re-surface the first-time setup token on demand. Mints nothing — just
        # reads what opennvr-core already printed. Says so if setup is complete.
        $ca = if (Test-Path ".env") { Get-ComposeArgs } else { @("-f", $ComposeFile) }
        Show-FirstTimeSetupToken -ComposeArgs $ca
        if ($script:SetupCode) { Show-RunningInfo }
    }

    "refresh-net" {
        # Rewrite data\net-hints\host-ips from the host's CURRENT networks —
        # and nothing else: no validation, no compose, no container churn.
        # The file is bind-mounted read-only into opennvr-core and re-read on
        # every discovery request, so camera discovery follows a host that
        # moved to a new network the moment this finishes. The camera dialog's
        # network dropdown points operators here.
        Set-HostIpEnv
        Write-NetHints
        $hintsFile = Join-Path "data\net-hints" "host-ips"
        if (Test-Path $hintsFile) {
            Write-Color "  ✓ Network hints refreshed: $(Get-Content $hintsFile)" Green
            Write-Color "  Camera discovery picks this up immediately - no restart needed." DarkGray
            $advFile = Join-Path "data\net-hints" "advertise-ips"
            if (Test-Path $advFile) {
                Write-Color "  ✓ WebRTC addresses: $(Get-Content $advFile) (live view picks these up within a minute)" Green
            }
        } else {
            Write-Color "  ⚠ No LAN address detected; hint file cleared." Yellow
        }
    }

    "update" {
        # Update to a newer release, safely: verify, back up, switch, check,
        # roll back on failure. Options: see scripts\update-host.ps1.
        . (Join-Path $PSScriptRoot "scripts\update-host.ps1")
        Invoke-Update $Rest
    }

    "auto-update" {
        # The Scheduled Task that lets the app's Update now and automatic updates work.
        . (Join-Path $PSScriptRoot "scripts\update-host.ps1")
        $action = if ($Rest.Count -gt 0) { $Rest[0] } else { "status" }
        Set-AutoUpdate $action
    }

    "host-agent" {
        # The agent on this machine: USB webcams and host monitoring.
        . (Join-Path $PSScriptRoot "scripts\host-agent.ps1")
        $action = if ($Rest.Count -gt 0) { $Rest[0] } else { "status" }
        Invoke-HostAgent $action
    }

    "uninstall" {
        # A clean slate: this install, every app, the database, keys, footage and
        # backups, after the operator types the confirmation. Nothing of any
        # other stack on the machine. Options: see scripts\uninstall.ps1.
        & (Join-Path $PSScriptRoot "scripts\uninstall.ps1") @Rest
        exit $LASTEXITCODE
    }

    default {
        Write-Color "Unknown command: $Command" Red
        Write-Color "Usage: .\start.ps1 [start|restart|up|build|down|logs|status|validate|token|refresh-net|install|reconfigure|update|auto-update|host-agent|uninstall]"
        exit 1
    }
}
} finally { Stop-RunLog }
