#!/usr/bin/env bash
# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# repair_networks_before_retry in start.sh. Compose 2.24 can leave a
# container off one of its networks. start.sh repaired that only after an
# `up` that succeeded. When the container was opennvr-core, core turned
# unhealthy, `up` failed with "dependency failed to start", every further
# attempt failed the same way and the repair was never reached: the
# detector, nginx and the apps stayed down until the network was attached by
# hand (Ventuno Q, 2026-12-21). The repair now runs after each failed
# attempt and waits for what it re-attached to be healthy.
#
#   1. with_retry: when the repair is called
#   2. repair_networks_before_retry: what it prints and how long it waits
#   3. the two together: a start that failed on the lost network succeeds
#   4. the wiring in start.sh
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
trap 'rm -rf "$WORK"' EXIT

for fn in with_retry repair_networks_before_retry; do
    awk -v f="$fn" '$0 ~ "^" f "\\(\\) \\{"{p=1} p{print} p && /^}/{exit}' "$START_SH" >> "$WORK/fn.sh"
done
# shellcheck disable=SC1091
. "$WORK/fn.sh"

ARGS="-f a.yml"
OPENNVR_RETRY_DELAYS="0 0"
SLEPT=0
sleep() { SLEPT=$((SLEPT + ${1:-0})); }
# What ensure_compose_networks prints (colour codes included, as start.sh does).
REPAIR_OUT=""
ensure_compose_networks() { echo "ensure $1" >> "$WORK/calls.log"; [ -n "$REPAIR_OUT" ] && printf '%b\n' "$REPAIR_OUT"; return 0; }
# HEALTH_SEQ: the health states `docker inspect` reports, one per call; the
# last one repeats. Counted in a file: start.sh reads the state in a subshell.
docker() {
    echo "$*" >> "$WORK/calls.log"
    if [ "$1" = inspect ]; then
        local n state
        n=$(cat "$WORK/inspects" 2>/dev/null || echo 0)
        n=$((n + 1)); echo "$n" > "$WORK/inspects"
        # shellcheck disable=SC2086
        set -- $HEALTH_SEQ
        [ "$n" -gt "$#" ] && n=$#
        eval "state=\${$n}"
        [ "$state" = "gone" ] && return 1
        echo "$state"
    fi
    return 0
}
reset() { : > "$WORK/calls.log"; echo 0 > "$WORK/inspects"; SLEPT=0; REPAIR_OUT=""; HEALTH_SEQ="healthy"; unset WITH_RETRY_REPAIR OPENNVR_REPAIR_WAIT; }
ATTACHED='  \033[1;33m⚠ Re-attached opennvr_core to open-nvr_opennvr_internal\033[0m — Compose left it off (see the Compose version warning).'

echo "Running repair-before-retry tests"
echo ""

start_test "both functions are in start.sh"
if [ "$(grep -c '() {' "$WORK/fn.sh")" -ge 2 ]; then pass; else fail "found $(grep -c '() {' "$WORK/fn.sh")"; fi

# ── 1. with_retry ──
hook() { echo hook >> "$WORK/calls.log"; return "${HOOK_RC:-0}"; }
always_fails() { return 3; }

start_test "the repair runs after every failed attempt, the last one included"
reset
WITH_RETRY_REPAIR=hook with_retry "Starting" always_fails 2>/dev/null; rc=$?
if [ "$rc" = 3 ] && [ "$(grep -c '^hook$' "$WORK/calls.log")" = 3 ]; then pass
else fail "rc=$rc hooks=$(grep -c '^hook$' "$WORK/calls.log")"; fi

start_test "a step that succeeds at once never runs it"
reset
WITH_RETRY_REPAIR=hook with_retry "Starting" true 2>/dev/null; rc=$?
if [ "$rc" = 0 ] && [ ! -s "$WORK/calls.log" ]; then pass; else fail "rc=$rc calls=$(cat "$WORK/calls.log")"; fi

start_test "a step that names no repair is retried as before"
reset
with_retry "Downloading" always_fails 2>/dev/null; rc=$?
if [ "$rc" = 3 ] && [ ! -s "$WORK/calls.log" ]; then pass; else fail "rc=$rc calls=$(cat "$WORK/calls.log")"; fi

start_test "a repair that fails does not change the step's result"
reset
HOOK_RC=1 WITH_RETRY_REPAIR=hook with_retry "Starting" always_fails 2>/dev/null; rc=$?
if [ "$rc" = 3 ] && [ "$(grep -c '^hook$' "$WORK/calls.log")" = 3 ]; then pass; else fail "rc=$rc"; fi

