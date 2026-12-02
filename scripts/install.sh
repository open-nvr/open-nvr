#!/usr/bin/env bash
# OpenNVR interactive installer for Linux and macOS.
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
BASE_COMPOSE="docker-compose.yml"
# MODE controls how already-set values behave:
#   install     — fresh setup; fill missing values, keep existing ones.
#   reconfigure — editing an existing install; re-prompt values with the
#                 current value as the default (Enter keeps, typing changes).
# --install-docker answers yes to the offer to install Docker (unattended
# provisioning); OPENNVR_INSTALL_DOCKER=1 does the same and =0 never offers.
MODE="install"
for arg in "$@"; do
    case "$arg" in
        --install-docker) OPENNVR_INSTALL_DOCKER=1 ;;
        *) MODE="$arg" ;;
    esac
done
cd "$PROJECT_ROOT"

if [[ ! -t 0 ]]; then
    echo "This installer is interactive. Run it from a terminal: ./scripts/install.sh" >&2
    exit 1
fi

info() { printf '  %s\n' "$*"; }
ok() { printf '  ✓ %s\n' "$*"; }
warn() { printf '  ⚠ %s\n' "$*"; }
die() { printf '  ✗ %s\n' "$*" >&2; exit 1; }

# The user is in the docker group, but this shell started before they joined
# it: usermod reaches new logins only, so these processes still lack the group
# and the socket refuses them. No usermod is needed, only a new shell.
docker_group_pending() {
    [[ " $(id -nG "$(id -un)" 2>/dev/null) " == *" docker "* ]] \
        && [[ " $(id -nG 2>/dev/null) " != *" docker "* ]]
}

# A daemon that is down and a socket this user may not open both make the
# docker client exit 1, and only its stderr tells them apart. The fix differs:
# start the daemon, or join the docker group (not sudo: start.sh refuses it,
# because the files it writes would then belong to root). Prints the headline
# and, on later lines, the fix, and returns 0 when Docker is unusable;
# returns 1 and prints nothing when it answers.
docker_unavailable_reason() {
    local err user
    err=$(docker info 2>&1 >/dev/null) && return 1
    user=$(id -un)
    case "$err" in
        *"permission denied"*|*"Permission denied"*)
            printf 'Docker is running, but %s may not use it (permission denied on the Docker socket).\n' "$user"
            if [[ " $(id -nG 2>/dev/null) " == *" docker "* ]]; then
                printf '      → %s already has the docker group, and the socket still refuses it.\n' "$user"
                printf '        Check who may open it:  ls -l /var/run/docker.sock  (expected: group docker, srw-rw----)\n'
            elif docker_group_pending; then
                printf '      → %s is already in the docker group; this shell started before that.\n' "$user"
                printf '        Run  newgrp docker  (or log out and back in), then re-run.\n'
            else
                printf '      → Join the docker group, open a new shell (or log out and back in), then re-run:\n'
                printf '          sudo usermod -aG docker %s && newgrp docker\n' "$user"
            fi
            printf '      → Not sudo ./start.sh: .env and the certificates would then belong to root.\n' ;;
        *)
            printf 'Docker is not running.\n'
            printf '      → Start the Docker daemon, then re-run.\n' ;;
    esac
}
# NOTE on `|| true` after every interactive `read`: this script runs under
# `set -e`. A `read` returns non-zero when it hits EOF (stdin closed, or a
# non-interactive/piped invocation that ran out of answers). Without the
# `|| true`, that non-zero status trips errexit and the installer exits
# SILENTLY mid-prompt — e.g. it bailed right after the camera-agent
# voice/chat question. Tolerating the failure lets us fall back to the
# default instead, matching the PowerShell installer (Read-Host has no
# errexit equivalent, which is why start.ps1 never had this bug).
ask_yes_no() {
    local prompt="$1" default="${2:-n}" answer hint
    [[ "$default" == "y" ]] && hint="Y/n" || hint="y/N"
    read -r -p "  $prompt [$hint]: " answer || true
    answer="${answer:-$default}"
    [[ "$answer" =~ ^[Yy] ]]
}
ask_value() {
    local prompt="$1" default="$2" answer
    read -r -p "  $prompt [$default]: " answer || true
    REPLY="${answer:-$default}"
}
ask_secret() {
    local prompt="$1" answer
    read -r -s -p "  $prompt: " answer || true
    printf '\n'
    REPLY="$answer"
}
# Print a short "what this is" block before a prompt.
#   explain <what-it-is> <required?> <default> [where-to-get-it]
explain() {
    printf '  %s\n' "$1"
    printf '    required: %-4s  default: %s\n' "$2" "$3"
    # An if, NOT ``[[ -n ... ]] && printf``: with no note argument the
    # && list makes the function's exit status 1, and under ``set -e``
    # the bare ``explain ...`` call kills the installer SILENTLY — the
    # camera-agent selection died exactly here (the only call site
    # without a note). Same failure family as the ``read || true``
    # rule documented above; keep explain() unconditionally returning 0.
    if [[ -n "${4:-}" ]]; then
        printf '    note: %s\n' "$4"
    fi
}
# Curated, ALWAYS-prompted value with an explanation. Enter keeps the current
# .env value (or the given default on a fresh install); typing overrides it.
configure_value() {
    local key="$1" label="$2" default="$3" what="$4" required="$5" where="${6:-}" current
    current=$(env_get "$key")
    [[ -n "$current" ]] && default="$current"
    printf '\n'
    explain "$what" "$required" "$default" "$where"
    ask_value "$label" "$default"
    env_set "$key" "$REPLY"
}

# ── The admin login, release notices and the install count ─────────────
# docs/WHAT_OPENNVR_SENDS.md is the promise these four functions keep:
# nothing leaves this machine unless a person typed an address or answered
# y, and a script is never asked.

# A person is at the keyboard. OPENNVR_INSTALLER_INTERACTIVE=1/0 overrides
# the terminal test (the tests drive the prompts through a pipe).
installer_interactive() {
    case "${OPENNVR_INSTALLER_INTERACTIVE:-}" in
        1) return 0 ;;
        0) return 1 ;;
    esac
    [[ -t 0 ]] && stdout_tty
}
# Shape only; whether the address is real is what the confirmation mail is
# for. The characters allowed are also safe inside the JSON sent below.
looks_like_email() {
    # In a variable: bash 3.2 (macOS) misreads a pattern written inline.
    local shape='^[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}$'
    [[ ${#1} -le 254 && "$1" =~ $shape ]]
}
trim_lower() {
    printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | sed -E 's/^[[:space:]]+//; s/[[:space:]]+$//'
}

# The first admin account. On a fresh install with a person present, their
# email address is the login name; it is stored on this machine only.
configure_admin_account() {
    local answer
    # An existing installation keeps its admin: the account is already in
    # the database under that name. A script gets the two questions it
    # always got, with the same defaults.
    if [[ "${FRESH_ENV:-false}" != "true" ]] || ! installer_interactive; then
        configure_value DEFAULT_ADMIN_USERNAME "Administrator username" "admin" \
            "Login name for the first OpenNVR admin account." "yes" \
            "You pick this yourself — no external account involved."
        configure_value DEFAULT_ADMIN_EMAIL "Administrator email" "admin@opennvr.local" \
            "Contact email tied to the admin account." "yes" \
            "Any address works; the placeholder is fine for an offline setup."
        return 0
    fi
    printf '\n'
    printf '  Your email address is the login name of the first OpenNVR admin account.\n'
    printf '    It stays on this machine. Type "admin" for a plain admin login instead.\n'
    while :; do
        read -r -p "  Administrator email (your login): " answer || answer="admin"
        answer=$(trim_lower "$answer")
        if [[ "$answer" == "admin" ]]; then
            env_set DEFAULT_ADMIN_USERNAME admin
            env_set DEFAULT_ADMIN_EMAIL admin@opennvr.local
            ok "Admin login: admin"
            return 0
        fi
        if ! looks_like_email "$answer"; then
            warn 'That is not an email address. Type one, or "admin".'
        elif [[ ${#answer} -gt 50 ]]; then
            warn 'A login name can be at most 50 characters. Type a shorter address, or "admin".'
        else
            env_set DEFAULT_ADMIN_USERNAME "$answer"
            env_set DEFAULT_ADMIN_EMAIL "$answer"
            ok "Admin login: $answer"
            return 0
        fi
    done
}

# POST one address to the notices service. 0 = accepted (a confirmation
# mail is on its way), 1 = refused as not an address, 2 = not reachable.
notices_post() {
    local base="${OPENNVR_NOTIFY_URL:-https://updates.opennvr.org}" code
    command -v curl >/dev/null 2>&1 || return 2
    code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 -X POST \
        -H 'content-type: application/json' \
        --data "{\"email\":\"$1\",\"source\":\"installer\"}" \
        "${base%/}/v1/subscribe" 2>/dev/null) || code=000
    case "$code" in
        200) return 0 ;;
        400) return 1 ;;
        *)   return 2 ;;
    esac
}
notices_subscribe() {
    local rc=0
    notices_post "$1" || rc=$?
    case "$rc" in
        0) env_set RELEASE_NOTICES subscribed
           ok "Check $1 for a confirmation link from OpenNVR. Nothing is sent until you use it." ;;
        1) warn "OpenNVR did not accept $1 as an email address. Nothing was stored. Sign up any time at https://opennvr.org/notify/" ;;
        *) warn "Could not reach OpenNVR from here, so nothing was sent. Sign up any time at https://opennvr.org/notify/" ;;
    esac
    return 0
}

# Release notices by email. Asked once; typing an address is the consent.
# The admin login is offered but never used unless the person says so.
configure_release_notices() {
    local answer admin_email same_hint=""
    # A script says what it wants in the environment and is never asked.
    if [[ -n "${OPENNVR_NOTIFY_EMAIL:-}" ]]; then
        answer=$(trim_lower "$OPENNVR_NOTIFY_EMAIL")
        case "$answer" in
            no|off|false|0) env_set RELEASE_NOTICES declined ;;
            *) if looks_like_email "$answer"; then notices_subscribe "$answer"
               else warn "OPENNVR_NOTIFY_EMAIL is not an email address; no release notices were requested."; fi ;;
        esac
        return 0
    fi
    [[ -z "$(env_get RELEASE_NOTICES)" ]] || return 0    # answered on an earlier run
    installer_interactive || return 0

    admin_email=$(env_get DEFAULT_ADMIN_EMAIL)
    if looks_like_email "$admin_email" && [[ "$admin_email" != *.local ]]; then
        same_hint=", \"same\" for $admin_email"
    else
        admin_email=""
    fi
    cat <<'BOX'

  ────────────────────────────────────────────────────────────────
   Get more out of this box

   OpenNVR is moving fast. One short mail per release tells you
   what your installation can do next.

     ✓ Security fixes, the day they ship
     ✓ New releases and what they add
     ✓ New apps, new camera and hardware support
     ✓ Performance gains you get by updating

   About 2 mails a month. Unsubscribe in one click.
   Your email goes to OpenNVR only and is never shared or sold.
  ────────────────────────────────────────────────────────────────
BOX
    while :; do
        read -r -p "  Email (or type \"no\" to skip${same_hint}): " answer || answer="no"
        answer=$(trim_lower "$answer")
        case "$answer" in
            no|n|skip)
                env_set RELEASE_NOTICES declined
                info "Skipped. You can sign up any time at https://opennvr.org/notify/"
                return 0 ;;
            same|y|yes)
                if [[ -n "$admin_email" ]]; then answer="$admin_email"
                else warn 'Type the address itself, or "no" to skip.'; continue; fi ;;
        esac
        if looks_like_email "$answer"; then
            notices_subscribe "$answer"
            return 0
        fi
        warn 'That is not an email address. Type one, or "no" to skip.'
    done
}

# The install count: a random ID, the version and the platform, once a day
# with the update check (server/updater/ping.py). Asked once, no default.
configure_install_count() {
    local answer
    case "$(trim_lower "${OPENNVR_INSTALL_COUNT:-}")" in
        on|yes|true|1)  env_set INSTALL_COUNT on;  ok "Install count: on (OPENNVR_INSTALL_COUNT)"; return 0 ;;
        off|no|false|0) env_set INSTALL_COUNT off; return 0 ;;
    esac
    [[ -z "$(env_get INSTALL_COUNT)" ]] || return 0      # answered on an earlier run
    installer_interactive || return 0
    cat <<'BOX'

  May we count this installation?
    It tells us how many OpenNVR boxes are running, on which versions and
    hardware, which decides where the work goes.
    Sends once a day: a random install ID, the version, the platform
    (for example linux/arm64). No email, no camera data, and the IP
    address is not stored.
BOX
    while :; do
        read -r -p "  Count this installation? (y/n): " answer || answer="n"
        case "$(trim_lower "$answer")" in
            y|yes) env_set INSTALL_COUNT on
                   ok "Counted from the next update check. Turn it off any time: INSTALL_COUNT=off in .env"
                   return 0 ;;
            n|no)  env_set INSTALL_COUNT off
                   info "Not counted."
                   return 0 ;;
            *)     info "Please type y or n." ;;
        esac
    done
}

banner() {
    cat <<'LOGO'

   ___                   _   ___     ______
  / _ \ _ __   ___ _ __ | \ | \ \   / /  _ \
 | | | | '_ \ / _ \ '_ \|  \| |\ \ / /| |_) |
 | |_| | |_) |  __/ | | | |\  | \ V / |  _ <
  \___/| .__/ \___|_| |_|_| \_|  \_/  |_| \_\
       |_|
  Self-hosted NVR — the cameras are yours.

LOGO
}

detect_platform() {
    case "$(uname -s)" in
        Linux*) PLATFORM="Linux"; DEFAULT_RECORDINGS="/var/lib/opennvr/recordings" ;;
        Darwin*) PLATFORM="macOS"; DEFAULT_RECORDINGS="/Users/Shared/opennvr-recordings" ;;
        *) die "Unsupported platform. On Windows run .\\scripts\\install.ps1" ;;
    esac
    # HOST_ARCH is Docker's platform vocabulary, not uname's. `docker compose
    # pull` resolves every image's manifest list against linux/$HOST_ARCH, and
    # when an image has no entry for it the daemon aborts the whole pull with a
    # bare "no matching manifest for linux/arm64/v8" — no image name, no
    # explanation, several services in. check_image_architectures() below turns
    # that into a named list before anything is downloaded.
    case "$(uname -m)" in
        x86_64|amd64)  HOST_ARCH="amd64" ;;
        arm64|aarch64) HOST_ARCH="arm64" ;;
        armv7l)        HOST_ARCH="arm" ;;
        # Unknown machine type: leave HOST_ARCH empty and skip the preflight
        # rather than guess a platform string and reject a valid install.
        *)             HOST_ARCH="" ;;
    esac
    ok "Detected $PLATFORM/${HOST_ARCH:-$(uname -m)} (Docker bridge mode)"
}

