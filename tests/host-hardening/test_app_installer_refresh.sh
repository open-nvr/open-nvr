#!/usr/bin/env bash
# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# refresh_app_installer in start.sh. The one-click installer's image holds
# its own copy of the app list. Compose built it once and kept it, so on a
# board that was updated with `git pull` and ./start.sh the App Catalog
# offered a new app and the installer refused it ("not in the installer's
# curated index"). start.sh now labels the image with a hash of what it is
# built from and rebuilds one whose label is not this checkout's.
#
#   1. with a stub docker: when it rebuilds, and when it leaves things alone
#   2. the wiring: the label in the Dockerfile, the build argument in the
#      compose file, the calls around `up`
set -u

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
START_SH="${REPO_ROOT}/start.sh"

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
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT

for fn in installer_inputs_hash export_installer_inputs refresh_app_installer restart_rebuilt_app_installer; do
    awk -v f="$fn" '$0 ~ "^" f "\\(\\) \\{"{p=1} p{print} p && /^}/{exit}' "$START_SH" >> "$WORK/fn.sh"
done
YELLOW=""; NC=""
APP_INSTALLER_IMAGE="opennvr/app-installer:local"
APP_INSTALLER_REBUILT=""
# shellcheck disable=SC1091
. "$WORK/fn.sh"

# A throwaway checkout with the installer's inputs.
SITE="$WORK/site"
mkdir -p "$SITE/scripts/app-installer" "$SITE/server/config"
echo "FROM scratch" > "$SITE/scripts/app-installer/Dockerfile"
echo "print('reconciler')" > "$SITE/scripts/app-installer/reconciler.py"
echo "- id: one" > "$SITE/server/config/apps_index.yml"
: > "$SITE/docker-compose.installer.yml"
cd "$SITE" || exit 2

# Stubs for what start.sh provides around the functions.
ENV_APP_INSTALLER="on"; ENV_PULL_POLICY=""
get_env_var() {
    case "$1" in
        APP_INSTALLER) echo "$ENV_APP_INSTALLER" ;;
        APPS_PULL_POLICY) echo "$ENV_PULL_POLICY" ;;
    esac
}
run_step() { :; }
with_retry() { shift; "$@"; }
# STUB_IMAGE: "" = no image yet, else the label the image carries.
# STUB_BUILD_FAILS=1: the build fails.
docker() {
    echo "$*" >> "$WORK/calls.log"
    case "$1 $2" in
        "image inspect")
            [ "${STUB_IMAGE-}" = "none" ] && return 1
            case "$*" in *--format*) echo "${STUB_IMAGE-}" ;; esac
            return 0 ;;
        "compose "*)
            case "$*" in *" build app-installer") [ "${STUB_BUILD_FAILS:-}" = 1 ] && return 1 ;; esac
            return 0 ;;
    esac
    return 0
}
run() { : > "$WORK/calls.log"; unset OPENNVR_INSTALLER_INPUTS; refresh_app_installer "-f a.yml" 2>"$WORK/err.log"; }
built() { grep -c ' build app-installer$' "$WORK/calls.log"; }

echo "Running app installer refresh tests"
echo ""

start_test "the four functions are in start.sh"
if [ "$(grep -c '() {' "$WORK/fn.sh")" -ge 4 ]; then pass; else fail "found $(grep -c '() {' "$WORK/fn.sh")"; fi

NOW=$(installer_inputs_hash)
start_test "the hash is 64 hex characters and changes with the app list"
echo "- id: two" >> server/config/apps_index.yml
THEN=$(installer_inputs_hash)
if [ "${#NOW}" = 64 ] && [ "$NOW" != "$THEN" ]; then pass; else fail "now=$NOW then=$THEN"; fi

start_test "an image built from this checkout is left alone"
STUB_IMAGE="$THEN" run
if [ "$(built)" = 0 ] && [ -z "$APP_INSTALLER_REBUILT" ]; then pass; else fail "$(cat "$WORK/calls.log")"; fi

