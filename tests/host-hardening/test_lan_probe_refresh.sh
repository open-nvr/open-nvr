#!/usr/bin/env bash
# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# refresh_lan_probe in start.sh. The LAN prober's image is the host agent's
# binary copied out of the core image. Compose built it once and kept it, so
# on a board that was updated with `git pull` and ./start.sh a new core ran
# beside a prober from an old one, which still had a fault the new core had
# fixed and restarted for ever (Ventuno Q, 2026-12-21). start.sh now labels
# the image with the id of the core image it was built from and rebuilds one
# whose label is not the core this start runs.
#
#   1. with a stub docker: when it rebuilds, and when it leaves things alone
#   2. the wiring: the label and the build argument in the compose overlay,
#      the image name, the calls around `up`
set -u

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
START_SH="${REPO_ROOT}/start.sh"
OVERLAY="${REPO_ROOT}/docker-compose.lan-discovery.yml"

TESTS_RUN=0
TESTS_FAILED=0
start_test() { TESTS_RUN=$((TESTS_RUN + 1)); printf "  [%2d] %s ... " "$TESTS_RUN" "$1"; }
pass() { echo "PASS"; }
fail() { echo "FAIL"; echo "      $1"; TESTS_FAILED=$((TESTS_FAILED + 1)); }

WORK=$(mktemp -d)
if [ -z "$WORK" ] || [ ! -d "$WORK" ]; then
    echo "✗ mktemp -d failed" >&2
    exit 2
fi
trap 'rm -rf "$WORK"' EXIT

for fn in export_lan_probe_core refresh_lan_probe restart_rebuilt_lan_probe; do
    awk -v f="$fn" '$0 ~ "^" f "\\(\\) \\{"{p=1} p{print} p && /^}/{exit}' "$START_SH" >> "$WORK/fn.sh"
done
YELLOW=""; NC=""
LAN_PROBE_IMAGE="opennvr/lan-probe:local"
LAN_PROBE_REBUILT=""
# shellcheck disable=SC1091
. "$WORK/fn.sh"

# Stubs for what start.sh provides around the functions.
ENV_CORE_IMAGE=""; ENV_CORE_TAG="main"
get_env_var() {
    case "$1" in
        CORE_IMAGE) echo "$ENV_CORE_IMAGE" ;;
        CORE_TAG) echo "$ENV_CORE_TAG" ;;
    esac
}
run_step() { :; }
with_retry() { shift; "$@"; }
# STUB_CORE: the id of the core image ("none" = not on this machine).
# STUB_PROBE: "none" = no prober image yet, else the label it carries.
# STUB_BUILD_FAILS=1: the build fails.
docker() {
    echo "$*" >> "$WORK/calls.log"
    case "$1 $2" in
        "image inspect")
            case "$3" in
                opennvr/lan-probe:local)
                    [ "${STUB_PROBE-}" = "none" ] && return 1
                    case "$*" in *--format*) echo "${STUB_PROBE-}" ;; esac
                    return 0 ;;
                *)
                    [ "${STUB_CORE-}" = "none" ] && return 1
                    echo "${STUB_CORE-}"
                    return 0 ;;
            esac ;;
        "compose "*)
            case "$*" in *" build lan-probe") [ "${STUB_BUILD_FAILS:-}" = 1 ] && return 1 ;; esac
            return 0 ;;
    esac
    return 0
}
WITH="-f docker-compose.yml -f docker-compose.lan-discovery.yml --profile x"
run() { : > "$WORK/calls.log"; unset OPENNVR_LAN_PROBE_CORE CORE_IMAGE CORE_TAG; refresh_lan_probe "${1:-$WITH}" 2>"$WORK/err.log"; }
built() { grep -c ' build lan-probe$' "$WORK/calls.log"; }

echo "Running LAN prober refresh tests"
echo ""

start_test "the three functions are in start.sh"
if [ "$(grep -c '() {' "$WORK/fn.sh")" -ge 3 ]; then pass; else fail "found $(grep -c '() {' "$WORK/fn.sh")"; fi

start_test "a prober built from this core is left alone"
STUB_CORE="sha256:new" STUB_PROBE="sha256:new" run
if [ "$(built)" = 0 ] && [ -z "$LAN_PROBE_REBUILT" ]; then pass; else fail "$(cat "$WORK/calls.log")"; fi

start_test "a prober built from an older core is rebuilt, with the new id exported"
STUB_CORE="sha256:new" STUB_PROBE="sha256:old" run
if [ "$(built)" = 1 ] && [ "$LAN_PROBE_REBUILT" = 1 ] && [ "${OPENNVR_LAN_PROBE_CORE:-}" = "sha256:new" ]; then pass
else fail "built=$(built) rebuilt=$LAN_PROBE_REBUILT core=${OPENNVR_LAN_PROBE_CORE:-}"; fi