# Does this image's manifest list carry an entry for the host architecture?
#   0 — yes
#   1 — the image resolves, but has no build for this architecture
#   2 — undeterminable (no buildx, private image, registry hiccup, or a
#       single-arch manifest with no platform metadata). Never a reason to
#       block an install: a false "unsupported" is worse than the raw
#       daemon error we are replacing.
image_supports_host_arch() {
    local image="$1" raw
    raw=$(docker buildx imagetools inspect --raw "$image" 2>/dev/null) || return 2
    # A bare image manifest (schema 2, single platform) has no "manifests"
    # key and therefore no platform metadata to check.
    case "$raw" in
        *'"manifests"'*) ;;
        *) return 2 ;;
    esac
    # Buildx attestation entries appear alongside the real ones with
    # "architecture":"unknown", so matching the host arch specifically is
    # what distinguishes a usable build from provenance metadata.
    if printf '%s' "$raw" | tr -d ' \t\r\n' | grep -q "\"architecture\":\"${HOST_ARCH}\""; then
        return 0
    fi
    return 1
}

# Preflight: name the images that cannot run here, before the pull starts.
# Only meaningful off amd64 — every image in the stack publishes amd64.
check_image_architectures() {
    [[ -n "$HOST_ARCH" && "$HOST_ARCH" != "amd64" ]] || return 0
    docker buildx version >/dev/null 2>&1 || return 0

    # A newline-delimited string plus an explicit counter, NOT an array:
    # macOS still ships bash 3.2, where `${#arr[@]}` on an empty array under
    # `set -u` is an "unbound variable" error — and an empty list is the
    # normal, successful outcome of this function.
    local images image rc unsupported="" count=0
    images=$(docker compose -f "$BASE_COMPOSE" config --images 2>/dev/null) || return 0
    [[ -n "$images" ]] || return 0

    info "Checking that the pinned images publish a linux/${HOST_ARCH} build..."
    while IFS= read -r image; do
        [[ -n "$image" ]] || continue
        rc=0
        image_supports_host_arch "$image" || rc=$?
        if [[ $rc -eq 1 ]]; then
            unsupported+="${image}"$'\n'
            count=$((count + 1))
        fi
    done <<< "$images"

    if [[ $count -eq 0 ]]; then
        ok "Every core image has a linux/${HOST_ARCH} build"
        return 0
    fi

    printf '\n'
    warn "This machine is ${PLATFORM}/${HOST_ARCH}. These images publish no linux/${HOST_ARCH} build:"
    printf '%s' "$unsupported" | while IFS= read -r image; do
        printf '      %s\n' "$image"
    done
    printf '\n'

    if [[ "${OPENNVR_ALLOW_EMULATION:-0}" == "1" ]]; then
        # Exported, not just set: the installer ends with `exec start.sh up`,
        # and every later `docker compose` call has to resolve the same way
        # or the stack comes up half-emulated and half-broken.
        export DOCKER_DEFAULT_PLATFORM=linux/amd64
        warn "OPENNVR_ALLOW_EMULATION=1 — pulling the linux/amd64 builds and running"
        warn "them under emulation. Detection latency will be several times worse."
        warn "On Docker Desktop, enable Settings -> General -> 'Use Rosetta for"
        warn "x86_64/amd64 emulation' first, or containers may fail to start at all."
        printf '\n'
        return 0
    fi

    printf '  Nothing has been downloaded. Left alone, the pull fails partway through\n'
    printf '  with "no matching manifest for linux/%s/v8" and no indication of which\n' "$HOST_ARCH"
    printf '  image caused it.\n\n'
    printf '  Options:\n'
    printf '    1. Install on an amd64 host.\n'
    printf '    2. Run the amd64 builds under emulation — slower, but functional.\n'
    printf '       On Docker Desktop enable Settings -> General -> "Use Rosetta for\n'
    printf '       x86_64/amd64 emulation", then re-run:\n'
    printf '         OPENNVR_ALLOW_EMULATION=1 ./scripts/install.sh\n'
    printf '    3. Build the images above from source for this architecture.\n\n'
    die "Aborting: ${count} image(s) have no linux/${HOST_ARCH} build."
}

# Best-effort IANA timezone of this host, used as the default for the TZ
# prompt. Containers never inherit the host's zone on their own, so whatever
# the operator confirms here must be written to .env explicitly.
detect_timezone() {
    local tz=""
    if command -v timedatectl >/dev/null 2>&1; then
        tz=$(timedatectl show -p Timezone --value 2>/dev/null || true)
    fi
    if [[ -z "$tz" && -f /etc/timezone ]]; then
        tz=$(cat /etc/timezone 2>/dev/null || true)
    fi
    if [[ -z "$tz" && -L /etc/localtime ]]; then
        tz=$(readlink /etc/localtime 2>/dev/null || true)
        tz="${tz##*zoneinfo/}"
    fi
    printf '%s' "${tz:-UTC}"
}

# ── Docker is not installed ───────────────────────────────
# Which of Docker's two documented installs fits this host:
#   apt:<distro>/<codename>  Docker's apt repository (Debian, Ubuntu, and a
#                            derivative such as Mint or 64-bit Raspberry Pi
#                            OS under its parent's name and codename)
#   script                   Docker's convenience script, https://get.docker.com,
#                            which knows every distribution Docker supports
# Neither the snap (it cannot bind-mount this folder) nor the distribution's
# own docker.io / docker-compose-v2 (docs/REFERENCE_APPLIANCE.md: Ubuntu
# 24.04's leaves new containers off a network) is ever chosen.
# OPENNVR_DOCKER_INSTALL=script forces the script (a release too new for the
# repository). OPENNVR_OS_RELEASE names another os-release file (tests).
docker_install_method() {
    local file="${OPENNVR_OS_RELEASE:-/etc/os-release}" id="" id_like="" codename="" ubuntu_codename=""
    if [[ "${OPENNVR_DOCKER_INSTALL:-}" == "script" ]]; then printf 'script'; return; fi
    if [[ -r "$file" ]]; then
        id=$(sed -n 's/^ID=//p' "$file" | tr -d '"')
        id_like=$(sed -n 's/^ID_LIKE=//p' "$file" | tr -d '"')
        codename=$(sed -n 's/^VERSION_CODENAME=//p' "$file" | tr -d '"')
        ubuntu_codename=$(sed -n 's/^UBUNTU_CODENAME=//p' "$file" | tr -d '"')
    fi
    if command -v apt-get >/dev/null 2>&1 && command -v dpkg >/dev/null 2>&1 && [[ "$id" != "raspbian" ]]; then
        case " $id $id_like " in
            *" ubuntu "*)
                if [[ -n "${ubuntu_codename:-$codename}" ]]; then printf 'apt:ubuntu/%s' "${ubuntu_codename:-$codename}"; return; fi ;;
            *" debian "*)
                if [[ -n "$codename" ]]; then printf 'apt:debian/%s' "$codename"; return; fi ;;
        esac
    fi
    printf 'script'
}

# Docker's own page for the chosen method.
docker_docs_url() {
    case "${DOCKER_INSTALL_METHOD:-}" in
        apt:ubuntu/*) printf 'https://docs.docker.com/engine/install/ubuntu/' ;;
        apt:debian/*) printf 'https://docs.docker.com/engine/install/debian/' ;;
        *)            printf 'https://docs.docker.com/engine/install/' ;;
    esac
}

# A step of the Docker install failed. Its own error is already on the
# screen; this says which step, the usual causes, and every way out.
docker_install_failed() {
    local step="$1" user
    user=$(id -un)
    printf '\n' >&2
    die "$(printf 'Installing Docker failed at:  %s\n' "$step"
           printf '      The error above is that command'"'"'s own. The usual causes: no route to\n'
           printf '      download.docker.com (offline host, a proxy to configure), a refused sudo\n'
           printf '      password, or a distribution release Docker has no packages for yet.\n'
           printf '      → Fix the cause and run ./start.sh again; every step is safe to repeat.\n'
           if [[ "${DOCKER_INSTALL_METHOD:-}" == apt:* ]]; then
               printf '      → A release too new for Docker'"'"'s repository: OPENNVR_DOCKER_INSTALL=script ./start.sh\n'
               printf '        installs with Docker'"'"'s convenience script instead.\n'
           fi
           printf '      → Or install Docker by hand: %s\n' "$(docker_docs_url)"
           printf '        then  sudo usermod -aG docker %s  , log out and back in, and run ./start.sh.\n' "$user"
           if [[ "${DOCKER_INSTALL_METHOD:-}" == apt:* ]]; then
               printf '      Left on this host: /etc/apt/keyrings/docker.asc and /etc/apt/sources.list.d/docker.list.\n'
               printf '        They are Docker'"'"'s repository and key, harmless to keep; remove both with sudo rm\n'
               printf '        and run  sudo apt-get update  to undo them.'
           else
               printf '      Nothing was left on this host.'
           fi)"
}

# Prints the command, then runs it, through sudo unless already root. A
# failure ends the installer through docker_install_failed.
SUDO="sudo"
DOCKER_INSTALL_METHOD=""
elevated() {
    info "  \$ ${SUDO:+$SUDO }$*"
    ${SUDO} "$@" && return 0
    docker_install_failed "${SUDO:+$SUDO }$*"
}

# On Linux the installer offers to put Docker there itself, with Docker's
# own documented steps, one sudo command at a time and each printed before
# it runs. Afterwards the service is enabled, the user joins the docker
# group, and the installer re-runs itself under that group (sg), so there is
# no logging out before the install can go on. macOS gets the Docker Desktop
# link: it has a licence prompt and a first run of its own.
install_docker_or_die() {
    local user manual
    user=$(id -un)
    if [[ "$PLATFORM" != "Linux" ]]; then
        die "$(printf 'Docker is not installed.\n'
              printf '      → Install Docker Desktop (https://docs.docker.com/desktop/setup/install/mac-install/), start it, then re-run.')"
    fi
    DOCKER_INSTALL_METHOD=$(docker_install_method)
    manual=$(printf 'Install Docker Engine from its repository, not a snap (%s),\n' "$(docker_docs_url)"
             printf '        then  sudo usermod -aG docker %s  , log out and back in, and re-run.' "$user")
    case "${OPENNVR_INSTALL_DOCKER:-}" in
        0|no|off) die "$(printf 'Docker is not installed.\n      → %s' "$manual")" ;;
    esac
    if [[ "$(id -u)" == "0" ]]; then
        SUDO=""
    elif ! command -v sudo >/dev/null 2>&1; then
        die "$(printf 'Docker is not installed, and there is no sudo here to install it with.\n      → %s' "$manual")"
    fi
    warn "Docker is not installed."
    info "The installer can install it now, with Docker's official steps${SUDO:+ (each one through sudo)}:"
    case "$DOCKER_INSTALL_METHOD" in
        apt:*) info "  Docker's apt repository for ${DOCKER_INSTALL_METHOD#apt:}: docker-ce, containerd, buildx, docker-compose-plugin" ;;
        *)     info "  Docker's convenience script, https://get.docker.com" ;;
    esac
    [[ -n "$SUDO" ]] && info "  then enable the service, add ${user} to the docker group and continue as that group"
    if [[ "${OPENNVR_INSTALL_DOCKER:-}" == "1" ]]; then
        info "Installing without asking (--install-docker / OPENNVR_INSTALL_DOCKER=1)."
    elif ! ask_yes_no "Install Docker now?" y; then
        die "$(printf 'Docker is needed before anything else can happen.\n      → %s' "$manual")"
    fi
    case "$DOCKER_INSTALL_METHOD" in
        apt:*)
            local distro codename arch
            distro="${DOCKER_INSTALL_METHOD#apt:}"; distro="${distro%%/*}"; codename="${DOCKER_INSTALL_METHOD##*/}"
            arch=$(dpkg --print-architecture)
            elevated apt-get update -qq
            elevated apt-get install -y -qq ca-certificates curl
            elevated install -m 0755 -d /etc/apt/keyrings
            elevated curl --proto '=https' --tlsv1.2 -fsSL "https://download.docker.com/linux/${distro}/gpg" -o /etc/apt/keyrings/docker.asc
            elevated chmod a+r /etc/apt/keyrings/docker.asc
            info "  \$ ${SUDO:+$SUDO }tee /etc/apt/sources.list.d/docker.list"
            printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/%s %s stable\n' \
                "$arch" "$distro" "$codename" | ${SUDO} tee /etc/apt/sources.list.d/docker.list >/dev/null \
                || docker_install_failed "${SUDO:+$SUDO }tee /etc/apt/sources.list.d/docker.list"
            elevated apt-get update -qq
            # Not -qq: this is a download of about 100 MB, and a quiet apt
            # prints nothing until it is over — on a slow link that is minutes
            # of a screen that looks hung. apt's own progress says it is not.
            info "  Downloading about 100 MB from download.docker.com; apt shows its progress."
            elevated apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin ;;
        *)
            local tmp
            tmp=$(mktemp "${TMPDIR:-/tmp}/get-docker.XXXXXX.sh")
            info "  \$ curl -fsSL https://get.docker.com -o ${tmp}"
            curl --proto '=https' --tlsv1.2 -fsSL https://get.docker.com -o "$tmp" \
                || docker_install_failed "curl https://get.docker.com"
            elevated sh "$tmp"
            rm -f "$tmp" ;;
    esac
    hash -r
    command -v docker >/dev/null 2>&1 || die "Docker was installed, but 'docker' is not on PATH. Open a new shell, then re-run."
    if command -v systemctl >/dev/null 2>&1; then
        elevated systemctl enable --now docker
    fi
    ok "Docker installed"
    if [[ -n "$SUDO" ]]; then
        elevated usermod -aG docker "$user"
        ok "${user} is in the docker group (every new shell has it; log out and back in once)"
        if ! command -v sg >/dev/null 2>&1; then
            info "Log out and back in (the group takes effect), then run ./start.sh again."
            exit 0
        fi
        continue_as_docker_group \
            || die "Could not continue as the docker group. Log out and back in, then run ./start.sh again."
    fi
}

