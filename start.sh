#!/usr/bin/env bash
# ============================================================
# OpenNVR - Smart Launcher (Linux / macOS)
# ============================================================
# One command does it all: run ./start.sh with no arguments. On a fresh
# checkout it launches the interactive installer (creates and configures .env,
# builds, and starts). On later runs it asks whether to start as-is or
# reconfigure. The sub-commands below are for scripted / power use.
#
# Usage:
#   ./start.sh              # smart start: install on first run, else start/reconfigure
#   ./start.sh --main       # first install of main's newest commit, not the last release
#   ./start.sh --ref REF    # first install of a branch, tag or commit (CI-built images)
#   ./start.sh up           # start now using the existing .env (no prompt)
#   ./start.sh build        # rebuild images and start
#   ./start.sh install      # re-run the interactive installer (reconfigure)
#   ./start.sh reconfigure  # alias for install
#   ./start.sh down         # stop all services
#   ./start.sh logs         # tail logs
#   ./start.sh status       # show container status
#   ./start.sh validate     # run pre-flight checks only
#   ./start.sh prune        # remove image tags from earlier releases (disk)
#   ./start.sh token        # re-print the first-time setup token
#   ./start.sh update       # update to the latest release (scripts/update-host.sh)
#   ./start.sh auto-update enable|disable|status   # the runner for in-app updates
#   ./start.sh time-sync-wait enable|disable|status   # no RTC: Docker waits for NTP at boot
#   ./start.sh host-agent install|uninstall|status|logs   # USB webcams + host monitoring
#   ./start.sh uninstall    # remove OpenNVR, apps, data and footage (typed confirmation; --dry-run first)
# ============================================================

set -e

# ── A build that changed nothing gives the same image ─────
# BuildKit attaches a provenance record to every image it builds, and the
# record carries the time of the build. On a Docker that keeps images in
# containerd (the default for new installs since Docker 29) that record is
# part of the image's id, so a build with nothing to do still produced a
# new id. Compose 2.24 takes a new id as a new image: on a Ventuno Q
# (2026-12-21) every ./start.sh replaced MediaMTX and the app installer,
# whose images are built on each start, and with MediaMTX everything that
# depends on it: core, the detector, nginx, nine containers in all, with
# recording and detection stopped for the restart. The images built here
# are used on this machine only; nothing reads the record. Without it an
# unchanged build keeps its id and the containers stay. A value somebody
# set on purpose is kept.
export BUILDX_NO_DEFAULT_ATTESTATIONS="${BUILDX_NO_DEFAULT_ATTESTATIONS:-1}"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
BRIGHT_CYAN='\033[1;36m'
GRAY='\033[38;5;245m'
WHITE='\033[1;37m'
NC='\033[0m'

# ── Detect OS ──────────────────────────────────────────────
# All supported platforms use the canonical bridge-networked stack.
# Camera discovery must use explicit IPs or unicast subnet scanning;
# multicast WS-Discovery and host-network Compose are not supported.
OS="$(uname -s)"
case "$OS" in
  Linux*)
    COMPOSE_FILE="docker-compose.yml"
    OS_LABEL="Linux (standard stack — bridge networking + TLS edge)"
    ;;
  Darwin*)
    COMPOSE_FILE="docker-compose.yml"
    OS_LABEL="macOS (bridge network mode)"
    ;;
  *)
    echo -e "${RED}Unsupported OS: $OS${NC}"
    echo "Please use start.ps1 on Windows."
    exit 1
    ;;
esac

# Operator escape hatch — pin a specific compose file regardless of
# OS detection. Useful for testing custom Compose overlays.
if [ -n "${OPENNVR_COMPOSE_FILE:-}" ]; then
    if [ -f "${OPENNVR_COMPOSE_FILE}" ]; then
        COMPOSE_FILE="${OPENNVR_COMPOSE_FILE}"
        OS_LABEL="${OS_LABEL} (overridden via OPENNVR_COMPOSE_FILE)"
    else
        echo -e "${RED}OPENNVR_COMPOSE_FILE=${OPENNVR_COMPOSE_FILE} not found${NC}"
        exit 1
    fi
fi

# `./start.sh --main` / `./start.sh --ref <branch|tag|sha>`: a fresh install
# of that commit instead of the last release (see prepare_ref_install). Only
# with the default command.
INSTALL_REF=""
INSTALL_FLAG=""
case "${1:-}" in
    --main)
        INSTALL_REF=main; INSTALL_FLAG="--main"; shift
        if [ $# -gt 0 ]; then
            echo -e "${RED}--main goes alone: ./start.sh --main${NC}" >&2
            exit 1
        fi
        ;;
    --ref|--ref=*)
        if [ "$1" = "--ref" ]; then
            shift; INSTALL_REF="${1:-}"; [ $# -gt 0 ] && shift
        else
            INSTALL_REF="${1#--ref=}"; shift
        fi
        INSTALL_REF="${INSTALL_REF#origin/}"
        INSTALL_FLAG="--ref $INSTALL_REF"
        # It is handed to git: nothing git could read as an option or a range.
        if [ $# -gt 0 ] || ! [[ "$INSTALL_REF" =~ ^[A-Za-z0-9_][A-Za-z0-9._/-]*$ ]] \
           || [[ "$INSTALL_REF" == *..* ]]; then
            echo -e "${RED}--ref takes one branch, tag or commit: ./start.sh --ref <branch|tag|sha>${NC}" >&2
            exit 1
        fi
        ;;
esac

COMMAND="${1:-start}"

# ── Refuse to run under sudo ──────────────────────────────
# `sudo ./start.sh` leaves .env (written 0600 by root), the cert dirs and
# whatever git touches owned by root; every later run as the normal user
# then dies with ".env: Permission denied" and nothing can be read back
# until someone with sudo chowns the checkout (seen on a test box,
# 2026-11-02). Docker access comes from the docker group, not from root.
# A root shell (`sudo su`, `su -`) has no SUDO_USER but does the same damage
# when the checkout belongs to a normal user (seen on a Ventuno Q,
# #1407), so then the owner of the checkout is who should run it.
# A genuine root login with a root-owned checkout is left alone, and so is
# an owner with no account here (a bare uid, or nobody on a squashed NFS
# mount): there is no one to send the reader to. The update timer keeps
# running as the user it was enabled with; nobody would see it refused.
# OPENNVR_ALLOW_SUDO=1 overrides for the rare host that really must run
# this way.
RUN_AS=""
if [ "$(id -u)" = "0" ] && [ "${OPENNVR_ALLOW_SUDO:-}" != "1" ]; then
    if [ -n "${SUDO_USER:-}" ] && [ "${SUDO_USER}" != "root" ]; then
        RUN_AS="$SUDO_USER"
    elif [ "$COMMAND" != "update" ] || [ "${2:-}" != "--from-queue" ]; then
        RUN_AS=$(ls -ld . 2>/dev/null | awk '{print $3}')
        [[ "$RUN_AS" =~ ^(root|nobody|[0-9]+)$ ]] && RUN_AS=""
    fi
fi
if [ -n "$RUN_AS" ]; then
    if [ "$RUN_AS" = "${SUDO_USER:-}" ]; then
        echo -e "${RED}Do not run start.sh with sudo.${NC}" >&2
    else
        echo -e "${RED}Do not run start.sh from a root shell: this checkout belongs to ${RUN_AS}.${NC}" >&2
    fi
    echo -e "  ${GRAY}Files it writes (.env, certificates, the checkout) would belong to root and the${NC}" >&2
    echo -e "  ${GRAY}next ./start.sh as ${RUN_AS} would fail with '.env: Permission denied'.${NC}" >&2
    echo "" >&2
    if [ "$RUN_AS" = "${SUDO_USER:-}" ]; then
        echo -e "  Run it as ${RUN_AS} instead (add the user to the docker group if needed):" >&2
    else
        echo -e "  Leave the root shell (exit) and run it as ${RUN_AS} (add the user to the docker group if needed):" >&2
    fi
    echo -e "    ${CYAN}sudo usermod -aG docker ${RUN_AS} && newgrp docker${NC}" >&2
    echo -e "  If a previous root run already left root-owned files here, give them back first:" >&2
    echo -e "    ${CYAN}sudo chown -R ${RUN_AS}:$(id -gn "${RUN_AS}" 2>/dev/null || echo "${RUN_AS}") \"$(pwd)\"${NC}" >&2
    echo -e "  ${GRAY}(OPENNVR_ALLOW_SUDO=1 skips this check.)${NC}" >&2
    exit 1
fi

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

case "$COMMAND" in
    start|up|build|install|reconfigure|refresh-certs) start_run_log "$COMMAND" ;;
esac

# ── Helper: read a value from .env ────────────────────────
get_env_var() {
    # The value as compose reads it: an unquoted inline comment (" # …") and
    # surrounding whitespace are not part of it. .env.example writes
    # ``DETECT_ONNX_BACKEND=auto   # auto (cvdnn …)``, and the flavour logic
    # below matches that value against ``auto``.
    local key="$1"
    grep -E "^${key}=" .env 2>/dev/null | cut -d'=' -f2- | sed -E 's/[[:space:]]+#.*$//; s/^[[:space:]]+//; s/[[:space:]]+$//' | tr -d '"' | tr -d "'"
}

# The user is in the docker group, but this shell started before they joined
# it: usermod reaches new logins only, so these processes still lack the group
# and the socket refuses them. No usermod is needed, only a new shell.
docker_group_pending() {
    [[ " $(id -nG "$(id -un)" 2>/dev/null) " == *" docker "* ]] \
        && [[ " $(id -nG 2>/dev/null) " != *" docker "* ]]
}

# ── Helper: why `docker info` failed ─────────────────────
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

# The same, printed the way run_validate prints a failed check: the headline
# in red, the fix below it. Returns 0 when it printed (Docker is unusable).
report_docker_unavailable() {
    local reason
    reason=$(docker_unavailable_reason) || return 1
    echo -e "  ${RED}✗ ${reason%%$'\n'*}${NC}" >&2
    case "$reason" in *$'\n'*) printf '%s\n' "${reason#*$'\n'}" >&2 ;; esac
    return 0
}

# ── OpenNVR Accelerate: hardware flavour ───────────────────
# OPENNVR_ACCEL=auto|cpu|intel|qualcomm in .env (default auto). auto reads the host:
#   intel     Linux with an Intel render node (/sys/class/drm/renderD*, 0x8086)
#   qualcomm  Linux arm64 with the Hexagon compute DSP (/dev/fastrpc-cdsp):
#             Dragonwing / Snapdragon boards on Qualcomm's Ubuntu
#   cpu       everything else — the macOS/Windows Docker VMs expose no devices
# A flavour is an overlay + the matching image tag suffix (-intel, -qualcomm),
# see docker-compose.accel-*.yml. The Intel NPU overlay joins when
# /dev/accel/accel0 is present. The flavour only fills DETECT_* values .env leaves at the CPU
# default; an explicit operator value (qsv, a provider list) always wins.
# The flavour image must be pullable (or already local) before we commit to
# it: flavour tags ride the release (0.2.0-intel), so a main checkout pinned
# to an older CORE_TAG, or an air-gapped host, would otherwise die on
# `docker pull`. A missing image means cpu, said out loud — never a dead stack.
accel_image() {
    local img
    img=$(get_env_var "DETECT_PIPELINE_IMAGE")
    [[ -n "$img" ]] && { echo "$img"; return; }
    local tag; tag=$(get_env_var "CORE_TAG")
    echo "ghcr.io/open-nvr/detect-pipeline:${tag:-latest}-$1"
}
accel_image_available() {
    local img="$1"
    docker image inspect "$img" >/dev/null 2>&1 && return 0
    docker manifest inspect "$img" >/dev/null 2>&1
}
ACCEL_RESOLVED=""
detect_accel() {
    [[ -n "$ACCEL_RESOLVED" ]] && { echo "$ACCEL_RESOLVED"; return; }
    local want accel=cpu
    want=$(get_env_var "OPENNVR_ACCEL" | tr '[:upper:]' '[:lower:]')
    case "$want" in
        cpu|intel|qualcomm) accel="$want" ;;
        ""|auto)
            if [[ "$OS" == Linux* ]]; then
                local v
                for v in /sys/class/drm/renderD*/device/vendor; do
                    [[ -r "$v" ]] && [[ "$(cat "$v" 2>/dev/null)" == "0x8086" ]] && { accel=intel; break; }
                done
                # The Hexagon NPU has no render node; its fastrpc device is the tell.
                [[ "$accel" == cpu && "$(uname -m)" == aarch64 && -e /dev/fastrpc-cdsp ]] && accel=qualcomm
            fi ;;
        *) echo "Unknown OPENNVR_ACCEL=$want (auto|cpu|intel|qualcomm); using cpu" >&2 ;;
    esac
    if [[ "$accel" != cpu ]]; then
        local img; img=$(accel_image "$accel")
        if ! accel_image_available "$img"; then
            echo -e "${YELLOW}Accelerate:${NC} the $accel flavour image $img is not available (not published for this CORE_TAG, or no registry access) — staying on cpu. Build it locally and set DETECT_PIPELINE_IMAGE, or wait for a release that ships -$accel tags." >&2
            accel=cpu
        fi
    fi
    ACCEL_RESOLVED="$accel"
    echo "$accel"
}
accel_args() {
    local accel="$1" args=""
    case "$accel" in
        intel)
            [[ -f docker-compose.accel-intel.yml ]] || { echo "docker-compose.accel-intel.yml not found" >&2; return 1; }
            args="-f docker-compose.accel-intel.yml"
            [[ -e /dev/accel/accel0 ]] && args="$args -f docker-compose.accel-intel-npu.yml"
            ;;
        qualcomm)
            [[ -f docker-compose.accel-qualcomm.yml ]] || { echo "docker-compose.accel-qualcomm.yml not found" >&2; return 1; }
            args="-f docker-compose.accel-qualcomm.yml"
            # Hardware video decode is opt-in (DETECT_HWACCEL=qualcomm in
            # .env) and its own overlay: compose refuses to start when a
            # listed device is absent, and not every Qualcomm board shows
            # its decoder at these nodes.
            if [[ "$(get_env_var "DETECT_HWACCEL" | tr '[:upper:]' '[:lower:]')" == qualcomm ]]; then
                local vdec venc
                vdec=$(get_env_var "QCOM_VIDEO_DECODER"); vdec="${vdec:-/dev/video32}"
                venc=$(get_env_var "QCOM_VIDEO_ENCODER"); venc="${venc:-/dev/video33}"
                if [[ -e "$vdec" && -e "$venc" && -f docker-compose.accel-qualcomm-decode.yml ]]; then
                    args="$args -f docker-compose.accel-qualcomm-decode.yml"
                else
                    echo -e "${YELLOW}Accelerate:${NC} DETECT_HWACCEL=qualcomm but $vdec and $venc are not both here — video decode stays on the CPU. (QCOM_VIDEO_DECODER / QCOM_VIDEO_ENCODER in .env name them on a board that shows them elsewhere.)" >&2
                fi
            fi
            ;;
    esac
    echo "$args"
}

# ── USB webcams on this machine (docs/WEBCAM.md) ───────────
# WEBCAMS=on (the .env.example default) adds docker-compose.webcams.yml,
# where MediaMTX captures the webcam itself. Linux only: Docker Desktop
# cannot see USB, and there the host agent does the job. Nothing else is
# checked: the overlay mounts only paths every Linux host has (/dev), so it
# goes in also on a machine that has never seen a webcam, and the first one
# plugged in shows up without another `up`. (It used to need
# /sys/class/video4linux, which exists only once a webcam driver loaded;
# without it the overlay was left out and a fresh VM's Add Camera said
# "set WEBCAMS=on" to an install that already had it.)
webcams_usable() {
    [[ "$(get_env_var WEBCAMS)" == "on" && "$(uname -s)" == "Linux" \
        && -f docker-compose.webcams.yml ]]
}

# TZ must be an IANA name. The recorder (MediaMTX, a Go program) falls back
# to UTC for anything else, e.g. the common "UTC+8", and recordings are then
# named in UTC while the operator expects local time (#1446). Core reads the
# names as UTC in that case, so playback works, but the clock is not the one
# that was asked for: say so here, where the operator is looking.
tz_is_iana() {
    local tz="$1"
    [[ -z "$tz" || "$tz" == "UTC" ]] && return 0
    [[ "$tz" == /* || "$tz" == *..* ]] && return 1
    if [[ -d /usr/share/zoneinfo ]]; then
        [[ -f "/usr/share/zoneinfo/$tz" ]]
    else
        # No database on this host to check against (macOS keeps it
        # elsewhere): a Region/City shape is the best that can be said.
        [[ "$tz" == */* ]]
    fi
}

warn_bad_timezone() {
    # As compose resolves it: the shell's TZ wins over the one in .env.
    local tz="${TZ:-$(get_env_var TZ)}"
    tz_is_iana "$tz" && return 0
    echo -e "${YELLOW}Timezone:${NC} TZ=${tz} is not an IANA timezone name (such as Asia/Shanghai or Europe/Berlin)." >&2
    echo -e "  ${GRAY}The recorder falls back to UTC for it, so recordings and the playback day run on UTC.${NC}" >&2
    echo -e "  ${GRAY}Set TZ to an IANA name in .env and run ./start.sh up again. For a bare offset, Etc/GMT-8 is UTC+8.${NC}" >&2
    return 0
}

# What core needs to know about the host, persisted to .env for the same
# reason as apply_accel_env's values (every compose entry point must see
# them). Runs in the PARENT shell: compose_args is a subshell.
#   OPENNVR_HOST_OS  linux|darwin, so Add Camera → Webcam can say what to do
#                    on THIS server (a browser on Windows looking at a Linux
#                    server must not be told to run start.ps1).
#   VIDEO_GID        the host's `video` group, which MediaMTX joins to open
#                    /dev/video* (the overlay's default is Debian's 44).
apply_host_env() {
    warn_bad_timezone
    local host_os=""
    case "$(uname -s)" in Linux*) host_os=linux ;; Darwin*) host_os=darwin ;; esac
    [[ -n "$host_os" && "$(get_env_var OPENNVR_HOST_OS)" != "$host_os" ]] && set_env_var OPENNVR_HOST_OS "$host_os"
    [[ "$(get_env_var WEBCAMS)" == "on" && "$host_os" == linux ]] || return 0
    if [[ ! -f docker-compose.webcams.yml ]]; then
        echo -e "${YELLOW}Webcams:${NC} WEBCAMS=on but docker-compose.webcams.yml is missing — USB webcams stay off." >&2
    else
        local vgid; vgid=$(getent group video 2>/dev/null | cut -d: -f3)
        [[ -n "$vgid" && "$(get_env_var VIDEO_GID)" != "$vgid" ]] && set_env_var VIDEO_GID "$vgid"
    fi
    return 0
}