start_test "a prober from before the label existed is rebuilt"
STUB_CORE="sha256:new" STUB_PROBE="" run
if [ "$(built)" = 1 ]; then pass; else fail "built=$(built)"; fi

start_test "no prober image yet: nothing is built here (up builds it), the id is exported"
STUB_CORE="sha256:new" STUB_PROBE="none" run
if [ "$(built)" = 0 ] && [ "${OPENNVR_LAN_PROBE_CORE:-}" = "sha256:new" ]; then pass; else fail "built=$(built)"; fi

start_test "the prober is not part of this start: docker is not asked anything"
STUB_CORE="sha256:new" STUB_PROBE="sha256:old" run "-f docker-compose.yml --profile x"
if [ ! -s "$WORK/calls.log" ]; then pass; else fail "$(cat "$WORK/calls.log")"; fi

start_test "the core image is not on this machine: nothing is built"
STUB_CORE="none" STUB_PROBE="sha256:old" run
if [ "$(built)" = 0 ] && [ -z "${OPENNVR_LAN_PROBE_CORE:-}" ]; then pass; else fail "built=$(built)"; fi

start_test "the core image asked for is the pinned one, the environment before .env"
ENV_CORE_TAG="0.1.13"; STUB_CORE="sha256:new" STUB_PROBE="sha256:new" run
pinned=$(grep -c '^image inspect ghcr.io/open-nvr/core:0.1.13 ' "$WORK/calls.log")
: > "$WORK/calls.log"; CORE_TAG="sha-abc1234" STUB_CORE="sha256:new" export_lan_probe_core "$WITH"
fromenv=$(grep -c '^image inspect ghcr.io/open-nvr/core:sha-abc1234 ' "$WORK/calls.log")
ENV_CORE_TAG="main"
if [ "$pinned" = 1 ] && [ "$fromenv" = 1 ]; then pass; else fail "pinned=$pinned fromenv=$fromenv"; fi

start_test "a build that fails does not stop the start, and says what is missing"
STUB_CORE="sha256:new" STUB_PROBE="sha256:old" STUB_BUILD_FAILS=1 run; rc=$?
if [ "$rc" = 0 ] && [ -z "$LAN_PROBE_REBUILT" ] && grep -q "could not be rebuilt" "$WORK/err.log"; then pass
else fail "rc=$rc rebuilt=$LAN_PROBE_REBUILT err=$(cat "$WORK/err.log")"; fi

start_test "after up, only a rebuilt prober is put in place"
: > "$WORK/calls.log"; LAN_PROBE_REBUILT=""; restart_rebuilt_lan_probe "-f a.yml"
none=$(wc -l < "$WORK/calls.log" | tr -d ' ')
LAN_PROBE_REBUILT=1; restart_rebuilt_lan_probe "-f a.yml"
if [ "$none" = 0 ] && grep -q 'compose -f a.yml up -d --no-deps --force-recreate lan-probe' "$WORK/calls.log"; then pass
else fail "none=$none calls=$(cat "$WORK/calls.log")"; fi

start_test "the overlay writes the label, passes the id and names the image"
# The ARG is Docker's to expand, so Compose must see it as \$\${...}.
if grep -q 'LABEL org.opennvr.lan-probe.core="\$\${OPENNVR_LAN_PROBE_CORE}"' "$OVERLAY" \
   && grep -q 'OPENNVR_LAN_PROBE_CORE: \${OPENNVR_LAN_PROBE_CORE:-}' "$OVERLAY" \
   && grep -q '^    image: opennvr/lan-probe:local$' "$OVERLAY" \
   && grep -q '^LAN_PROBE_IMAGE="opennvr/lan-probe:local"$' "$START_SH"; then pass
else fail "label, build argument or image name missing"; fi

start_test "start.sh: refresh before up, restart after it, id exported for a build"
before=$(grep -n 'refresh_lan_probe "\$ARGS"' "$START_SH" | cut -d: -f1 | head -1)
up=$(grep -n 'docker compose \$ARGS up -d \$up_flags' "$START_SH" | cut -d: -f1 | head -1)
after=$(grep -n 'restart_rebuilt_lan_probe "\$ARGS"' "$START_SH" | cut -d: -f1 | head -1)
if [ -n "$before" ] && [ -n "$up" ] && [ -n "$after" ] && [ "$before" -lt "$up" ] && [ "$up" -lt "$after" ] \
   && grep -q '^    export_lan_probe_core "\$ARGS" || true$' "$START_SH"; then pass
else fail "before=$before up=$up after=$after"; fi

echo ""
if [ "$TESTS_FAILED" = 0 ]; then
    echo "All $TESTS_RUN tests passed."
else
    echo "$TESTS_FAILED of $TESTS_RUN tests FAILED."
    exit 1
fi