# Re-runs the installer under the docker group (sg), for a user who is in it
# while this shell is not: right after the install above, or a usermod from an
# earlier run whose shell is still open. Only once: OPENNVR_AS_DOCKER_GROUP
# marks the re-run, so a socket that still refuses ends in the hint, not a
# loop. Returns 1 when it cannot (no sg, or already the re-run).
continue_as_docker_group() {
    [[ -z "${OPENNVR_AS_DOCKER_GROUP:-}" ]] || return 1
    command -v sg >/dev/null 2>&1 || return 1
    # exec does not come back, so try sg first: where it wants a group
    # password (a group from LDAP, or one /etc/gshadow does not list the user
    # in) the caller's hint has to be what the user sees, not sg's error.
    sg docker -c true </dev/null >/dev/null 2>&1 || return 1
    info "Continuing the installer as the docker group ..."
    printf '\n'
    local cmd
    cmd=$(printf '%q ' bash "${BASH_SOURCE[0]}" "$MODE")
    export OPENNVR_AS_DOCKER_GROUP=1
    exec sg docker -c "${cmd% }"
}

check_prerequisites() {
    local reason owner
    # These two need no Docker, so they come first: a checkout cloned with
    # sudo has to stop the run before Docker is installed, not after it.
    [[ -f "$BASE_COMPOSE" ]] || die "$BASE_COMPOSE was not found in $PROJECT_ROOT"
    # Everything below writes here (.env, certificates, data/). A checkout made
    # with `sudo git clone` belongs to root, and the first write would die on
    # "cp: cannot create regular file '.env': Permission denied".
    if [[ ! -w "$PROJECT_ROOT" ]]; then
        owner=$(ls -ld "$PROJECT_ROOT" 2>/dev/null | awk '{print $3}')
        die "$(printf '%s is not writable by %s (it belongs to %s).\n' "$PROJECT_ROOT" "$(id -un)" "${owner:-another user}"
              printf '      → Give the checkout to the user who runs OpenNVR, then re-run:\n'
              printf '          sudo chown -R %s:%s "%s"' "$(id -un)" "$(id -gn "$(id -un)")" "$PROJECT_ROOT")"
    fi
    command -v docker >/dev/null 2>&1 || install_docker_or_die
    docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is required. Update Docker and re-run."
    if reason=$(docker_unavailable_reason); then
        # In the group, but this shell predates it: carry on as the group
        # instead of sending the user off to log out. Only for a refused
        # socket — a stopped daemon is not fixed by the group.
        if [[ "$reason" == *"permission denied"* ]] && docker_group_pending; then
            ok "$(id -un) is in the docker group (this shell started before that)"
            continue_as_docker_group || true
        fi
        die "$reason"
    fi
    command -v openssl >/dev/null 2>&1 || die "openssl is required to generate credentials"
}

env_get() {
    local key="$1" value
    value=$(grep -E "^${key}=" .env 2>/dev/null | tail -n 1 | cut -d= -f2- || true)
    value=$(printf '%s' "$value" | sed -E 's/[[:space:]]+#.*$//; s/^"(.*)"$/\1/; s/^'"'"'(.*)'"'"'$/\1/')
    printf '%s' "$value"
}
env_set() {
    local key="$1" value="$2" tmp found=false line
    tmp=$(mktemp "${PROJECT_ROOT}/.env.tmp.XXXXXX")
    if [[ -f .env ]]; then
        while IFS= read -r line || [[ -n "$line" ]]; do
            if [[ "$line" == "$key="* ]]; then
                if [[ "$found" == false ]]; then printf '%s=%s\n' "$key" "$value" >> "$tmp"; found=true; fi
            else
                printf '%s\n' "$line" >> "$tmp"
            fi
        done < .env
    fi
    [[ "$found" == true ]] || printf '\n%s=%s\n' "$key" "$value" >> "$tmp"
    mv "$tmp" .env
}
is_missing_or_placeholder() {
    local value="$1"
    [[ -z "$value" || "$value" =~ ^(dev_|insecure_|change_me|your_|changeme|placeholder|dummy|CKLghtP4rWz8J9vN2xQ5mT7yU8kF6bD3eH1aG4cS0wE=) ]]
}
random_hex() { openssl rand -hex "$1"; }
random_password() { openssl rand -hex 16; }
random_fernet() { openssl rand -base64 32 | tr '/+' '_-' | tr -d '\n'; }

ensure_plain_value() {
    local key="$1" label="$2" default="$3" current
    current=$(env_get "$key")
    if [[ -n "$current" ]]; then
        # Fresh install: keep whatever's already there, don't nag.
        [[ "$MODE" == "reconfigure" ]] || return 0
        # Reconfigure: offer the current value as the default so the operator
        # can change it, but Enter keeps it.
        default="$current"
    fi
    ask_value "$label" "$default"
    env_set "$key" "$REPLY"
}
ensure_secret_value() {
    local key="$1" label="$2" generated="$3" current
    current=$(env_get "$key")
    if ! is_missing_or_placeholder "$current"; then
        ok "$label already configured"
        return 0
    fi
    if ask_yes_no "$label is missing or insecure. Use a newly generated value?" y; then
        env_set "$key" "$generated"
    else
        ask_secret "Enter $label"
        [[ -n "$REPLY" ]] || die "$label cannot be empty"
        env_set "$key" "$REPLY"
    fi
    ok "$label configured"
}