start_test "an image built from an older checkout is rebuilt, with the new hash exported"
STUB_IMAGE="$NOW" run
if [ "$(built)" = 1 ] && [ "$APP_INSTALLER_REBUILT" = 1 ] && [ "${OPENNVR_INSTALLER_INPUTS:-}" = "$THEN" ]; then pass
else fail "built=$(built) rebuilt=$APP_INSTALLER_REBUILT inputs=${OPENNVR_INSTALLER_INPUTS:-}"; fi

start_test "an image from before the label existed is rebuilt"
STUB_IMAGE="" run
if [ "$(built)" = 1 ]; then pass; else fail "built=$(built)"; fi

start_test "no image yet: nothing is built here (up builds it), the hash is exported"
STUB_IMAGE="none" run
if [ "$(built)" = 0 ] && [ "${OPENNVR_INSTALLER_INPUTS:-}" = "$THEN" ]; then pass; else fail "built=$(built)"; fi

start_test "one-click install off: docker is not asked anything"
ENV_APP_INSTALLER="off"; STUB_IMAGE="$NOW" run; ENV_APP_INSTALLER="on"
if [ ! -s "$WORK/calls.log" ]; then pass; else fail "$(cat "$WORK/calls.log")"; fi

start_test "a site that pulls its installer image is not rebuilt"
ENV_PULL_POLICY="missing"; STUB_IMAGE="$NOW" run; ENV_PULL_POLICY=""
if [ ! -s "$WORK/calls.log" ]; then pass; else fail "$(cat "$WORK/calls.log")"; fi

start_test "a build that fails does not stop the start, and says what is missing"
STUB_IMAGE="$NOW" STUB_BUILD_FAILS=1 run; rc=$?
if [ "$rc" = 0 ] && [ -z "$APP_INSTALLER_REBUILT" ] && grep -q "could not be rebuilt" "$WORK/err.log"; then pass
else fail "rc=$rc rebuilt=$APP_INSTALLER_REBUILT err=$(cat "$WORK/err.log")"; fi

start_test "after up, only a rebuilt installer is put in place"
: > "$WORK/calls.log"; APP_INSTALLER_REBUILT=""; restart_rebuilt_app_installer "-f a.yml"
none=$(wc -l < "$WORK/calls.log" | tr -d ' ')
APP_INSTALLER_REBUILT=1; restart_rebuilt_app_installer "-f a.yml"
if [ "$none" = 0 ] && grep -q 'compose -f a.yml up -d --no-deps --force-recreate app-installer' "$WORK/calls.log"; then pass
else fail "none=$none calls=$(cat "$WORK/calls.log")"; fi

cd "$REPO_ROOT" || exit 2

start_test "the Dockerfile writes the label and the compose file passes the hash"
if grep -q 'LABEL org.opennvr.installer.inputs="${OPENNVR_INSTALLER_INPUTS}"' scripts/app-installer/Dockerfile \
   && grep -q 'OPENNVR_INSTALLER_INPUTS: ${OPENNVR_INSTALLER_INPUTS:-}' docker-compose.installer.yml; then pass
else fail "label or build argument missing"; fi

start_test "start.sh: refresh before up, restart after it, hash exported for a build"
before=$(grep -n 'refresh_app_installer "\$ARGS"' "$START_SH" | cut -d: -f1 | head -1)
up=$(grep -n 'docker compose \$ARGS up -d \$up_flags' "$START_SH" | cut -d: -f1 | head -1)
after=$(grep -n 'restart_rebuilt_app_installer "\$ARGS"' "$START_SH" | cut -d: -f1 | head -1)
if [ -n "$before" ] && [ -n "$up" ] && [ -n "$after" ] && [ "$before" -lt "$up" ] && [ "$up" -lt "$after" ] \
   && grep -q '^    export_installer_inputs || true$' "$START_SH"; then pass
else fail "before=$before up=$up after=$after"; fi

echo ""
if [ "$TESTS_FAILED" = 0 ]; then
    echo "All $TESTS_RUN tests passed."
else
    echo "$TESTS_FAILED of $TESTS_RUN tests FAILED."
    exit 1
fi