# The flavour's DETECT_* defaults go into the environment compose reads
# (shell wins over .env). This must run in the PARENT shell — compose_args
# is used as $(compose_args), and an export inside that subshell is lost —
# so every command that builds ARGS calls apply_accel_env first.
#
# PERSISTED to .env (set_env_var), not merely exported: this process is one
# of several compose entry points. A `docker compose up -d <service>` run by
# hand — to add a fake-camera rig, to restart one app — rebuilds every
# service whose config differs from the running one, and with these values
# living only in start.sh's environment it rebuilt them WITHOUT the
# accelerator: the detect-pipeline and the yolov8 adapter came back as the
# plain cpu image, no NPU device, and the host went to 99 % CPU while every
# health check still said "accelerator in use" (Ventuno Q, 2026-11-01).
# With the resolved values in .env, every entry point sees the same stack.
# Only values the operator left at the default are filled, and a value a
# previous flavour filled is reset when the flavour changes, so an
# operator's own setting is never overwritten.
apply_accel_env() {
    local accel; accel=$(detect_accel)
    reset_stale_accel_fills "$accel"
    case "$accel" in
        intel)
            case "$(get_env_var DETECT_HWACCEL)" in ""|cpu) set_env_var DETECT_HWACCEL vaapi ;; esac
            case "$(get_env_var DETECT_ONNX_BACKEND)" in ""|auto) set_env_var DETECT_ONNX_BACKEND ort ;; esac
            # Pin the device rather than AUTO: AUTO warms up on CPU and can sit
            # there for a long time — measured on Arrow Lake: NPU 7.4 ms/frame,
            # iGPU 7.7, OpenVINO CPU 15.5, AUTO 17.0 after 30 frames. The NPU
            # also leaves the iGPU to decode and costs almost no CPU.
            if [[ -z "$(get_env_var DETECT_ONNX_PROVIDERS)" ]]; then
                if [[ -e /dev/accel/accel0 ]]; then set_env_var DETECT_ONNX_PROVIDERS "OpenVINOExecutionProvider:NPU"
                else set_env_var DETECT_ONNX_PROVIDERS "OpenVINOExecutionProvider:GPU"; fi
            fi
            # The ONNX adapters: each follows <NAME>_ONNX_PROVIDERS, then the
            # shared ADAPTER_ONNX_PROVIDERS, then the overlay's default — an
            # accelerator only where that model is proven on Intel: yolov8 on
            # the iGPU, the pose adapter on the NPU (its model reset an Arrow
            # Lake host when compiled for the iGPU); InsightFace, plate OCR
            # and package detection stay on CPU until proven. Everything is
            # a plain env override in .env; see docs/HARDWARE.md.
            if [[ -z "$(get_env_var YOLO_POSE_ONNX_PROVIDERS)" && -z "$(get_env_var ADAPTER_ONNX_PROVIDERS)" ]]; then
                [[ -e /dev/accel/accel0 ]] && set_env_var YOLO_POSE_ONNX_PROVIDERS "OpenVINOExecutionProvider:NPU"
            fi
            ;;
        qualcomm)
            # Decode stays in software (ffmpeg has no path to the Qualcomm
            # video core); the detector goes to the Hexagon Tensor Processor.
            case "$(get_env_var DETECT_ONNX_BACKEND)" in ""|auto) set_env_var DETECT_ONNX_BACKEND ort ;; esac
            [[ -n "$(get_env_var DETECT_ONNX_PROVIDERS)" ]] || set_env_var DETECT_ONNX_PROVIDERS "QNNExecutionProvider:htp"
            # The DSP and DMA-heap nodes are group-owned; the overlay adds the
            # groups to the container. Read them off the host unless .env pins them.
            local gid
            if [[ -z "$(get_env_var FASTRPC_GID)" ]]; then
                gid=$(getent group fastrpc 2>/dev/null | cut -d: -f3); [[ -n "$gid" ]] && set_env_var FASTRPC_GID "$gid"
            fi
            if [[ -z "$(get_env_var DMAHEAP_GID)" ]]; then
                gid=$(getent group dmaheap 2>/dev/null | cut -d: -f3); [[ -n "$gid" ]] && set_env_var DMAHEAP_GID "$gid"
            fi
            # The captioner goes to the NPU too: the litertlm adapter (Gemma
            # 4 E2B compiled for the Hexagon, 2.5 s a photo on a Ventuno Q
            # where Ollama's qwen3-vl on the same CPU took 60–90 s and saved
            # nothing). Filled only when .env still names a CPU captioner
            # with no tag of its own — an operator's own pick (blip, a
            # pinned tag) is kept — and only when the image exists for this
            # ADAPTER_TAG (or as latest-qualcomm before a release ships it).
            fill_qualcomm_captioner
            fill_qualcomm_agent_llm
            fill_qualcomm_embedder
            ;;
    esac
    # Speech to text is resolved for EVERY flavour: STT_ADAPTER=auto is
    # the NPU adapter on a Qualcomm board and parakeet everywhere else.
    resolve_stt_adapter "$accel"
    write_env_var OPENNVR_ACCEL_RESOLVED "$accel"
}
# Is docker-compose.apps.yml — where the captioner is defined — in the
# compose set this .env resolves to? Yes unless the default apps are off
# and no pick names the file or the camera agent (which brings it).
captioner_file_in_set() {
    local picks; picks=$(get_env_var OPENNVR_EXAMPLE_COMPOSE)
    case ",${picks}," in *,docker-compose.apps.yml,*|*,docker-compose.camera-agent.yml,*) return 0 ;; esac
    case "$(printf '%s' "$(get_env_var OPENNVR_DEFAULT_APPS)" | tr '[:upper:]' '[:lower:]')" in
        off|false|0|no) return 1 ;;
        *) return 0 ;;
    esac
}
fill_qualcomm_captioner() {
    # Two cases fill here: the switch from a CPU captioner to litertlm, and
    # a litertlm the installer (or the operator) already chose but left
    # without its -qualcomm tag — the fresh install of 0.1.11 on a Ventuno
    # Q wrote CAPTION_ADAPTER=litertlm and an empty tag, this function saw
    # "not a CPU captioner" and returned, and `docker compose pull` went
    # looking for litertlm-adapter:0.1.11, which does not exist
    # (2026-11-13). An adapter the operator set to anything else is left
    # alone.
    case "$(get_env_var CAPTION_ADAPTER)" in ""|moondream|ollamavlm|litertlm) ;; *) return 0 ;; esac
    [[ -z "$(get_env_var CAPTION_ADAPTER_TAG)" ]] || return 0
    local tag img; tag=$(get_env_var ADAPTER_TAG)
    for tag in "${tag:-latest}-qualcomm" "latest-qualcomm"; do
        img="ghcr.io/open-nvr/litertlm-adapter:${tag}"
        if accel_image_available "$img"; then
            set_env_var CAPTION_ADAPTER litertlm
            set_env_var CAPTION_ADAPTER_TAG "$tag"
            # The NPU captioner keeps up with every visit (1.7 s a photo on
            # a Ventuno Q; measured with the detector live, bench/), so the
            # visit descriptions the CPU installer switched off come on
            # with it: captions and colour/type questions (the sweep of
            # visits already recorded stays the operator's choice, below).
            # Filled only at this moment — the
            # switch from a CPU captioner — so a value the operator set
            # since is never touched; leaving the flavour resets them.
            # Only where the captioner will actually run: the service is
            # defined by docker-compose.apps.yml (since 2026-11-14; before
            # that by the camera agent's file, so a plain install had no
            # captioner, and flags switched on there described nothing and
            # told the operator search by caption works when it could not
            # — fresh install, 2026-11-12). The apps file is in every set
            # unless OPENNVR_DEFAULT_APPS=off and no pick names it or the
            # agent. The adapter and tag are still filled either way.
            if ! captioner_file_in_set; then
                echo -e "${YELLOW}Accelerate:${NC} the NPU captioner (litertlm) is available but nothing in this install runs it: OPENNVR_DEFAULT_APPS=off keeps docker-compose.apps.yml, where it is defined, out of the stack. Add the file to OPENNVR_EXAMPLE_COMPOSE to describe visits and search them by caption." >&2
                return 0
            fi
            case "$(get_env_var EVENTS_CAPTION_ENRICHMENT)" in ""|false) set_env_var EVENTS_CAPTION_ENRICHMENT true ;; esac
            case "$(get_env_var EVENTS_DESCRIPTOR_ENRICHMENT)" in ""|false) set_env_var EVENTS_DESCRIPTOR_ENRICHMENT true ;; esac
            # The sweep of older visits is the operator's choice (Footage
            # Search → Configure → Backfill history), not the flavour's.
            # People too: with the captioner on the NPU the two extra
            # questions a person visit costs (top clothing, carrying) are
            # a second or two of NPU on an image it already holds, so
            # "person in a blue kurta" becomes an exact claim and not only
            # a caption word (Ventuno Q, 2026-11-08). On the CPU the same
            # questions are tens of seconds each, so the installer's false
            # stays there. The same rule as the three above: filled at the
            # switch, an operator's own value never touched, reset on
            # leaving the flavour. What it records: what each person wears
            # and carries, per visit, on this box only.
            case "$(get_env_var EVENTS_DESCRIPTOR_PEOPLE)" in ""|false) set_env_var EVENTS_DESCRIPTOR_PEOPLE true ;; esac
            return 0
        fi
    done
    echo -e "${YELLOW}Accelerate:${NC} the NPU captioner image ghcr.io/open-nvr/litertlm-adapter:*-qualcomm is not available (no registry access?) — the captioner stays on $(get_env_var CAPTION_ADAPTER)." >&2
}

fill_qualcomm_agent_llm() {
    # The camera agent's LLM goes to the NPU too: the litertlm adapter
    # answers /v1/chat/completions on the engine the captioner uses (a
    # turn 0.8–2.0 s on a Ventuno Q against 20–25 s for granite4:micro on
    # its CPU, 10 of 10 tool choices right on the agent's evaluation
    # questions; bench/ventuno-q-npu-agent-llm-2026-11-07.md). Filled only
    # when the captioner fill put litertlm there and .env names no LLM
    # provider of its own — an operator's cloud endpoint is kept. The
    # bundle's window is fixed at 4,096 tokens: LLM_WINDOW_TOKENS makes
    # the agent send each turn only the tool schemas the question needs.
    [[ "$(get_env_var CAPTION_ADAPTER)" == litertlm ]] || return 0
    # A box this fill already put on the NPU adapter (its own URL, so no
    # operator's endpoint is being touched) gains the fallback when .env
    # names a host Ollama, even though the switch itself is past.
    if [[ "$(get_env_var LLM_BASE_URL)" == "http://caption-adapter:9006" ]]; then
        local ext0; ext0=$(get_env_var OLLAMA_EXTERNAL_URL)
        [[ -n "$ext0" && -z "$(get_env_var LLM_FALLBACK_URL)" ]] && set_env_var LLM_FALLBACK_URL "$ext0"
        return 0
    fi
    case "$(get_env_var LLM_PROVIDER)" in ""|ollama) ;; *) return 0 ;; esac
    [[ -z "$(get_env_var LLM_BASE_URL)" ]] || return 0
    set_env_var LLM_PROVIDER openai
    set_env_var LLM_BASE_URL http://caption-adapter:9006
    set_env_var LLM_MODEL gemma-4-e2b-npu
    set_env_var LLM_WINDOW_TOKENS 4096
    # A pre-warm is seconds on the NPU; the installer turned it off for the CPU.
    case "$(get_env_var LLM_PREWARM)" in ""|false) set_env_var LLM_PREWARM true ;; esac
    # A host Ollama, when .env names one, answers while the NPU adapter is
    # away (restarting, reloading its model): slower, with a spoken notice.
    local ext; ext=$(get_env_var OLLAMA_EXTERNAL_URL)
    [[ -n "$ext" && -z "$(get_env_var LLM_FALLBACK_URL)" ]] && set_env_var LLM_FALLBACK_URL "$ext"
    return 0
}

# The search embedder on the NPU: SigLIP2 through ai-adapter's siglip_qnn
# (docker-compose.accel-qualcomm.yml replaces the CPU clip image for the
# `embeddings` profile). Filled only when the image exists for this
# ADAPTER_TAG (or as latest-qualcomm): an EMPTY EVENTS_EMBED_ENRICHMENT
# goes on and the `embeddings` profile is added to OPENNVR_EXAMPLE_PROFILE
# so the adapter starts and registers; leaving the flavour resets both.
# A flag that says `false` is the operator's answer (typed, or given to
# the installer) and is kept: until 2026-11-25 the fill read false as
# "unset" and switched the embedder back on at every start, so a Qualcomm
# board had no way to turn search by meaning off (Ventuno Q with a full
# disk: the 4 GB image returned after each removal). With the flag false
# the `embeddings` profile an earlier fill added is taken out again, or
# the adapters would still start. An `enrichment` pick is the operator's
# and is left alone.
# The per-camera `embed` skill assignment stays the operator's gate: the
# flag and the adapter do nothing for a camera without it.
fill_qualcomm_embedder() {
    local tag img; tag=$(get_env_var ADAPTER_TAG)
    for tag in "${tag:-latest}-qualcomm" "latest-qualcomm"; do
        img="ghcr.io/open-nvr/siglip-qnn-adapter:${tag}"
        if accel_image_available "$img"; then
            # The tag that EXISTS is the one the overlay must ask for. Found
            # as latest-qualcomm but left unsaid, the overlay requested
            # <ADAPTER_TAG>-qualcomm — no such image for a release older
            # than the embedder — and one missing image cancelled every
            # other pull of the project (fresh install, 2026-11-12).
            set_env_var EMBED_ADAPTER_TAG "$tag"
            local profiles; profiles=$(get_env_var OPENNVR_EXAMPLE_PROFILE)
            if [[ "$(get_env_var EVENTS_EMBED_ENRICHMENT | tr '[:upper:]' '[:lower:]')" == false ]]; then
                case ",${profiles}," in
                    *,embeddings,*)
                        profiles=$(printf '%s' ",${profiles}," | sed -e 's/,embeddings,/,/g' -e 's/^,//' -e 's/,$//')
                        set_env_var OPENNVR_EXAMPLE_PROFILE "$profiles" ;;
                esac
                return 0
            fi
            [[ -n "$(get_env_var EVENTS_EMBED_ENRICHMENT)" ]] || set_env_var EVENTS_EMBED_ENRICHMENT true
            case ",${profiles}," in
                *,embeddings,*|*,enrichment,*) ;;
                *) set_env_var OPENNVR_EXAMPLE_PROFILE "${profiles:+$profiles,}embeddings" ;;
            esac
            return 0
        fi
    done
    echo -e "${YELLOW}Accelerate:${NC} the NPU embedder image ghcr.io/open-nvr/siglip-qnn-adapter:*-qualcomm is not available (no registry access, or not published yet) — search keeps matching words only." >&2
}

# Speech to text for the camera agent. STT_ADAPTER in .env is one word:
#   auto (default)  whisper_qnn on a Qualcomm board whose NPU image is
#                   available, parakeet everywhere else
#   parakeet        Parakeet TDT 0.6B v3 on the CPU
#   whisper         faster-whisper on the CPU (Hindi, translation)
#   whisper_qnn     Whisper-Small w8a16 on the Hexagon NPU (Qualcomm only)
# Compose needs four values the word implies — the image, the uvicorn
# module, the tag (the NPU image carries the flavour) and the ONNX
# provider — so this turns the word into them on every start. "auto"
# itself never reaches compose: the derived image and module always do.
# Measured on a Ventuno Q (bench/ventuno-q-stt-2026-11-09.md): the NPU
# adapter answers in 361 ms an utterance against parakeet's 774 ms on the
# same box's CPU, with the same accuracy on clean speech, and it tells
# silence and noise from speech, which parakeet cannot — hence the default.
resolve_stt_adapter() {
    local accel="$1" want; want=$(get_env_var STT_ADAPTER | tr '[:upper:]' '[:lower:]')
    case "$want" in
        whisper_qnn)
            if [[ "$accel" == qualcomm ]] && fill_whisper_qnn; then return 0; fi
            echo -e "${YELLOW}Accelerate:${NC} STT_ADAPTER=whisper_qnn, but this is not a Qualcomm board with the image ghcr.io/open-nvr/whisper-qnn-adapter:*-qualcomm available — speech to text stays on parakeet." >&2
            set_env_var STT_ADAPTER parakeet
            fill_stt_cpu parakeet ;;
        ""|auto)
            if [[ "$accel" == qualcomm ]] && fill_whisper_qnn; then return 0; fi
            fill_stt_cpu parakeet ;;
        parakeet|whisper)
            # An explicit CPU pick: compose derives the image and module
            # from the word itself; only a stale NPU fill is cleared.
            fill_stt_cpu "$want" ;;
        *)  ;;   # an operator's own image/module: leave every value alone
    esac
}
# The NPU adapter's four values, when its image exists for this ADAPTER_TAG
# (or as latest-qualcomm before a release ships it). Returns 1 otherwise.
fill_whisper_qnn() {
    local tag img; tag=$(get_env_var ADAPTER_TAG)
    for tag in "${tag:-latest}-qualcomm" "latest-qualcomm"; do
        img="ghcr.io/open-nvr/whisper-qnn-adapter:${tag}"
        if accel_image_available "$img"; then
            set_env_var STT_ADAPTER_IMAGE whisper-qnn-adapter
            set_env_var STT_ADAPTER_MODULE adapters.whisper_qnn.main
            set_env_var STT_ADAPTER_TAG "$tag"
            set_env_var STT_ONNX_PROVIDERS QNNExecutionProvider:htp
            return 0
        fi
    done
    return 1
}
# A CPU adapter's values: the image and module named outright (so
# STT_ADAPTER=auto never reaches compose as "auto-adapter"), the NPU
# provider cleared, and a tag the NPU fill wrote put back on ADAPTER_TAG.
# A tag the operator pinned (no -qualcomm suffix) is kept.
fill_stt_cpu() {
    local name="$1"
    set_env_var STT_ADAPTER_IMAGE "${name}-adapter"
    set_env_var STT_ADAPTER_MODULE "adapters.${name}.main"
    set_env_var STT_ONNX_PROVIDERS ""
    case "$(get_env_var STT_ADAPTER_TAG)" in *-qualcomm) set_env_var STT_ADAPTER_TAG "" ;; esac
}

# The flavour changed since the last run (OPENNVR_ACCEL edited, or the disk
# moved to another box). Put back the CPU default in every value the
# PREVIOUS flavour filled — recognised by being exactly that flavour's fill,
# so a value the operator typed survives.
reset_stale_accel_fills() {
    local now="$1" prev; prev=$(get_env_var OPENNVR_ACCEL_RESOLVED)
    [[ -z "$prev" || "$prev" == "$now" ]] && return 0
    local key val
    for key in DETECT_HWACCEL DETECT_ONNX_BACKEND DETECT_ONNX_PROVIDERS YOLO_POSE_ONNX_PROVIDERS CAPTION_ADAPTER LLM_BASE_URL STT_ADAPTER EVENTS_EMBED_ENRICHMENT EMBED_ADAPTER_TAG; do
        val=$(get_env_var "$key")
        case "$prev:$key:$val" in
            intel:DETECT_HWACCEL:vaapi) write_env_var DETECT_HWACCEL cpu ;;
            # The NPU captioner has no CPU image: back to the installer's
            # non-CUDA pick, riding ADAPTER_TAG again.
            qualcomm:CAPTION_ADAPTER:litertlm)
                write_env_var CAPTION_ADAPTER moondream; write_env_var CAPTION_ADAPTER_TAG ""
                # ...and the descriptions it switched on: a CPU captioner
                # cannot keep up with every visit (#583).
                write_env_var EVENTS_CAPTION_ENRICHMENT false; write_env_var EVENTS_DESCRIPTOR_ENRICHMENT false
                write_env_var EVENTS_DESCRIPTOR_PEOPLE false ;;
            # The agent's LLM on the NPU adapter: back to Ollama, the CPU
            # pre-warm off again, the window the runtime's own.
            qualcomm:LLM_BASE_URL:http://caption-adapter:9006)
                write_env_var LLM_PROVIDER ""; write_env_var LLM_BASE_URL ""; write_env_var LLM_MODEL ""
                write_env_var LLM_WINDOW_TOKENS ""; write_env_var LLM_PREWARM false; write_env_var LLM_FALLBACK_URL "" ;;
            # Speech to text on the Hexagon has no CPU image: an explicit
            # whisper_qnn goes back to parakeet (auto resolves itself on
            # every start, see resolve_stt_adapter), riding ADAPTER_TAG
            # again, the derived names cleared.
            qualcomm:STT_ADAPTER:whisper_qnn)
                write_env_var STT_ADAPTER parakeet; write_env_var STT_ADAPTER_TAG ""
                write_env_var STT_ADAPTER_IMAGE ""; write_env_var STT_ADAPTER_MODULE ""; write_env_var STT_ONNX_PROVIDERS "" ;;
            # The NPU embedder has no CPU image here: the flag the fill set
            # goes back to empty (off, and still "unset", so a return to
            # the flavour fills it again) and the profile it added is
            # removed (an `enrichment` profile the operator chose is kept).
            qualcomm:EVENTS_EMBED_ENRICHMENT:true)
                write_env_var EVENTS_EMBED_ENRICHMENT ""
                local _p; _p=$(get_env_var OPENNVR_EXAMPLE_PROFILE)
                _p=$(printf '%s' ",${_p}," | sed -e 's/,embeddings,/,/g' -e 's/^,//' -e 's/,$//')
                write_env_var OPENNVR_EXAMPLE_PROFILE "$_p" ;;
            # The embedder tag the fill found on the registry: nothing to
            # ride on a CPU flavour (the clip image follows ADAPTER_TAG).
            qualcomm:EMBED_ADAPTER_TAG:*-qualcomm) write_env_var EMBED_ADAPTER_TAG "" ;;
            intel:DETECT_ONNX_BACKEND:ort|qualcomm:DETECT_ONNX_BACKEND:ort) write_env_var DETECT_ONNX_BACKEND auto ;;
            intel:DETECT_ONNX_PROVIDERS:OpenVINOExecutionProvider:NPU|intel:DETECT_ONNX_PROVIDERS:OpenVINOExecutionProvider:GPU|qualcomm:DETECT_ONNX_PROVIDERS:QNNExecutionProvider:htp)
                write_env_var DETECT_ONNX_PROVIDERS "" ;;
            intel:YOLO_POSE_ONNX_PROVIDERS:OpenVINOExecutionProvider:NPU) write_env_var YOLO_POSE_ONNX_PROVIDERS "" ;;
        esac
    done
    echo -e "  ${YELLOW}Accelerate:${NC} flavour changed ${prev} → ${now}; the values ${prev} had filled in .env were reset." >&2
}

# The compose file set and profiles this run resolved, written where every
# `docker compose` invocation in this directory reads them (Compose takes
# COMPOSE_FILE / COMPOSE_PROFILES / COMPOSE_PATH_SEPARATOR from .env). A
# bare `docker compose up -d <service>` then rebuilds that service with the
# same overlays — the accelerator flavour included — instead of the plain
# base file. Passing -f by hand still replaces the set, so the documented
# way to add an overlay is OPENNVR_EXAMPLE_COMPOSE / OPENNVR_EXAMPLE_PROFILE
# in .env and `./start.sh up`.
persist_compose_set() {
    local args="$1" files="" profiles="" tok prev=""
    for tok in $args; do
        case "$prev" in
            -f) files="${files:+$files:}$tok" ;;
            --profile) profiles="${profiles:+$profiles,}$tok" ;;
        esac
        prev="$tok"
    done
    write_env_var COMPOSE_PATH_SEPARATOR ":"
    write_env_var COMPOSE_FILE "$files"
    write_env_var COMPOSE_PROFILES "$profiles"
}
accel_summary() {
    local accel; accel=$(detect_accel)
    case "$accel" in
        intel)
            local npu="no NPU"; [[ -e /dev/accel/accel0 ]] && npu="NPU"
            local shared; shared=${ADAPTER_ONNX_PROVIDERS:-$(get_env_var ADAPTER_ONNX_PROVIDERS)}
            local adapters
            if [[ -n "$shared" ]]; then adapters="adapters on ${shared}"
            else
                local y8 pose
                y8=${YOLOV8_ONNX_PROVIDERS:-$(get_env_var YOLOV8_ONNX_PROVIDERS)}
                pose=${YOLO_POSE_ONNX_PROVIDERS:-$(get_env_var YOLO_POSE_ONNX_PROVIDERS)}
                adapters="yolov8 on ${y8:-OpenVINOExecutionProvider:GPU}, pose on ${pose:-CPUExecutionProvider}, other adapters on CPU unless set"
            fi
            echo -e "${CYAN}Accelerate:${NC} intel flavour — iGPU decode (${DETECT_HWACCEL:-$(get_env_var DETECT_HWACCEL)}), detector on ${DETECT_ONNX_PROVIDERS:-$(get_env_var DETECT_ONNX_PROVIDERS)}, ${adapters} (${npu} present)"
            ;;
        qualcomm)
            echo -e "${CYAN}Accelerate:${NC} qualcomm flavour — software decode, detector on ${DETECT_ONNX_PROVIDERS:-$(get_env_var DETECT_ONNX_PROVIDERS)} (Hexagon NPU via /dev/fastrpc-cdsp); adapters: yolov8, yolo-pose, insightface, package-detection, fast-plate-ocr on the NPU (override <NAME>_ONNX_PROVIDERS or ADAPTER_ONNX_PROVIDERS in .env); captioner: $(get_env_var CAPTION_ADAPTER)$([[ "$(get_env_var CAPTION_ADAPTER)" == litertlm ]] && echo " (Gemma on the NPU)")"
            ;;
        *) echo -e "${GRAY}Accelerate:${NC} cpu flavour (set OPENNVR_ACCEL in .env, or add an Intel iGPU / a Qualcomm NPU)" ;;
    esac
}