prepare_environment() {
    if [[ ! -f .env ]]; then
        [[ -f .env.example ]] || die ".env.example is missing"
        cp .env.example .env
        ok "Created .env from .env.example"
        # Everything in .env right now is the example file's default, not
        # an answer the operator gave. Prompts that "keep the current
        # value" must know the difference (configure_enrichment_flags).
        FRESH_ENV=true
    else
        ok "Using existing .env; existing values will be preserved"
        FRESH_ENV=false
    fi
    # Until the last question is answered (main, just before start.sh up):
    # if this run stops part-way, ./start.sh knows and offers to finish it
    # instead of starting a half-configured install (#1098).
    env_set SETUP_STATE in_progress

    # Secrets — generated automatically. Never prompted unless the value is
    # still a placeholder from .env.example (or empty).
    ensure_secret_value POSTGRES_PASSWORD "PostgreSQL password" "$(random_password)"
    ensure_secret_value SECRET_KEY "JWT signing key" "$(random_hex 32)"
    ensure_secret_value CREDENTIAL_ENCRYPTION_KEY "credential encryption key" "$(random_fernet)"
    ensure_secret_value INTERNAL_API_KEY "internal API key" "$(random_password)"
    ensure_secret_value MEDIAMTX_SECRET "MediaMTX webhook secret" "$(random_hex 32)"

    # Rarely-changed database identifiers — filled only if missing (no nagging
    # on a fresh install, editable in reconfigure mode).
    ensure_plain_value POSTGRES_USER "PostgreSQL user" "opennvr_user"
    ensure_plain_value POSTGRES_DB "PostgreSQL database" "opennvr_db"

    # Curated settings most people set. Press Enter to accept the default shown
    # in [brackets]; type a value to change it. All are local — no accounts,
    # no API keys.
    printf '\n  ── Basic settings ─────────────────────────────────────\n'
    configure_admin_account
    configure_value RECORDINGS_PATH "Recordings folder on this machine" "$DEFAULT_RECORDINGS" \
        "Host directory where recorded video segments are written." "yes" \
        "Created automatically if it does not exist yet."
    configure_value TZ "Timezone (IANA name)" "$(detect_timezone)" \
        "Timezone used to name recording folders and align the playback timeline." "yes" \
        "Auto-detected from this machine; the recorder and backend containers both use it."
    local tz_value
    tz_value=$(env_get TZ)
    [[ "$tz_value" == "UTC" || "$tz_value" == */* ]] || \
        warn "'$tz_value' does not look like an IANA timezone (e.g. Asia/Kolkata); the containers will fall back to UTC if it is invalid"

    mkdir -p "$(env_get RECORDINGS_PATH)" 2>/dev/null || warn "Could not create the recordings directory; Docker will try"

    # The only two things that can leave this machine for the project, each
    # asked once and each skipped for a script (docs/WHAT_OPENNVR_SENDS.md).
    configure_release_notices
    configure_install_count
}

find_example_compose() {
    local name="$1" candidate
    for candidate in "docker-compose.${name}.yml" "docker-compose.${name}.yaml" \
                     "examples/${name}/docker-compose.yml" "examples/${name}/docker-compose.yaml" \
                     "examples/${name}/compose.yml" "examples/${name}/compose.yaml"; do
        [[ -f "$candidate" ]] && { printf '%s' "$candidate"; return 0; }
    done
    return 1
}

# The App Catalog as the installer sees it: one "id<TAB>name<TAB>summary"
# line per server/config/apps_index.yml entry whose id is a service in
# docker-compose.apps.yml -- the same "installable by construction" rule
# scripts/validate_apps_index.py enforces for the catalog UI. awk, not
# python or yq: the installer runs before anything is installed.
catalog_apps() {
    local index="server/config/apps_index.yml" overlay="docker-compose.apps.yml"
    [[ -f "$index" && -f "$overlay" ]] || return 0
    awk -v overlay="$overlay" '
        BEGIN {
            while ((getline line < overlay) > 0)
                if (match(line, /^  [a-z0-9-]+:$/)) svc[substr(line, 3, RLENGTH - 3)] = 1
        }
        function flush() {
            if (id != "" && (id in svc)) printf "%s\t%s\t%s\n", id, name, summary
            id = ""; name = ""; summary = ""
        }
        /^- id: / { flush(); id = $3; next }
        /^  name: / { name = $0; sub(/^  name: /, "", name); next }
        /^  summary: / {
            summary = $0; sub(/^  summary: /, "", summary)
            if (summary == ">-" || summary == ">" || summary == "|") { getline; summary = $0; sub(/^ +/, "", summary) }
            gsub(/^["\047]|["\047]$/, "", summary)
            if (length(summary) > 72) summary = substr(summary, 1, 71) "…"
            next
        }
        END { flush() }
    ' "$index"
}

prompt_overlay_defaults() {
    # Collect the specs into an array FIRST. Feeding them to the loop via
    # `done < <(grep ...)` redirected the loop's stdin — and ask_value's
    # plain `read` then consumed the NEXT SPEC as the "answer" instead of
    # asking the terminal. Net effect: no prompts shown, and .env entries
    # like LLAMACPP_GPU_LAYERS='${NGINX_BIND_HOST:-0.0.0.0}' which compose
    # interpolates to 0.0.0.0 → the llamacpp adapter crashed on int().
    local file="$1" spec body key default current specs=()
    mapfile -t specs < <(grep -oE '\$\{[A-Z][A-Z0-9_]*:-[^}]+\}' "$file" | sort -u || true)
    for spec in "${specs[@]}"; do
        [[ -n "$spec" ]] || continue
        body="${spec#\$\{}"; body="${body%\}}"
        key="${body%%:-*}"; default="${body#*:-}"
        current=$(env_get "$key")
        [[ -n "$current" ]] && continue
        ask_value "$key" "$default"
        env_set "$key" "$REPLY"
    done
}

# ── Hardware-aware model suggestion ────────────────────────────────
# Detect the resources of the machine that will RUN the LLM and map them
# to a sensible Ollama model tier. Suggestion only — every prompt still
# lets the operator type anything. Tiers mirror
# examples/camera-agent/MODELS_AND_LATENCY.md; update both together.
#
# detect_llm_hardware <host|container> → sets HW_RAM_GB, HW_CORES, HW_ACCEL
detect_llm_hardware() {
    local where="$1"
    HW_RAM_GB=0; HW_CORES=0; HW_ACCEL="cpu"
    if [[ "$PLATFORM" == "macOS" ]]; then
        HW_RAM_GB=$(( $(sysctl -n hw.memsize 2>/dev/null || echo 0) / 1073741824 ))
        HW_CORES=$(sysctl -n hw.ncpu 2>/dev/null || echo 0)
        # Apple Silicon → Metal, but ONLY when the model runs on the host:
        # the Docker VM has no GPU access, and its RAM is the VM's
        # allowance, not the machine's.
        if [[ "$where" == "host" && "$(uname -m)" == "arm64" ]]; then
            HW_ACCEL="metal"
        fi
        if [[ "$where" == "container" ]]; then
            HW_RAM_GB=$(( $(docker info --format '{{.MemTotal}}' 2>/dev/null || echo 0) / 1073741824 ))
        fi
    else
        HW_RAM_GB=$(( $(awk '/MemTotal/{print $2}' /proc/meminfo 2>/dev/null || echo 0) / 1048576 ))
        HW_CORES=$(nproc 2>/dev/null || echo 0)
        # NVIDIA on Linux: Ollama uses CUDA both in-container (with the
        # nvidia runtime) and on the host, so it counts either way.
        if command -v nvidia-smi >/dev/null 2>&1 \
           && nvidia-smi -L >/dev/null 2>&1; then
            HW_ACCEL="cuda"
        elif [[ "${NVIDIA_REBOOT_PENDING:-}" == "yes" ]]; then
            # The driver is installed but not LOADED until this box
            # reboots, so nvidia-smi answers nothing. Sizing for the CPU
            # here bakes a small model into .env for a machine one reboot
            # away from a GPU — the field report this came from had a
            # 30 GB CUDA box suggesting qwen3:1.7b.
            HW_ACCEL="cuda"
        elif [[ "$(uname -m)" == "aarch64" && -e /dev/fastrpc-cdsp ]]; then
            # Qualcomm Dragonwing / Snapdragon with the Hexagon NPU (the
            # same test start.sh's OPENNVR_ACCEL=auto makes). The LLM still
            # runs on the ARM cores — Ollama has no Hexagon backend — so the
            # LLM tier is sized like a CPU box; what the NPU changes is the
            # captioner (suggest_models).
            HW_ACCEL="qualcomm"
        fi
    fi
}

# ── Sizing the models to the machine ───────────────────────────────
# Both Ollama models are RESIDENT AT ONCE (the shipped compose sets
# OLLAMA_KEEP_ALIVE=-1 so answers stay snappy), and they share the box with
# the OpenNVR stack itself. So what has to fit is the SUM, not either model
# on its own — sizing them independently is what put a 4 GB vision model on
# 8 GB machines and left them thrashing.
#
# Measured on a running install: the 13 stack containers hold ~2 GB RSS, and
# Docker Desktop adds its VM overhead on top of that. Leave the operator's
# own machine some room too — a desktop with zero free RAM is a broken one.
OPENNVR_STACK_GB=3
OPENNVR_OS_HEADROOM_GB=2

# compute_model_budget → sets HW_MODEL_BUDGET_GB, the RAM left for models.
compute_model_budget() {
    HW_MODEL_BUDGET_GB=$(( HW_RAM_GB - OPENNVR_STACK_GB - OPENNVR_OS_HEADROOM_GB ))
    (( HW_MODEL_BUDGET_GB < 0 )) && HW_MODEL_BUDGET_GB=0
    return 0
}

# speed_rank <speed> → 0 (fastest) .. 4 (slowest). The catalog's speed column
# is editorial prose; this is the only place that turns it into an ordering.
speed_rank() {
    case "$1" in
        fastest) echo 0 ;; fast) echo 1 ;; medium) echo 2 ;;
        slower)  echo 3 ;; slowest) echo 4 ;; *) echo 2 ;;
    esac
}

# catalog_pick <kind> <max_ram_gb> [max_speed_rank] → largest TESTED model of
# that kind that fits BOTH ceilings, or empty. Reads the catalog so the tiers
# can never drift from the menu the operator is shown.
catalog_pick() {
    local kind="$1" cap="$2" speed_cap="${3:-9}"
    local catalog="examples/camera-agent/model_catalog.txt"
    local k model min_ram tested speed rest best="" best_ram=-1
    [[ -f "$catalog" ]] || return 0
    while IFS='|' read -r k model min_ram tested speed rest; do
        [[ "$k" == "$kind" && "$tested" == "yes" ]] || continue
        (( min_ram <= cap )) || continue
        (( $(speed_rank "$speed") <= speed_cap )) || continue
        (( min_ram > best_ram )) && { best="$model"; best_ram="$min_ram"; }
    done < <(grep -v '^#' "$catalog")
    printf '%s|%s' "$best" "$best_ram"
}

# suggest_models → sets SUGGEST_LLM, SUGGEST_VLM, SUGGEST_CAPTION_ADAPTER.
#
# Two ceilings, deliberately:
#   * SPEED — a model that fits in RAM can still be unusable. CPU-only boxes
#     get a tier matched to their cores, because "it fits" and "it answers
#     before the operator gives up" are different questions.
#   * TESTED — never suggest past the envelope this agent has actually been
#     exercised with. "This machine CAN run a bigger model" is detectable;
#     "bigger will be BETTER at tool-calling and voice latency" is not, so
#     untested headroom stays a note in the menu, never a default.
#
# The tool-routing floor still applies: below ~1.5b the agent misroutes tools
# noticeably, so the tiny tier is only chosen where nothing else fits.
suggest_models() {
    compute_model_budget
    local cap_llm
    if [[ "$HW_ACCEL" != "cpu" ]]; then cap_llm=4        # GPU: the default too; nothing tested sits above it
    # 4+ cores: granite4:micro. Measured (MODELS_AND_LATENCY.md, "Measured
    # again"): 44/60 on the Investigate step where qwen3:1.7b scored 21/60,
    # because it looks before it decides; about twice the seconds a turn.
    elif (( HW_CORES >= 4 )); then      cap_llm=3        # CPU: granite4:micro
    else                                cap_llm=1        # weak CPU: the tiny tier
    fi
    (( cap_llm > HW_MODEL_BUDGET_GB )) && cap_llm=$HW_MODEL_BUDGET_GB

    local picked llm_ram
    picked=$(catalog_pick llm "$cap_llm")
    SUGGEST_LLM="${picked%%|*}"; llm_ram="${picked##*|}"
    if [[ -z "$SUGGEST_LLM" ]]; then
        # Nothing fits the budget. Suggest the smallest tested model anyway —
        # the operator may know something we do not (swap, a spare box, an
        # external Ollama) — and let the menu's own fit warning speak.
        SUGGEST_LLM="qwen2.5:0.5b"; llm_ram=1
    fi

    # Whatever the LLM did not take. A vision model this machine cannot hold
    # is worse than a smaller one: it evicts the LLM on every question.
    local remaining=$(( HW_MODEL_BUDGET_GB - llm_ram ))
    (( remaining < 0 )) && remaining=0
    # What to PRESELECT if the operator chooses ollamavlm against the
    # advice below (a Mac, say): the largest tested vision model the
    # leftover budget holds, speed be damned — they have already decided
    # to serve vision through Ollama — else the tested low-RAM pick, and
    # the menu's own fit warning speaks. Without this the vision menu
    # opened with a blank default, and Enter wrote an EMPTY
    # OLLAMA_VLM_MODEL into .env.
    picked=$(catalog_pick vlm "$remaining")
    SUGGEST_VLM_IF_CHOSEN="${picked%%|*}"
    [[ -z "$SUGGEST_VLM_IF_CHOSEN" ]] && SUGGEST_VLM_IF_CHOSEN="moondream"
    # On a weak CPU, serving vision through Ollama is slow enough to be a
    # worse experience than the small in-container model, whatever fits.
    if [[ "$HW_ACCEL" == "cpu" ]] && (( HW_CORES < 4 )); then remaining=0; fi
    # Vision gets a SPEED ceiling too, not just a RAM one — the same rule the
    # LLM already got. Without it every machine with room landed on the same
    # 4B model: it fits, so it wins, even CPU-only where a caption costs ~25 s
    # against ~1-2 s on a GPU. Fitting in RAM and answering before the
    # operator gives up are different questions.
    local vlm_speed_cap=9
    [[ "$HW_ACCEL" == "cpu" || "$HW_ACCEL" == "qualcomm" ]] && vlm_speed_cap=1        # CPU: the fast tier only
    picked=$(catalog_pick vlm "$remaining" "$vlm_speed_cap")
    SUGGEST_VLM="${picked%%|*}"
    # Vision through Ollama is a GPU path, full stop. Ollama's `moondream`
    # is the 1.8B checkpoint; served on a CPU it takes 30 s+ per image,
    # and core's enrichers give up at 15-20 s — so every visit cost the box
    # two cores of compute and saved nothing (#583). The moondream ADAPTER
    # is a 0.5B int8 build on onnxruntime in its own container: the same
    # VQA answers, roughly ten times faster on the same cores. Apple
    # Silicon is deliberately on the CPU side of this line: Metal makes
    # the LLM fast, but the adapter container runs in the Docker VM with
    # no GPU either way, and the 0.5B build is what fits that VM.
    if [[ "$HW_ACCEL" == "cuda" && -n "$SUGGEST_VLM" ]]; then
        SUGGEST_CAPTION_ADAPTER="ollamavlm"
        SUGGEST_CAPTION_REASON="an NVIDIA GPU serves vision through Ollama at ~1-2 s a frame"
    elif [[ "$HW_ACCEL" == "cuda" ]]; then
        SUGGEST_CAPTION_ADAPTER="moondream"
        SUGGEST_CAPTION_REASON="too little RAM left for an Ollama vision model beside the LLM"
        SUGGEST_VLM=""
    elif [[ "$HW_ACCEL" == "qualcomm" ]]; then
        # The Hexagon NPU runs Gemma 4 E2B through LiteRT-LM: 2.5 s a photo
        # warm on a Ventuno Q, where Ollama's qwen3-vl 2B on the same ARM
        # cores took 60–90 s and every caption outran core's deadline
        # (2026-11-05). start.sh's qualcomm flavour fills the same pick and
        # the -qualcomm tag; this keeps the installer's story consistent.
        SUGGEST_CAPTION_ADAPTER="litertlm"
        SUGGEST_CAPTION_REASON="the Qualcomm NPU runs Gemma 4 E2B at ~2.5 s a photo; a CPU vision model here takes a minute"
        SUGGEST_VLM=""
    else
        SUGGEST_CAPTION_ADAPTER="moondream"
        SUGGEST_CAPTION_REASON="no CUDA GPU: the in-container 0.5B moondream answers in seconds where Ollama's 1.8B takes 30 s+ a frame on CPU"
        SUGGEST_VLM=""
    fi
}

# suggest_enrichment_default <caption_adapter> → "true" | "false": should
# core describe every recorded visit (captions + colour/type descriptors)
# on this machine, with this captioner?
#
# The enrichers are ON by default in code, which is right when the
# captioner runs on a GPU and wrong when it runs on CPU: every finished
# visit is one caption plus two VQA questions, and a captioner that takes
# seconds per image on the cores the detector and recorder also need
# cannot keep up with a busy camera. The result on the field box was ~2
# cores burnt continuously for zero captions saved (#583). Frigate ships
# its equivalent off and per-camera opt-in for the same reason.
#
# "On a GPU" means the RESOLVED adapter, not the box: the only captioner
# that uses the GPU is ollamavlm proxying to a CUDA Ollama. A CUDA box
# that got the in-container moondream (too little RAM beside the LLM) or
# whose operator typed blip runs its captions on CPU like any other, and
# gets the CPU answer. Everything recorded while the flags are off is
# still describable later: turn both back on together with
# EVENTS_ENRICHMENT_BACKFILL=true and the sweep works through it.
suggest_enrichment_default() {
    local adapter="${1:-}"
    if [[ "$HW_ACCEL" == "cuda" && "$adapter" == "ollamavlm" ]]; then
        echo "true"
    elif [[ "$HW_ACCEL" == "qualcomm" && "$adapter" == "litertlm" ]]; then
        echo "true"            # the NPU captioner: seconds a photo, off the ARM cores
    else
        echo "false"
    fi
}

# configure_enrichment_flags → writes EVENTS_CAPTION_ENRICHMENT and
# EVENTS_DESCRIPTOR_ENRICHMENT. One question, both flags: they ride the
# same adapter and fail the same way, and an operator asked twice about
# "descriptors" and "captions" cannot tell them apart.
#
# What counts as "the operator's last answer": a value in a .env that
# existed before this run. On a fresh install .env was just copied from
# .env.example (prepare_environment sets FRESH_ENV), so the "true" found
# there is the example file's default and is ignored — otherwise the
# hardware default would never apply to the one install it was written
# for. A deliberately split pair (captions on, descriptors off) is kept
# as it is and said so; one yes/no cannot express it, and a reconfigure
# must not flatten a choice it cannot ask about. A GPU captioner is not
# asked at all: on is right there, and a prompt would only invite
# turning off the thing that makes search work.
configure_enrichment_flags() {
    local adapter suggested cur_c cur_d default
    adapter=$(env_get CAPTION_ADAPTER)
    suggested=$(suggest_enrichment_default "$adapter")
    cur_c=$(env_get EVENTS_CAPTION_ENRICHMENT)
    cur_d=$(env_get EVENTS_DESCRIPTOR_ENRICHMENT)
    if [[ "${FRESH_ENV:-false}" == "true" ]]; then cur_c=""; cur_d=""; fi
    if [[ -n "$cur_c" && -n "$cur_d" && "$cur_c" != "$cur_d" ]]; then
        ok "Keeping your split setting: captions=${cur_c}, descriptors=${cur_d} (edit .env to change)"
        return 0
    fi
    if [[ "$suggested" == "true" && -z "$cur_c" ]]; then
        env_set EVENTS_CAPTION_ENRICHMENT true
        env_set EVENTS_DESCRIPTOR_ENRICHMENT true
        local where="GPU"; [[ "$adapter" == "litertlm" ]] && where="NPU"
        ok "Visit descriptions (captions + colour/type) ON — ${adapter} on the ${where} keeps up with the visit rate"
        return 0
    fi
    default="n"
    [[ "${cur_c:-$suggested}" == "true" ]] && default="y"
    printf '\n'
    explain "Describe every recorded visit in the background (a caption plus colour/type questions per visit) so search matches words like 'white van'. Here the captioner (${adapter:-moondream}) runs on the CPU: it takes seconds per image and a busy camera outruns it, so the work burns CPU the detector and recorder need and saves nothing. Leave it off unless traffic is light. Anything recorded meanwhile can be described later: set both flags to true together with EVENTS_ENRICHMENT_BACKFILL=true." \
        "no" "$default" \
        "Hardware detected: ${HW_ACCEL}, captioner: ${adapter:-moondream}. Turn on later by setting EVENTS_CAPTION_ENRICHMENT=true and EVENTS_DESCRIPTOR_ENRICHMENT=true in .env."
    if ask_yes_no "Describe every recorded visit in the background?" "$default"; then
        env_set EVENTS_CAPTION_ENRICHMENT true
        env_set EVENTS_DESCRIPTOR_ENRICHMENT true
    else
        env_set EVENTS_CAPTION_ENRICHMENT false
        env_set EVENTS_DESCRIPTOR_ENRICHMENT false
    fi
}

# suggest_whisper_model → speech-to-text sized to the CPU that will run it.
# Transcription is on the voice critical path: a model that takes four
# seconds to transcribe "is anyone at the door" makes the agent feel broken,
# so weak machines get the fast tier and strong ones the accurate one.
suggest_whisper_model() {
    if   (( HW_CORES >= 8 && HW_RAM_GB >= 16 )); then echo "small.en"
    elif (( HW_CORES >= 4 )); then                    echo "base.en"
    else                                              echo "tiny.en"; fi
}

# ── Catalog-driven model menu ───────────────────────────────────────
# Renders examples/camera-agent/model_catalog.txt (kind|model|min_ram_gb|
# tested|speed|summary) as a numbered menu, annotated for the DETECTED
# hardware, with the hardware-sized suggestion preselected. The operator
# picks a number or types any Ollama model name. Falls back to a plain
# prompt when the catalog file is missing. Sets PICKED_MODEL.
pick_model_from_catalog() {
    local kind="$1" suggest="$2" label="$3"
    local catalog="examples/camera-agent/model_catalog.txt"
    PICKED_MODEL="$suggest"
    if [[ ! -f "$catalog" ]]; then
        ask_value "$label" "$suggest"
        PICKED_MODEL="$REPLY"
        return 0
    fi
    local -a names
    local line model min_ram tested speed summary idx=0 default_idx=""
    printf '\n  %s — pick a number, or type any Ollama model name:\n' "$label"
    while IFS='|' read -r k model min_ram tested speed summary; do
        [[ "$k" == "$kind" ]] || continue
        idx=$((idx + 1))
        names[$idx]="$model"
        local fit="" mark=""
        if (( HW_RAM_GB > 0 && min_ram > HW_MODEL_BUDGET_GB )); then
            # Against the BUDGET, not total RAM: a 4 GB model on an 8 GB box
            # "fits" only if you ignore the stack and the other model.
            fit="  [needs ~${min_ram} GB — only ~${HW_MODEL_BUDGET_GB} GB free for models]"
        fi
        [[ "$model" == "$suggest" ]] && { mark="  ← suggested"; default_idx="$idx"; }
        printf '   %d. %-16s ~%sGB  %-8s %-8s %s%s%s\n' \
            "$idx" "$model" "$min_ram" "$speed" \
            "$([[ "$tested" == yes ]] && echo tested || echo untested)" \
            "$summary" "$fit" "$mark"
    done < <(grep -v '^#' "$catalog")
    # No suggestion matched a row (or none was given): default to the
    # first entry rather than show "[]" and accept an empty answer.
    if [[ -z "$default_idx" && -z "$suggest" && idx -ge 1 ]]; then
        default_idx=1
        PICKED_MODEL="${names[1]}"
    fi
    read -r -p "  ${label} [${default_idx:-$suggest}]: " REPLY || true
    REPLY="${REPLY:-${default_idx:-$suggest}}"
    if [[ "$REPLY" =~ ^[0-9]+$ ]] && (( REPLY >= 1 && REPLY <= idx )); then
        PICKED_MODEL="${names[$REPLY]}"
    elif [[ -n "$REPLY" ]]; then
        PICKED_MODEL="$REPLY"
    fi
}

# --- ollama runtime helpers (tested: test_installer_ollama_gate.sh) ---
# One probe, one waiter, one starter. These used to be five copy-pasted
# curl lines and — worse — "the binary is on PATH" was accepted as "the
# runtime is up". That is how a finished install ended up pointing the
# agent at a :11434 that answered nothing. The rule now lives in one
# place: ONLY A LIVE ENDPOINT COUNTS.
# 127.0.0.1, never "localhost": where localhost resolves to ::1 first
# (the Windows default, and some Linux /etc/hosts), a v4-only Ollama
# bind makes the probe time out and a RUNNING Ollama reads as dead.
OLLAMA_LOCAL_URL="http://127.0.0.1:11434"

ollama_endpoint_up() {
    curl -sf --max-time 2 "${OLLAMA_LOCAL_URL}/api/version" >/dev/null 2>&1
}

# ollama_installed → is the binary on PATH? Answers "should we offer to
# install it", and nothing else. Never "is it working".
ollama_installed() {
    command -v ollama >/dev/null 2>&1
}

# wait_for_ollama <seconds> — poll until it answers. Prints progress: a
# silent 60-second wait is indistinguishable from a hung installer, and
# the old 10-second SILENT poll declared defeat while the service was
# still coming up (reported from the field on a CUDA box).
wait_for_ollama() {
    local secs="${1:-60}" waited=0
    if ollama_endpoint_up; then
        return 0
    fi
    printf '  Waiting for Ollama to answer on :11434 (up to %ss)' "$secs"
    while (( waited < secs )); do
        sleep 2
        waited=$((waited + 2))
        printf '.'
        if ollama_endpoint_up; then
            printf ' up after %ss\n' "$waited"
            return 0
        fi
    done
    printf ' still silent\n'
    return 1
}

# try_start_ollama — actually start the service rather than printing a
# hint and hoping. Returns 0 only when a start was attempted and worked.
try_start_ollama() {
    if [[ "$PLATFORM" == "macOS" ]]; then
        if command -v brew >/dev/null 2>&1; then
            info "Starting Ollama (brew services start ollama)..."
            if brew services start ollama >/dev/null 2>&1; then
                return 0
            fi
        fi
        info "Starting the Ollama app..."
        open -a Ollama >/dev/null 2>&1
        return
    fi
    command -v systemctl >/dev/null 2>&1 || return 1
    if ask_yes_no "Start Ollama now (sudo systemctl start ollama)?" y; then
        if sudo systemctl start ollama; then
            return 0
        fi
        warn "systemctl start ollama failed."
    fi
    return 1
}

# ollama_start_diagnosis — what to look at when it will not come up. The
# old message ("start it: sudo systemctl start ollama") was wrong exactly
# when it mattered: the operator had already started it.
ollama_start_diagnosis() {
    if [[ "$PLATFORM" == "macOS" ]]; then
        warn "Open the Ollama app (or: brew services start ollama)."
        return 0
    fi
    if command -v systemctl >/dev/null 2>&1; then
        warn "ollama.service is: $(systemctl is-active ollama 2>/dev/null || echo unknown)"
        warn "See why:  journalctl -u ollama -n 20 --no-pager"
    else
        warn "Start it with:  ollama serve"
    fi
    return 0
}

# --- pending NVIDIA driver reboot (Linux) --------------------------
# Ollama's official installer installs a CUDA driver when it finds an
# NVIDIA card without one, and signs off with ">>> Reboot to complete
# NVIDIA CUDA driver install." Until that reboot nvidia-smi cannot talk
# to the GPU — so detect_llm_hardware read a 30 GB CUDA box as CPU-only
# and wrote a CPU-tier model into .env for a machine one reboot away
# from running something far bigger. That is the bug this flag exists
# for.
NVIDIA_REBOOT_PENDING=""

nvidia_hardware_present() {
    [[ "$PLATFORM" == "macOS" ]] && return 1
    if command -v lspci >/dev/null 2>&1; then
        if lspci 2>/dev/null | grep -qi nvidia; then
            return 0
        fi
    fi
    # No pciutils on a minimal server — ask the PCI bus directly.
    # 0x10de is NVIDIA's vendor id.
    grep -qil 0x10de /sys/bus/pci/devices/*/vendor 2>/dev/null
}

nvidia_driver_live() {
    command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1
}

# detect_nvidia_reboot_pending [installer-log] → sets NVIDIA_REBOOT_PENDING.
# Two signals: the installer's own wording, and the state it leaves
# behind (a card on the bus with no driver answering). The second is the
# backstop for the first — Ollama can reword its output, and the state
# is the thing that actually matters. Called ONLY right after Ollama's
# installer runs: on any other machine "an NVIDIA card with no live
# driver" could as easily mean nobody ever installed one, and telling
# that operator to reboot would be a guess.
detect_nvidia_reboot_pending() {
    local log="${1:-}"
    [[ "$PLATFORM" == "macOS" ]] && return 0
    if [[ -n "$log" && -f "$log" ]] && grep -qi "reboot to complete" "$log"; then
        NVIDIA_REBOOT_PENDING="yes"
    elif nvidia_hardware_present && ! nvidia_driver_live; then
        NVIDIA_REBOOT_PENDING="yes"
    fi
    return 0
}

# nvidia_reboot_notice — printed at detection AND again as the last
# thing before the stack starts. main() ends in `exec start.sh up`,
# after which this script never gets another word in, and compose output
# would bury a single early warning several screens up.
nvidia_reboot_notice() {
    printf '\n'
    warn "────────────────────────────────────────────────────────"
    warn "NVIDIA driver installed — THIS MACHINE NEEDS A REBOOT."
    warn ""
    warn "Until you reboot, nvidia-smi cannot see the GPU, so Ollama"
    warn "answers on the CPU or fails to start at all."
    warn ""
    warn "The models below are sized for the GPU you will have AFTER"
    warn "the reboot, not for the CPU-only machine this looks like"
    warn "right now."
    warn ""
    warn "When this finishes:"
    warn "    sudo reboot"
    warn "    cd ${PROJECT_ROOT} && ./start.sh up"
    warn "Every answer is already saved in .env — nothing to redo."
    warn "────────────────────────────────────────────────────────"
    printf '\n'
}

# check_ollama_bridge_reachable — probe :11434 from the address the
# CONTAINER will use, not from this shell.
#
# A host-local probe is not the test that matters. The agent runs in a
# container and reaches this machine through host.docker.internal, which
# on Linux Docker Engine is the bridge gateway (the `host-gateway` entry
# in docker-compose.camera-agent.yml). Ollama's Linux service binds
# 127.0.0.1, which answers localhost and REFUSES that gateway: a green
# install that fails on the very first question. Docker Desktop proxies
# host.docker.internal to the host loopback, so this is Linux Docker
# Engine's problem alone.
check_ollama_bridge_reachable() {
    local gw
    gw=$(docker network inspect bridge --format '{{range .IPAM.Config}}{{.Gateway}}{{end}}' 2>/dev/null || true)
    [[ -n "$gw" ]] || return 0
    if curl -sf --max-time 3 "http://${gw}:11434/api/version" >/dev/null 2>&1; then
        ok "Docker can reach Ollama at ${gw}:11434 — the address the agent uses."
        return 0
    fi
    warn "Ollama answers on localhost but REFUSES ${gw}:11434, which is what"
    warn "host.docker.internal resolves to inside the container. The agent"
    warn "would fail its first question with 'connection refused'."
    warn "Cause: Ollama's Linux service binds 127.0.0.1 by default."
    info ""
    info "The fix — a systemd drop-in that binds every interface:"
    info "    sudo mkdir -p /etc/systemd/system/ollama.service.d"
    info "    sudo tee /etc/systemd/system/ollama.service.d/10-opennvr-host.conf <<CONF"
    info "    [Service]"
    info '    Environment="OLLAMA_HOST=0.0.0.0:11434"'
    info "    CONF"
    info "    sudo systemctl daemon-reload && sudo systemctl restart ollama"
    info ""
    if ! ask_yes_no "Apply that now?" y; then
        warn "Skipped — apply it before first use, or the agent cannot reach Ollama."
        return 0
    fi
    if ! { sudo mkdir -p /etc/systemd/system/ollama.service.d \
           && printf '[Service]\nEnvironment="OLLAMA_HOST=0.0.0.0:11434"\n' \
              | sudo tee /etc/systemd/system/ollama.service.d/10-opennvr-host.conf >/dev/null \
           && sudo systemctl daemon-reload \
           && sudo systemctl restart ollama; }; then
        warn "Could not apply the drop-in — run the commands above by hand."
        return 0
    fi
    wait_for_ollama 30 || true
    if curl -sf --max-time 3 "http://${gw}:11434/api/version" >/dev/null 2>&1; then
        ok "Docker can now reach Ollama at ${gw}:11434."
    else
        warn "Still refused from ${gw}:11434 — the bind was not the only cause."
        warn "Check the host firewall:  sudo ufw allow in on docker0"
    fi
    return 0
}

choose_example() {
    EXAMPLE_NAME=""; EXAMPLE_COMPOSE=""; EXAMPLE_PROFILE=""
    env_set OPENNVR_EXAMPLE ""
    env_set OPENNVR_EXAMPLE_COMPOSE ""
    env_set OPENNVR_EXAMPLE_PROFILE ""

    printf '\n  ── Apps ───────────────────────────────────────────────\n'
    info "Apps add AI on top of the core NVR. Two run on every install already --"
    info "occupancy-counting and footage-search (opt out: OPENNVR_DEFAULT_APPS=off)."
    info "The Camera Agent lets you ask your cameras questions out loud or by chat."
    info "Everything listed here can also be installed later from Settings -> App Catalog."
    ask_yes_no "Pick apps to run from the first start?" n || return 0

    # The menu IS the App Catalog, not a directory listing. An earlier
    # version walked examples/*/ and stamped "[no Compose manifest]" on
    # anything without its own compose file -- which was every catalog
    # app (they share docker-compose.apps.yml), two weight-baking helper
    # images and two SDK tutorials that are not apps at all. Only the
    # Camera Agent, which has its own overlay, ever showed as installable.
    local ids=() names=() summaries=() composes=() id title summary
    local name manifest choice index mark
    if manifest=$(find_example_compose camera-agent); then
        ids+=("camera-agent"); composes+=("$manifest")
        names+=("Camera Agent"); summaries+=("Ask your cameras questions -- voice or chat, on a local LLM.")
    fi
    while IFS=$'\t' read -r id title summary; do
        [[ -n "$id" ]] || continue
        ids+=("$id"); composes+=("docker-compose.apps.yml"); names+=("$title"); summaries+=("$summary")
    done < <(catalog_apps)
    [[ ${#ids[@]} -gt 0 ]] || { warn "No installable apps were found"; return 0; }

    # Default to the Camera Agent: the mode, LLM-runtime and model prompts
    # below all exist to serve it, and a default of 0 made Enter decline
    # the very thing this section had just finished pitching.
    local default_choice=0
    [[ "${ids[0]}" == "camera-agent" ]] && default_choice=1

    printf '\n  Available apps:\n'
    index=1
    for id in "${ids[@]}"; do
        mark=""
        (( index == default_choice )) && mark="  <- default"
        case "$id" in occupancy-counting|footage-search) mark="  [on by default]" ;; esac
        printf '  %2d. %-27s %s%s\n' "$index" "$id" "${names[$((index - 1))]}" "$mark"
        printf '      %-27s %s\n' "" "${summaries[$((index - 1))]}"
        index=$((index + 1))
    done
    printf '   0. Core stack and the default apps only\n\n'
    read -r -p "  Select apps, comma-separated [$default_choice]: " choice || true  # EOF-safe under set -e (see ask_* note)
    choice="${choice:-$default_choice}"
    choice="${choice//[[:space:]]/}"
    [[ "$choice" =~ ^[0-9]+(,[0-9]+)*$ ]] || die "Invalid selection"

    # Several apps may be picked at once. They are persisted the way
    # start.sh reads them back: comma-separated compose files (deduplicated
    # -- every catalog app is the one apps overlay) and comma-separated
    # profiles, one per app (each catalog app carries its own id as a
    # profile in docker-compose.apps.yml, so a pick starts that app and its
    # adapters and nothing else).
    local picked=() n seen=","
    IFS=',' read -r -a picked <<< "$choice"
    for n in "${picked[@]}"; do
        (( n == 0 )) && continue
        (( n >= 1 && n <= ${#ids[@]} )) || die "Selection out of range: $n"
        id="${ids[$((n - 1))]}"
        [[ "$seen" == *",$id,"* ]] && continue
        seen="$seen$id,"
        EXAMPLE_NAME="${EXAMPLE_NAME:+$EXAMPLE_NAME,}$id"
        EXAMPLE_PROFILE="${EXAMPLE_PROFILE:+$EXAMPLE_PROFILE,}$id"
        manifest="${composes[$((n - 1))]}"
        [[ ",$EXAMPLE_COMPOSE," == *",$manifest,"* ]] || EXAMPLE_COMPOSE="${EXAMPLE_COMPOSE:+$EXAMPLE_COMPOSE,}$manifest"
    done
    [[ -n "$EXAMPLE_NAME" ]] || return 0
    # The Camera Agent is the one app with prompts of its own below.
    name=""
    [[ ",$EXAMPLE_NAME," == *",camera-agent,"* ]] && name="camera-agent"
    if [[ "$name" == "camera-agent" ]]; then
        printf '\n'
        explain "Camera Agent runs in VOICE mode (speak, hear spoken answers) or CHAT mode (type, read answers). Voice adds Whisper speech-to-text and Piper text-to-speech; chat is lighter." \
            "pick one" "1 (voice)"
        ask_value "Camera Agent mode: 1=voice, 2=chat" "1"
        [[ "$REPLY" == "2" ]] && EXAMPLE_PROFILE="${EXAMPLE_PROFILE/camera-agent/camera-agent-chat}"

        printf '\n'
        # ── LLM runtime: bundled container vs the host machine ─────
        # Asked BEFORE the model prompts: where the LLM runs decides
        # which hardware the model suggestion below should be sized
        # for (host GPU/RAM vs the Docker VM's CPU-only allowance).
        # Host Ollama is the default on EVERY platform. On macOS and
        # Windows the Docker VM has no GPU access (no Metal/CUDA for
        # Linux guests), so the bundled container answers on plain CPU
        # — minutes per turn. On Linux the container can reach the GPU,
        # but only once the host toolkit is wired up, and it still
        # costs a 3.2 GB image plus a second model store beside the
        # Ollama the box likely already has. Host Ollama is the answer
        # that is right on all three, and the gate below installs and
        # starts it when it is missing rather than leaving a broken URL.
        local llm_default="2" host_ollama="" llm_where="container"
        if command -v curl >/dev/null 2>&1 && ollama_endpoint_up; then
            host_ollama="yes"
        fi
        explain "Where should the LLM run? Ollama running ON this machine uses the real GPU (Metal on Apple Silicon, CUDA on Linux) and skips a 3.2 GB image — the installer offers to set it up if you do not have it. In Docker on macOS/Windows the container CANNOT use the GPU at all: answers take minutes of pure CPU. Pick the bundled container only if you want the LLM compose-managed with everything else." \
            "pick one" "$llm_default (Ollama on this machine)"
        if [[ -n "$host_ollama" ]]; then
            ok "Found Ollama already running on this machine (:11434)"
        fi
        ask_value "LLM runtime: 1=bundled container, 2=Ollama on this machine / external URL" "$llm_default"
        if [[ "$REPLY" == "2" ]]; then
            llm_where="host"
            configure_value OLLAMA_EXTERNAL_URL "External LLM endpoint" "http://host.docker.internal:11434" \
                "Ollama-compatible endpoint the agent calls for the LLM. host.docker.internal reaches this machine from inside Docker." "yes" \
                "Native Ollama: http://host.docker.internal:11434 | LAN box: http://<ip>:11434"
            # --- ollama-availability gate (tested: test_installer_ollama_gate.sh) ---
            # Offer to install / start right here, so "external" never
            # means "broken until you read the docs". Warning-and-proceeding
            # is not enough: seen in the field on Linux, the installer
            # printed the download URL, carried on, and produced a finished
            # install whose agent pointed at :11434 with nothing listening.
            #
            # THE RULE: only a live endpoint counts. An earlier version of
            # this gate accepted `command -v ollama` as a runtime and
            # shipped exactly the dead-endpoint install it exists to
            # prevent — with a louder warning attached. The binary being on
            # PATH decides whether to OFFER an install; it never decides
            # whether the LLM works.
            if [[ -z "$host_ollama" ]]; then
                local ext_url ollama_ready=""
                ext_url=$(env_get OLLAMA_EXTERNAL_URL)
                case "$ext_url" in
                    ""|*host.docker.internal*|*localhost*|*127.0.0.1*)
                        # The endpoint is THIS machine — a local Ollama is
                        # genuinely required.
                        if ollama_installed; then
                            warn "Ollama is installed but not answering on :11434."
                            if try_start_ollama && wait_for_ollama 60; then
                                ok "Ollama is answering on :11434."
                                ollama_ready="yes"
                            else
                                ollama_start_diagnosis
                            fi
                        elif [[ "$PLATFORM" == "macOS" ]] && command -v brew >/dev/null 2>&1; then
                            if ask_yes_no "Ollama is not installed. Install it now with Homebrew?" y; then
                                if brew install ollama && brew services start ollama \
                                   && wait_for_ollama 60; then
                                    ok "Ollama installed and answering on :11434."
                                    ollama_ready="yes"
                                else
                                    warn "Install did not produce a live endpoint — https://ollama.com/download"
                                fi
                            fi
                        elif [[ "$PLATFORM" != "macOS" ]] && command -v curl >/dev/null 2>&1; then
                            if ask_yes_no "Ollama is not installed. Install it now (Ollama's official installer: curl -fsSL https://ollama.com/install.sh | sh)?" y; then
                                # Download THEN run — never `curl | sh` for the
                                # verdict: when curl fails, sh reads empty input
                                # and exits 0, so a dead network reads as a
                                # successful install and we ship the exact
                                # broken state this gate exists to prevent.
                                local _tmp _log
                                _tmp=$(mktemp); _log=$(mktemp)
                                # tee, not a bare run: the operator still watches
                                # it live AND we get to read what it said. Under
                                # `set -o pipefail` the pipeline still reports
                                # sh's real exit status, not tee's.
                                if curl -fsSL https://ollama.com/install.sh -o "$_tmp" \
                                   && sh "$_tmp" 2>&1 | tee "$_log"; then
                                    # ">>> Reboot to complete NVIDIA CUDA driver
                                    # install." is the line that made a 30 GB
                                    # CUDA box size itself as CPU-only.
                                    detect_nvidia_reboot_pending "$_log"
                                    rm -f "$_tmp" "$_log"
                                    if wait_for_ollama 60; then
                                        ok "Ollama installed and answering on :11434."
                                        ollama_ready="yes"
                                    elif ollama_installed \
                                         && try_start_ollama && wait_for_ollama 60; then
                                        ok "Ollama is answering on :11434."
                                        ollama_ready="yes"
                                    elif ollama_installed; then
                                        warn "Ollama is installed but will not answer on :11434."
                                        ollama_start_diagnosis
                                    else
                                        warn "The installer ran but ollama is still not available."
                                    fi
                                else
                                    rm -f "$_tmp" "$_log"
                                    warn "Install failed — get it from https://ollama.com/download"
                                fi
                            fi
                        fi
                        # A pending NVIDIA driver reboot is the one known
                        # cause of a dead endpoint that has a known remedy:
                        # the service comes up once the box reboots. Falling
                        # back to the bundled container here would hand a GPU
                        # machine the CPU runtime permanently. This is the
                        # ONLY way past this gate without a live endpoint,
                        # and it still takes an explicit yes.
                        if [[ -z "$ollama_ready" && "${NVIDIA_REBOOT_PENDING:-}" == "yes" ]]; then
                            nvidia_reboot_notice
                            if ask_yes_no "Keep Ollama on this machine (it starts after the reboot)?" y; then
                                ollama_ready="yes"
                            fi
                        fi
                        if [[ -z "$ollama_ready" ]]; then
                            # No local Ollama and none installed. Proceeding
                            # as-is ships an agent wired to a dead endpoint —
                            # the honest default is the runtime that works.
                            if ask_yes_no "Without Ollama on this machine that endpoint answers nothing. Use the bundled ollama container instead?" y; then
                                llm_where="container"
                                env_set OLLAMA_EXTERNAL_URL ""
                                ok "Switched to the bundled ollama container."
                            fi
                        fi
                        # The installer does NOT proceed without a working LLM
                        # runtime (operator decision, from the field). The only
                        # ways past this point are a verified Ollama here or an
                        # explicit switch to the bundled container — the first
                        # version of this gate kept a warn-and-continue exit,
                        # which was the original bug wearing a louder warning.
                        while [[ "$llm_where" == "host" && -z "$ollama_ready" ]]; do
                            local _resp=""
                            if ! read -r -p "  Install Ollama (https://ollama.com/download) in another terminal, then press Enter to re-check — or type 'container' to use the bundled runtime: " _resp; then
                                # Stdin ran dry (unattended run): hanging
                                # forever helps no one, and proceeding broken
                                # is the bug this gate exists to prevent.
                                # Take the runtime that works.
                                warn "No interactive input — using the bundled ollama container."
                                _resp="container"
                            fi
                            case "$_resp" in
                                container|c|C)
                                    llm_where="container"
                                    env_set OLLAMA_EXTERNAL_URL ""
                                    ok "Switched to the bundled ollama container."
                                    ;;
                                *)
                                    if ollama_endpoint_up; then
                                        ok "Ollama is answering on :11434."
                                        ollama_ready="yes"
                                    elif ollama_installed; then
                                        # Installed but silent: try to START it
                                        # rather than tell the operator to. The
                                        # old branch called this "ready" and
                                        # walked out of the loop with a dead
                                        # endpoint.
                                        warn "Ollama is installed but still not answering on :11434."
                                        if try_start_ollama && wait_for_ollama 60; then
                                            ok "Ollama is answering on :11434."
                                            ollama_ready="yes"
                                        else
                                            ollama_start_diagnosis
                                        fi
                                    else
                                        warn "Ollama is still not installed."
                                    fi
                                    ;;
                            esac
                        done
                        ;;
                    *)
                        # A remote endpoint (another box on the LAN). A local
                        # Ollama is irrelevant — do not nag about installing
                        # one; just check the endpoint actually answers.
                        if command -v curl >/dev/null 2>&1 \
                           && ! curl -sf --max-time 3 "${ext_url%/}/api/version" >/dev/null 2>&1; then
                            warn "Remote LLM endpoint ${ext_url} is not answering right now —"
                            warn "make sure it is up (and reachable from Docker) before first use."
                        fi
                        ;;
                esac
            fi
            # Reachability from the CONTAINER, not from this shell. Runs on
            # the already-running path too (host_ollama=yes skips everything
            # above) — that operator's bind is exactly as suspect, and it is
            # the commonest way to reach this point.
            if [[ "$llm_where" == "host" && "$PLATFORM" != "macOS" ]]; then
                case "$(env_get OLLAMA_EXTERNAL_URL)" in
                    ""|*host.docker.internal*|*localhost*|*127.0.0.1*)
                        if ollama_endpoint_up; then
                            check_ollama_bridge_reachable
                        fi
                        ;;
                    *) ;;   # a LAN box: not ours to probe or fix
                esac
            fi
            # --- end ollama-availability gate ---
        fi
        if [[ "$llm_where" == "host" ]]; then
            info "The bundled ollama container will be skipped entirely."
        else
            env_set OLLAMA_EXTERNAL_URL ""
        fi

        # ── Hardware-aware model suggestions ───────────────────────
        # Size the defaults for the machine that will actually run the
        # model. Suggestions only — type any Ollama model to override.
        detect_llm_hardware "$llm_where"
        suggest_models
        local llm_suggest vlm_suggest hw_desc
        llm_suggest="$SUGGEST_LLM"
        vlm_suggest="$SUGGEST_VLM"
        hw_desc="${HW_RAM_GB} GB RAM, ${HW_CORES} cores"
        case "$HW_ACCEL" in
            metal) hw_desc="Apple Silicon GPU (Metal), $hw_desc" ;;
            cuda)
                # Do not claim a GPU this box cannot use yet — say when.
                if [[ "${NVIDIA_REBOOT_PENDING:-}" == "yes" ]]; then
                    hw_desc="NVIDIA GPU (CUDA, after reboot), $hw_desc"
                else
                    hw_desc="NVIDIA GPU (CUDA), $hw_desc"
                fi
                ;;
            *)     hw_desc="CPU only, $hw_desc" ;;
        esac
        if [[ "$llm_where" == "container" && "$PLATFORM" == "macOS" ]]; then
            hw_desc="$hw_desc (Docker VM allowance)"
        fi
        ok "Detected: $hw_desc → ~${HW_MODEL_BUDGET_GB} GB for models after the stack"
        if [[ -n "$vlm_suggest" ]]; then
            ok "Suggesting ${llm_suggest} + ${vlm_suggest} (both stay resident)"
        else
            ok "Suggesting ${llm_suggest}; scene description via the in-container moondream adapter — ${SUGGEST_CAPTION_REASON}"
        fi

        printf '\n  ── Camera Agent models (all local, no API keys) ───────\n'
        explain "The local chat model that answers your questions; must support tool calling. The suggestion is sized for this machine ($hw_desc), capped at the largest model this agent is tested with — 'untested' entries are known-good models nobody has validated with THIS agent yet." \
            "yes" "$llm_suggest"
        pick_model_from_catalog llm "$llm_suggest" "Local LLM model (Ollama)"
        env_set OLLAMA_MODEL "$PICKED_MODEL"
        # The agent's start-up pre-warm (prompt + tools through the LLM once)
        # is seconds on a GPU and minutes of every core on a CPU box: off there.
        if [[ "$HW_ACCEL" == "cuda" ]]; then env_set LLM_PREWARM true; else env_set LLM_PREWARM false; fi
        # Pull offer AFTER the model choice, so it pulls what was chosen.
        if [[ "$llm_where" == "host" ]]; then
            local ext_model
            ext_model=$(env_get OLLAMA_MODEL); ext_model=${ext_model:-$llm_suggest}
            # Gate on the ENDPOINT, not the binary: `ollama pull` needs a
            # running server, so with a dead :11434 (a pending driver reboot,
            # say) the binary check only bought a noisy failure.
            if ollama_endpoint_up; then
                if ollama list 2>/dev/null | awk 'NR>1{print $1}' | grep -qx "$ext_model"; then
                    ok "Model ${ext_model} is already available on this machine."
                elif ask_yes_no "Pull the model now (ollama pull ${ext_model})?" y; then
                    ollama pull "$ext_model" \
                        || warn "Pull failed — run 'ollama pull ${ext_model}' manually before first use."
                else
                    warn "Before first use:  ollama pull ${ext_model}"
                fi
            else
                if [[ "${NVIDIA_REBOOT_PENDING:-}" == "yes" ]]; then
                    warn "Ollama is not answering yet. AFTER THE REBOOT, pull the model:"
                else
                    warn "Ollama is not answering, so nothing can be pulled yet."
                    warn "Before first use, ON THIS MACHINE:"
                fi
                warn "    ollama pull ${ext_model}"
                if [[ "$(env_get CAPTION_ADAPTER)" == "ollamavlm" ]]; then
                    warn "    ollama pull $(env_get OLLAMA_VLM_MODEL)"
                fi
            fi
        fi
        if [[ "$EXAMPLE_PROFILE" == "camera-agent" ]]; then
            configure_value WHISPER_MODEL_SIZE "Whisper speech-to-text model" \
                "$(suggest_whisper_model)" \
                "Transcribes your spoken questions (voice mode only). Sized for this machine — transcription is on the voice critical path, so weak boxes get the fast tier." "yes" \
                "tiny.en (fastest) | base.en (balanced) | small.en (most accurate)."
        fi
        # When the LLM runs on a host Ollama WITH A CUDA GPU, the VLM belongs
        # there too: the ollamavlm adapter proxies scene questions to the
        # same GPU-fast Ollama. Same adapter contract, same audited KAI-C
        # path — only where the weights execute changes. Everywhere else —
        # CPU, Apple Silicon, the bundled container — the in-container
        # moondream adapter is the default: suggest_models explains why
        # (Ollama's 1.8B moondream on CPU is what burnt two cores for
        # nothing in #583). ...and only if there is RAM for it: both
        # Ollama models stay resident, so proxying vision to an Ollama that
        # cannot hold both means every scene question evicts the chat model.
        local caption_default="moondream"
        if [[ "$llm_where" == "host" && "$SUGGEST_CAPTION_ADAPTER" == "ollamavlm" ]]; then
            caption_default="ollamavlm"
        elif [[ "$SUGGEST_CAPTION_ADAPTER" == "litertlm" ]]; then
            caption_default="litertlm"
        fi
        configure_caption_adapter "$caption_default"
        # ollamavlm chosen → suggest a VLM sized like the LLM was.
        if [[ "$(env_get CAPTION_ADAPTER)" == "ollamavlm" ]]; then
            # Chosen where it was not suggested (no CUDA GPU, or no RAM
            # left): still preselect something real, sized to what is
            # left, so Enter never writes an empty model name.
            [[ -z "$vlm_suggest" ]] && vlm_suggest="$SUGGEST_VLM_IF_CHOSEN"
            explain "Multimodal Ollama model the ollamavlm adapter uses for scene questions; the adapter auto-pulls it. qwen3-vl:2b-instruct (measured: no false yeses, the best counter) is suggested on an accelerator; moondream is the tested CPU pick." \
                "yes" "$vlm_suggest"
            pick_model_from_catalog vlm "$vlm_suggest" "Vision model (Ollama)"
            env_set OLLAMA_VLM_MODEL "$PICKED_MODEL"
        fi

        # ── Describing every recorded visit: on for a GPU, asked on CPU ──
        # The captioner just chosen is also what core calls, in the
        # background, for EVERY finished visit (a caption + two colour/type
        # questions) so search can match "white van" and the agent can
        # answer "did a blue car come?". On a CUDA box that costs ~1-2 s a
        # visit and stays on. With a CPU captioner — which is every
        # adapter except ollamavlm on a CUDA Ollama — the same work takes
        # seconds per image and cannot keep up with a busy camera: the
        # field box spent two cores on it, continuously, and saved
        # nothing (#583). So it is offered here with the reason,
        # defaulting off, and a pre-existing .env keeps the last answer.
        # After CAPTION_ADAPTER on purpose: the answer depends on it.
        configure_enrichment_flags
        ENRICHMENT_ASKED=true
    fi
    if [[ "$EXAMPLE_NAME" != "camera-agent" ]]; then
        # Catalog apps are not prompted here: their knobs (cameras, zones,
        # thresholds) live in the App Catalog's config form after start,
        # and prompt_overlay_defaults over the shared apps overlay would
        # ask about every image tag of every app, chosen or not.
        info "Catalog apps take their cameras, zones and thresholds from"
        info "Settings -> App Catalog once the stack is up."
    fi
    env_set OPENNVR_EXAMPLE "$EXAMPLE_NAME"
    env_set OPENNVR_EXAMPLE_COMPOSE "$EXAMPLE_COMPOSE"
    env_set OPENNVR_EXAMPLE_PROFILE "$EXAMPLE_PROFILE"
    ok "Selected $EXAMPLE_NAME ($EXAMPLE_PROFILE)"
    if [[ "$name" == "camera-agent" ]]; then
        info "The local LLM model downloads on first start — usually the slowest step."
    fi
}

