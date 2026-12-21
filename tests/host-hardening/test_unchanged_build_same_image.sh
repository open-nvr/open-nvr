#!/usr/bin/env bash
# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# A build that changed nothing must not replace running containers.
# BuildKit's default provenance record carries the build time; on a Docker
# that keeps images in containerd it is part of the image id, so an
# unchanged build gave a new id, and Compose 2.24 replaced the container and
# everything depending on it: every ./start.sh on a Ventuno Q restarted
# MediaMTX, core and the detector (2026-12-21). start.sh turns the default
# record off for its builds, and the app installer builds the same way.
#
#   1. the wiring in start.sh and the installer overlay
#   2. with a real Docker on a containerd image store: two unchanged builds
#      give one id with the setting (skipped where there is no such Docker)
set -u

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
START_SH="${REPO_ROOT}/start.sh"

TESTS_RUN=0
TESTS_FAILED=0
start_test() { TESTS_RUN=$((TESTS_RUN + 1)); printf "  [%2d] %s ... " "$TESTS_RUN" "$1"; }
pass() { echo "PASS"; }
skip() { echo "SKIP ($1)"; }
fail() { echo "FAIL"; echo "      $1"; TESTS_FAILED=$((TESTS_FAILED + 1)); }

echo "Running unchanged-build tests"
echo ""

LINE='export BUILDX_NO_DEFAULT_ATTESTATIONS="${BUILDX_NO_DEFAULT_ATTESTATIONS:-1}"'

start_test "start.sh turns the default provenance record off, once"
if [ "$(grep -c -F -x "$LINE" "$START_SH")" = 1 ]; then pass; else fail "the export line is missing or repeated"; fi

start_test "it is set before anything in start.sh runs docker"
set_at=$(grep -n -F -x "$LINE" "$START_SH" | cut -d: -f1)
first_docker=$(grep -n -E '^[^#]*\bdocker (compose|build|buildx)\b' "$START_SH" | head -1 | cut -d: -f1)
if [ -n "$set_at" ] && [ -n "$first_docker" ] && [ "$set_at" -lt "$first_docker" ]; then pass
else fail "set at line ${set_at:-?}, first docker call at line ${first_docker:-?}"; fi

start_test "a value somebody set is kept, and the default is 1"
kept=$(BUILDX_NO_DEFAULT_ATTESTATIONS=0 bash -c "$LINE; echo \$BUILDX_NO_DEFAULT_ATTESTATIONS")
dflt=$(env -u BUILDX_NO_DEFAULT_ATTESTATIONS bash -c "$LINE; echo \$BUILDX_NO_DEFAULT_ATTESTATIONS")
if [ "$kept" = 0 ] && [ "$dflt" = 1 ]; then pass; else fail "kept=$kept default=$dflt"; fi

start_test "the app installer builds the same way"
if grep -q -F -- '- BUILDX_NO_DEFAULT_ATTESTATIONS=${BUILDX_NO_DEFAULT_ATTESTATIONS:-1}' "${REPO_ROOT}/docker-compose.installer.yml"; then pass
else fail "docker-compose.installer.yml does not pass the setting"; fi

start_test "real Docker: two unchanged builds give one image id"
if ! docker info >/dev/null 2>&1; then
    skip "no Docker here"
elif ! docker info 2>/dev/null | grep -q 'io.containerd.snapshotter'; then
    skip "this Docker does not keep images in containerd"
else
    WORK=$(mktemp -d)
    if [ -z "$WORK" ] || [ ! -d "$WORK" ]; then echo "✗ mktemp -d failed" >&2; exit 2; fi
    TAG="opennvr-test/unchanged-build:$$"
    printf 'FROM scratch\nLABEL org.opennvr.test="unchanged-build"\n' > "$WORK/Dockerfile"
    one=""; two=""
    if BUILDX_NO_DEFAULT_ATTESTATIONS=1 docker build -q -t "$TAG" "$WORK" >/dev/null 2>&1; then
        one=$(docker image inspect "$TAG" --format '{{.Id}}' 2>/dev/null)
        BUILDX_NO_DEFAULT_ATTESTATIONS=1 docker build -q -t "$TAG" "$WORK" >/dev/null 2>&1
        two=$(docker image inspect "$TAG" --format '{{.Id}}' 2>/dev/null)
    fi
    docker image remove "$TAG" >/dev/null 2>&1
    rmdir "$WORK" 2>/dev/null || { unlink "$WORK/Dockerfile"; rmdir "$WORK"; }
    if [ -n "$one" ] && [ "$one" = "$two" ]; then pass; else fail "first=$one second=$two"; fi
fi

echo ""
if [ "$TESTS_FAILED" = 0 ]; then
    echo "All $TESTS_RUN tests passed."
else
    echo "$TESTS_FAILED of $TESTS_RUN tests FAILED."
    exit 1
fi