# The multicast prober (docker-compose.lan-discovery.yml) is built FROM the
# core image, copying /opt/opennvr-host/linux-<arch>/opennvr-host out of it.
# Releases before 0.1.11 do not carry that directory, and a build that
# fails takes the whole `up` with it: a checkout of main with the installer's
# release pin (CORE_TAG=0.1.10) could not start at all (Ventuno Q,
# 2026-11-12). A pin that is not a release number (main, latest, edge, a
# commit) is taken as current.
#
# 0.1.11 and 0.1.12 carry the binary, but a prober that cannot start: it
# takes the host agent's lock file next to its key, and this overlay mounts
# the key read-only, so it restarted for ever (#960). The fix (#959, no lock
# with -discovery-only) is in no release up to 0.1.12, so the first core
# whose prober runs is the next one. On an older pin the overlay is left out,
# which leaves Add Camera with the subnet sweep, all those pins ever had.
LAN_DISCOVERY_MIN_CORE="0.1.13"
lan_discovery_core_ok() {
    local tag; tag=$(get_env_var CORE_TAG)
    case "$tag" in
        ""|main|latest|edge) return 0 ;;
    esac
    [[ "$tag" =~ ^[0-9]+(\.[0-9]+){1,3}$ ]] || return 0
    version_ge "$tag" "$LAN_DISCOVERY_MIN_CORE"
}

# ── Build Docker Compose profile args ─────────────────────
compose_args() {
    local args="-f $COMPOSE_FILE"
    # USB webcams served by MediaMTX (docker-compose.webcams.yml): Linux
    # only — the overlay passes the host's video devices into the container,
    # which Docker Desktop cannot do. VIDEO_GID is the host's `video` group,
    # so the container (1000:1000) may open /dev/video*.
    if [[ "$(get_env_var LAN_DISCOVERY)" == "on" && "$(uname -s)" == "Linux" ]]; then
        if [[ ! -f docker-compose.lan-discovery.yml ]]; then
            echo "LAN_DISCOVERY=on but docker-compose.lan-discovery.yml is missing" >&2
        elif lan_discovery_core_ok; then
            args="$args -f docker-compose.lan-discovery.yml"
        else
            echo -e "${YELLOW}Discovery:${NC} LAN_DISCOVERY=on needs core $LAN_DISCOVERY_MIN_CORE or newer (the prober is built from the core image's host-agent binary); CORE_TAG=$(get_env_var CORE_TAG) has no prober that can start. Multicast discovery is left out until the pin moves; Add Camera's subnet sweep still finds cameras." >&2
        fi
    fi
    # USB webcams: see webcams_usable and apply_host_env (which says why when
    # WEBCAMS=on cannot be honoured; this runs in a subshell, so it stays quiet).
    webcams_usable && args="$args -f docker-compose.webcams.yml"
    # One-click app install/removal from the App Catalog
    # (docs/APPS_INSTALL.md): the app-installer, the one container that
    # holds the Docker socket. The installer asks; APP_INSTALLER=on in
    # .env is the answer. The overlay mounts this checkout at ${PWD}, so
    # the launcher must run from the repo root (it always does).
    # Built-in Let's Encrypt (docker-compose.yml `acme`): on by itself for a
    # site with a public DNS name, unless ACME_DISABLE says otherwise.
    if [[ -n "$(get_env_var PUBLIC_HOSTNAME)" ]]; then
        case "$(get_env_var ACME_DISABLE | tr 'A-Z' 'a-z')" in
            1|true|yes|on) ;;
            *) args="$args --profile acme" ;;
        esac
    fi
    if [[ "$(get_env_var APP_INSTALLER)" == "on" ]]; then
        if [[ -f docker-compose.installer.yml ]]; then
            args="$args -f docker-compose.installer.yml --profile app-installer"
        else
            echo "APP_INSTALLER=on but docker-compose.installer.yml is missing" >&2
        fi
    fi
    local example_compose example_profile
    example_compose=$(get_env_var "OPENNVR_EXAMPLE_COMPOSE")
    example_profile=$(get_env_var "OPENNVR_EXAMPLE_PROFILE")
    # Both OPENNVR_EXAMPLE_* values are comma-separated lists: the installer
    # lets an operator pick several apps at once (the Camera Agent's own
    # overlay plus the shared apps overlay, one profile per catalog app).
    # A single value is a list of one, so older .env files read unchanged.
    local f
    for f in ${example_compose//,/ }; do
        [[ -f "$f" ]] || {
            echo "Configured example Compose file not found: $f" >&2
            if [[ "$f" == *camera-agent-lite* ]]; then
                echo "camera-agent-lite was removed — the camera-agent example (with" >&2
                echo "OLLAMA_EXTERNAL_URL for host-GPU/CPU Ollama) replaces it." >&2
                echo "Fix: re-run ./scripts/install.sh reconfigure, or clear the" >&2
                echo "OPENNVR_EXAMPLE* lines in .env." >&2
            fi
            return 1
        }
        args="$args -f $f"
    done
    if [[ -n "$example_compose" ]]; then
        # External LLM runtime (.env OLLAMA_EXTERNAL_URL): overlay that
        # skips the bundled ollama container and points the agent at the
        # operator's endpoint instead — the GPU path on macOS/Windows,
        # where the in-VM container is CPU-only. Only meaningful for the
        # camera-agent profiles, and harmless to append with them.
        # The same overlay when the agent's LLM is an OpenAI-compatible
        # endpoint (LLM_PROVIDER=openai: a cloud provider, or the NPU
        # caption adapter on the qualcomm flavour): no Ollama to start.
        local external_llm
        external_llm=$(get_env_var "OLLAMA_EXTERNAL_URL")
        [[ "$(get_env_var LLM_PROVIDER)" == openai ]] && external_llm="${external_llm:-openai}"
        if [[ -n "$external_llm" && "$example_compose" == *camera-agent.yml* ]]; then
            args="$args -f docker-compose.camera-agent.external-llm.yml"
        fi
    fi
    local p
    for p in ${example_profile//,/ }; do args="$args --profile $p"; done
    # The camera agent depends on the captioner, which docker-compose.apps.yml
    # defines (moved there 2026-11-14 so visit descriptions work without
    # the agent). The agent's file therefore always brings the apps file;
    # with no apps profile on, nothing but the captioner starts from it.
    local agent_needs_apps=0
    [[ ",$example_compose," == *,docker-compose.camera-agent.yml,* ]] && agent_needs_apps=1
    # Hardware flavour overlay (OpenNVR Accelerate) — see detect_accel above.
    # Resolved here so a missing overlay fails the command early, but
    # APPENDED LAST (below the apps file): Compose merges files in order
    # and the last definition of a service wins, so an overlay placed
    # before docker-compose.apps.yml lost every override of a service that
    # file defines — the NPU embedder, insightface, the plate reader and
    # package detection all came up on their CPU images on a Qualcomm box
    # (Ventuno Q, 2026-11-10: clip-adapter:main where siglip-qnn-adapter
    # was asked for). The overlay's own overrides of docker-compose.yml
    # and the example files are unaffected by the move.
    local accel accel_overlay
    accel=$(detect_accel)
    accel_overlay=$(accel_args "$accel") || return 1
    # Default-on apps: occupancy-counting + footage-search ride the always-on
    # Tier-0 stream and need no extra adapter, model, or GPU, so a stock
    # install runs them (profile ``default-apps`` in docker-compose.apps.yml).
    # Opt out with OPENNVR_DEFAULT_APPS=off in .env. Lowercasing via ``tr``
    # (not ${var,,}) so macOS bash 3.2 works.
    local default_apps
    default_apps=$(get_env_var "OPENNVR_DEFAULT_APPS" 2>/dev/null)
    case "$(printf '%s' "$default_apps" | tr '[:upper:]' '[:lower:]')" in
        off|false|0|no) ;;
        *)
            [[ ",$example_compose," != *,docker-compose.apps.yml,* ]] && args="$args -f docker-compose.apps.yml"
            args="$args --profile default-apps"
            ;;
    esac
    [[ "$agent_needs_apps" == 1 && " $args " != *" docker-compose.apps.yml "* ]] && args="$args -f docker-compose.apps.yml"
    # Visit descriptions need the captioner running. When either flag is
    # true and no profile already starts it (the agent's two, or
    # enrichment / descriptions picked by hand), enable `descriptions`:
    # the captioner and its registration job, nothing else. Before this
    # the flags alone started nothing, and a stock install with captions
    # "on" had no captioner (Ventuno Q handover install, 2026-11-13).
    if [[ " $args " == *" docker-compose.apps.yml "* ]]; then
        local want_captions=0
        [[ "$(get_env_var EVENTS_CAPTION_ENRICHMENT)" == true || "$(get_env_var EVENTS_DESCRIPTOR_ENRICHMENT)" == true ]] && want_captions=1
        case ",${example_profile}," in *,camera-agent,*|*,camera-agent-chat,*|*,enrichment,*|*,descriptions,*) want_captions=0 ;; esac
        [[ "$want_captions" == 1 ]] && args="$args --profile descriptions"
        # Search by meaning needs the embedders running: the same rule for
        # EVENTS_EMBED_ENRICHMENT and the `embeddings` profile (the
        # qualcomm flavour's fill adds the profile to the picks itself;
        # elsewhere the flag alone started nothing, and search matched
        # labels and plates only — 2026-11-14).
        local want_embeddings=0
        [[ "$(get_env_var EVENTS_EMBED_ENRICHMENT)" == true ]] && want_embeddings=1
        case ",${example_profile}," in *,embeddings,*|*,enrichment,*) want_embeddings=0 ;; esac
        [[ "$want_embeddings" == 1 ]] && args="$args --profile embeddings"
        # Voice search needs the speech adapter running: VOICE_SEARCH=on
        # (the installer's question) enables `voice` — the adapter and its
        # registration job — unless the voice agent, which carries it,
        # is already picked. The chat agent does not carry it.
        if [[ "$(get_env_var VOICE_SEARCH)" == on ]]; then
            case ",${example_profile}," in *,camera-agent,*|*,voice,*) ;; *) args="$args --profile voice" ;; esac
        fi
    fi
    [[ -n "$accel_overlay" ]] && args="$args $accel_overlay"
    # A flavour overlay overrides only services of docker-compose.yml. Its
    # overrides of services that OTHER files define travel as fragments
    # beside it — <overlay>-apps.yml for docker-compose.apps.yml (pose,
    # faces, plates, packages, the embedder, the captioner, speech to
    # text), <overlay>-agent.yml for docker-compose.camera-agent.yml
    # (none today; the mechanism stays) —
    # and each is appended only when its file is in the set. An override
    # of a service no file defines is a service with no image, and Compose
    # 2.24 (the board's distro package) rejected the whole project for it:
    # a fresh plain install on a Ventuno Q could not start at all
    # (2026-11-12). Newer Compose skips services whose profile is off,
    # which is how the single-file overlay went unnoticed. Order is kept:
    # the fragments of an earlier overlay precede a later overlay's (the
    # Intel NPU file's pose bit lands after the Intel apps fragment).
    if [[ -n "$accel_overlay" ]]; then
        local ov frag
        for ov in $accel_overlay; do
            [[ "$ov" == -f ]] && continue
            frag="${ov%.yml}-apps.yml"
            [[ -f "$frag" && " $args " == *" docker-compose.apps.yml "* ]] && args="$args -f $frag"
            frag="${ov%.yml}-agent.yml"
            [[ -f "$frag" && " $args " == *" docker-compose.camera-agent.yml "* ]] && args="$args -f $frag"
        done
    fi
    # Opt-in host-side debug ports for mediamtx. Off by default because
    # Docker's publishing is all-or-nothing per container — see the header
    # of docker-compose.debug-ports.yml and #298.
    local debug_ports
    debug_ports=$(get_env_var "OPENNVR_DEBUG_PORTS" 2>/dev/null)
    case "$(printf '%s' "$debug_ports" | tr '[:upper:]' '[:lower:]')" in
        1|true|on|yes) args="$args -f docker-compose.debug-ports.yml" ;;
    esac
    echo "$args"
}

# ── Helper: check if a TCP port is in use ─────────────────
port_in_use() {
    local port="$1"
    if command -v ss &>/dev/null; then
        ss -tuln 2>/dev/null | grep -q ":${port} "
    elif command -v lsof &>/dev/null; then
        lsof -iTCP:"$port" -sTCP:LISTEN &>/dev/null
    else
        return 1
    fi
}

# `command -v python3` is not enough: Windows ships a "python3" App Execution
# Alias stub that resolves on PATH but fails to run. Trusting it would make
# every port look unbindable and hard-fail the launcher, so confirm the
# interpreter actually works before relying on it.
python3_usable() {
    command -v python3 >/dev/null 2>&1 && python3 -c 'import socket' >/dev/null 2>&1
}

# ── Helper: can this port actually be BOUND? ──────────────────────
# Deliberately different from port_in_use(): a port can have no listener
# and still be unbindable. Windows/WSL hosts reserve ranges via WinNAT
# (`netsh interface ipv4 show excludedportrange`) that are re-rolled at
# every boot, and Docker cannot bind inside one — loopback publications
# included, which is why 127.0.0.1-only ports are no safer. Because a
# single failed binding aborts EVERY port publication for that container,
# one reserved port silently takes a whole service's port set down. Only
# a real bind() answers this.
#
# $2 selects the protocol (tcp|udp|both, default both). It has to match
# what compose actually publishes: probing UDP for a TCP-only publication
# would reject a perfectly good port whose UDP twin happens to be reserved.
port_bindable() {
    local port="$1" proto="${2:-both}"
    if python3_usable; then
        # On Linux a non-root user may not bind below
        # ip_unprivileged_port_start (80, 443), but the Docker daemon
        # publishes as root and can: that EACCES says nothing about the
        # port, so it counts as bindable. In use (EADDRINUSE) still fails.
        python3 -c '
import errno, os, socket, sys
p, proto = int(sys.argv[1]), sys.argv[2]
types = {"tcp": [socket.SOCK_STREAM], "udp": [socket.SOCK_DGRAM]}.get(
    proto, [socket.SOCK_STREAM, socket.SOCK_DGRAM])
try:
    with open("/proc/sys/net/ipv4/ip_unprivileged_port_start") as f:
        unprivileged = int(f.read())
except (OSError, ValueError):
    unprivileged = 0
privileged = p < unprivileged and hasattr(os, "geteuid") and os.geteuid() != 0
for typ in types:
    s = socket.socket(socket.AF_INET, typ)
    try:
        s.bind(("0.0.0.0", p))
    except OSError as e:
        if not (privileged and e.errno == errno.EACCES):
            sys.exit(1)
    finally:
        s.close()
' "$port" "$proto" >/dev/null 2>&1
        return $?
    fi
    # No python3: fall back to the weaker listener check. It cannot see
    # reserved-but-unbound ports, but that is a Windows phenomenon and
    # this branch only runs on hosts without python3.
    ! port_in_use "$port"
}

# A port held by our OWN stack is not a conflict: the stack is simply
# already running, and Docker frees the port when the container is
# recreated. Without this, re-running the launcher against a live stack
# would either refuse to start (explicit port) or silently drift to the
# next candidate and move the ICE port on every restart.
port_owned_by_stack() {
    local port="$1"
    docker ps --filter "publish=${port}" --format '{{.Names}}' 2>/dev/null \
        | grep -q '^opennvr_'
}

