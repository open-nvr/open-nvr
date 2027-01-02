#!/usr/bin/env bash
# Regression tests: ./start.sh says so when TZ is not an IANA timezone name.
#
# Seen on a site with TZ=UTC+8 in .env (#1446): the recorder (MediaMTX, a Go
# program) cannot load that and silently names recordings in UTC, while the
# operator expects local time. Nothing said a word about it.
#
# Sources only the two functions out of start.sh; starts nothing.
#
# Run with: bash tests/host-hardening/test_timezone_warning.sh
set -u

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
WORK="$(mktemp -d)"
[[ -n "$WORK" && -d "$WORK" ]] || { echo "no temp dir"; exit 2; }
trap 'rm -rf "$WORK"' EXIT

TESTS_RUN=0
TESTS_FAILED=0
start_test() { TESTS_RUN=$((TESTS_RUN + 1)); printf "  [%2d] %s ... " "$TESTS_RUN" "$1"; }
pass() { echo "PASS"; }
fail() { echo "FAIL"; echo "      $1"; TESTS_FAILED=$((TESTS_FAILED + 1)); }

echo "Running timezone-warning tests"
echo ""

# The functions under test, as start.sh defines them.
for fn in get_env_var tz_is_iana warn_bad_timezone; do
    sed -n "/^${fn}() {/,/^}/p" "$REPO_ROOT/start.sh"
done > "$WORK/fns.sh"
YELLOW=''; GRAY=''; NC=''
# shellcheck disable=SC1091
. "$WORK/fns.sh"
unset TZ
cd "$WORK" || exit 2

warning_for() { printf 'TZ=%s\n' "$1" > .env; warn_bad_timezone 2>&1; }

for good in "Asia/Kolkata" "UTC" "Europe/Berlin" "Etc/GMT-8"; do
    start_test "TZ=$good is accepted silently"
    out=$(warning_for "$good")
    [[ -z "$out" ]] && pass || fail "unexpected output: $out"
done

for bad in "UTC+8" "GMT+5:30" "IST" "+08:00" "../etc/passwd"; do
    start_test "TZ=$bad is reported with the fix"
    out=$(warning_for "$bad")
    if [[ "$out" == *"TZ=$bad is not an IANA timezone name"* && "$out" == *"Etc/GMT-8"* ]]; then
        pass
    else
        fail "got: $out"
    fi
done

start_test "no TZ in .env is accepted silently (compose defaults to UTC)"
: > .env
out=$(warn_bad_timezone 2>&1)
[[ -z "$out" ]] && pass || fail "unexpected output: $out"

start_test "the shell's TZ wins over .env, as it does for compose"
printf 'TZ=Asia/Kolkata\n' > .env
out=$(TZ="UTC+8" warn_bad_timezone 2>&1)
[[ "$out" == *"TZ=UTC+8 is not"* ]] && pass || fail "got: $out"

start_test "start.sh checks the timezone before it starts the stack"
grep -q '^    warn_bad_timezone$' "$REPO_ROOT/start.sh" && pass || fail "warn_bad_timezone is not called"

echo ""
echo "Ran $TESTS_RUN tests, $TESTS_FAILED failed"
[[ "$TESTS_FAILED" -eq 0 ]]