# ── Docker VM allowance check (macOS; Windows equivalent in install.ps1) ──
# On macOS/Windows every container shares ONE VM whose CPU/RAM allowance
# is a Docker Desktop setting — often left at a small default (half the
# cores, a few GB). detect-pipeline, the caption VLM, and postgres all
# live inside it. We CANNOT change that setting from here (it belongs to
# Docker Desktop and needs an Apply & Restart); what we can do is notice
# it is undersized for what was just selected and say exactly what to
# change. Thresholds: 6 GB / 4 CPUs for the core stack, 8 GB when a
# camera-agent example was selected with the BUNDLED LLM (the container
# LLM is the one big in-VM RAM consumer; with an external LLM the core
# threshold applies).
check_docker_vm_allowance() {
    [[ "$PLATFORM" == "macOS" ]] || return 0
    local vm_mem_gb vm_cpus host_mem_gb host_cpus
    vm_mem_gb=$(( $(docker info --format '{{.MemTotal}}' 2>/dev/null || echo 0) / 1073741824 ))
    vm_cpus=$(docker info --format '{{.NCPU}}' 2>/dev/null || echo 0)
    host_mem_gb=$(( $(sysctl -n hw.memsize 2>/dev/null || echo 0) / 1073741824 ))
    host_cpus=$(sysctl -n hw.ncpu 2>/dev/null || echo 0)
    (( vm_mem_gb > 0 && vm_cpus > 0 )) || return 0

    local need_mem=6
    if [[ ",$EXAMPLE_NAME," == *",camera-agent,"* && -z "$(env_get OLLAMA_EXTERNAL_URL)" ]]; then
        need_mem=8
    fi
    info "Docker VM allowance: ${vm_cpus} CPUs / ${vm_mem_gb} GB (this machine has ${host_cpus} CPUs / ${host_mem_gb} GB)."
    if (( vm_mem_gb < need_mem || vm_cpus < 4 )); then
        warn "That is on the small side for what you selected (recommended: ≥4 CPUs, ≥${need_mem} GB)."
        warn "OpenNVR cannot change this itself — raise it in Docker Desktop:"
        warn "  Settings → Resources → CPUs / Memory → Apply & restart,"
        warn "then re-run ./start.sh up. Containers share this allowance;"
        warn "detect-pipeline and the vision model are the main consumers."
        if (( host_mem_gb >= 16 )); then
            info "With ${host_mem_gb} GB in this machine, giving Docker $(( host_mem_gb / 2 )) GB is a safe choice."
        fi
    fi
}