# Distinguishes a RESERVED port (nothing listening — waiting cannot help)
# from an IN-USE one (something listening — possibly a container teardown
# still in flight, since Docker frees published ports asynchronously).
# Without the wait, `down` immediately followed by `up` races: the container
# is already gone from `docker ps` while the proxy still holds the socket,
# so a routine stop/start would hard-fail or silently drift.
port_usable() {
    local port="$1" proto="${2:-both}" deadline
    port_bindable "$port" "$proto" && return 0
    port_owned_by_stack "$port" && return 0
    port_in_use "$port" || return 1
    deadline=$(( $(date +%s) + 6 ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
        sleep 1
        port_bindable "$port" "$proto" && return 0
    done
    return 1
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
# ── Docker Compose version ─────────────────────────────────
# Compose 2.24.x — what Ubuntu 24.04's docker-compose-v2 package ships —
# attaches a container's networks one `network connect` at a time after
# creating it and randomly drops one of them (docker/compose#11533, fixed
# in 2.26.1). opennvr-core then comes up on opennvr_apps only, cannot
# resolve `db` or `nats`, and its health check still reports green: the
# Ventuno Q benchmark board lost core and nats this way on a plain
# `./start.sh up`. run_validate warns below this version and
# ensure_compose_networks repairs the damage after every up regardless.
COMPOSE_MIN_VERSION="2.26.1"

# "2.24.6+ds1-0ubuntu2" → "2.24.6"; "v2.29.7" → "2.29.7"; "" when the
# plugin is missing or prints something that is not a version.
compose_version() {
    docker compose version --short 2>/dev/null | sed -E 's/^v//; s/[^0-9.].*$//' | grep -E '^[0-9]+(\.[0-9]+)*$'
}

# version_ge A B — true when dotted version A is B or newer (numeric parts,
# missing parts count as 0). bash 3.2 compatible.
version_ge() {
    local a b i x y
    IFS=. read -r -a a <<<"$1"
    IFS=. read -r -a b <<<"$2"
    for i in 0 1 2 3; do
        x=${a[$i]:-0}; y=${b[$i]:-0}
        [ "$x" -gt "$y" ] 2>/dev/null && return 0
        [ "$x" -lt "$y" ] 2>/dev/null && return 1
    done
    return 0
}

# ── Post-up: every container on every network it declares ──
# Compares the resolved config with what Docker actually attached and
# reconnects what is missing — a no-op on a healthy stack, the fix for
# the Compose bug above on an old one. Prints each repair so the operator
# knows why the version warning matters. Skipped (non-fatal) without a
# JSON parser; a missing check must never block a working start.
ensure_compose_networks() {
    local args="$1"
    local cfg ps plan name net fixed=0
    python3_usable || return 0
    cfg=$(docker compose $args config --format json 2>/dev/null) || return 0
    ps=$(docker compose $args ps --format json 2>/dev/null) || return 0
    [ -n "$cfg" ] && [ -n "$ps" ] || return 0

    plan=$(printf '%s' "$cfg" | OPENNVR_PS_JSON="$ps" python3 -c '
import json, os, subprocess, sys
try:
    cfg = json.load(sys.stdin)
except Exception:
    sys.exit(0)
raw = os.environ.get("OPENNVR_PS_JSON", "").strip()
# Compose >= 2.21 prints one JSON object per line; older prints an array.
try:
    ps = json.loads(raw)
    if isinstance(ps, dict):
        ps = [ps]
except Exception:
    ps = []
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                ps.append(json.loads(line))
            except Exception:
                pass
nets = cfg.get("networks") or {}
def real(alias):
    return (nets.get(alias) or {}).get("name") or alias
services = cfg.get("services") or {}
for c in ps:
    svc, name = c.get("Service"), c.get("Name")
    if not svc or not name or str(c.get("State") or "").lower() != "running":
        continue
    spec = services.get(svc)
    if spec is None:
        continue  # a profile or overlay this run was not told about
    decl = spec.get("networks")
    aliases = list(decl.keys()) if isinstance(decl, dict) else list(decl or [])
    if len(aliases) < 2 or spec.get("network_mode"):
        continue  # the bug only ever drops a SECONDARY network
    want = {real(a) for a in aliases}
    # DNS names compose would have given the container on each network:
    # the service name, the container name, and any aliases declared on
    # that network. A bare `network connect` carries NONE of them, so the
    # re-attached core answered on opennvr_internal but nothing on it
    # could resolve `opennvr-core` — the detect-pipeline lost camera
    # discovery for ten minutes on the Ventuno Q (2026-11-02).
    dns = {}
    for a in aliases:
        extra = (decl.get(a) or {}).get("aliases") if isinstance(decl, dict) else None
        dns[real(a)] = ",".join(dict.fromkeys([svc, name] + list(extra or [])))
    out = subprocess.run(
        ["docker", "inspect", "-f", "{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}", name],
        capture_output=True, text=True,
    )
    if out.returncode != 0:
        continue
    have = set(out.stdout.split())
    for net in sorted(want - have):
        print(name, net, dns.get(net, svc))
' 2>/dev/null) || return 0
    [ -n "$plan" ] || return 0

    local aliases alias_args a
    while read -r name net aliases; do
        [ -n "$name" ] && [ -n "$net" ] || continue
        # Re-attach WITH the names compose would have registered, or the
        # container is reachable by IP only on that network.
        alias_args=""
        for a in ${aliases//,/ }; do
            alias_args="$alias_args --alias $a"
        done
        # shellcheck disable=SC2086
        if docker network connect $alias_args "$net" "$name" >/dev/null 2>&1; then
            echo -e "  ${YELLOW}⚠ Re-attached $name to $net${NC} — Compose left it off (see the Compose version warning)."
            fixed=$((fixed + 1))
        else
            echo -e "  ${RED}✗ $name is not on $net and could not be attached.${NC}" >&2
            echo -e "  ${GRAY}    docker network connect $net $name${NC}" >&2
        fi
    done <<<"$plan"
    [ "$fixed" -gt 0 ] && echo -e "  ${GRAY}  Upgrade Docker Compose to $COMPOSE_MIN_VERSION or newer to stop this happening.${NC}"
    return 0
}

# Reads the resolved config so overlays and profiles are included and this
# stays correct as compose changes. Skipped (non-fatal) when no JSON parser
# is available — a missing pre-flight must never block a working start.
preflight_published_ports() {
    local args="$1"
    local json entries port proto blocked=""

    json=$(docker compose $args config --format json 2>/dev/null) || return 0
    [ -n "$json" ] || return 0

    if python3_usable; then
        entries=$(printf '%s' "$json" | python3 -c '
import json, sys
try:
    cfg = json.load(sys.stdin)
except Exception:
    sys.exit(0)
seen = set()
for svc in (cfg.get("services") or {}).values():
    for p in (svc.get("ports") or []):
        pub = str(p.get("published") or "")
        # Ranges ("8888-8889") are not worth expanding here; compose
        # normalises our entries to single ports anyway.
        if not pub.isdigit():
            continue
        key = (pub, p.get("protocol") or "tcp")
        if key not in seen:
            seen.add(key)
            print(key[0], key[1])
')
    elif command -v jq >/dev/null 2>&1; then
        entries=$(printf '%s' "$json" \
            | jq -r '.services[].ports[]? | select(.published != null)
                     | "\(.published) \(.protocol // "tcp")"' 2>/dev/null \
            | grep -E '^[0-9]+ ' | sort -u)
    else
        return 0
    fi

    [ -n "$entries" ] || return 0

    while read -r port proto; do
        [ -n "$port" ] || continue
        port_usable "$port" "$proto" || blocked="${blocked}${port}/${proto} "
    done <<EOF
$entries
EOF

    [ -n "$blocked" ] || return 0

    echo -e "  ${RED}These published ports cannot be bound on this host:${NC}" >&2
    echo -e "  ${RED}    ${blocked}${NC}" >&2
    echo -e "  ${GRAY}  Docker publishing is all-or-nothing per container, so the${NC}" >&2
    echo -e "  ${GRAY}  affected service would fail to publish ANY of its ports.${NC}" >&2
    echo -e "  ${GRAY}  A port can be unbindable while nothing is listening on it:${NC}" >&2
    echo -e "  ${GRAY}  on Windows, WinNAT reserves ranges that are re-rolled at every${NC}" >&2
    echo -e "  ${GRAY}  boot (loopback publications included). Inspect them with:${NC}" >&2
    echo -e "  ${GRAY}    netsh interface ipv4 show excludedportrange protocol=tcp${NC}" >&2
    echo -e "  ${GRAY}    netsh interface ipv4 show excludedportrange protocol=udp${NC}" >&2
    echo -e "  ${GRAY}  Free the port, or reserve it permanently (admin):${NC}" >&2
    echo -e "  ${GRAY}    netsh int ipv4 add excludedportrange protocol=tcp startport=<port> numberofports=1 store=persistent${NC}" >&2
    return 1
}

# Chooses the WebRTC ICE media port and exports WEBRTC_ICE_PORT for the
# compose interpolation in docker-compose.yml. Returns non-zero when no
# usable port exists, so the caller can fail with a clear message instead
# of letting `docker compose up` die on an opaque daemon error.
configure_webrtc_ice_port() {
    # Fixed, ordered candidate list rather than any free port: the set of
    # ports an operator may need to allow through a firewall has to stay
    # small and documentable. Spread far apart because the reserved ranges
    # are handed out as runs of contiguous 100-port blocks.
    local candidates="8189 18189 28189 38189"
    local preferred="8189"
    local explicit port

    explicit="${WEBRTC_ICE_PORT:-$(get_env_var WEBRTC_ICE_PORT 2>/dev/null || echo "")}"

    # An explicit operator choice is never silently overridden — it is
    # usually mirrored by a firewall rule or router port-forward, so moving
    # off it would break remote viewing in a way that is very hard to trace.
    if [ -n "$explicit" ]; then
        case "$explicit" in
            ''|*[!0-9]*)
                echo -e "  ${RED}WEBRTC_ICE_PORT='${explicit}' is not a valid port (1024-65535).${NC}" >&2
                return 1
                ;;
        esac
        if [ "$explicit" -lt 1024 ] || [ "$explicit" -gt 65535 ]; then
            echo -e "  ${RED}WEBRTC_ICE_PORT=${explicit} is out of range (1024-65535).${NC}" >&2
            return 1
        fi
        if ! port_usable "$explicit" both; then
            echo -e "  ${RED}WEBRTC_ICE_PORT=${explicit} cannot be bound on this host.${NC}" >&2
            echo -e "  ${GRAY}  MediaMTX would fail to publish ALL of its ports, not just this one,${NC}" >&2
            echo -e "  ${GRAY}  so Live View would break with no visible error.${NC}" >&2
            echo -e "  ${GRAY}  Free the port, or pick another one via WEBRTC_ICE_PORT in .env.${NC}" >&2
            return 1
        fi
        export WEBRTC_ICE_PORT="$explicit"
        return 0
    fi

    for port in $candidates; do
        if port_usable "$port" both; then
            export WEBRTC_ICE_PORT="$port"
            if [ "$port" != "$preferred" ]; then
                # Loud on purpose: a silently drifting port is how this
                # turns into an unexplainable firewall problem weeks later.
                echo -e "  ${YELLOW}WebRTC ICE port ${preferred} is unavailable — using ${port} for this run.${NC}" >&2
                echo -e "  ${GRAY}  To pin a stable port for firewall rules, set WEBRTC_ICE_PORT in .env.${NC}" >&2
            fi
            return 0
        fi
    done

    echo -e "  ${RED}No usable WebRTC ICE port found (tried: ${candidates}).${NC}" >&2
    echo -e "  ${GRAY}  Set WEBRTC_ICE_PORT in .env to a port that is free on this host.${NC}" >&2
    return 1
}

# ── Pre-flight validation ──────────────────────────────────
run_validate() {
    local errors=0
    local warnings=0

    echo -e "${BRIGHT_CYAN}  Running pre-flight checks...${NC}"
    echo ""

    # 1. Docker: down, or not reachable by this user (the message says which).
    if report_docker_unavailable; then
        errors=$((errors + 1))
    else
        echo -e "  ${GREEN}✓ Docker is running${NC}"
        # 1b. Compose version — see COMPOSE_MIN_VERSION.
        local compose_ver
        compose_ver=$(compose_version)
        if [ -z "$compose_ver" ]; then
            echo -e "  ${YELLOW}⚠ Could not read the Docker Compose version${NC}"
            echo "      → Docker Compose v2 (the plugin, 'docker compose') is required."
            warnings=$((warnings + 1))
        elif version_ge "$compose_ver" "$COMPOSE_MIN_VERSION"; then
            echo -e "  ${GREEN}✓ Docker Compose $compose_ver${NC}"
        else
            echo -e "  ${YELLOW}⚠ Docker Compose $compose_ver is older than $COMPOSE_MIN_VERSION${NC}"
            echo "      → 2.24–2.25 randomly leave a new container off one of its networks"
            echo "        (docker/compose#11533): core loses the database, health stays green."
            echo "        start.sh re-attaches them after every up; upgrade to stop relying on that."
            echo "        Ubuntu's docker-compose-v2 package is affected — Docker's own repository"
            echo "        ships a current docker-compose-plugin: https://docs.docker.com/engine/install/"
            warnings=$((warnings + 1))
        fi
    fi

    # 2. Compose file
    if [ ! -f "$COMPOSE_FILE" ]; then
        echo -e "  ${RED}✗ Compose file not found: $COMPOSE_FILE${NC}"
        errors=$((errors + 1))
    else
        echo -e "  ${GREEN}✓ Compose file: $COMPOSE_FILE${NC}"
    fi

    # 3. .env file
    if [ ! -f ".env" ]; then
        echo -e "  ${YELLOW}⚠ No .env file — run installer first: ./start.sh install${NC}"
        errors=$((errors + 1))
    else
        echo -e "  ${GREEN}✓ .env file found${NC}"

        # 4. Default secrets check
        local insecure_keys=()
        for key in SECRET_KEY CREDENTIAL_ENCRYPTION_KEY INTERNAL_API_KEY MEDIAMTX_SECRET POSTGRES_PASSWORD; do
            local val
            val=$(get_env_var "$key")
            if echo "$val" | grep -qiE "^(dev_|insecure_|change_me|your_|changeme|placeholder|dummy)"; then
                insecure_keys+=("$key")
            fi
        done
        if [ ${#insecure_keys[@]} -gt 0 ]; then
            echo -e "  ${YELLOW}⚠ Default dev secrets detected (not safe for production):${NC}"
            for k in "${insecure_keys[@]}"; do
                echo -e "      ${GRAY}- $k${NC}"
            done
            echo -e "      → Run: ${CYAN}./scripts/generate-secrets.sh --write${NC}"
            warnings=$((warnings + 1))
        else
            echo -e "  ${GREEN}✓ Secrets look non-default${NC}"
        fi

        # 5. (password managed via first-time setup page — no check needed)

        # 6. Recordings path
        local rec_path
        rec_path=$(get_env_var "RECORDINGS_PATH")
        if [ -n "$rec_path" ] && [ "$rec_path" != "./recordings" ] && [ ! -d "$rec_path" ]; then
            echo -e "  ${YELLOW}⚠ RECORDINGS_PATH does not exist: $rec_path${NC}"
            echo -e "      → Docker will attempt to create it."
            warnings=$((warnings + 1))
        elif [ -n "$rec_path" ]; then
            echo -e "  ${GREEN}✓ RECORDINGS_PATH: $rec_path${NC}"
        fi
    fi

    # 6b. Disk space where the images and the models land. A full disk is
    # the one failure that leaves half a stack behind: the pull of a model
    # dies with "no space left on device", a container is created but never
    # started, and every later health check reads green around the hole
    # (Ventuno Q, 55 GB eMMC, 2026-11-01). Say it before the pull.
    local docker_root free_gb least_gb least_at path
    docker_root=$(docker info --format '{{.DockerRootDir}}' 2>/dev/null)
    least_gb=""; least_at=""
    for path in "${docker_root:-/var/lib/docker}" "."; do
        free_gb=$(df -Pk "$path" 2>/dev/null | awk 'NR==2 {printf "%d", $4/1024/1024}')
        [ -z "$free_gb" ] && continue
        if [ -z "$least_gb" ] || [ "$free_gb" -lt "$least_gb" ]; then least_gb=$free_gb; least_at=$path; fi
    done
    if [ -n "$least_gb" ]; then
        if [ "$least_gb" -lt "${OPENNVR_DISK_MIN_GB:-2}" ]; then
            echo -e "  ${RED}✗ ${least_gb} GB free at ${least_at} — not enough to pull an image or a model${NC}"
            echo -e "      → ${CYAN}./start.sh prune${NC} removes image tags from earlier releases; move RECORDINGS_PATH to a bigger disk."
            errors=$((errors + 1))
        elif [ "$least_gb" -lt "${OPENNVR_DISK_WARN_GB:-8}" ]; then
            echo -e "  ${YELLOW}⚠ ${least_gb} GB free at ${least_at} — a release upgrade or a new model may not fit${NC}"
            echo -e "      → ${CYAN}./start.sh prune${NC} removes image tags from earlier releases."
            warnings=$((warnings + 1))
        else
            echo -e "  ${GREEN}✓ ${least_gb} GB free at ${least_at}${NC}"
        fi
    fi
    # 7. Port conflicts
    local ports=(8000 8554 8888 8889 9997)
    local busy_ports=()
    for p in "${ports[@]}"; do
        port_in_use "$p" && busy_ports+=("$p")
    done
    if [ ${#busy_ports[@]} -gt 0 ]; then
        echo -e "  ${YELLOW}⚠ Ports already in use on host: ${busy_ports[*]}${NC}"
        echo -e "      → Another service may conflict. Check: ss -tuln"
        warnings=$((warnings + 1))
    else
        echo -e "  ${GREEN}✓ Required ports appear free${NC}"
    fi

    echo ""
    if [ $errors -gt 0 ]; then
        echo -e "  ${RED}✗ $errors error(s) — cannot start.${NC}"
        return 1
    elif [ $warnings -gt 0 ]; then
        echo -e "  ${YELLOW}⚠ $warnings warning(s) — review above before production.${NC}"
    else
        echo -e "  ${GREEN}✓ All checks passed.${NC}"
    fi
    echo ""
    return 0
}

# ── Banner (for non-install commands) ────────────────────
print_banner() {
    echo -e "${CYAN}"
    echo "  ╔══════════════════════════════════════════════╗"
    echo "  ║           OpenNVR - Smart Launcher           ║"
    echo "  ╚══════════════════════════════════════════════╝"
    echo -e "${NC}"
    echo -e "  OS detected   : ${GREEN}${OS_LABEL}${NC}"
    echo -e "  Compose file  : ${GREEN}${COMPOSE_FILE}${NC}"
    echo -e "  Command       : ${GREEN}${COMMAND}${NC}"
    echo ""
}

# ── NIC topology detection (ISSUE-6 v2) ────────────────────
#
# OpenNVR ships in two operational shapes:
#
#   single-NIC   — a Pi on home WiFi, one routable interface.
#                  Cameras and operators share that one network. nginx
#                  binds to 0.0.0.0 (the only NIC there is); there's
#                  no NIC-level isolation to offer.
#
#   dual-NIC     — paper-compliant deployment. eth0 = camera VLAN
#                  (cameras only, no default route, future V-016
#                  enforcement). eth1 = uplink/management (operators
#                  reach the UI here). nginx binds to eth1's IP only,
#                  so cameras physically cannot probe the management
#                  plane even if one is compromised.
#
# This function inspects the host's routable interfaces and decides
# which mode applies. It cannot tell which NIC is "camera-LAN" vs
# "uplink" automatically — that's a deployment choice the operator
# declares via CAMERA_NETWORK_INTERFACE / MGMT_NETWORK_INTERFACE in
# .env. With those set, we bind nginx to the management NIC's IP;
# without them on a multi-NIC host, we keep 0.0.0.0 and warn loudly
# so the operator knows they're not getting paper-compliant isolation.
#
# VLAN-tagged sub-interfaces (eth0.10, eth0.20) count as separate
# NICs and are handled the same way as physical separation, because
# the kernel presents them identically.

# Print "<iface>:<ip>" for every routable IPv4 interface, one per
# line: the networks this machine is plugged into. Excludes loopback,
# container and VM bridges, and VPN tunnels.
#
# Installation review (2026-12-02), P0-8: tailscale0 counted as a second
# network, so a one-cable board was asked the camera/operator topology
# question, which does not apply to a VPN. VPNs are still advertised to
# viewers (detect_advertise_nics); they are just not a LAN to bind to.
detect_routable_nics() {
    local iface ip
    while IFS=: read -r iface ip; do
        [ -n "$ip" ] || continue
        is_vpn_tunnel_source "$ip" "$iface" && continue
        echo "$iface:$ip"
    done <<EOF
$(detect_all_nics)
EOF
    return 0
}

# Every routable IPv4 interface but the container and VM bridges: VPN
# tunnels included.
detect_all_nics() {
    if command -v ip >/dev/null 2>&1; then
        # Linux iproute2 path.
        ip -4 -o addr show scope global 2>/dev/null \
            | awk '{print $2":"$4}' \
            | sed 's|/[0-9]*||' \
            | grep -Ev '^(docker|br-|veth|virbr|lxcbr|lxdbr|cni|flannel|cali|vxlan|podman|cilium|kube)' \
            || true
    elif command -v ifconfig >/dev/null 2>&1; then
        # macOS / BSD fallback. The awk pairs each iface line with
        # the next "inet " line under it.
        ifconfig 2>/dev/null \
            | awk '/^[a-zA-Z]/{iface=$1; sub(/:$/,"",iface)}
                   /^[[:space:]]+inet /{print iface":"$2}' \
            | grep -v ':127\.' \
            | grep -Ev '^(lo|utun|awdl|llw|anpi|en[3-9]|bridge)' \
            || true
    fi
}

# Like detect_routable_nics, but VPN tunnels (tun/tap/wg/tailscale/...)
# are kept: these are the addresses a remote viewer on the VPN reaches the
# server on. Only Docker's own interfaces are dropped.
detect_advertise_nics() {
    if command -v ip >/dev/null 2>&1; then
        detect_all_nics
    else
        detect_routable_nics
    fi
}

# Resolve a declared interface name (e.g. "eth1") to its IPv4 address.
# Returns empty string if the interface has no address or doesn't exist.
nic_ip() {
    local iface="$1"
    if [ -z "$iface" ]; then return; fi
    if command -v ip >/dev/null 2>&1; then
        ip -4 -o addr show dev "$iface" 2>/dev/null \
            | awk '{print $4}' | sed 's|/[0-9]*||' | head -1
    elif command -v ifconfig >/dev/null 2>&1; then
        ifconfig "$iface" 2>/dev/null \
            | awk '/^[[:space:]]+inet /{print $2; exit}'
    fi
}

# Returns "single", "dual-declared", or "multi-undeclared" on stdout.
# Side effects: exports NGINX_BIND_HOST so the subsequent
# `docker compose up -d --remove-orphans` picks it up via the compose interpolation
# in docker-compose.yml.
configure_nginx_bind_host() {
    local nics nic_count mode
    nics=$(detect_routable_nics)
    nic_count=$(echo "$nics" | grep -c ':' || true)

    if [ "$nic_count" -le 1 ]; then
        # Single-NIC mode — 0.0.0.0 is correct (= the one NIC).
        mode="single"
        export NGINX_BIND_HOST="${NGINX_BIND_HOST:-0.0.0.0}"
        # ISSUE-6 v8: even in single-NIC, browsers need a real host
        # in the WebRTC ICE candidates and the token-endpoint URLs.
        # detect_lan_ip prefers NGINX_BIND_HOST when set, falls back
        # to hostname / ipconfig discovery for single-NIC where the
        # bind host is the wildcard.
        local single_host
        single_host=$(detect_lan_ip 2>/dev/null || echo "")
        if [ -n "$single_host" ]; then
            set_env_var MEDIAMTX_PUBLIC_URL "https://${single_host}"
            set_env_var MEDIAMTX_WEBRTC_HOSTS "${single_host}"
            # ISSUE-6 v9: propagate to cert SAN — see dual-declared
            # branch for the rationale.
            if [ -z "$(get_env_var OPENNVR_HOST_IP 2>/dev/null)" ]; then
                export OPENNVR_HOST_IP="${single_host}"
            fi
        fi
        echo -e "  ${GRAY}NIC topology: single-NIC mode (one routable interface)${NC}" >&2
        echo -e "  ${GRAY}nginx will bind to 0.0.0.0:443 — the only network it can reach${NC}" >&2
        return 0
    fi

    # Multi-NIC host.
    local cam_iface mgmt_iface mgmt_ip existing_bind
    cam_iface=$(get_env_var "CAMERA_NETWORK_INTERFACE" 2>/dev/null || echo "")
    mgmt_iface=$(get_env_var "MGMT_NETWORK_INTERFACE" 2>/dev/null || echo "")
    existing_bind=$(get_env_var "NGINX_BIND_HOST" 2>/dev/null || echo "")

    if [ -n "$cam_iface" ] && [ -n "$mgmt_iface" ]; then
        # Operator declared the topology. Bind nginx to the management
        # NIC's IP so the camera VLAN cannot reach the UI.
        mgmt_ip=$(nic_ip "$mgmt_iface")
        if [ -z "$mgmt_ip" ]; then
            echo -e "  ${RED}MGMT_NETWORK_INTERFACE=${mgmt_iface} has no IPv4 address.${NC}" >&2
            echo -e "  ${YELLOW}Aborting before docker compose up.${NC}" >&2
            return 1
        fi
        mode="dual-declared"
        export NGINX_BIND_HOST="$mgmt_ip"
        # ISSUE-6 v8: tell opennvr-core and mediamtx where browsers
        # will reach them. MEDIAMTX_PUBLIC_URL → token endpoint
        # emits HTTPS URLs through nginx. MEDIAMTX_WEBRTC_HOSTS →
        # mediamtx advertises ICE candidates the LAN browser can
        # reach for the UDP/8189 media path.
        set_env_var MEDIAMTX_PUBLIC_URL "https://${mgmt_ip}"
        set_env_var MEDIAMTX_WEBRTC_HOSTS "${mgmt_ip}"
        # ISSUE-6 v9: propagate the IP to the cert init containers
        # so the TLS cert SAN list includes the IP browsers will
        # actually visit. Without this, the cert is generated with
        # only loopback in the SAN and the browser warns about both
        # CN/IP mismatch AND self-signed CA. With it, only the
        # CA-not-trusted warning fires (one click to accept).
        # We don't override an operator-set OPENNVR_HOST_IP — they
        # may have a specific reason to want a different SAN entry.
        if [ -z "$(get_env_var OPENNVR_HOST_IP 2>/dev/null)" ]; then
            export OPENNVR_HOST_IP="${mgmt_ip}"
        fi
        echo -e "  ${GREEN}NIC topology: dual-NIC (cameras isolated from operator network)${NC}" >&2
        echo -e "  ${GRAY}  camera network : ${WHITE}${cam_iface}${GRAY}  (UI not exposed here)${NC}" >&2
        echo -e "  ${GRAY}  operator uplink: ${WHITE}${mgmt_iface} (${mgmt_ip})${GRAY}  ← UI bound here${NC}" >&2
        echo -e "  ${WHITE}  Web UI:${NC} ${CYAN}https://${mgmt_ip}/${NC}" >&2
        return 0
    fi

    # Multi-NIC, operator hasn't declared. Honor explicit
    # NGINX_BIND_HOST if set (operator made a conscious choice
    # earlier and persisted it to .env). Otherwise, if we have a
    # TTY, walk the operator through a topology decision; if not
    # (CI / scripted invocation), fall back to 0.0.0.0 with a warning.
    if [ -n "$existing_bind" ]; then
        export NGINX_BIND_HOST="$existing_bind"
        echo -e "  ${GRAY}NIC topology: multi-NIC, NGINX_BIND_HOST=${existing_bind} (explicit choice)${NC}" >&2
        return 0
    fi

    if [ -t 0 ] && stdout_tty; then
        prompt_nic_topology "$nics" || return $?
        return 0
    fi

    mode="multi-undeclared"
    export NGINX_BIND_HOST="0.0.0.0"
    # Best-effort browser-facing URLs even without a declared topology:
    # this branch previously exported no MEDIAMTX_PUBLIC_URL at all, so
    # compose fell back to https://localhost and live view broke for
    # every LAN client. detect_lan_ip is now route-aware (default-route
    # source IP), so its guess is the operator-facing NIC, not
    # enumeration luck.
    local fallback_host
    fallback_host=$(detect_lan_ip 2>/dev/null || echo "")
    if [ -n "$fallback_host" ]; then
        set_env_var MEDIAMTX_PUBLIC_URL "https://${fallback_host}"
        set_env_var MEDIAMTX_WEBRTC_HOSTS "${fallback_host}"
        if [ -z "$(get_env_var OPENNVR_HOST_IP 2>/dev/null)" ]; then
            export OPENNVR_HOST_IP="${fallback_host}"
        fi
    fi
    echo -e "  ${YELLOW}NIC topology: multi-NIC, undeclared (non-interactive)${NC}" >&2
    echo -e "  ${GRAY}  Detected ${nic_count} routable interfaces:${NC}" >&2
    echo "$nics" | while IFS=: read -r iface ip; do
        echo -e "  ${GRAY}    - ${WHITE}${iface}${GRAY} (${ip})${NC}" >&2
    done
    echo -e "  ${YELLOW}  nginx will bind to 0.0.0.0:443, which reaches ALL of these.${NC}" >&2
    echo -e "  ${YELLOW}  Re-run ./start.sh up interactively to configure NIC isolation,${NC}" >&2
    echo -e "  ${YELLOW}  or set NGINX_BIND_HOST/CAMERA_NETWORK_INTERFACE/MGMT_NETWORK_INTERFACE${NC}" >&2
    echo -e "  ${YELLOW}  in .env directly.${NC}" >&2
    return 0
}

# ── Interactive NIC topology walkthrough ───────────────────
#
# Triggered when start.sh detects multi-NIC undeclared AND has a
# TTY. Presents the detected NICs, asks the operator how their
# network is set up (single-LAN, dual-NIC, or "decide later"), and
# persists the choice to .env so subsequent runs skip the prompt.
#
# For dual-NIC, the prompt also offers to apply paper-compliant
# host hardening (nftables forward-drop between camera and uplink
# NICs) via the separate ./scripts/apply-camera-vlan-hardening.sh
# script — the operator sees every command before any sudo is
# requested, and a one-line revert is available.

write_env_var() {
    # Three behaviours, in priority order:
    #   1. ^KEY=...        (already uncommented)  → update in place
    #   2. ^#KEY=...       (commented placeholder) → uncomment + update
    #   3. neither present                        → append at end
    # This avoids the cosmetic foot-gun where .env ends up with both
    # the original commented placeholder AND a freshly-appended
    # uncommented duplicate after the NIC walkthrough writes.
    local key="$1" value="$2" file="${3:-.env}"
    if [ ! -f "$file" ]; then
        echo "${key}=${value}" > "$file"
        return 0
    fi
    # Portable sed -i across GNU and BSD via .bak suffix.
    if grep -q "^${key}=" "$file" 2>/dev/null; then
        sed -i.bak "s|^${key}=.*|${key}=${value}|" "$file" \
            && rm -f "${file}.bak"
    elif grep -qE "^#[[:space:]]*${key}=" "$file" 2>/dev/null; then
        # Uncomment-in-place: the original placeholder line (e.g.
        # ``#CAMERA_NETWORK_INTERFACE=eth0`` from .env.example) gets
        # rewritten as ``CAMERA_NETWORK_INTERFACE=<chosen-value>``.
        sed -i.bak -E "s|^#[[:space:]]*${key}=.*|${key}=${value}|" "$file" \
            && rm -f "${file}.bak"
    else
        echo "${key}=${value}" >> "$file"
    fi
}

# export + persist in one step.
#
# Values detected from the host topology (the LAN IP browsers reach us on)
# used to be exported only, so they lived just in this script's process. Any
# `docker compose up -d` that recreated a container without them baked an
# empty value in — which silently killed live WebRTC, because MediaMTX then
# advertises only its own Docker-bridge address as an ICE candidate. Writing
# them to .env makes every compose entry point see the same value.
#
# Always overwrites: these are DETECTED, so a host whose LAN IP changed must
# refresh rather than keep a stale value. Operator-set values are read via
# get_env_var by the callers before they decide, so they are not clobbered.
set_env_var() {
    local key="$1" value="$2"
    export "${key}=${value}"
    write_env_var "$key" "$value"
}

prompt_nic_topology() {
    local nics="$1"
    local -a nic_array=()
    while IFS=: read -r iface ip; do
        [ -z "$iface" ] && continue
        nic_array+=("$iface:$ip")
    done < <(echo "$nics")
    local n=${#nic_array[@]}

    echo "" >&2
    echo -e "  ${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}" >&2
    echo -e "  ${YELLOW}NIC topology: I see ${n} routable interfaces.${NC}" >&2
    echo -e "  ${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}" >&2
    echo "" >&2
    echo -e "  ${WHITE}Detected interfaces:${NC}" >&2
    local i
    for i in $(seq 1 "$n"); do
        local entry="${nic_array[$((i-1))]}"
        local iface="${entry%%:*}"
        local ip="${entry##*:}"
        printf "    %b%d)%b %-14s %b%s%b\n" \
            "$WHITE" "$i" "$NC" "$iface" "$GRAY" "$ip" "$NC" >&2
    done
    echo "" >&2
    echo -e "  ${WHITE}How is your network set up?${NC}" >&2
    echo "" >&2
    echo -e "    ${WHITE}1)${NC} ${WHITE}Simple${NC} ${GRAY}— one network for cameras, phone, and computer.${NC}" >&2
    echo -e "       ${GRAY}Most home / small-office setups.${NC}" >&2
    echo -e "       ${GRAY}Tip: change every camera's default password before connecting.${NC}" >&2
    echo "" >&2
    echo -e "    ${WHITE}2)${NC} ${WHITE}Advanced${NC} ${GRAY}— cameras on a separate network from operators.${NC}" >&2
    echo -e "       ${GRAY}Needs two network cables or a VLAN-aware managed switch.${NC}" >&2
    echo -e "       ${GRAY}Stronger isolation if a camera gets hacked.${NC}" >&2
    echo "" >&2
    echo -e "    ${WHITE}3)${NC} ${WHITE}Not sure${NC} ${GRAY}— I'll pick the safe default (Simple) for you.${NC}" >&2
    echo "" >&2

    # Enter takes Simple, the safe default the menu promises. An empty
    # answer used to be a hidden "skip for now": nginx bound to 0.0.0.0
    # but no stream address or WebRTC hosts were written, so the stack
    # came up with live view pointing at localhost, and the menu asked
    # again at every up. On a box with several interfaces (WiFi and a
    # VPN) an operator who pressed Enter here got a half-configured
    # install and no error (Ventuno Q, 2026-11-13). The read tolerates
    # EOF (set -e; same rule as the installer's prompts).
    local choice
    read -rp "  Your choice [1]: " choice || true
    choice="${choice:-1}"
    choice=$(echo "$choice" | tr '[:upper:]' '[:lower:]')
    # Normalise numeric choices to letter aliases so the case block
    # below stays compact. "3" = Not sure → defaults to Simple (= 1 = s).
    case "$choice" in
        1) choice="s" ;;
        2) choice="d" ;;
        3) choice="s" ;;
    esac

    case "$choice" in
        s)
            write_env_var NGINX_BIND_HOST "0.0.0.0"
            export NGINX_BIND_HOST="0.0.0.0"
            local lan_hint
            lan_hint=$(detect_lan_ip 2>/dev/null || echo "")
            # ISSUE-6 v8: emit HTTPS URLs through nginx and tell
            # mediamtx where to advertise ICE candidates.
            # ISSUE-6 v9: also propagate to OPENNVR_HOST_IP so the
            # cert SAN includes the LAN IP — see dual-declared
            # branch for the rationale.
            if [ -n "$lan_hint" ]; then
                set_env_var MEDIAMTX_PUBLIC_URL "https://${lan_hint}"
                # Every routable address, not only the one the UI URL
                # names: a browser that reaches this host over a second
                # interface (a VPN such as Tailscale, WiFi beside the
                # cable) gets a video session and then no video, because
                # the only ICE candidate advertised is an address it
                # cannot route to — "deadline exceeded while waiting
                # connection" in MediaMTX's log (Ventuno Q, 2026-11-13,
                # watched over Tailscale). Advertising all of them costs
                # nothing: the browser tries each and keeps the one that
                # answers.
                local all_hosts
                all_hosts=$(echo "$nics" | awk -F: '{print $2}' | grep -v '^$' | paste -sd, -)
                case ",${all_hosts}," in *",${lan_hint},"*) ;; *) all_hosts="${lan_hint}${all_hosts:+,$all_hosts}" ;; esac
                set_env_var MEDIAMTX_WEBRTC_HOSTS "${all_hosts}"
                if [ -z "$(get_env_var OPENNVR_HOST_IP 2>/dev/null)" ]; then
                    export OPENNVR_HOST_IP="${lan_hint}"
                fi
            fi
            echo "" >&2
            echo -e "  ${GREEN}✓ Single-LAN mode saved.${NC}" >&2
            echo -e "  ${GRAY}  nginx will bind to 0.0.0.0:443 (reachable from any${NC}" >&2
            echo -e "  ${GRAY}  device that can route to this host).${NC}" >&2
            if [ -n "$lan_hint" ]; then
                echo -e "  ${WHITE}  Web UI:${NC} ${CYAN}https://${lan_hint}/${NC}" >&2
            else
                echo -e "  ${WHITE}  Web UI:${NC} ${CYAN}https://<server-ip>/${NC}" >&2
            fi
            echo -e "  ${GRAY}  (Wrote NGINX_BIND_HOST=0.0.0.0 to .env)${NC}" >&2
            return 0
            ;;
        d)
            local cam_choice mgmt_choice cam_iface mgmt_iface mgmt_ip
            read -rp "  Which number is the CAMERA-LAN side?     [1-${n}]: " cam_choice || true
            read -rp "  Which number is the OPERATOR-UPLINK side? [1-${n}]: " mgmt_choice || true
            # Validation: numeric, in range, distinct.
            if ! [[ "$cam_choice" =~ ^[0-9]+$ ]] || \
               [ "$cam_choice" -lt 1 ] || [ "$cam_choice" -gt "$n" ]; then
                echo -e "  ${RED}Invalid camera-NIC choice: ${cam_choice}. Aborting.${NC}" >&2
                return 1
            fi
            if ! [[ "$mgmt_choice" =~ ^[0-9]+$ ]] || \
               [ "$mgmt_choice" -lt 1 ] || [ "$mgmt_choice" -gt "$n" ]; then
                echo -e "  ${RED}Invalid uplink-NIC choice: ${mgmt_choice}. Aborting.${NC}" >&2
                return 1
            fi
            if [ "$cam_choice" = "$mgmt_choice" ]; then
                echo -e "  ${RED}Same NIC chosen for both sides — that defeats isolation.${NC}" >&2
                echo -e "  ${RED}Aborting; nothing written to .env.${NC}" >&2
                return 1
            fi
            cam_iface="${nic_array[$((cam_choice-1))]%%:*}"
            mgmt_iface="${nic_array[$((mgmt_choice-1))]%%:*}"
            mgmt_ip="${nic_array[$((mgmt_choice-1))]##*:}"

            write_env_var CAMERA_NETWORK_INTERFACE "$cam_iface"
            write_env_var MGMT_NETWORK_INTERFACE "$mgmt_iface"
            export NGINX_BIND_HOST="$mgmt_ip"
            # First-run parity with the dual-declared branch of
            # configure_nginx_bind_host: that branch only runs on the
            # NEXT ./start.sh up (it reads the interface names we just
            # wrote to .env). Without these exports, the compose up
            # that follows THIS walkthrough falls back to
            # https://localhost for the browser-facing stream URLs and
            # advertises no reachable WebRTC ICE host — live view
            # broken until a restart nobody knows they need.
            set_env_var MEDIAMTX_PUBLIC_URL "https://${mgmt_ip}"
            set_env_var MEDIAMTX_WEBRTC_HOSTS "${mgmt_ip}"
            if [ -z "$(get_env_var OPENNVR_HOST_IP 2>/dev/null)" ]; then
                export OPENNVR_HOST_IP="${mgmt_ip}"
            fi
            echo "" >&2
            echo -e "  ${GREEN}✓ Dual-NIC mode saved.${NC}" >&2
            echo -e "  ${GRAY}  camera network : ${WHITE}${cam_iface}${GRAY}  (UI not exposed here)${NC}" >&2
            echo -e "  ${GRAY}  operator uplink: ${WHITE}${mgmt_iface} (${mgmt_ip})${GRAY}  ← UI bound here${NC}" >&2
            echo "" >&2
            echo -e "  ${WHITE}  Web UI:${NC} ${CYAN}https://${mgmt_ip}/${NC}" >&2
            echo -e "  ${GRAY}  (Wrote CAMERA_NETWORK_INTERFACE + MGMT_NETWORK_INTERFACE to .env)${NC}" >&2
            echo "" >&2

            # Offer the paper-compliant host hardening as a separate
            # consent step. The harden script is the only thing in
            # the OpenNVR install path that asks for sudo, so we
            # surface the choice loudly.
            local harden_script="./scripts/apply-camera-vlan-hardening.sh"
            if [ -x "$harden_script" ]; then
                echo -e "  ${WHITE}Apply host firewall rules to enforce the camera/uplink separation?${NC}" >&2
                echo -e "  ${GRAY}This installs Linux firewall (nftables) rules that block IP${NC}" >&2
                echo -e "  ${GRAY}forwarding between ${cam_iface} (cameras) and ${mgmt_iface} (uplink).${NC}" >&2
                echo -e "  ${GRAY}Effect: a compromised camera cannot use this host as a${NC}" >&2
                echo -e "  ${GRAY}stepping stone to reach your LAN. Requires sudo once.${NC}" >&2
                echo -e "  ${GRAY}Every command is printed before running. Reverse with:${NC}" >&2
                echo -e "  ${GRAY}    ./scripts/revert-camera-vlan-hardening.sh${NC}" >&2
                echo "" >&2
                local apply_choice
                read -rp "  Apply hardening now? [y/N]: " apply_choice || true
                if [[ "$apply_choice" =~ ^[Yy]$ ]]; then
                    bash "$harden_script" \
                        --camera-iface "$cam_iface" \
                        --mgmt-iface "$mgmt_iface" \
                        || echo -e "  ${YELLOW}Hardening failed/aborted; see output above.${NC}" >&2
                else
                    echo -e "  ${GRAY}Skipped. Run ${WHITE}${harden_script}${GRAY} later when ready.${NC}" >&2
                fi
            fi
            return 0
            ;;
        l)
            # "Later": bind to every interface, write nothing, ask again
            # at the next up. Typed on purpose only — Enter is Simple.
            export NGINX_BIND_HOST="0.0.0.0"
            echo "" >&2
            echo -e "  ${GRAY}Skipping for now. nginx will bind to 0.0.0.0:443.${NC}" >&2
            echo -e "  ${GRAY}You'll see this prompt again next ./start.sh up.${NC}" >&2
            return 0
            ;;
        *)
            echo -e "  ${RED}Invalid choice: ${choice}. Aborting.${NC}" >&2
            return 1
            ;;
    esac
}

# ── Security posture surfacer (ISSUE-6 v5) ─────────────────
#
# Prints a banner *every* ./start.sh up/build flagging any
# actionable security limitation we can detect: single-LAN trust
# mode, dual-NIC declared but kernel-level hardening not applied,
# legacy escape-hatch env vars left set, etc. Silent when there's
# nothing to flag — operators with a fully-locked-down deployment
# don't get noise.
#
# Detection signals:
#   * NIC topology      — CAMERA_/MGMT_NETWORK_INTERFACE in .env
#   * Hardening applied — presence of ./host-hardening/snapshot-active
#                         symlink (created by apply, removed by revert)
#   * Legacy flags      — ALLOW_REMOTE_MEDIAMTX in env
#
# The function writes to stderr so it's visible alongside other
# boot output but doesn't pollute anything that captures stdout.

print_security_posture() {
    local cam_iface mgmt_iface
    cam_iface=$(get_env_var "CAMERA_NETWORK_INTERFACE" 2>/dev/null || echo "")
    mgmt_iface=$(get_env_var "MGMT_NETWORK_INTERFACE" 2>/dev/null || echo "")

    local warnings=""
    local has_warnings=0

    # 1. Single-LAN trust mode. NIC vars unset → operator picked
    #    Simple (or hasn't declared) → cameras and operators share
    #    one network. Same security finding as before, friendlier
    #    wording: lead with an actionable tip (change camera default
    #    passwords) rather than scary jargon.
    if [ -z "$cam_iface" ] && [ -z "$mgmt_iface" ]; then
        has_warnings=1
        warnings+="  ${CYAN}ℹ${NC}  ${WHITE}Simple network setup${NC} ${GRAY}(cameras and computer on one network)${NC}\n"
        warnings+="     ${GRAY}Tip: change every camera's default password before you${NC}\n"
        warnings+="     ${GRAY}connect it. That's how most home cameras get hacked.${NC}\n"
        warnings+="     ${GRAY}Want stronger isolation? See dual-NIC mode in ${WHITE}.env.example${GRAY}.${NC}\n"
    fi

    # 2. Dual-NIC declared but kernel-level hardening not active.
    #    Audience here is advanced (they picked dual-NIC), so keep
    #    the technical detail — but compact it.
    if [ -n "$cam_iface" ] && [ -n "$mgmt_iface" ]; then
        if [ ! -L "./host-hardening/snapshot-active" ]; then
            has_warnings=1
            warnings+="  ${YELLOW}⚠${NC}  ${WHITE}Camera/uplink isolation not enforced at the firewall${NC}\n"
            warnings+="     ${GRAY}nginx is bound to ${mgmt_iface} only (good), but the kernel${NC}\n"
            warnings+="     ${GRAY}doesn't yet block forwarding between ${cam_iface} and ${mgmt_iface}.${NC}\n"
            warnings+="     ${GRAY}Fix: ${WHITE}./scripts/apply-camera-vlan-hardening.sh${NC}\n"
        fi
    fi

    # 3. Legacy ALLOW_REMOTE_MEDIAMTX env var — compact, technical.
    if [ -n "${ALLOW_REMOTE_MEDIAMTX:-}" ] || \
       [ -n "$(get_env_var ALLOW_REMOTE_MEDIAMTX 2>/dev/null)" ]; then
        has_warnings=1
        warnings+="  ${YELLOW}⚠${NC}  ${WHITE}ALLOW_REMOTE_MEDIAMTX is set but ignored${NC} ${GRAY}(retired in V-015).${NC}\n"
        warnings+="     ${GRAY}Remove the line from .env to silence.${NC}\n"
    fi

    if [ "$has_warnings" -eq 1 ]; then
        echo "" >&2
        echo -e "  ${WHITE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}" >&2
        echo -e "  ${WHITE}Heads up:${NC}" >&2
        echo -e "  ${WHITE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}" >&2
        printf "%b" "$warnings" >&2
        echo "" >&2
    fi
}

# ── Access URL surfacer (ISSUE-6) ──────────────────────────
#
# Until ISSUE-6 the script told the operator to hit
# http://localhost:8000 — which only works on the host machine
# because opennvr-core is bound to 127.0.0.1. With the nginx TLS
# reverse proxy in the compose, LAN clients hit https://<host-ip>/
# instead, and the host's own browser can use either.
#
# We try to detect the LAN-facing IP best-effort so the operator
# sees a clickable URL. Failure paths fall back to a generic
# "https://<server-ip>/" string so the message is never misleading.
# True if this source-IP / egress-interface pair looks like a VPN
# tunnel rather than the operator's LAN. Route-aware detection has one
# failure mode the heuristics it replaced did not: on a host running a
# full-tunnel VPN (Tailscale, WireGuard, ...) the default route IS the
# tunnel, so `ip route get` deterministically returns the tunnel IP —
# and MEDIAMTX_PUBLIC_URL, the WebRTC ICE hosts, and the cert SAN get
# pinned to an address LAN browsers can't reach. Two independent
# signals, either one disqualifies:
#   * egress device named like a tunnel (wg*, tun*, tap*, utun*,
#     tailscale*, zt* (ZeroTier), nebula*)
#   * source address in 100.64.0.0/10 — the CGNAT range Tailscale
#     allocates from; never a home/office LAN address in practice
# Operators who genuinely WANT the tunnel address (remote-only access)
# set OPENNVR_HOST_IP in .env, which wins before detection runs.
is_vpn_tunnel_source() {
    local src="$1" dev="$2"
    case "$dev" in
        wg*|tun*|tap*|utun*|tailscale*|zt*|nebula*) return 0 ;;
    esac
    case "$src" in
        100.*)
            local second
            second="${src#100.}"
            second="${second%%.*}"
            case "$second" in
                6[4-9]|7[0-9]|8[0-9]|9[0-9]|1[0-1][0-9]|12[0-7]) return 0 ;;
            esac
            ;;
    esac
    return 1
}

