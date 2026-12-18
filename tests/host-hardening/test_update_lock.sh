#!/usr/bin/env bash
# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# upd_lock in scripts/update-host.sh, when the update folder is not this
# user's. A data/updates made by Docker as root (a missing bind-mount
# source, after a bare `docker compose up`) made the lock fail; that was
# taken for a stale lock, and the update ended on
#   ./scripts/update-host.sh: line 128: data/updates/.lock/pid: No such file or directory
# It must say whose the folder is and how to give it back instead.
#
# Run as a normal user: root writes everywhere, so the cases cannot happen.
set -u

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
if [ "$(id -u)" = 0 ]; then
    echo "SKIP: run as a normal user (root can write any folder)"
    exit 0
fi

PASS=0; FAIL=0
ok()  { echo "  ✓ $1"; PASS=$((PASS + 1)); }
bad() { echo "  ✗ $1"; FAIL=$((FAIL + 1)); }

SITE=$(mktemp -d) || { echo "mktemp failed"; exit 1; }
[ -n "$SITE" ] && [ -d "$SITE" ] || { echo "no temp dir"; exit 1; }
cleanup() { chmod -R u+w "$SITE" 2>/dev/null; rm -rf "$SITE"; }
trap cleanup EXIT

# upd_lock in a subshell of a throwaway site folder; prints its output and
# returns its exit code.
run_lock() {
    (
        cd "$SITE" || exit 99
        RED=; YELLOW=; GREEN=; CYAN=; GRAY=; NC=
        # shellcheck source=scripts/update-host.sh
        . "$ROOT/scripts/update-host.sh"
        # Not the folder's owner: chmod fails, as it does on a root-owned one.
        [ "${NOT_OWNER:-}" = 1 ] && chmod() { return 1; }
        upd_lock
        echo "LOCKED pid=$(cat "$UPD_DIR/.lock/pid")"
    ) 2>&1
}

echo "update folder this user cannot write"
mkdir -p "$SITE/data/updates" && chmod 555 "$SITE/data/updates"
out=$(NOT_OWNER=1 run_lock); code=$?
[ "$code" = 1 ] && ok "stops with exit 1" || bad "exit $code (want 1): $out"
case "$out" in *"Taking over a stale"*) bad "still claims a stale lock: $out" ;; *) ok "no stale-lock claim" ;; esac
case "$out" in *"No such file"*) bad "raw shell error leaks: $out" ;; *) ok "no raw shell error" ;; esac
case "$out" in *"sudo chown -R $(id -un):$(id -gn) data/updates"*) ok "gives the chown to run" ;; *) bad "no chown hint: $out" ;; esac
chmod 755 "$SITE/data/updates"

echo "stale lock this user cannot write into"
mkdir -p "$SITE/data/updates/.lock" && chmod 555 "$SITE/data/updates/.lock"
out=$(run_lock); code=$?
[ "$code" = 1 ] && ok "stops with exit 1" || bad "exit $code (want 1): $out"
case "$out" in *"No such file"*|*"Permission denied"*) bad "raw shell error leaks: $out" ;; *) ok "no raw shell error" ;; esac
case "$out" in *"sudo rm -rf data/updates/.lock"*) ok "says how to remove it" ;; *) bad "no removal hint: $out" ;; esac
chmod 755 "$SITE/data/updates/.lock"

echo "stale lock of this user is still taken over"
out=$(run_lock); code=$?
[ "$code" = 0 ] && ok "exit 0" || bad "exit $code: $out"
case "$out" in *"Taking over a stale update lock"*) ok "warns about the stale lock" ;; *) bad "no warning: $out" ;; esac
case "$out" in *"LOCKED pid="[0-9]*) ok "holds the lock" ;; *) bad "lock not written: $out" ;; esac
[ ! -e "$SITE/data/updates/.lock" ] && ok "lock removed on exit" || bad "lock left behind"

echo "fresh site: lock taken without a warning"
rm -rf "$SITE/data"
out=$(run_lock); code=$?
[ "$code" = 0 ] && ok "exit 0" || bad "exit $code: $out"
case "$out" in *"Taking over"*) bad "warned on a fresh site: $out" ;; *) ok "no warning" ;; esac

echo ""
echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