# One-click app install/removal from Settings -> App Catalog
# (docs/APPS_INSTALL.md): a small helper container, the app-installer,
# holds the Docker socket and applies what an administrator clicks; the
# web app itself never touches Docker, and the helper acts only on apps
# from the curated catalog. Off, the catalog shows the command to run.
ask_one_click_apps() {
    local default=y
    [[ "$(env_get APP_INSTALLER)" == "off" ]] && default=n
    printf '\n  ── App Catalog ────────────────────────────────────────\n'
    info "Apps can be installed and removed with one click from Settings -> App Catalog."
    info "That runs a small helper container with access to Docker; it applies only"
    info "apps from the curated catalog. Without it the catalog shows a command to run."
    if ask_yes_no "Install and remove apps with one click?" "$default"; then
        env_set APP_INSTALLER on
        env_set APPS_INSTALL_ENABLED true
        ok "One-click apps: on (the app-installer starts with OpenNVR)"
    else
        env_set APP_INSTALLER off
        env_set APPS_INSTALL_ENABLED false
        info "One-click apps: off (later: APP_INSTALLER=on and APPS_INSTALL_ENABLED=true in .env, then ./start.sh up)"
    fi
}

# configure_caption_adapter <default> → the "which captioner" question and,
# for litertlm, the -qualcomm tag. Shared by the Camera Agent's block
# (which sizes its default against the LLM) and the plain install.
configure_caption_adapter() {
    local caption_default="$1"
    configure_value CAPTION_ADAPTER "Scene-description model" "$caption_default" \
        "Describes what a camera sees. moondream runs inside Docker (0.5B, answers questions, the right pick without a CUDA GPU — on CPU it is ~10x faster than Ollama's 1.8B moondream); blip runs inside Docker (plain captions only, fastest); ollamavlm proxies to your Ollama (only worth it on an NVIDIA GPU; needs an adapter tag newer than 0.1.3, and OLLAMA_EXTERNAL_URL without the Camera Agent); litertlm runs Gemma 4 E2B on the Qualcomm Hexagon NPU (Dragonwing / Snapdragon boards only; a 2.7 GB one-time download; the -qualcomm image tag, which start.sh fills in)." "yes" \
        "moondream | blip | ollamavlm | litertlm — all local."
    if [[ "$(env_get CAPTION_ADAPTER)" == "litertlm" && -z "$(env_get CAPTION_ADAPTER_TAG)" ]]; then
        # The NPU captioner is published only as a -qualcomm image. The
        # installer pulls the picked set a few lines below, and a pull of
        # litertlm-adapter:<ADAPTER_TAG> (no suffix) aborts the whole pull
        # with "not found" — the first fresh install of 0.1.11 on a Ventuno
        # Q died exactly there (2026-11-13). So the tag is pinned here,
        # where the choice is made, not deferred to start.sh (whose fill
        # also skipped it, see fill_qualcomm_captioner).
        local qtag; qtag="$(env_get ADAPTER_TAG)"
        qtag="${qtag:-latest}-qualcomm"
        env_set CAPTION_ADAPTER_TAG "$qtag"
        info "litertlm runs from the -qualcomm image: CAPTION_ADAPTER_TAG=${qtag}."
    fi
}