detect_lan_ip() {
    # Self-review M-1: on dual-NIC hosts, NGINX_BIND_HOST is the
    # *authoritative* answer for "which IP does the operator browse
    # to" — `configure_nginx_bind_host` already picked the right
    # NIC. Prefer it over any fallback so we don't show a URL that
    # nginx isn't actually bound to. Skip 0.0.0.0 because that's
    # "all interfaces" and not a real visit target.
    if [ -n "${NGINX_BIND_HOST:-}" ] && [ "$NGINX_BIND_HOST" != "0.0.0.0" ]; then
        echo "$NGINX_BIND_HOST"
        return
    fi
    # OPENNVR_HOST_IP from .env wins next — it's what the cert SAN
    # list was generated against, so it's the URL with the *least*
    # browser warning.
    local override
    override=$(get_env_var "OPENNVR_HOST_IP" 2>/dev/null || echo "")
    if [ -n "$override" ]; then
        echo "$override"
        return
    fi
    # Route-aware detection: the source IP the kernel would use to
    # reach the internet. On multi-NIC hosts this lands on the
    # operator-facing NIC by construction — a directly-attached
    # camera NIC has no default route — unlike the `hostname -I`
    # fallback below, whose ordering is interface-enumeration luck
    # and can pick the camera NIC (wrong MEDIAMTX_PUBLIC_URL, wrong
    # WebRTC ICE hosts, wrong cert SAN). No packet is sent: `ip
    # route get` is a pure routing-table lookup.
    if command -v ip >/dev/null 2>&1; then
        local route_out route_src route_dev
        route_out=$(ip -4 route get 1.1.1.1 2>/dev/null | head -n 1)
        route_src=$(printf '%s\n' "$route_out" \
            | awk '{for (i=1; i<=NF; i++) if ($i == "src") {print $(i+1); exit}}')
        route_dev=$(printf '%s\n' "$route_out" \
            | awk '{for (i=1; i<=NF; i++) if ($i == "dev") {print $(i+1); exit}}')
        # A tunnel egress means "the default route is the VPN", not
        # "this is the operator-facing NIC" — skip to the LAN
        # heuristics below instead of pinning URLs/certs to an
        # address LAN browsers can't reach (see is_vpn_tunnel_source).
        if [ -n "$route_src" ] && ! is_vpn_tunnel_source "$route_src" "${route_dev:-}"; then
            echo "$route_src"
            return
        fi
    fi
    # No usable default route (an air-gapped host, or one whose only
    # default route is a VPN): the first global address on a non-tunnel
    # interface, in interface order — deterministic, unlike the
    # `hostname -I` fallback below.
    local nic_if nic_addr
    while IFS=: read -r nic_if nic_addr; do
        [ -n "$nic_addr" ] || continue
        if is_vpn_tunnel_source "$nic_addr" "$nic_if"; then continue; fi
        echo "$nic_addr"
        return
    done <<EOF
$(detect_routable_nics)
EOF
    # Linux: hostname -I returns space-separated v4/v6 addresses on
    # configured interfaces. Take the first non-loopback v4.
    if command -v hostname >/dev/null 2>&1; then
        local first
        first=$(hostname -I 2>/dev/null | tr ' ' '\n' \
                | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' \
                | grep -v '^127\.' \
                | head -n 1 || true)
        if [ -n "$first" ]; then
            echo "$first"
            return
        fi
    fi
    # macOS fallback — ipconfig getifaddr en0 or en1.
    if command -v ipconfig >/dev/null 2>&1; then
        for iface in en0 en1 en2; do
            local ip
            ip=$(ipconfig getifaddr "$iface" 2>/dev/null || true)
            if [ -n "$ip" ]; then echo "$ip"; return; fi
        done
    fi
    echo ""
}

# ── Camera-discovery LAN IPs (OPENNVR_LAN_IPS) ─────────────
# The bridge-networked core container can't see the host's NICs, so ONVIF
# discovery relies on the launcher exporting the host's LAN address(es).
# OPENNVR_HOST_IP (exported by configure_nginx_bind_host) covers the
# operator-facing NIC, but on a multi-NIC host the camera LAN is usually a
# *different* NIC — so export every routable private IPv4 as OPENNVR_LAN_IPS
# too and discovery scans each NIC's subnet. Compose passes both variables
# to opennvr-core; an operator-set .env value always wins.
export_camera_lan_ips() {
    if [ -n "${OPENNVR_LAN_IPS:-}" ] || [ -n "$(get_env_var OPENNVR_LAN_IPS 2>/dev/null)" ]; then
        return 0
    fi
    local ips="" iface ip
    while IFS=: read -r iface ip; do
        [ -n "$ip" ] || continue
        if is_vpn_tunnel_source "$ip" "$iface"; then continue; fi
        # RFC1918 only — a public or CGNAT address is never a camera LAN.
        case "$ip" in
            10.*|192.168.*|172.1[6-9].*|172.2[0-9].*|172.3[01].*) ;;
            *) continue ;;
        esac
        case ",${ips}," in *",${ip},"*) continue ;; esac
        ips="${ips:+${ips},}${ip}"
    done <<EOF
