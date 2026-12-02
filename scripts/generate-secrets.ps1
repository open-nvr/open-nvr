# ============================================================
# OpenNVR - Secrets Generator (Windows PowerShell)
# ============================================================
# Fills in the secrets .env still lacks: a missing or empty value, or the
# public placeholder from .env.example. A secret that is already set is
# never changed, because the install depends on it: the database keeps
# its password, and camera passwords stay encrypted with the credential
# key. Values are never printed.
#
# Usage:
#   .\scripts\generate-secrets.ps1         # show which would be filled
#   .\scripts\generate-secrets.ps1 -Write  # fill them in .env
#
# Installation review (2026-12-02), P0-9: this used to print every
# generated value, -Write replaced all five (breaking a running install),
# and without Python's cryptography package it left the public example
# credential key in place, which core refuses.
# ============================================================

param(
    [switch]$Write
)

$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$EnvFile     = if ($env:OPENNVR_ENV_FILE) { $env:OPENNVR_ENV_FILE } else { Join-Path $ProjectRoot ".env" }
$EnvExample  = Join-Path $ProjectRoot ".env.example"
$Utf8NoBom   = New-Object System.Text.UTF8Encoding $false

function Write-Color($Text, $Color = "White") {
    Write-Host $Text -ForegroundColor $Color
}

function New-RandomBytes([int]$Count) {
    $bytes = New-Object byte[] $Count
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return ,$bytes
}
function New-Hex([int]$Bytes) { return ((New-RandomBytes $Bytes) | ForEach-Object { $_.ToString('x2') }) -join '' }

function New-Secret([string]$Key) {
    switch ($Key) {
        'POSTGRES_PASSWORD'         { return New-Hex 16 }
        'SECRET_KEY'                { return New-Hex 32 }
        # A Fernet key: 32 random bytes, urlsafe base64 with padding.
        'CREDENTIAL_ENCRYPTION_KEY' { return [Convert]::ToBase64String((New-RandomBytes 32)).Replace('+', '-').Replace('/', '_') }
        'INTERNAL_API_KEY'          { return New-Hex 16 }
        'MEDIAMTX_SECRET'           { return New-Hex 32 }
    }
}

# The same rule as the installer (scripts\install.sh is_missing_or_placeholder).
function Test-MissingOrPlaceholder([string]$Value) {
    return ([string]::IsNullOrEmpty($Value) -or
        $Value -match '^(dev_|insecure_|change_me|your_|changeme|placeholder|dummy|CKLghtP4rWz8J9vN2xQ5mT7yU8kF6bD3eH1aG4cS0wE=)')
}

# The value as compose reads it: no inline comment, no surrounding blanks.
function Get-EnvValue([string]$Key) {
    if (-not (Test-Path $EnvFile)) { return '' }
    $line = Get-Content $EnvFile | Where-Object { $_ -match "^$Key=" } | Select-Object -Last 1
    if (-not $line) { return '' }
    $v = $line.Substring($Key.Length + 1) -replace '\s+#.*$', ''
    return $v.Trim().Trim('"').Trim("'")
}

function Set-EnvVar([string]$Key, [string]$Value) {
    $lines   = @(Get-Content $EnvFile)
    $found   = $false
    $updated = foreach ($l in $lines) {
        if ($l -match "^$Key=") {
            if (-not $found) { $found = $true; "$Key=$Value" }
        } else { $l }
    }
    if (-not $found) { $updated = @($updated) + "$Key=$Value" }
    [System.IO.File]::WriteAllLines($EnvFile, [string[]]$updated, $Utf8NoBom)
}

Write-Color ""
Write-Color "OpenNVR - secrets" Cyan
Write-Color ""

if ($Write -and -not (Test-Path $EnvFile)) {
    Copy-Item $EnvExample $EnvFile
    Write-Color "✓ .env created from .env.example" Green
}

$missing = 0
foreach ($key in 'POSTGRES_PASSWORD', 'SECRET_KEY', 'CREDENTIAL_ENCRYPTION_KEY', 'INTERNAL_API_KEY', 'MEDIAMTX_SECRET') {
    $label = "  {0,-27} " -f $key
    if (-not (Test-MissingOrPlaceholder (Get-EnvValue $key))) {
        Write-Host $label -NoNewline; Write-Host 'already set, kept' -ForegroundColor Gray
        continue
    }
    $missing++
    if ($Write) {
        Set-EnvVar $key (New-Secret $key)
        Write-Host $label -NoNewline; Write-Host 'generated' -ForegroundColor Green
    } else {
        Write-Host $label -NoNewline; Write-Host 'missing or a placeholder' -ForegroundColor Yellow
    }
}
Write-Color ""

if ($missing -eq 0) {
    Write-Color "✓ Every secret is set. Nothing to do." Green
} elseif (-not $Write) {
    Write-Color "Fill them in .env:  .\scripts\generate-secrets.ps1 -Write" Cyan
    Write-Color "(Values are never printed; secrets already set are never changed.)" Gray
} else {
    Write-Color "✓ $missing secret(s) written to .env. They are not shown." Green
    Write-Color "Keep a backup of .env and never commit it." Yellow
    Write-Color "Start OpenNVR:  .\start.ps1 up" Cyan
}
Write-Color ""