# Visit descriptions and search by meaning are core features: the
# captioner and the embedders run from docker-compose.apps.yml, which
# every stock install carries, so they are asked on EVERY install. Until
# the captioner moved there (2026-11-14) these questions lived inside the
# Camera Agent's block only, and a plain install kept .env.example's
# "true" for both description flags — harmless while nothing ran a
# captioner, and a CPU captioner on every visit the moment one did.
ENRICHMENT_ASKED=false
configure_descriptions_and_search() {
    if [[ "$ENRICHMENT_ASKED" != true ]]; then
        [[ -n "${HW_ACCEL:-}" ]] || detect_llm_hardware container
        # The captioner the flavour runs best, written only where .env has
        # none yet (a fresh file carries .env.example's value, not an
        # answer): Gemma on the Hexagon NPU on a Qualcomm board, the
        # in-container moondream everywhere else — ollamavlm needs an
        # Ollama, which without the agent means OLLAMA_EXTERNAL_URL.
        local suggested="moondream"
        [[ "$HW_ACCEL" == "qualcomm" ]] && suggested="litertlm"
        if [[ "${FRESH_ENV:-false}" == "true" || -z "$(env_get CAPTION_ADAPTER)" ]]; then
            env_set CAPTION_ADAPTER "$suggested"
            [[ "$suggested" == "litertlm" ]] || env_set CAPTION_ADAPTER_TAG ""
        fi
        printf '\n  ── Visit descriptions and search ──────────────────────\n'
        configure_enrichment_flags
        if [[ "$(env_get EVENTS_CAPTION_ENRICHMENT)" == "true" ]]; then
            configure_caption_adapter "$(env_get CAPTION_ADAPTER)"
        fi
        ENRICHMENT_ASKED=true
    fi
    configure_embeddings_flag
    configure_voice_search
}

# configure_voice_search → writes VOICE_SEARCH. Speaking a search into the
# search page needs the speech-to-text adapter (docker-compose.apps.yml,
# profile `voice`), which start.sh starts when this is on. The voice
# agent carries the same adapter, so with it picked the answer is on and
# nothing is asked. Default on where the adapter has the Qualcomm NPU
# (Whisper on the Hexagon, 361 ms an utterance measured on a Ventuno Q),
# off on the CPU, where a speech model stays loaded for the odd spoken
# search. An existing .env keeps the operator's last answer.
configure_voice_search() {
    if [[ ",${EXAMPLE_PROFILE:-}," == *,camera-agent,* ]]; then
        env_set VOICE_SEARCH on
        ok "Voice search: on (the Camera Agent's speech adapter serves the search page too)"
        return 0
    fi
    local cur default="n" where
    cur=$(env_get VOICE_SEARCH)
    [[ "${FRESH_ENV:-false}" == "true" ]] && cur=""
    if [[ -n "$cur" ]]; then
        [[ "$cur" == "on" ]] && default="y"
    elif [[ "${HW_ACCEL:-cpu}" == "qualcomm" ]]; then
        default="y"
    fi
    if [[ "${HW_ACCEL:-cpu}" == "qualcomm" ]]; then
        where="Whisper on the Hexagon NPU, under half a second an utterance"
    else
        where="a speech model on the CPU, loaded all the time for the odd spoken search — leave it off on a small box"
    fi
    printf '\n'
    explain "Voice search: speak a search into the search page instead of typing it; the clip is transcribed on this box and nothing leaves it. The speech adapter runs in its own container, here ${where}." \
        "no" "$default" \
        "Hardware detected: ${HW_ACCEL:-cpu}. Turn on later: VOICE_SEARCH=on in .env, then ./start.sh up."
    if ask_yes_no "Voice search (speak your searches)?" "$default"; then
        env_set VOICE_SEARCH on
        ok "Voice search: on"
    else
        env_set VOICE_SEARCH off
        info "Voice search: off (later: VOICE_SEARCH=on in .env, then ./start.sh up)"
    fi
}

# configure_embeddings_flag → writes EVENTS_EMBED_ENRICHMENT. One picture
# vector per visit, so Footage Search finds "a person by the gate at
# night" from the frame itself. The embedder is its own container in
# docker-compose.apps.yml; start.sh starts it whenever the flag is true.
# Default on where the embedder has an accelerator (the Qualcomm NPU),
# off on the CPU, where it is a model call per visit beside detection and
# recording. A "no" is written as false and start.sh's qualcomm fill
# keeps it (it fills only an empty flag). An existing .env keeps the
# operator's last answer.
configure_embeddings_flag() {
    local cur default="n" where
    cur=$(env_get EVENTS_EMBED_ENRICHMENT)
    [[ "${FRESH_ENV:-false}" == "true" ]] && cur=""
    if [[ -n "$cur" ]]; then
        [[ "$cur" == "true" ]] && default="y"
    elif [[ "${HW_ACCEL:-cpu}" == "qualcomm" ]]; then
        default="y"
    fi
    if [[ "${HW_ACCEL:-cpu}" == "qualcomm" ]]; then
        where="on the Hexagon NPU, cheap beside the detector"
    else
        where="on the CPU, a model call per visit beside detection and recording — leave it off unless traffic is light"
    fi
    printf '\n'
    explain "Search by meaning: one picture vector per visit, so Footage Search finds 'a person by the gate at night' from the frame itself, not only from labels and plates. The embedder runs in its own container, here ${where}. Visits recorded while it is off can be embedded later from Footage Search -> Configure -> Backfill history." \
        "no" "$default" \
        "Hardware detected: ${HW_ACCEL:-cpu}. Turn on later: EVENTS_EMBED_ENRICHMENT=true in .env, then ./start.sh up. Cameras are picked in Footage Search -> Configure -> Cameras."
    if ask_yes_no "Search by meaning (frame embeddings)?" "$default"; then
        env_set EVENTS_EMBED_ENRICHMENT true
        ok "Search by meaning: on (pick the cameras in Footage Search -> Configure -> Cameras)"
    else
        env_set EVENTS_EMBED_ENRICHMENT false
        info "Search by meaning: off (later: EVENTS_EMBED_ENRICHMENT=true in .env, then ./start.sh up)"
    fi
}