$(detect_routable_nics)
EOF
    if [ -n "$ips" ]; then
        export OPENNVR_LAN_IPS="$ips"
        case "$ips" in
            *,*) echo -e "  ${GRAY}Camera discovery will cover subnets of: ${ips}${NC}" >&2 ;;
        esac
    fi
}

# ── Host LAN IP hint file (./data/net-hints/host-ips) ──────
# The OPENNVR_HOST_IP/OPENNVR_LAN_IPS env vars are frozen into the core
# container at creation, so they go stale when the host moves to another
# subnet. This file is bind-mounted read-only into the container (see
# docker-compose.yml) and rewritten on every launcher run; the server's
# detect_local_subnets() reads it first, so ONVIF discovery follows the
# host's *current* networks without a container recreate.
write_net_hints() {
    local hints="" candidate
    for candidate in \
        "${OPENNVR_HOST_IP:-}" "$(get_env_var OPENNVR_HOST_IP 2>/dev/null || true)" \
        "${OPENNVR_LAN_IPS:-}" "$(get_env_var OPENNVR_LAN_IPS 2>/dev/null || true)"; do
        local token
        for token in $(printf '%s' "$candidate" | tr ',' ' '); do
            [ -n "$token" ] || continue
            case " ${hints} " in *" ${token} "*) continue ;; esac
            hints="${hints}${hints:+ }${token}"
        done
    done
    # Best-effort: a permission problem (e.g. the dir was first created
    # root-owned by Docker) must not abort the launch under set -e.
    if [ -n "$hints" ]; then
        { mkdir -p ./data/net-hints \
            && printf '%s\n' "$hints" > ./data/net-hints/host-ips.tmp \
            && mv -f ./data/net-hints/host-ips.tmp ./data/net-hints/host-ips; } 2>/dev/null \
            || echo -e "  ${YELLOW}⚠ Couldn't write ./data/net-hints/host-ips (check permissions)${NC}" >&2
    else
        rm -f ./data/net-hints/host-ips 2>/dev/null || true
    fi
    write_advertise_hints "$hints"
}

# ── WebRTC advertise hint file (./data/net-hints/advertise-ips) ──
# The addresses a viewer's browser may reach this server on, which core
# advertises as WebRTC ICE host candidates (webrtc_ice_host_service.py).
# Unlike host-ips (which ONVIF discovery scans as camera LANs) this one
# includes VPN tunnels — WireGuard, Tailscale, FortiClient — so a remote
# viewer on the VPN gets a candidate it can use. On a dual-NIC host with
# nginx bound to one address, only that address: the media ports are
# published there alone. $1 = the host-ips list, listed first so the
# operator-facing LAN address leads.
write_advertise_hints() {
    local adv="" token iface ip bind
    bind="${NGINX_BIND_HOST:-$(get_env_var NGINX_BIND_HOST 2>/dev/null || true)}"
    if [ -n "$bind" ] && [ "$bind" != "0.0.0.0" ]; then
        adv="$bind"
    else
        for token in $1; do
            case " ${adv} " in *" ${token} "*) continue ;; esac
            adv="${adv}${adv:+ }${token}"
        done
        while IFS=: read -r iface ip; do
            [ -n "$ip" ] || continue
            case "$ip" in 127.*|169.254.*) continue ;; esac
            case " ${adv} " in *" ${ip} "*) continue ;; esac
            adv="${adv}${adv:+ }${ip}"
        done <<EOF
$(detect_advertise_nics)
EOF
    fi
    if [ -n "$adv" ]; then
        { mkdir -p ./data/net-hints \
            && printf '%s\n' "$adv" > ./data/net-hints/advertise-ips.tmp \
            && mv -f ./data/net-hints/advertise-ips.tmp ./data/net-hints/advertise-ips; } 2>/dev/null \
            || echo -e "  ${YELLOW}⚠ Couldn't write ./data/net-hints/advertise-ips (check permissions)${NC}" >&2
    else
        rm -f ./data/net-hints/advertise-ips 2>/dev/null || true
    fi
}

# The last lines of up/build: where to open OpenNVR and, on a first start,
# the setup code next to it. The code used to be printed in the middle, as
# core's own log banner ("Pass this token in the `setup_token` field of
# POST /auth/first-time-setup ..."), followed by the update runner's lines,
# the URLs, a certificate tip and the API docs; "paste the setup token shown
# above" then pointed at something already scrolled away (2026-12-03).
print_access_urls() {
    local lan_ip
    lan_ip=$(detect_lan_ip)
    echo ""
    if [ -n "$lan_ip" ]; then
        echo -e "    Open        ${CYAN}https://${lan_ip}/${NC}      ${GRAY}(on this machine: https://localhost/)${NC}"
    else
        echo -e "    Open        ${CYAN}https://localhost/${NC}      ${GRAY}(from another device: https://<this machine's address>/)${NC}"
    fi
    [ -z "${SETUP_CODE:-}" ] || echo -e "    Setup code  ${WHITE}${SETUP_CODE}${NC}"
    # An active agent example has its own page (sign in with your OpenNVR account).
    _ex_profile="$(get_env_var OPENNVR_EXAMPLE_PROFILE 2>/dev/null)"
    _ex="$(get_env_var OPENNVR_EXAMPLE 2>/dev/null)"
    case "${_ex_profile}:${_ex}" in
        camera-agent:*|camera-agent-chat:*|*:camera-agent)
            echo -e "    Camera Agent ${CYAN}https://${lan_ip:-localhost}:9100/demo${NC}  ${GRAY}(ask your cameras, by voice or chat)${NC}"
            ;;
    esac
    if [ -n "${SETUP_CODE:-}" ]; then
        echo ""
        echo -e "    Paste the code on the first page to create your admin account; it works once."
        echo -e "    ${GRAY}The browser warns about the certificate the first time: click Advanced, then Accept the risk.${NC}"
        echo -e "    ${GRAY}Code refused? Run ${CYAN}./start.sh restart${GRAY} for a new one.${NC}"
    fi
}

# ── The verdict: one honest line at the end of up/build ───
# Installation review (2026-12-02), P0-6: "✓ OpenNVR is running!" was printed
# the moment `compose up -d` returned, before core was healthy; a core that
# then timed out or went unhealthy aborted the run under `set -e`, silently
# skipping the update-runner and time-sync steps; and a container stuck in
# a crash loop (the LAN probe, #960) was never mentioned. Now the steps all
# run, and the last thing said is the verdict: running only when core is
# healthy, with every container that is not well named.
#
# Containers that are not well, one line each. Reads lines of
# "name|status|health|exit code|restart count" (docker inspect).
stack_problems_from() {
    local name status health code restarts
    while IFS='|' read -r name status health code restarts; do
        name=${name#/}
        [ -n "$name" ] || continue
        case "$status" in
            restarting) echo "$name: keeps crashing and restarting (${restarts:-?} restarts so far)" ;;
            dead)       echo "$name: dead" ;;
            created)    echo "$name: created but never started" ;;
            exited)     [ "${code:-0}" = 0 ] || echo "$name: stopped with an error (exit $code)" ;;
            running)
                if [ "$health" = unhealthy ]; then
                    echo "$name: running but unhealthy"
                elif [ "${restarts:-0}" -ge 3 ] 2>/dev/null; then
                    echo "$name: running, but has restarted $restarts times"
                fi ;;
        esac
    done
    return 0
}

stack_problems() {   # $1: compose args
    local ids services
    # This run's services only. `ps -a` alone also lists containers of the
    # project that this compose set no longer has (left by KEEP_ORPHANS, or
    # stopped weeks ago when Docker shut down), and their old exit codes
    # read as failures of this start (seen on a Windows stack, 2026-12-02).
    # shellcheck disable=SC2086
    services=$(docker compose $1 config --services 2>/dev/null)
    # shellcheck disable=SC2086
    ids=$(docker compose $1 ps -aq $services 2>/dev/null) || return 0
    [ -n "$ids" ] || return 0
    # shellcheck disable=SC2086
    docker inspect --format '{{.Name}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}|{{.State.ExitCode}}|{{.RestartCount}}' \
        $ids 2>/dev/null | stack_problems_from
}

# $1: compose args, $2: ok when opennvr-core became healthy. Returns 1 when
# it did not, so the command ends with an error, as it did before.
print_verdict() {
    local args="$1" core="$2" admin problems
    admin=$(get_env_var "DEFAULT_ADMIN_USERNAME" 2>/dev/null || true)
    admin=${admin:-admin}
    problems=$(stack_problems "$args")
    echo ""
    if [ "$core" = ok ] && [ -z "$problems" ]; then
        echo -e "  ${GREEN}✓ OpenNVR is running.${NC}"
        print_access_urls "$admin"
        return 0
    fi
    if [ "$core" = ok ]; then
        echo -e "  ${YELLOW}⚠ OpenNVR is running, but not everything is well:${NC}"
    else
        echo -e "  ${RED}✗ OpenNVR is not ready: opennvr-core did not become healthy.${NC}"
    fi
    if [ -n "$problems" ]; then
        printf '%s\n' "$problems" | sed 's/^/      /'
        echo -e "  ${GRAY}See why: ${CYAN}docker logs --tail 50 <name>${NC}"
    fi
    if [ "$core" = ok ]; then
        print_access_urls "$admin"
        return 0
    fi
    echo -e "  ${GRAY}Fix what the lines above point to, then run ${CYAN}./start.sh up${GRAY} again.${NC}"
    return 1
}

# Where to find other OpenNVR users. Printed last by `up` and `build` so it is
# the final thing on screen; `up` runs on every restart and update too, so keep
# it to these few lines. Static links only — nothing here contacts the network.
print_community_links() {
    echo ""
    echo -e "  ${BRIGHT_CYAN}Community & help${NC}"
    echo -e "  Discord         → ${CYAN}https://opennvr.org/discord${NC}"
    echo -e "  Discussions     → ${CYAN}https://github.com/open-nvr/open-nvr/discussions${NC}"
    echo -e "  Report a bug    → ${CYAN}https://github.com/open-nvr/open-nvr/issues${NC}"
    echo -e "  Release notices → ${CYAN}https://opennvr.org/notify/${NC}  ${GRAY}(one short mail per release, if you want it)${NC}"
    echo -e "  ${GRAY}Like OpenNVR? A star on GitHub helps others find it.${NC}"
    echo ""
}

# ── First-time setup token surfacer ────────────────────────
#
# V-001 / M0 C-1 UX: the OpenNVR server mints a one-time setup token
# on first boot and prints it to its stdout (so /auth/first-time-setup
# can refuse anonymous LAN access). With `docker compose up -d --remove-orphans` the
# operator never sees that stdout — they have to grep the logs.
#
# ISSUE-5 fix: the previous version polled for 30s after `compose up
# -d`, but `compose up -d --remove-orphans` returns the moment containers are
# *scheduled*, not when they're *healthy*. Post-ISSUE-3 the
# yolov8-weights-init container takes ~3 min on x86 / ~10-15 min on a
# Pi 5 to export the ONNX model before opennvr-core even starts
# booting. A 30-second poll always lost that race on slow hardware and
# fell through to a misleading "either the admin is already activated
# or the server is still starting" message.
#
# Strategy now: wait for opennvr-core's Docker healthcheck to pass
# first (with progress feedback so the operator isn't staring at a
# silent terminal for 15 min), THEN extract the banner from the logs.
# Once healthy, the banner is unambiguously present — its absence then
# means the admin is already activated, which we report as such.
# What the database says about first-time setup (#1092). Core arms a setup
# token while any user still has no password (first_time_setup_service), so
# "healthy and no token in the log" alone proves nothing: a core that never
# set up its database is healthy with no token too. Prints one word:
#   complete   an active superuser has a password and nobody is pending
#   pending    a user still has no password (its token is not in the log)
#   no_admin   the tables exist but hold no user
#   no_schema  there is no users table: core never set up the database
#   unknown    the database could not be asked
# $1 = psql's exit code, $2 = its output ("ready|pending|total" on success).
classify_setup_state() {
    local rc="$1" out="$2" ready pending total
    if [ "$rc" -ne 0 ]; then
        case "$out" in
            *'relation "users" does not exist'*) echo no_schema ;;
            *) echo unknown ;;
        esac
        return 0
    fi
    IFS='|' read -r ready pending total <<<"$(printf '%s' "$out" | tr -d '[:space:]')"
    case "${ready}x${pending}x${total}" in
        *[!0-9x]*|x*|*xx*|*x) echo unknown; return 0 ;;
    esac
    if [ "$pending" -gt 0 ]; then echo pending
    elif [ "$ready" -gt 0 ]; then echo complete
    elif [ "$total" -eq 0 ]; then echo no_admin
    else echo unknown
    fi
}

setup_state_from_db() {
    local compose_args="$1" out rc
    # The db container has POSTGRES_USER/POSTGRES_DB in its environment.
    # shellcheck disable=SC2016
    out=$(docker compose $compose_args exec -T db sh -c         'psql -X -q -tA -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT (SELECT count(*) FROM users WHERE is_superuser AND is_active AND password_set), (SELECT count(*) FROM users WHERE NOT password_set), (SELECT count(*) FROM users)"'         2>&1) && rc=0 || rc=$?
    classify_setup_state "$rc" "$out"
}

# The code from core's banner: the one line that is nothing but the code
# (server/main.py prints it between two dashed lines; token_urlsafe).
setup_code_from_banner() {
    printf '%s\n' "$1" | sed -n 's/^[[:space:]]*\([A-Za-z0-9_-]\{20,\}\)[[:space:]]*$/\1/p' \
        | grep -m 1 '[A-Za-z0-9]'      # not the dashed lines around it
}

print_first_time_setup_token() {
    local compose_args="$1"
    local container="opennvr_core"   # container_name from docker-compose.*.yml
    # OPENNVR_SETUP_TOKEN_MAX_WAIT_S exists so a future smoke-test
    # harness can short-circuit the 20-minute production timeout with
    # something testable, e.g. OPENNVR_SETUP_TOKEN_MAX_WAIT_S=10.
    local max_wait_s="${OPENNVR_SETUP_TOKEN_MAX_WAIT_S:-1200}"  # 20 min
    local poll_interval_s=2
    local elapsed=0
    local last_health=""
    local last_message_at=0
    local banner=""

    echo ""
    echo -e "  ${GRAY}Waiting for opennvr-core to be healthy before showing the${NC}"
    echo -e "  ${GRAY}first-time setup token. Init containers can take 10-15 min${NC}"
    echo -e "  ${GRAY}on a Pi 5 the first time (YOLOv8 .pt → ONNX export).${NC}"

    while [ "$elapsed" -lt "$max_wait_s" ]; do
        # docker inspect returns "" if the container hasn't been
        # created yet (e.g. yolov8-weights-init is still running and
        # opennvr-core hasn't been scheduled). Treat that as "waiting".
        local health
        health=$(docker inspect --format='{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' \
                 "$container" 2>/dev/null || echo "absent")

        case "$health" in
            healthy)
                echo -e "  ${GREEN}✓ opennvr-core is healthy${NC}"
                break
                ;;
            unhealthy)
                echo ""
                echo -e "  ${YELLOW}opennvr-core reported unhealthy. Inspect:${NC}"
                echo -e "  ${GRAY}    docker compose $compose_args logs --tail 100 opennvr-core${NC}"
                echo ""
                return 1
                ;;
            none)
                # The container is running but defines no healthcheck
                # (e.g. someone built a custom image that stripped it).
                # There's no signal to wait on — fall through to the
                # banner extraction immediately. The token banner is
                # printed early in lifespan, so if the container has
                # gotten this far it's almost certainly in the logs.
                echo -e "  ${GRAY}  opennvr-core has no healthcheck; checking logs now${NC}"
                break
                ;;
            absent|starting|"")
                # Progress message every ~15 seconds so the operator
                # knows we're still alive (init containers can run
                # silently for several minutes).
                if [ "$health" != "$last_health" ] || \
                   [ $((elapsed - last_message_at)) -ge 15 ]; then
                    case "$health" in
                        absent)
                            echo -e "  ${GRAY}  [${elapsed}s] opennvr-core not yet created (init containers running)...${NC}"
                            ;;
                        starting|"")
                            echo -e "  ${GRAY}  [${elapsed}s] opennvr-core booting...${NC}"
                            ;;
                    esac
                    last_message_at=$elapsed
                fi
                ;;
        esac
        last_health="$health"
        sleep "$poll_interval_s"
        elapsed=$((elapsed + poll_interval_s))
    done

    if [ "$elapsed" -ge "$max_wait_s" ]; then
        echo ""
        echo -e "  ${YELLOW}Timed out after ${max_wait_s}s waiting for opennvr-core${NC}"
        echo -e "  ${YELLOW}to become healthy. Check init container progress:${NC}"
        echo -e "  ${GRAY}    docker compose $compose_args ps${NC}"
        echo -e "  ${GRAY}    docker compose $compose_args logs --tail 100 opennvr-core${NC}"
        echo -e "  ${GRAY}Once healthy, retrieve the token manually:${NC}"
        echo -e "  ${GRAY}    docker compose $compose_args logs opennvr-core | grep -A 6 'first-time setup token'${NC}"
        echo ""
        return 1
    fi

    # Server is healthy — the lifespan hook prints the banner *very*
    # early in boot (right after admin user creation) so it's
    # definitely in the logs by now. Use --tail 5000 to scoop the
    # early-boot region without a brittle --since time window.
    # -A 6 matches the operator-facing guidance in the React form,
    # README, and the fallback message below — keep aligned so
    # operators see the same command surface everywhere.
    #
    # ``tail -7`` keeps only the LAST banner. If opennvr-core
    # crash-looped during boot, ``maybe_arm`` runs once per restart
    # and prints a fresh banner with a new token each time; the
    # earlier banners are stale (their in-memory tokens died with the
    # container) and would mislead the operator into copy-pasting an
    # invalidated value. Banners are exactly 7 lines (match line + 6
    # via ``-A 6``).
    banner=$(docker compose $compose_args logs \
            --no-color --no-log-prefix --tail 5000 opennvr-core 2>/dev/null \
        | grep -A 6 "first-time setup token" \
        | tail -7 \
        || true)

    # The code alone: the banner's other lines are core's API note. It is
    # shown at the end, next to the address (print_access_urls).
    [ -z "$banner" ] || SETUP_CODE=$(setup_code_from_banner "$banner")
    if [ -n "${SETUP_CODE:-}" ]; then
        echo -e "  ${GREEN}✓ First-time setup code ready (shown at the end).${NC}"
    elif [ -n "$banner" ]; then
        # A banner whose code could not be picked out: show it as it is.
        echo ""
        echo "$banner" | sed 's/^/  /'
        echo ""
    else
        # Healthy and no banner. That is what an install whose setup is
        # done looks like, but also one whose core never set up its
        # database (#1092): ask the database which it is.
        local admin_user state lan_ip url
        admin_user=$(get_env_var "DEFAULT_ADMIN_USERNAME" 2>/dev/null || echo "admin")
        admin_user=${admin_user:-admin}
        state=$(setup_state_from_db "$compose_args")
        lan_ip=$(detect_lan_ip 2>/dev/null || true)
        # Core's own port is bound to 127.0.0.1 over plain HTTP; the web UI
        # is nginx's HTTPS, the address the verdict (print_access_urls) shows.
        url="https://${lan_ip:-localhost}/"
        echo ""
        case "$state" in
            complete)
                echo -e "  ${GREEN}First-time setup is already complete.${NC}"
                echo -e "  ${GRAY}Log in at ${CYAN}${url}${GRAY} as ${WHITE}${admin_user}${GRAY}.${NC}"
                echo -e "  ${GRAY}(To re-arm the setup token, wipe the database volume and restart.)${NC}"
                ;;
            pending)
                echo -e "  ${YELLOW}First-time setup is not done, and core's log no longer shows its token.${NC}"
                echo -e "  ${GRAY}Run ${CYAN}./start.sh restart${GRAY}: core prints a fresh one.${NC}"
                ;;
            no_schema|no_admin)
                if [ "$state" = no_schema ]; then
                    echo -e "  ${YELLOW}opennvr-core is running but has not set up its database (it has no tables),${NC}"
                else
                    echo -e "  ${YELLOW}opennvr-core is running but its database has no administrator yet,${NC}"
                fi
                echo -e "  ${YELLOW}so there is no setup token and nobody can log in. See why:${NC}"
                echo -e "  ${GRAY}    docker compose $compose_args logs opennvr-core | grep -iE 'database|error' | tail -20${NC}"
                echo -e "  ${GRAY}Then run ${CYAN}./start.sh restart${GRAY}: core sets the database up and prints the token.${NC}"
                ;;
            *)
                echo -e "  ${YELLOW}Could not ask the database whether first-time setup is done.${NC}"
                echo -e "  ${GRAY}If you have set an admin password, log in at ${CYAN}${url}${GRAY} as ${WHITE}${admin_user}${GRAY}.${NC}"
                echo -e "  ${GRAY}Otherwise run ${CYAN}./start.sh restart${GRAY} for a fresh setup token.${NC}"
                ;;
        esac
        echo ""
    fi
}

