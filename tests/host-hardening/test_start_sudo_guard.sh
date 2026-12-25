#!/usr/bin/env bash
# Regression tests: start.sh refuses to run under sudo, and from a root shell
# in a checkout that belongs to a normal user.
# A `sudo ./start.sh` leaves .env and the checkout root-owned, and every
# later run as the normal user fails with ".env: Permission denied".
set -u

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"

TESTS_RUN=0
TESTS_FAILED=0
start_test() { TESTS_RUN=$((TESTS_RUN + 1)); printf "  [%2d] %s ... " "$TESTS_RUN" "$1"; }
pass() { echo "PASS"; }
fail() { echo "FAIL"; echo "      $1"; TESTS_FAILED=$((TESTS_FAILED + 1)); }

echo "Running start.sh sudo-guard tests"
echo ""

# A fake `id` on PATH makes the script believe it runs as uid 0 without
# needing root in the test environment; `id -gn <user>` answers too.
FAKE_BIN="$(mktemp -d)"
cat > "${FAKE_BIN}/id" <<'FAKE'
#!/usr/bin/env bash
case "$1" in
  -u) echo 0 ;;
  -gn) echo "${2:-root}" ;;
  *) echo 0 ;;
esac
FAKE
# A fake `ls` gives the checkout the owner a test asks for (root by default).
cat > "${FAKE_BIN}/ls" <<'FAKE'
#!/usr/bin/env bash
if [ "$1" = "-ld" ]; then
    echo "drwxr-xr-x 1 ${FAKE_OWNER:-root} group 0 Jan 1 00:00 ${2:-.}"
else
    exec /bin/ls "$@"
fi
FAKE
chmod +x "${FAKE_BIN}/id" "${FAKE_BIN}/ls"
trap 'rm -rf "${FAKE_BIN}"' EXIT

run_start() {   # $1 = SUDO_USER value ("" = unset), $2 = command (and its options), rest = extra env
    local sudo_user="$1"; shift
    local cmd="$1"; shift
    if [ -n "$sudo_user" ]; then
        env "$@" SUDO_USER="$sudo_user" PATH="${FAKE_BIN}:${PATH}" \
            bash "${REPO_ROOT}/start.sh" $cmd </dev/null 2>&1
    else
        env -u SUDO_USER "$@" PATH="${FAKE_BIN}:${PATH}" \
            bash "${REPO_ROOT}/start.sh" $cmd </dev/null 2>&1
    fi
}

# ── 1. sudo + a real command is refused before anything runs ──
start_test "sudo ./start.sh up is refused with the repair hint"
out=$(run_start alice up); rc=$?
if [ "$rc" -eq 1 ] && echo "$out" | grep -q "Do not run start.sh with sudo" \
   && echo "$out" | grep -q "chown -R alice:alice"; then
    pass
else
    fail "expected exit 1 and the sudo refusal; rc=${rc}, output:
${out}"
fi

# ── 2. the refusal names the docker-group fix for the invoking user ──
start_test "refusal tells the user to join the docker group"
if echo "$out" | grep -q "usermod -aG docker alice"; then
    pass
else
    fail "expected 'usermod -aG docker alice' in:
${out}"
fi

# ── 3. OPENNVR_ALLOW_SUDO=1 skips the guard ──
# An unknown command stops the script right after the guard, so the test
# never reaches docker: it only proves the guard did not fire.
start_test "OPENNVR_ALLOW_SUDO=1 bypasses the guard"
out=$(run_start alice no-such-command OPENNVR_ALLOW_SUDO=1); rc=$?
if ! echo "$out" | grep -q "Do not run start.sh with sudo" && echo "$out" | grep -q "Unknown command"; then
    pass
else
    fail "guard fired despite OPENNVR_ALLOW_SUDO=1; rc=${rc}, output:
${out}"
fi

# ── 4. a plain root login (no SUDO_USER) in root's own checkout is not refused ──
start_test "root without SUDO_USER passes the guard"
out=$(run_start "" no-such-command); rc=$?
if ! echo "$out" | grep -q "Do not run start.sh with sudo" && echo "$out" | grep -q "Unknown command"; then
    pass
else
    fail "guard fired for a plain root login; rc=${rc}, output:
${out}"
fi

# ── 5. a root shell in a normal user's checkout is refused ──
# `sudo su`, `su` and `su -` leave no SUDO_USER behind (#1407).
start_test "root shell in alice's checkout is refused, and names alice"
out=$(run_start "" up FAKE_OWNER=alice); rc=$?
if [ "$rc" -eq 1 ] && echo "$out" | grep -q "Do not run start.sh from a root shell" \
   && echo "$out" | grep -q "Leave the root shell (exit) and run it as alice" \
   && echo "$out" | grep -q "chown -R alice:alice"; then
    pass
else
    fail "expected exit 1 and the root-shell refusal; rc=${rc}, output:
${out}"
fi

# ── 6. OPENNVR_ALLOW_SUDO=1 skips that check too ──
start_test "OPENNVR_ALLOW_SUDO=1 bypasses the root-shell check"
out=$(run_start "" no-such-command FAKE_OWNER=alice OPENNVR_ALLOW_SUDO=1); rc=$?
if ! echo "$out" | grep -q "Do not run start.sh" && echo "$out" | grep -q "Unknown command"; then
    pass
else
    fail "guard fired despite OPENNVR_ALLOW_SUDO=1; rc=${rc}, output:
${out}"
fi

# ── 7. an owner with no account here is nobody to send the reader to ──
start_test "root shell in a checkout owned by a bare uid passes the guard"
out=$(run_start "" no-such-command FAKE_OWNER=1000); rc=$?
if ! echo "$out" | grep -q "Do not run start.sh" && echo "$out" | grep -q "Unknown command"; then
    pass
else
    fail "guard fired for a checkout owned by uid 1000; rc=${rc}, output:
${out}"
fi

# ── 8. the update timer is not refused ──
# Run in an empty folder: with no .env there, a tick does nothing at all.
start_test "a tick of the update timer passes the root-shell check"
EMPTY="$(mktemp -d)"
out=$(cd "$EMPTY" && run_start "" "update --from-queue" FAKE_OWNER=alice); rc=$?
rmdir "$EMPTY" 2>/dev/null || true
if ! echo "$out" | grep -q "Do not run start.sh"; then
    pass
else
    fail "guard fired for the update timer; rc=${rc}, output:
${out}"
fi

# ── 9. only the timer's own command is let through ──
start_test "--from-queue on another command does not skip the check"
out=$(run_start "" "up --from-queue" FAKE_OWNER=alice); rc=$?
if [ "$rc" -eq 1 ] && echo "$out" | grep -q "Do not run start.sh from a root shell"; then
    pass
else
    fail "expected the root-shell refusal; rc=${rc}, output:
${out}"
fi

echo ""
echo "Tests run: ${TESTS_RUN}, failed: ${TESTS_FAILED}"
[ "$TESTS_FAILED" -eq 0 ]