# Network steps (image pulls, builds that fetch base images, `compose up`)
# are tried again: one DNS blip or one dropped connection used to end the
# whole install with Docker's raw error (installation review, 2026-12-02:
# three of six fresh installs on a Wi-Fi board died that way). Docker keeps
# what was already downloaded, so another attempt continues where the last
# one stopped. OPENNVR_RETRY_DELAYS: seconds before each further attempt.
with_retry() {
    local what="$1"; shift
    local delays attempt=1 rc total wait
    read -r -a delays <<<"${OPENNVR_RETRY_DELAYS:-10 30}"
    total=$(( ${#delays[@]} + 1 ))
    while :; do
        if "$@"; then return 0; else rc=$?; fi
        if (( attempt >= total )); then
            echo "  ✗ $what failed $total times (exit $rc)." >&2
            return "$rc"
        fi
        wait=${delays[$((attempt - 1))]}
        echo "  ⚠ $what failed (attempt $attempt of $total). Trying again in ${wait}s; what was already downloaded is kept." >&2
        sleep "$wait"
        attempt=$((attempt + 1))
    done
}

pull_and_build() {
    printf '\n'
    info "First-time setup downloads several container images (and, for the"
    info "Camera Agent, a local LLM model of ~1 GB). Depending on your network"
    info "this can take 8-15 minutes. Later starts are much faster — everything"
    info "is cached, so you only pay this cost once."
    check_image_architectures
    printf '\n'
    info "Pulling the OpenNVR core stack..."
    run_step "Downloading the OpenNVR images"
    with_retry "Downloading the OpenNVR images" docker compose -f "$BASE_COMPOSE" pull --ignore-buildable

    choose_example
    configure_descriptions_and_search
    ask_one_click_apps
    check_docker_vm_allowance
    COMPOSE_ARGS=(-f "$BASE_COMPOSE")
    if [[ -n "$EXAMPLE_COMPOSE" ]]; then
        local f p
        for f in ${EXAMPLE_COMPOSE//,/ }; do COMPOSE_ARGS+=(-f "$f"); done
        # External-LLM overlay, same condition as compose_args in start.sh.
        # Without it the bundled ollama/ollama-model-pull services are still
        # in an ACTIVE profile here, so `pull` downloads the 3.7 GB
        # ollama/ollama image for containers the launcher then never starts.
        if [[ -n "$(env_get OLLAMA_EXTERNAL_URL)" && "$EXAMPLE_COMPOSE" == *camera-agent.yml* ]]; then
            COMPOSE_ARGS+=(-f docker-compose.camera-agent.external-llm.yml)
        fi
        # The agent depends on the captioner, defined in the apps file
        # (same rule as compose_args in start.sh).
        if [[ ",$EXAMPLE_COMPOSE," == *,docker-compose.camera-agent.yml,* && ",$EXAMPLE_COMPOSE," != *,docker-compose.apps.yml,* ]]; then
            COMPOSE_ARGS+=(-f docker-compose.apps.yml)
        fi
        for p in ${EXAMPLE_PROFILE//,/ }; do COMPOSE_ARGS+=(--profile "$p"); done
        info "Pulling images for $EXAMPLE_NAME..."
        run_step "Downloading the images for $EXAMPLE_NAME"
        with_retry "Downloading the images for $EXAMPLE_NAME" docker compose "${COMPOSE_ARGS[@]}" pull --ignore-buildable
    fi
    # The app-installer has no published image; build it here with the
    # rest rather than at the first ``start.sh up``.
    if [[ "$(env_get APP_INSTALLER)" == "on" && -f docker-compose.installer.yml ]]; then
        COMPOSE_ARGS+=(-f docker-compose.installer.yml --profile app-installer)
    fi
    info "Building services that do not publish a pre-built image..."
    run_step "Building the services that have no published image"
    with_retry "Building the services that have no published image" docker compose "${COMPOSE_ARGS[@]}" build
    run_step ""
}

# ── A log of every install and start ─────────────────────
# Installation review (2026-12-02), P0-4: after a failed install the user
# had only the terminal's scrollback. Every install and start now writes
# what the terminal showed to data/logs/<command>-<time>.log (mode 600,
# colour codes stripped, the newest 20 kept) and says where at the start.
# What a person types is not in it: input is not captured, so a typed
# secret never reaches the file. The first script of a run starts the log;
# the ones it hands over to (start.sh → install.sh → start.sh up) find
# OPENNVR_LOG_FILE set and append to the same file.
#
# Whether output was a terminal is decided BEFORE it is sent through tee;
# the prompts' terminal checks use stdout_tty, not `[ -t 1 ]`, which is
# false from then on.
stdout_tty() { [ "${OPENNVR_STDOUT_TTY:-}" = 1 ] || [ -t 1 ]; }
start_run_log() {
    local kind="$1" dir="data/logs" log old
    # Whatever happens below, a failure is reported and the log closed.
    trap on_run_exit EXIT
    # Handed over by an earlier script of this run: the log is already open.
    [ -n "${OPENNVR_LOG_FILE:-}" ] && return 0
    # Cannot log (a missing tool, a read-only folder): carry on without.
    command -v date >/dev/null 2>&1 && command -v tee >/dev/null 2>&1 \
        && command -v sed >/dev/null 2>&1 || return 0
    mkdir -p "$dir" 2>/dev/null || return 0
    log="$dir/$kind-$(date +%Y%m%d-%H%M%S).log"
    ( umask 077; : > "$log" ) 2>/dev/null || return 0
    [ -t 1 ] && export OPENNVR_STDOUT_TTY=1
    export OPENNVR_LOG_FILE="$PWD/$log"
    exec > >(tee -a "$log") 2>&1
    export OPENNVR_LOG_PID=$!
    echo "  Log of this run: $log"
    ls -1t "$dir"/*.log 2>/dev/null | tail -n +21 | while IFS= read -r old; do rm -f -- "$old"; done
    return 0
}
# At exit: stop writing, let tee take the last lines, then strip the colour
# codes from the file. Without the wait the terminal saw everything and the
# file lost the end: the shell exited (and a terminal session closed) before
# tee had written it. A run handed over with exec keeps the same process but
# not its children, so this waits by PID, not with `wait`.
close_run_log() {
    local i log="${OPENNVR_LOG_FILE:-}"
    exec 1>&- 2>&-
    if [ -n "${OPENNVR_LOG_PID:-}" ]; then
        for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25; do
            kill -0 "$OPENNVR_LOG_PID" 2>/dev/null || break
            sleep 0.2
        done
    fi
    [ -n "$log" ] && [ -f "$log" ] || return 0
    ( umask 077
      sed -E 's/\x1b\[[0-9;?]*[A-Za-z]//g; s/\r$//' "$log" > "$log.tmp" 2>/dev/null && mv -f "$log.tmp" "$log"
    ) 2>/dev/null
    return 0
}

# ── When a step fails: what failed and what to do ────────
# Installation review (2026-12-02), P0-5: a failed pull or build ended the
# install with Docker's raw error and nothing else. The long steps that can
# fail are named (run_step); if the script exits with an error while one is
# running, a short report says which step, the likely cause read from the
# log, where the log is, and that running the same command again continues.
# Failures outside a named step already print their own message.
RUN_STEP=""
run_step() { RUN_STEP="$1"; }
failure_cause() {   # $1: the log file. Prints one sentence, or nothing.
    local tail
    tail=$(tail -n 300 "$1" 2>/dev/null) || return 0
    case "$tail" in
        *"o space left on device"*)
            echo "the disk is full. Free some space (\`docker system df\` shows what Docker holds), then run it again." ;;
        *"toomanyrequests"*|*"rate limit"*)
            echo "the image registry is refusing for now (rate limit). Wait a few minutes, then run it again." ;;
        *"permission denied while trying to connect to the Docker daemon"*|*"docker.sock: connect: permission denied"*)
            echo "this user may not use Docker. Log out and in again after joining the docker group, then run it again." ;;
        *"port is already allocated"*|*"address already in use"*)
            echo "a port OpenNVR needs is taken by another program. Stop that program, then run it again." ;;
        *"server misbehaving"*|*"Temporary failure in name resolution"*|*"no such host"*|*"i/o timeout"*|*"connection timed out"*|*"connection reset by peer"*|*"TLS handshake timeout"*|*"failed to do request"*|*"failed to copy"*|*"unexpected EOF"*)
            echo "the network: a download could not reach its server. Check this machine's internet connection and DNS, then run it again." ;;
    esac
}
report_failure() {  # $1: the exit status
    local rc="$1" cause=""
    [ "$rc" -ne 0 ] && [ -n "$RUN_STEP" ] || return 0
    if [ -n "${OPENNVR_LOG_FILE:-}" ]; then
        sleep 0.5                                   # let tee catch up with the error
        cause=$(failure_cause "$OPENNVR_LOG_FILE")
    fi
    echo ""
    if [ "$rc" -eq 130 ]; then                       # Ctrl-C: nothing to diagnose
        echo "  ✗ OpenNVR did not finish: \"$RUN_STEP\" was stopped."
        cause=""
    else
        echo "  ✗ OpenNVR did not finish: \"$RUN_STEP\" failed (exit $rc)."
    fi
    [ -n "$cause" ] && echo "    Likely cause: $cause"
    [ -n "${OPENNVR_LOG_FILE:-}" ] && echo "    Everything above is in ${OPENNVR_LOG_FILE#"$PWD"/}"
    echo "    Run the same command again: it continues where it stopped and keeps what was downloaded."
    return 0
}
on_run_exit() {
    local rc=$?
    report_failure "$rc"
    close_run_log
    return 0
}

main() {
    # Run on its own (./scripts/install.sh); from start.sh the log is open.
    start_run_log install
    banner
    printf '  OpenNVR interactive installer\n\n'
    # Over SSH, a dropped connection kills this run part-way (#1098).
    if [[ -n "${SSH_CONNECTION:-}${SSH_TTY:-}" && -z "${TMUX:-}" && -z "${STY:-}" ]]; then
        warn "You are installing over SSH. If the connection drops, the installer stops."
        info "Running it inside tmux or screen avoids that; if it does stop, run ./start.sh"
        info "again and it offers to finish the setup where it stopped."
        printf '\n'
    fi
    detect_platform
    check_prerequisites
    prepare_environment
    pull_and_build
    # The host agent (docs/HOST_AGENT.md): USB webcams on this machine and its
    # own CPU/memory/disk/temperature readings. `up` installs it when
    # HOST_AGENT=on (on Linux it asks for sudo once, for the systemd unit).
    if [[ "$(uname -s)" == "Linux" ]]; then
        # On Linux a webcam needs no host install: MediaMTX serves it with the
        # device passed into its container (docker-compose.webcams.yml).
        # Yes by default (#904): a webcam plugged in later just works. Only an
        # .env that already says off keeps no as its answer.
        local wc_default=y
        [[ "$(env_get WEBCAMS)" == "off" ]] && wc_default=n
        if ask_yes_no "Use USB webcams plugged into this machine as cameras?" "$wc_default"; then
            env_set WEBCAMS on; ok "USB webcams: on (Add Camera → Webcam lists them)"
        else
            env_set WEBCAMS off; info "USB webcams: off (later: WEBCAMS=on in .env, then ./start.sh up)"
        fi
        env_set HOST_AGENT off
        # Discovery by multicast needs the host's network; a small container
        # on it does that on Linux with nothing to install.
        env_set LAN_DISCOVERY on; ok "Camera discovery by multicast: on (a prober on the host's network)"
    else
        # Docker Desktop cannot see USB: the host agent streams webcams from
        # the host and reports the machine's own CPU/memory/disk readings.
        local ha_default=y
        [[ "$(env_get HOST_AGENT)" == "off" ]] && ha_default=n
        if ask_yes_no "Install the OpenNVR host agent (USB webcams on this machine, its real CPU/memory/disk readings)?" "$ha_default"; then
            env_set HOST_AGENT on; ok "Host agent: installed when OpenNVR starts"
        else
            env_set HOST_AGENT off; info "Host agent: off (later: ./start.sh host-agent install)"
        fi
    fi
    # The runner behind OpenNVR Updates in the app: `up` installs it (one
    # sudo on Linux). The policy starts as automatic: releases install by
    # themselves at night, with a backup and rollback; the app can change that.
    if [[ "$(env_get UPDATE_RUNNER)" == "off" ]]; then
        info "Update runner: off (later: ./start.sh auto-update enable)"
    else
        env_set UPDATE_RUNNER on
        ok "Update runner: installed when OpenNVR starts; releases install by themselves at night (change this in Configuration → OpenNVR Updates)"
    fi
    # No working RTC (many boards): `up` makes Docker wait for NTP at boot,
    # so cameras never start recording on the time saved at shutdown (#1023).
    if [[ "$(uname -s)" == "Linux" ]]; then
        # shellcheck source=scripts/time-sync.sh
        . "$PROJECT_ROOT/scripts/time-sync.sh"
        if ts_applicable && ! ts_rtc_usable && [[ "$(env_get TIME_SYNC_WAIT)" != "off" ]]; then
            ok "No working hardware clock: Docker will wait for NTP at boot, at most ${TS_WAIT_SECONDS} s (set up when OpenNVR starts; opt out: ./start.sh time-sync-wait disable)"
        fi
    fi
    # Every question is answered: an install that stops from here on is
    # complete as configured, and start.sh up can simply be run again.
    env_set SETUP_STATE done
    printf '\n  Configuration and images are ready. Starting OpenNVR...\n\n'
    # Last word before exec — after this, compose owns the terminal and a
    # notice printed 200 lines ago is gone.
    if [[ "${NVIDIA_REBOOT_PENDING:-}" == "yes" ]]; then
        nvidia_reboot_notice
    fi
    exec "$PROJECT_ROOT/start.sh" up
}
main "$@"