# ── Front door reachability ────────────────────────────────
# nginx's own healthcheck runs INSIDE its container, so it stays "healthy"
# while the host cannot reach it at all. Docker Desktop's port forwarder
# for a container can go stale (seen after a Docker backend hiccup, across
# a stop/start): it still accepts on :443, then drops the connection before
# nginx ever sees it. Every page fails, nothing reaches any log, and it
# looks like nginx holding a stale address for opennvr-core — it is not;
# nginx re-resolves upstreams per request. Restarting nginx makes Docker
# rebuild the forward, so probe from the host the way a browser would and
# do that restart here instead of leaving the operator to find it.
edge_https_ok() {
    [ "$(curl -sk -o /dev/null -w '%{http_code}' --max-time 5 "$1" 2>/dev/null)" = "200" ]
}

check_edge_reachable() {
    local container="opennvr_nginx"   # container_name from compose
    command -v curl >/dev/null 2>&1 || return 0
    # Not running = opennvr-core never got healthy (nginx waits on it), which
    # print_first_time_setup_token has already reported. Nothing to probe.
    [ "$(docker inspect --format '{{.State.Status}}' "$container" 2>/dev/null)" = "running" ] || return 0

    local port host url i
    port="${NGINX_HOST_HTTPS_PORT:-$(get_env_var NGINX_HOST_HTTPS_PORT 2>/dev/null || echo "")}"
    port="${port:-443}"
    host="${NGINX_BIND_HOST:-$(get_env_var NGINX_BIND_HOST 2>/dev/null || echo "")}"
    if [ -z "$host" ] || [ "$host" = "0.0.0.0" ]; then host="127.0.0.1"; fi
    url="https://${host}:${port}/healthz"

    # A few tries: nginx may have been started a moment ago.
    for i in 1 2 3 4 5; do
        edge_https_ok "$url" && return 0
        sleep 2
    done

    # Unreachable from here. Is nginx itself answering, inside Docker?
    if ! docker exec "$container" wget -q -O - --no-check-certificate https://localhost/healthz >/dev/null 2>&1; then
        echo -e "  ${YELLOW}nginx is running but not answering its own health check. Inspect:${NC}"
        echo -e "  ${GRAY}    docker logs --tail 50 ${container}${NC}"
        return 0
    fi

    echo -e "  ${YELLOW}nginx is healthy but ${url} is unreachable from this host —${NC}"
    echo -e "  ${YELLOW}Docker's port forward to it went stale. Restarting nginx ...${NC}"
    docker restart "$container" >/dev/null 2>&1
    for i in 1 2 3 4 5 6 7 8 9 10; do
        sleep 2
        if edge_https_ok "$url"; then
            echo -e "  ${GREEN}✓ Web UI reachable again at https://${host}:${port}/${NC}"
            return 0
        fi
    done
    echo -e "  ${RED}The Web UI is still unreachable from this host after restarting nginx.${NC}"
    echo -e "  ${GRAY}Restart Docker (Docker Desktop on macOS/Windows), then run ./start.sh up again.${NC}"
}

# ── Raw start / build (no front-door prompt) ───────────────
# These assume .env already exists — the smart `start` front door and the
# installer guarantee that before calling them. Kept as their own commands so
# the installer can `exec start.sh up` without re-triggering the front door
# (which would loop), and so power users can bypass the prompt.
INSTALLER="$(dirname "$0")/scripts/install.sh"

# Did the interactive installer stop before its last question (#1098)? It
# writes SETUP_STATE=in_progress when it opens .env and done at the end; an
# older .env has no SETUP_STATE and counts as done.
setup_unfinished() {
    [ "$(get_env_var SETUP_STATE)" = "in_progress" ]
}

warn_setup_unfinished() {
    echo -e "  ${YELLOW}⚠ Setup did not finish: the installer stopped before its last question,${NC}"
    echo -e "  ${YELLOW}  so the settings it never asked about kept their defaults (one-click apps,${NC}"
    echo -e "  ${YELLOW}  webcams, the update runner, ...). Finish it: ${CYAN}./start.sh${YELLOW}.${NC}"
}

# ── Missing images, downloaded before up ──────────────────
# Installation review (2026-12-02), P0-11: the installer pulled the base
# compose file only; the images of the overlays this set adds (the hardware
# flavour, apps, examples) were then pulled inside `up`, with no step of its
# own. Now the exact resolved set's missing images are downloaded first, as
# a named step (a failure says so). `--policy missing` contacts no registry
# when every image is present, so a restart stays offline and an air-gapped
# site's loaded images are used as they are. Services built from this
# folder are skipped; `up` builds them.
pull_missing_images() {    # $1: compose args
    # Compose before 2.22 has no --policy: leave it to `up`, as before.
    docker compose pull --help 2>/dev/null | grep -q -- '--policy' || return 0
    run_step "Downloading the images"
    # shellcheck disable=SC2086
    with_retry "Downloading the images" docker compose $1 pull --ignore-buildable --policy missing
    run_step ""
}

# ── One-click installer: rebuilt when this checkout is newer ──
# The installer image carries its own copy of the app list
# (server/config/apps_index.yml, its trust anchor) and of its code. Compose
# builds that image once and then keeps it, so after a `git pull` the App
# Catalog offered apps the installer refused as "not in the installer's
# curated index". The image is labelled with a hash of what it was built
# from; a label that differs from this checkout's means: build it again.
APP_INSTALLER_IMAGE="opennvr/app-installer:local"
APP_INSTALLER_REBUILT=""

installer_inputs_hash() {
    local tool
    if command -v sha256sum >/dev/null 2>&1; then tool="sha256sum"
    elif command -v shasum >/dev/null 2>&1; then tool="shasum -a 256"
    else return 1
    fi
    # shellcheck disable=SC2086
    LC_ALL=C cat scripts/app-installer/Dockerfile scripts/app-installer/*.py \
        server/config/apps_index.yml 2>/dev/null | $tool | cut -d' ' -f1
}

# Exports the hash the build writes into the image label. True when the
# installer is in use and its inputs could be hashed.
export_installer_inputs() {
    [[ "$(get_env_var APP_INSTALLER)" == "on" && -f docker-compose.installer.yml ]] || return 1
    # An image somebody else built and this site only pulls: not ours to rebuild.
    case "$(get_env_var APPS_PULL_POLICY)" in ""|build) ;; *) return 1 ;; esac
    local want
    want=$(installer_inputs_hash) || return 1
    [ -n "$want" ] || return 1
    export OPENNVR_INSTALLER_INPUTS="$want"
}

refresh_app_installer() {    # $1: compose args
    APP_INSTALLER_REBUILT=""
    export_installer_inputs || return 0
    # Not built yet: `up` builds it, with the label.
    docker image inspect "$APP_INSTALLER_IMAGE" >/dev/null 2>&1 || return 0
    local have
    have=$(docker image inspect "$APP_INSTALLER_IMAGE" \
        --format '{{ index .Config.Labels "org.opennvr.installer.inputs" }}' 2>/dev/null)
    [ "$have" = "$OPENNVR_INSTALLER_INPUTS" ] && return 0
    run_step "Rebuilding the app installer"
    echo "  The app installer was built from an older copy of this folder; rebuilding it so it knows this one's app list."
    # shellcheck disable=SC2086
    if with_retry "Rebuilding the app installer" docker compose $1 build app-installer; then
        APP_INSTALLER_REBUILT=1
    else
        # Never a reason not to start: the old installer still installs what it knows.
        echo -e "  ${YELLOW}The app installer could not be rebuilt; apps added since it was built cannot be installed with one click until it is (./start.sh build).${NC}" >&2
    fi
    run_step ""
}

# After `up`: Compose 2.24 keeps a container whose image was rebuilt under
# the same tag, so the rebuilt installer is put in place by name.
restart_rebuilt_app_installer() {    # $1: compose args
    [ "$APP_INSTALLER_REBUILT" = 1 ] || return 0
    # shellcheck disable=SC2086
    with_retry "Restarting the app installer" docker compose $1 up -d --no-deps --force-recreate app-installer >/dev/null 2>&1 \
        || echo -e "  ${YELLOW}The rebuilt app installer could not be restarted; run ./start.sh again.${NC}" >&2
}

# ── LAN prober: rebuilt when the core image is newer ──────
# The prober (docker-compose.lan-discovery.yml) is the host agent's binary
# copied out of the core image. Compose builds it once and then keeps it, so
# after a `git pull` and ./start.sh a new core ran beside the prober of an
# old one: on a Ventuno Q (2026-12-21) a prober built on 2 December still
# had the lock-file fault that 0.1.13 fixed, and restarted for ever. The
# image is labelled with the id of the core image it was built from; a label
# that differs from the core this start will run means: build it again.
LAN_PROBE_IMAGE="opennvr/lan-probe:local"
LAN_PROBE_REBUILT=""

# Exports the core image's id for the build to write into the label. True
# when the prober is part of this start and the core image is here.
export_lan_probe_core() {    # $1: compose args
    case " $1 " in *" docker-compose.lan-discovery.yml "*) ;; *) return 1 ;; esac
    local image tag id
    # As Compose resolves the build argument: the environment, then .env.
    image="${CORE_IMAGE:-$(get_env_var CORE_IMAGE)}"; tag="${CORE_TAG:-$(get_env_var CORE_TAG)}"
    id=$(docker image inspect "${image:-ghcr.io/open-nvr/core}:${tag:-latest}" --format '{{ .Id }}' 2>/dev/null) || return 1
    [ -n "$id" ] || return 1
    export OPENNVR_LAN_PROBE_CORE="$id"
}

refresh_lan_probe() {    # $1: compose args
    LAN_PROBE_REBUILT=""
    export_lan_probe_core "$1" || return 0
    # Not built yet: `up` builds it, with the label.
    docker image inspect "$LAN_PROBE_IMAGE" >/dev/null 2>&1 || return 0
    local have
    have=$(docker image inspect "$LAN_PROBE_IMAGE" \
        --format '{{ index .Config.Labels "org.opennvr.lan-probe.core" }}' 2>/dev/null)
    [ "$have" = "$OPENNVR_LAN_PROBE_CORE" ] && return 0
    run_step "Rebuilding camera discovery"
    echo "  Camera discovery was built from an older OpenNVR; rebuilding it from this one."
    # shellcheck disable=SC2086
    if with_retry "Rebuilding camera discovery" docker compose $1 build lan-probe; then
        LAN_PROBE_REBUILT=1
    else
        # Never a reason not to start: Add Camera still finds cameras by address.
        echo -e "  ${YELLOW}Camera discovery could not be rebuilt; Add Camera may not find cameras by itself until it is (./start.sh build).${NC}" >&2
    fi
    run_step ""
}

# After `up`: Compose 2.24 keeps a container whose image was rebuilt under
# the same tag, so the rebuilt prober is put in place by name.
restart_rebuilt_lan_probe() {    # $1: compose args
    [ "$LAN_PROBE_REBUILT" = 1 ] || return 0
    # shellcheck disable=SC2086
    with_retry "Restarting camera discovery" docker compose $1 up -d --no-deps --force-recreate lan-probe >/dev/null 2>&1 \
        || echo -e "  ${YELLOW}The rebuilt camera discovery could not be restarted; run ./start.sh again.${NC}" >&2
}

# ── Bind-mount folders, made as this user ─────────────────
# Installation review (2026-12-02), P0-10: a bind mount whose source is
# missing is created by the Docker daemon, as root. Only three folders were
# made here beforehand; the rest of ./data (net-hints, plugin-keys, acme,
# ...) came out root-owned on Linux, and the next thing this user wrote
# there failed with "Permission denied". The list is read from the resolved
# compose set rather than kept by hand, so a new mount is covered too.
# Only sources inside this folder are made; others belong to the operator.
compose_bind_sources() {   # $1: compose args. One absolute path per line.
    # shellcheck disable=SC2086
    docker compose $1 config 2>/dev/null | awk '
        /^[[:space:]]*- type: bind[[:space:]]*$/ { want = 1; next }
        want && /^[[:space:]]*source:/ {
            sub(/^[[:space:]]*source:[[:space:]]*/, "")
            gsub(/^["\047]|["\047][[:space:]]*$/, "")
            print; want = 0; next
        }
        /^[[:space:]]*- / { want = 0 }'
}

ensure_bind_folders() {    # $1: compose args
    local src
    while IFS= read -r src; do
        case "$src" in "$PWD"/*) ;; *) continue ;; esac
        { [ -e "$src" ] || [ -L "$src" ]; } && continue
        mkdir -p -- "$src" 2>/dev/null || true
    done <<EOF
$(compose_bind_sources "$1")
EOF
    return 0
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
        # A step that names a repair gets it after each failed attempt,
        # the last one included: see repair_networks_before_retry.
        if [ -n "${WITH_RETRY_REPAIR:-}" ]; then "$WITH_RETRY_REPAIR" || true; fi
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

# ── A failed `up`: the networks are repaired before it is tried again ──
# ensure_compose_networks ran only after an `up` that succeeded. When the
# container Compose 2.24 left off a network is opennvr-core, core cannot
# reach the database, turns unhealthy, and `up` fails with "dependency
# failed to start: container opennvr_core is unhealthy". Every further
# attempt failed the same way, the repair was never reached, and the
# detector, nginx and the apps stayed down until somebody attached the
# network by hand (Ventuno Q, 2026-12-21). So the repair also runs between
# attempts, and waits for what it re-attached to report healthy, because
# the next `up` gives up at once on a dependency that is still unhealthy.
# OPENNVR_REPAIR_WAIT: the longest that wait may take, in seconds.
repair_networks_before_retry() {
    local out name state waited=0 limit="${OPENNVR_REPAIR_WAIT:-120}" pending
    out=$(ensure_compose_networks "$ARGS" 2>&1) || true
    [ -n "$out" ] || return 0
    echo "$out"
    local names
    names=$(printf '%s\n' "$out" | sed -n 's/.*Re-attached \([^ ]*\) to .*/\1/p' | sort -u)
    [ -n "$names" ] || return 0
    echo "  Waiting for what was re-attached to be healthy before trying again ..."
    while :; do
        pending=""
        for name in $names; do
            state=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$name" 2>/dev/null) || state="none"
            case "$state" in healthy|none) ;; *) pending="$pending $name" ;; esac
        done
        [ -z "$pending" ] && return 0
        [ "$waited" -ge "$limit" ] && return 0
        sleep 2
        waited=$((waited + 2))
    done
}

# ── Post-up: nginx loads the checkout's config ──
# nginx copies its site config in when its container starts
# (nginx/15-opennvr-layout.sh). `compose up` leaves a running nginx alone
# when its image and mounts are unchanged, which is every update: a new
# nginx/opennvr.conf from a release or a `git pull` was never loaded until
# something restarted the container. Render it again in place and reload.
# If the new config fails `nginx -t`, nothing is reloaded and the running
# nginx keeps serving what it had. Never fatal: a running site stays up.
refresh_nginx_config() {
    local args="$1" cid
    cid=$(docker compose $args ps -q nginx 2>/dev/null | head -n 1)
    [ -n "$cid" ] || return 0
    [ "$(docker inspect -f '{{.State.Running}}' "$cid" 2>/dev/null)" = true ] || return 0
    docker exec "$cid" sh /opt/opennvr-nginx/15-opennvr-layout.sh >/dev/null 2>&1 || true
    if docker exec "$cid" nginx -t >/dev/null 2>&1 && docker exec "$cid" nginx -s reload >/dev/null 2>&1; then
        return 0
    fi
    echo -e "  ${YELLOW}! nginx did not take the new config (nginx -t or reload failed); it keeps the one it had.${NC}" >&2
    echo -e "  ${GRAY}  docker compose restart nginx shows why.${NC}" >&2
    return 0
}

run_up() {
    if [ ! -f ".env" ]; then
        echo -e "${RED}  No .env found. Run ./start.sh (no arguments) to set up.${NC}"
        exit 1
    fi
    print_banner
    # Starting a half-configured install is allowed (the updater, scripts),
    # but never silently (#1098).
    if setup_unfinished; then warn_setup_unfinished; echo ""; fi
    run_validate || exit 1
    apply_accel_env; apply_host_env; ARGS=$(compose_args)
    persist_compose_set "$ARGS"
    configure_nginx_bind_host || exit 1
    configure_webrtc_ice_port || exit 1
    preflight_published_ports "$ARGS" || exit 1
    export_camera_lan_ips
    write_net_hints
    echo -e "  ${GREEN}Starting all services ...${NC}"
    # The updater (scripts/update-host.sh) brings the stack up through here
    # too, with KEEP_ORPHANS=1 (containers from overlays this run was not
    # told about are not removed) and UP_BUILD=1 (images the release
    # builds from its own files are rebuilt from the new checkout).
    # The updater's hand-off folders and the host agent's key-hash folder,
    # bind-mounted into core: made here as this user, or Docker would create
    # them root-owned on Linux and the agent's key hash could never be written.
    mkdir -p data/updates data/update-requests data/host-agent
    ensure_bind_folders "$ARGS"
    pull_missing_images "$ARGS"
    # The LAN prober (docker-compose.lan-discovery.yml) is the host agent's
    # code in a container: it needs the agent key, and core its hash.
    if [[ "$(get_env_var LAN_DISCOVERY)" == "on" && "$(uname -s)" == "Linux" ]]; then
        # shellcheck source=scripts/host-agent.sh
        . "$(dirname "$0")/scripts/host-agent.sh"
        ha_init_key
    fi
    local up_flags="--remove-orphans"
    [ "${KEEP_ORPHANS:-}" = 1 ] && up_flags=""
    [ "${UP_BUILD:-}" = 1 ] && up_flags="$up_flags --build"
    refresh_app_installer "$ARGS"
    refresh_lan_probe "$ARGS"
    run_step "Starting OpenNVR"
    WITH_RETRY_REPAIR=repair_networks_before_retry with_retry "Starting OpenNVR" docker compose $ARGS up -d $up_flags
    restart_rebuilt_app_installer "$ARGS"
    restart_rebuilt_lan_probe "$ARGS"
    ensure_compose_networks "$ARGS"
    refresh_nginx_config "$ARGS"
    run_step ""
    echo ""
    print_security_posture
    # Not healthy in time: still do the host steps below, then say so.
    local core=ok
    print_first_time_setup_token "$ARGS" || core=failed
    [ "$core" = ok ] && check_edge_reachable
    # An installed host agent follows the core it talks to (scripts/host-agent.sh).
    # shellcheck source=scripts/host-agent.sh
    . "$(dirname "$0")/scripts/host-agent.sh"
    run_host_agent_refresh || true
    # The runner behind OpenNVR Updates in the app (scripts/update-host.sh).
    # shellcheck source=scripts/update-host.sh
    . "$(dirname "$0")/scripts/update-host.sh"
    run_update_runner_refresh || true
    # No working RTC: Docker waits for NTP at boot (scripts/time-sync.sh, #1023).
    # shellcheck source=scripts/time-sync.sh
    . "$(dirname "$0")/scripts/time-sync.sh"
    run_time_sync_wait_refresh || true
    local verdict=0
    print_verdict "$ARGS" "$core" || verdict=1
    print_community_links
    return "$verdict"
}