start_test "the repair does not outlive the step it was named for"
reset
WITH_RETRY_REPAIR=hook with_retry "Starting" true 2>/dev/null
if [ -z "${WITH_RETRY_REPAIR:-}" ]; then pass; else fail "still set: $WITH_RETRY_REPAIR"; fi

# ── 2. repair_networks_before_retry ──
start_test "nothing was off its network: one check, no output, no wait"
reset
out=$(repair_networks_before_retry 2>&1)
if [ -z "$out" ] && [ "$(cat "$WORK/calls.log")" = "ensure -f a.yml" ]; then pass
else fail "out=$out calls=$(cat "$WORK/calls.log")"; fi

start_test "it says what was re-attached and waits for it to be healthy"
reset
REPAIR_OUT="$ATTACHED"; HEALTH_SEQ="unhealthy starting healthy"
repair_networks_before_retry > "$WORK/out.log" 2>&1
if grep -q "Re-attached opennvr_core" "$WORK/out.log" && grep -q "Waiting for what was re-attached" "$WORK/out.log" \
   && [ "$(grep -c '^inspect .* opennvr_core$' "$WORK/calls.log")" = 3 ] && [ "$SLEPT" = 4 ]; then pass
else fail "slept=$SLEPT inspects=$(grep -c '^inspect' "$WORK/calls.log") out=$(cat "$WORK/out.log")"; fi

start_test "a container with no health check is not waited for"
reset
REPAIR_OUT="$ATTACHED"; HEALTH_SEQ="none"
repair_networks_before_retry >/dev/null 2>&1
if [ "$SLEPT" = 0 ]; then pass; else fail "slept=$SLEPT"; fi

start_test "a container that is gone is not waited for"
reset
REPAIR_OUT="$ATTACHED"; HEALTH_SEQ="gone"
repair_networks_before_retry >/dev/null 2>&1
if [ "$SLEPT" = 0 ]; then pass; else fail "slept=$SLEPT"; fi

start_test "the wait ends at OPENNVR_REPAIR_WAIT when it never turns healthy"
reset
REPAIR_OUT="$ATTACHED"; HEALTH_SEQ="unhealthy"
OPENNVR_REPAIR_WAIT=10 repair_networks_before_retry >/dev/null 2>&1; rc=$?
if [ "$rc" = 0 ] && [ "$SLEPT" = 10 ]; then pass; else fail "rc=$rc slept=$SLEPT"; fi

start_test "a repair that could not attach anything does not wait"
reset
REPAIR_OUT='  ✗ opennvr_core is not on open-nvr_opennvr_internal and could not be attached.'
out=$(repair_networks_before_retry 2>&1)
if echo "$out" | grep -q "could not be attached" && [ "$SLEPT" = 0 ] && ! grep -q '^inspect' "$WORK/calls.log"; then pass
else fail "slept=$SLEPT out=$out"; fi

# ── 3. together: the start that used to fail three times ──
start_test "a start that failed on the lost network succeeds on the next attempt"
reset
REPAIR_OUT="$ATTACHED"; HEALTH_SEQ="unhealthy healthy"
UPS=0
up() { UPS=$((UPS + 1)); REPAIRED=$(grep -c '^ensure ' "$WORK/calls.log"); [ "$REPAIRED" -ge 1 ]; }
WITH_RETRY_REPAIR=repair_networks_before_retry with_retry "Starting OpenNVR" up > "$WORK/out.log" 2>&1; rc=$?
if [ "$rc" = 0 ] && [ "$UPS" = 2 ] && [ "$SLEPT" = 2 ] && grep -q "attempt 1 of 3" "$WORK/out.log"; then pass
else fail "rc=$rc ups=$UPS out=$(cat "$WORK/out.log")"; fi

# ── 4. wiring ──
start_test "both starts in start.sh name the repair, and still repair after a good up"
n=$(grep -c '^    WITH_RETRY_REPAIR=repair_networks_before_retry with_retry "Starting OpenNVR" docker compose \$ARGS up -d ' "$START_SH")
after=$(grep -A4 'WITH_RETRY_REPAIR=repair_networks_before_retry with_retry' "$START_SH" | grep -c 'ensure_compose_networks "\$ARGS"')
if [ "$n" = 2 ] && [ "$after" = 2 ]; then pass; else fail "named=$n repaired-after=$after"; fi

echo ""
if [ "$TESTS_FAILED" = 0 ]; then
    echo "All $TESTS_RUN tests passed."
else
    echo "$TESTS_FAILED of $TESTS_RUN tests FAILED."
    exit 1
fi