# Image tags from earlier releases, and dangling layers. An upgrade pulls the
# new release's tags next to the old ones and nothing removes the old: three
# releases in, a 55 GB disk held 23 GB of images, nine of them unreachable.
# Keeps every tag of the release in .env (CORE_TAG / ADAPTER_TAG, in every
# flavour), every image a container still references, and the weights images.
run_prune() {
    local core_tag adapter_tag in_use img tag repo root
    core_tag=$(get_env_var CORE_TAG); adapter_tag=$(get_env_var ADAPTER_TAG)
    root=$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)
    in_use=$(docker ps -a --format '{{.Image}}' 2>/dev/null | sort -u)
    local -a victims=()
    while read -r img; do
        [ -z "$img" ] && continue
        case "$img" in ghcr.io/open-nvr/*) ;; *) continue ;; esac
        repo="${img%:*}"; tag="${img##*:}"
        case "$repo" in *-weights) continue ;; esac
        if [ -n "$core_tag" ] && { [ "$tag" = "$core_tag" ] || [[ "$tag" == "$core_tag"-* ]]; }; then continue; fi
        if [ -n "$adapter_tag" ] && { [ "$tag" = "$adapter_tag" ] || [[ "$tag" == "$adapter_tag"-* ]]; }; then continue; fi
        grep -qx "$img" <<<"$in_use" && continue
        victims+=("$img")
    done < <(docker images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -v '<none>')
    echo -e "  ${BRIGHT_CYAN}Disk before:${NC} $(df -Ph "$root" | awk 'NR==2 {print $4" free of "$2}')"
    if [ ${#victims[@]} -eq 0 ]; then
        echo -e "  ${GREEN}✓ No image tags from earlier releases to remove.${NC}"
    else
        echo -e "  ${YELLOW}Removing ${#victims[@]} image tag(s) not from release ${core_tag:-?} / adapters ${adapter_tag:-?}:${NC}"
        printf '      %s\n' "${victims[@]}"
        docker rmi "${victims[@]}" >/dev/null 2>&1 || true
    fi
    docker image prune -f >/dev/null 2>&1 || true
    echo -e "  ${BRIGHT_CYAN}Disk after:${NC}  $(df -Ph "$root" | awk 'NR==2 {print $4" free of "$2}')"
    echo -e "  ${GRAY}Models Ollama holds are not touched: ${CYAN}ollama list${GRAY} / ${CYAN}ollama rm <model>${GRAY}.${NC}"
}

run_build() {
    if [ ! -f ".env" ]; then
        echo -e "${RED}  No .env found. Run ./start.sh (no arguments) to set up.${NC}"
        exit 1
    fi
    print_banner
    run_validate || exit 1
    apply_accel_env; apply_host_env; ARGS=$(compose_args)
    persist_compose_set "$ARGS"
    configure_nginx_bind_host || exit 1
    configure_webrtc_ice_port || exit 1
    preflight_published_ports "$ARGS" || exit 1
    export_camera_lan_ips
    write_net_hints
    echo -e "  ${GREEN}Building images and starting all services ...${NC}"
    ensure_bind_folders "$ARGS"
    pull_missing_images "$ARGS"
    export_installer_inputs || true
    export_lan_probe_core "$ARGS" || true
    run_step "Building images"
    with_retry "Building images" docker compose $ARGS build
    run_step "Starting OpenNVR"
    WITH_RETRY_REPAIR=repair_networks_before_retry with_retry "Starting OpenNVR" docker compose $ARGS up -d --remove-orphans
    ensure_compose_networks "$ARGS"
    refresh_nginx_config "$ARGS"
    run_step ""
    echo ""
    print_security_posture
    local core=ok verdict=0
    print_first_time_setup_token "$ARGS" || core=failed
    [ "$core" = ok ] && check_edge_reachable
    print_verdict "$ARGS" "$core" || verdict=1
    print_community_links
    return "$verdict"
}

# ── Smart front door (bare `./start.sh`) ───────────────────
# One command for everything:
#   * No .env yet            → run the interactive installer, which creates
#                              .env, configures it, builds, and starts.
#   * .env exists + a TTY    → ask whether to start as-is or reconfigure.
#   * .env exists, no TTY    → just start (CI / piped: never block on a prompt).
# ── ./start.sh --main / --ref: a fresh install of a commit ─
# A fresh clone installs the last release: .env.example pins CORE_TAG to it,
# so a clone of main ran main's compose files and scripts with the release's
# images. --main installs main's newest commit as one piece instead: the
# folder checked out at origin/main, and CORE_TAG=sha-<7>, the images CI
# built from exactly that commit (every push to open-nvr/open-nvr publishes
# them, branches included). --ref does the same for any branch, tag or
# commit. The installer writes that tag into the new .env
# (OPENNVR_INSTALL_CORE_TAG); the adapters stay on ADAPTER_TAG's release.
#
# For test sites and trying what is coming. No release key signs it, so the
# updater calls the site off-release; ./start.sh update --adopt takes it to
# the next release, ./start.sh update --ref <ref> --unsigned elsewhere.
# A folder already set up is moved with update --ref, which backs up first.
MAIN_INSTALL_IMAGES="open-nvr/core open-nvr/detect-pipeline"

# Is $1:$2 on GHCR? Asked anonymously over HTTPS, so it works before Docker
# is installed (the installer may install it). 0 yes, 1 no, 2 cannot tell.
ghcr_tag_exists() {   # $1: repository (open-nvr/core), $2: tag
    command -v curl >/dev/null 2>&1 || return 2
    local token code
    token=$(curl -fsS --max-time 15 "https://ghcr.io/token?scope=repository:$1:pull" 2>/dev/null \
        | sed -n 's/.*"token":"\([^"]*\)".*/\1/p')
    [ -n "$token" ] || return 2
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 -I \
        -H "Authorization: Bearer $token" \
        -H "Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json" \
        "https://ghcr.io/v2/$1/manifests/$2" 2>/dev/null)
    case "$code" in
        200) return 0 ;;
        404) return 1 ;;
        *)   return 2 ;;
    esac
}

prepare_ref_install() {   # $1: branch, tag or commit; $2: the flag as typed
    local ref="$1" flag="$2"
    if [ -f ".env" ]; then
        echo -e "${RED}$flag is for a first install; this folder is already set up (.env exists).${NC}" >&2
        echo -e "  ${GRAY}To move this site onto $ref (with a backup first):${NC} ${CYAN}./start.sh update --ref $ref --unsigned${NC}" >&2
        exit 1
    fi
    if ! git rev-parse --git-dir >/dev/null 2>&1; then
        echo -e "${RED}$flag needs this folder to be a git clone of OpenNVR.${NC}" >&2
        exit 1
    fi
    local changed
    changed=$(git status --porcelain --untracked-files=no)
    if [ -n "$changed" ]; then
        echo -e "${RED}$flag checks out $ref, but these files were changed here:${NC}" >&2
        printf '%s\n' "$changed" | sed 's/^/    /' >&2
        echo -e "  ${GRAY}Save and undo them first (git stash, or git checkout -- <file>).${NC}" >&2
        exit 1
    fi

    # A branch on origin, else a tag on origin, else a commit id.
    echo -e "  ${BRIGHT_CYAN}Installing $ref:${NC} finding its commit ..."
    local kind="" commit=""
    if git fetch -q origin "+refs/heads/$ref:refs/remotes/origin/$ref" 2>/dev/null; then
        kind=branch; commit=$(git rev-parse "refs/remotes/origin/$ref")
    elif git fetch -q origin "refs/tags/$ref:refs/tags/$ref" 2>/dev/null; then
        kind=tag; commit=$(git rev-parse "refs/tags/$ref^{commit}")
    elif [[ "$ref" =~ ^[0-9a-f]{7,40}$ ]]; then
        kind=commit
        commit=$(git rev-parse -q --verify "$ref^{commit}" 2>/dev/null) || commit=""
        if [ -z "$commit" ]; then
            git fetch -q origin 2>/dev/null || true
            [ "${#ref}" = 40 ] && { git fetch -q origin "$ref" 2>/dev/null || true; }
            commit=$(git rev-parse -q --verify "$ref^{commit}" 2>/dev/null) || commit=""
        fi
    fi
    if [ -z "$commit" ]; then
        echo -e "${RED}origin has no branch or tag called $ref, and no commit $ref was found.${NC}" >&2
        echo -e "  ${GRAY}Check the name (and this machine's internet connection).${NC}" >&2
        exit 1
    fi
    local tag="sha-${commit:0:7}" repo rc

    # A commit from before installs could be pinned to a commit: its own
    # installer would quietly install the release images instead.
    if ! git show "$commit:scripts/install.sh" 2>/dev/null | grep -q OPENNVR_INSTALL_CORE_TAG; then
        echo -e "${RED}$ref (${commit:0:12}) is older than installing a commit directly; its installer would install the release.${NC}" >&2
        echo -e "  ${GRAY}Install the release or main first, then move it:${NC} ${CYAN}./start.sh update --ref $ref --unsigned${NC}" >&2
        exit 1
    fi

    # The images: a commit CI has not built cannot be installed, and nothing
    # has changed in the folder at this point.
    for repo in $MAIN_INSTALL_IMAGES; do
        rc=0
        ghcr_tag_exists "$repo" "$tag" || rc=$?
        if [ "$rc" = 1 ]; then
            echo -e "${RED}ghcr.io/$repo:$tag is not published yet.${NC}" >&2
            echo -e "  ${GRAY}$ref's commit (${commit:0:12}, $(git log -1 --format=%cr "$commit")) has no images.${NC}" >&2
            echo -e "  ${GRAY}CI builds every push to open-nvr/open-nvr: if it is still building, wait and run ${CYAN}./start.sh $flag${GRAY} again.${NC}" >&2
            echo -e "  ${GRAY}A branch from a fork never gets images.${NC}" >&2
            exit 1
        elif [ "$rc" = 2 ]; then
            echo -e "  ${YELLOW}⚠ Could not ask GHCR whether ghcr.io/$repo:$tag exists; going on (the download will tell).${NC}"
        fi
    done

    local moved=0
    if [ "$(git rev-parse HEAD)" != "$commit" ]; then
        if [ "$kind" = branch ]; then
            # A local branch that origin's does not contain holds someone's
            # work: resetting it would lose that.
            if git show-ref -q --verify "refs/heads/$ref" \
               && ! git merge-base --is-ancestor "refs/heads/$ref" "$commit"; then
                echo -e "${RED}The local branch $ref has commits origin's $ref does not; $flag would drop them.${NC}" >&2
                echo -e "  ${GRAY}Rename it first: git branch -m $ref my-$ref${NC}" >&2
                exit 1
            fi
            git checkout -q -B "$ref" "$commit" || {
                echo -e "${RED}Could not check out $ref (${commit:0:12}).${NC}" >&2; exit 1; }
            # So a later `git pull` knows where from.
            git branch -q --set-upstream-to="origin/$ref" "$ref" 2>/dev/null || true
        else
            git checkout -q --detach "$commit" || {
                echo -e "${RED}Could not check out $ref (${commit:0:12}).${NC}" >&2; exit 1; }
        fi
        echo -e "  ${GREEN}✓ Checked out $ref at ${commit:0:12}.${NC}"
        moved=1
    fi

    echo -e "  ${GREEN}✓ $ref at ${commit:0:12}; its images are ${CYAN}$tag${GREEN}.${NC}"
    export OPENNVR_INSTALL_CORE_TAG="$tag"
    # Go on with that commit's own start.sh and installer, not this one's.
    # Plain: it may be older than --ref, and the tag rides in the environment.
    if [ "$moved" = 1 ]; then exec bash "$0"; fi
}

run_start() {
    if [ ! -f ".env" ]; then
        echo -e "  ${GREEN}First run — launching the OpenNVR installer ...${NC}"
        exec bash "$INSTALLER"
    fi

    if setup_unfinished && [ -t 0 ] && stdout_tty; then
        # The installer stopped part-way (#1098): continue it. Install mode
        # on an existing .env asks every question again with the answers so
        # far as defaults, then starts OpenNVR. No menu: every question takes
        # Enter, so finishing is as quick as skipping, and `./start.sh up`
        # (documented, used by the updater and scripts) still starts as is.
        echo ""
        echo -e "  ${YELLOW}Setup was not finished last time.${NC} Continuing it: the questions you"
        echo -e "  already answered show your answers; press Enter to keep each one."
        echo ""
        exec bash "$INSTALLER"
    fi

    if [ -t 0 ] && stdout_tty; then
        echo ""
        echo -e "  ${WHITE}An existing OpenNVR configuration (.env) was found.${NC}"
        echo -e "    ${WHITE}1)${NC} ${GRAY}Start with the current configuration${NC}"
        echo -e "    ${WHITE}2)${NC} ${GRAY}Reconfigure (change settings / example), then start${NC}"
        echo -e "    ${WHITE}3)${NC} ${GRAY}Quit${NC}"
        echo ""
        local choice
        read -rp "  Your choice [1]: " choice
        choice="${choice:-1}"
        case "$choice" in
            1) run_up ;;
            2) exec bash "$INSTALLER" reconfigure ;;
            3) echo -e "  ${GRAY}Nothing started.${NC}"; exit 0 ;;
            *) echo -e "  ${RED}Invalid choice: $choice${NC}"; exit 1 ;;
        esac
    else
        run_up
    fi
}

# ── Run command ────────────────────────────────────────────
case "$COMMAND" in

  start)
    if [ -n "$INSTALL_REF" ]; then prepare_ref_install "$INSTALL_REF" "$INSTALL_FLAG"; fi
    run_start
    ;;

  install|reconfigure)
    # Force the interactive installer in reconfigure mode (edit existing values).
    exec bash "$INSTALLER" reconfigure
    ;;

  up)
    run_up
    ;;

  build)
    run_build
    ;;

  restart)
    # Deliberately not `docker compose restart` / `docker restart`: those
    # replay the port bindings frozen into the container at creation time
    # and never re-run the ICE probe or the port pre-flight. That matters
    # most after a reboot, which is exactly when WinNAT re-rolls its
    # reserved ranges — the one moment the chosen port may need to change
    # is the one moment those commands cannot change it.
    #
    # Stopping first also frees the ports, so the probe can return to the
    # preferred ICE port when a previous run had to fall back.
    apply_accel_env; apply_host_env; ARGS=$(compose_args) || exit 1
    accel_summary
    echo -e "  ${YELLOW}Stopping all services ...${NC}"
    docker compose $ARGS stop
    run_up
    ;;

  down)
    print_banner
    ARGS=$(compose_args 2>/dev/null || echo "-f $COMPOSE_FILE")
    echo -e "  ${YELLOW}Stopping all services ...${NC}"
    docker compose $ARGS down
    echo -e "  ${GREEN}✓ All services stopped.${NC}"
    ;;

  logs)
    print_banner
    ARGS=$(compose_args 2>/dev/null || echo "-f $COMPOSE_FILE")
    echo -e "  ${GREEN}Tailing logs (Ctrl+C to exit) ...${NC}"
    docker compose $ARGS logs -f
    ;;

  status)
    ARGS=$(compose_args 2>/dev/null || echo "-f $COMPOSE_FILE")
    docker compose $ARGS ps
    ;;

  validate)
    print_banner
    run_validate
    ;;
  prune)
    print_banner
    run_prune
    ;;

  token)
    # Re-surface the first-time setup token on demand (e.g. if it scrolled off
    # or you started the stack outside this launcher). Mints nothing — it just
    # reads what opennvr-core already printed. If setup is already complete,
    # it says so and reminds you how to re-arm.
    ARGS=$(compose_args 2>/dev/null || echo "-f $COMPOSE_FILE")
    print_first_time_setup_token "$ARGS"
    [ -z "${SETUP_CODE:-}" ] || print_access_urls
    ;;

  refresh-net)
    # Rewrite ./data/net-hints/host-ips from the host's CURRENT networks —
    # and nothing else: no validation, no compose, no container churn. The
    # file is bind-mounted read-only into opennvr-core and re-read on every
    # discovery request, so camera discovery follows a host that moved to a
    # new network the moment this finishes. The camera dialog's network
    # dropdown points operators here. An operator-set OPENNVR_HOST_IP /
    # OPENNVR_LAN_IPS (.env or environment) still wins over detection.
    if [ -z "${OPENNVR_HOST_IP:-}" ] && [ -z "$(get_env_var OPENNVR_HOST_IP 2>/dev/null || true)" ]; then
        detected_ip=$(detect_lan_ip)
        [ -n "$detected_ip" ] && export OPENNVR_HOST_IP="$detected_ip"
    fi
    export_camera_lan_ips
    write_net_hints
    if [ -f ./data/net-hints/host-ips ]; then
        echo -e "  ${GREEN}✓ Network hints refreshed:${NC} $(cat ./data/net-hints/host-ips)"
        echo -e "  ${GRAY}Camera discovery picks this up immediately — no restart needed.${NC}"
        if [ -f ./data/net-hints/advertise-ips ]; then
            echo -e "  ${GREEN}✓ WebRTC addresses:${NC} $(cat ./data/net-hints/advertise-ips) ${GRAY}(live view picks these up within a minute)${NC}"
        fi
    else
        echo -e "  ${YELLOW}⚠ No LAN address detected; hint file cleared.${NC}"
    fi
    ;;

  refresh-certs)
    # ISSUE-6 v9: regenerate the TLS certs on demand. Used when:
    #   - The host's LAN IP changed (DHCP renewal, moved to a new
    #     network) and the cert SAN no longer matches.
    #   - The operator just set OPENNVR_HOST_IP in .env and wants
    #     the cert to pick it up without waiting for a full restart.
    #   - The existing certs expired (3650-day lifetime, unlikely
    #     but possible on long-running deployments).
    # Strategy: stop the services that hold the cert volumes open,
    # delete the cert directories, and re-up. The init containers
    # are idempotent (skip if cert exists), so deleting forces
    # regeneration on the next boot.
    print_banner
    ARGS=$(compose_args 2>/dev/null || echo "-f $COMPOSE_FILE")
    echo -e "  ${YELLOW}This will:${NC}"
    echo -e "  ${GRAY}    1. Stop nginx and mediamtx${NC}"
    echo -e "  ${GRAY}    2. Delete ./nginx-certs/ and ./mediamtx-certs/${NC}"
    echo -e "  ${GRAY}    3. Restart the stack so the init containers regenerate${NC}"
    echo -e "  ${GRAY}       fresh certs with the current OPENNVR_HOST_IP value.${NC}"
    echo ""
    if [ -t 0 ]; then
        read -rp "  Continue? [y/N]: " confirm
        if ! [[ "$confirm" =~ ^[Yy]$ ]]; then
            echo -e "  ${GRAY}Aborted. No changes made.${NC}"
            exit 0
        fi
    fi
    echo -e "  ${YELLOW}Stopping nginx and mediamtx ...${NC}"
    docker compose $ARGS stop nginx mediamtx 2>/dev/null || true
    echo -e "  ${YELLOW}Removing old certs ...${NC}"
    rm -rf ./nginx-certs ./mediamtx-certs
    echo -e "  ${GREEN}✓ Old certs removed.${NC}"
    echo -e "  ${YELLOW}Restarting stack to regenerate certs ...${NC}"
    configure_nginx_bind_host || exit 1
    configure_webrtc_ice_port || exit 1
    preflight_published_ports "$ARGS" || exit 1
    export_camera_lan_ips
    write_net_hints
    with_retry "Starting OpenNVR" docker compose $ARGS up -d --remove-orphans
    echo ""
    echo -e "  ${GREEN}✓ Fresh certs will be generated by the init containers.${NC}"
    echo -e "  ${GRAY}You'll need to accept the new cert in your browser on next visit.${NC}"
    ;;

  update)
    # Update to a newer release, safely: verify, back up, switch, check,
    # roll back on failure. The options are listed in the script's header.
    # shellcheck source=scripts/update-host.sh
    . "$(dirname "$0")/scripts/update-host.sh"
    shift
    run_update "$@"
    ;;

  auto-update)
    # The timer that lets the app's Update now and automatic updates work.
    # shellcheck source=scripts/update-host.sh
    . "$(dirname "$0")/scripts/update-host.sh"
    run_auto_update "${2:-status}"
    ;;

  time-sync-wait)
    # Hosts with no working RTC: Docker starts once NTP has set the clock.
    # shellcheck source=scripts/time-sync.sh
    . "$(dirname "$0")/scripts/time-sync.sh"
    shift
    run_time_sync_wait "$@"
    ;;

  host-agent)
    # The agent on this machine: USB webcams and host monitoring.
    # shellcheck source=scripts/host-agent.sh
    . "$(dirname "$0")/scripts/host-agent.sh"
    run_host_agent "${2:-status}"
    ;;

  uninstall)
    # A clean slate: this install, every app, the database, keys, footage and
    # backups, after the operator types the confirmation. Nothing of any
    # other stack on the machine. Options (--dry-run, --keep-recordings, ...)
    # are listed in the script's header.
    shift
    exec "$(dirname "$0")/scripts/uninstall.sh" "$@"
    ;;

  *)
    echo -e "${RED}Unknown command: $COMMAND${NC}"
    echo "Usage: ./start.sh [start|restart|up|build|down|logs|status|validate|prune|token|refresh-net|install|reconfigure|refresh-certs|update|auto-update|time-sync-wait|host-agent|uninstall]"
    exit 1
    ;;
esac
