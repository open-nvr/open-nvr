#!/usr/bin/env bash
# The installer's admin login and install count (scripts/install.sh,
# docs/WHAT_OPENNVR_SENDS.md).
#
# The rules these tests defend:
#   * every question has a default: Enter at the admin login means "admin";
#   * the installer never asks for, or sends, an email address (release
#     notices are a link at the end of every start, opened by the person);
#   * the install count is on for a NEW installation, without a question,
#     interactive or scripted, and says so in one line;
#   * an installation made before that default, which nobody asked, stays
#     uncounted; an earlier answer is kept;
#   * an air-gapped installation is never counted, whatever else says so;
#   * the installer itself sends nothing to the project.
set -u

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO_ROOT" || exit 1

TESTS_RUN=0
TESTS_FAILED=0
start_test() { TESTS_RUN=$((TESTS_RUN + 1)); printf "  [%2d] %s ... " "$TESTS_RUN" "$1"; }
pass() { echo "PASS"; }
fail() { echo "FAIL"; echo "      $1"; TESTS_FAILED=$((TESTS_FAILED + 1)); }

echo "Running installer admin login and install count tests"
echo ""

for fn in info ok warn ask_value explain configure_value env_get env_set installer_interactive looks_like_email \
          trim_lower configure_admin_account air_gapped configure_install_count; do
    eval "$(awk "/^${fn}\\(\\)/,/^}/" scripts/install.sh)"
    declare -F "$fn" >/dev/null || { echo "✗ could not extract $fn from scripts/install.sh" >&2; exit 1; }
done

WORK=$(mktemp -d)
# A full /tmp makes mktemp print nothing, and every path below would then be
# relative to /. Stop instead of running anywhere unexpected.
[ -n "$WORK" ] && [ -d "$WORK" ] || { echo "mktemp -d failed (is TMPDIR full?)" >&2; exit 2; }
trap 'rm -rf "$WORK"' EXIT
PROJECT_ROOT="$WORK"
cd "$WORK" || exit 1

# curl is replaced by a recorder: anything the installer tried to send would
# land in sent.log. Nothing should.
mkdir -p "$WORK/bin"
cat > "$WORK/bin/curl" <<'SH'
#!/usr/bin/env bash
echo "$*" >> "$SENT_LOG"
printf '200'
SH
chmod +x "$WORK/bin/curl"
export SENT_LOG="$WORK/sent.log"
PATH="$WORK/bin:$PATH"

reset() {  # $1: fresh|existing|resumed, then .env lines
    local kind="$1"; shift
    : > .env; : > "$SENT_LOG"
    local line; for line in "$@"; do echo "$line" >> .env; done
    FRESH_ENV=false; PRIOR_SETUP_STATE=""
    case "$kind" in
        fresh) FRESH_ENV=true ;;
        resumed) PRIOR_SETUP_STATE=in_progress ;;
    esac
    unset OPENNVR_INSTALL_COUNT OPENNVR_AIR_GAPPED
    export OPENNVR_INSTALLER_INTERACTIVE=1
}
sent() { cat "$SENT_LOG"; }
expect() {  # name actual expected
    if [ "$2" = "$3" ]; then return 0; fi
    fail "$1: expected '$3', got '$2'"; return 1
}

# ── the address check ──
start_test "looks_like_email accepts addresses and refuses everything else"
bad=""
for good in a@b.co first.last+tag@sub.example.org USER_1@host-name.example; do
    looks_like_email "$good" || bad="$bad refused:$good"
done
for junk in "" no admin a@b "a b@c.com" "a@b..com" "a@b.c" 'a"@b.com' 'a@b.com"' "a@b.com,x@y.com" 'a\@b.com' '{a}@b.com' "a@b.com
x"; do
    looks_like_email "$junk" && bad="$bad accepted:[$junk]"
done
[ -z "$bad" ] && pass || fail "$bad"

# ── the admin login ──
start_test "fresh install: Enter at the admin login is \"admin\""
reset fresh
out=$(configure_admin_account 2>&1 <<<"")
if expect username "$(env_get DEFAULT_ADMIN_USERNAME)" "admin" \
   && expect email "$(env_get DEFAULT_ADMIN_EMAIL)" "admin@opennvr.local" \
   && grep -q 'Administrator login \[admin\]' "$REPO_ROOT/scripts/install.sh" \
   && ! echo "$out" | grep -q "not an email address"; then pass
else fail "prompt output: $out"; fi

start_test "fresh install: the email typed is the login, lower-cased, and is not sent"
reset fresh
configure_admin_account >/dev/null 2>&1 <<<"  Asha@Example.COM "
if expect username "$(env_get DEFAULT_ADMIN_USERNAME)" "asha@example.com" \
   && expect email "$(env_get DEFAULT_ADMIN_EMAIL)" "asha@example.com" && expect sent "$(sent)" ""; then pass; fi

start_test "fresh install: junk is asked again, then Enter gives the plain login"
reset fresh
long="$(printf 'x%.0s' $(seq 1 60))@example.com"
out=$(printf 'not-an-email\n%s\n\n' "$long" | configure_admin_account 2>&1)
if expect username "$(env_get DEFAULT_ADMIN_USERNAME)" "admin" \
   && expect email "$(env_get DEFAULT_ADMIN_EMAIL)" "admin@opennvr.local" \
   && echo "$out" | grep -q "not an email address" && echo "$out" | grep -q "at most 50"; then pass
else fail "prompt output: $out"; fi

start_test "fresh install: input ending mid-prompt falls back to admin instead of looping"
reset fresh
configure_admin_account >/dev/null 2>&1 </dev/null
if expect username "$(env_get DEFAULT_ADMIN_USERNAME)" "admin"; then pass; fi

start_test "a script (no terminal) gets the two questions it always got, same defaults"
reset fresh; export OPENNVR_INSTALLER_INTERACTIVE=0
configure_admin_account >/dev/null 2>&1 </dev/null
if expect username "$(env_get DEFAULT_ADMIN_USERNAME)" "admin" \
   && expect email "$(env_get DEFAULT_ADMIN_EMAIL)" "admin@opennvr.local"; then pass; fi

start_test "an existing installation keeps its admin name on reconfigure"
reset existing "DEFAULT_ADMIN_USERNAME=operator" "DEFAULT_ADMIN_EMAIL=op@site.example"
configure_admin_account >/dev/null 2>&1 <<<""
if expect username "$(env_get DEFAULT_ADMIN_USERNAME)" "operator" \
   && expect email "$(env_get DEFAULT_ADMIN_EMAIL)" "op@site.example"; then pass; fi

# ── the install count ──
start_test "a new installation is counted, without a question, and is told so"
reset fresh
out=$(configure_install_count 2>&1 </dev/null)
if expect count "$(env_get INSTALL_COUNT)" "on" && expect sent "$(sent)" "" \
   && echo "$out" | grep -q "install count: on" && echo "$out" | grep -q "INSTALL_COUNT=off" \
   && ! echo "$out" | grep -qiE "y/n|\?"; then pass
else fail "output: $out"; fi

start_test "a scripted new installation is counted too"
reset fresh; export OPENNVR_INSTALLER_INTERACTIVE=0
configure_install_count >/dev/null 2>&1 </dev/null
if expect count "$(env_get INSTALL_COUNT)" "on"; then pass; fi

start_test "an install whose first run stopped part-way is still new, and counted"
reset resumed
configure_install_count >/dev/null 2>&1 </dev/null
if expect count "$(env_get INSTALL_COUNT)" "on"; then pass; fi

start_test "an installation from before this default, never asked, stays uncounted"
reset existing "SETUP_STATE=done"
out=$(configure_install_count 2>&1 </dev/null)
if expect count "$(env_get INSTALL_COUNT)" "" && expect out "$out" ""; then pass; fi

start_test "an earlier answer is kept: off stays off"
reset fresh "INSTALL_COUNT=off"
out=$(configure_install_count 2>&1 </dev/null)
if expect count "$(env_get INSTALL_COUNT)" "off" && expect out "$out" ""; then pass; fi

start_test "a script can say off, or on, in the environment"
reset fresh; export OPENNVR_INSTALL_COUNT=off
configure_install_count >/dev/null 2>&1 </dev/null
off=$(env_get INSTALL_COUNT)
reset existing; export OPENNVR_INSTALL_COUNT=on
configure_install_count >/dev/null 2>&1 </dev/null
if expect off "$off" "off" && expect on "$(env_get INSTALL_COUNT)" "on"; then pass; fi

start_test "air-gapped in .env: never counted, even if the count was on"
reset fresh "AIR_GAPPED=on" "INSTALL_COUNT=on"
out=$(configure_install_count 2>&1 </dev/null)
if expect count "$(env_get INSTALL_COUNT)" "off" && expect sent "$(sent)" "" \
   && echo "$out" | grep -q "Air-gapped"; then pass
else fail "output: $out"; fi

start_test "OPENNVR_AIR_GAPPED=on is kept in .env and wins over OPENNVR_INSTALL_COUNT=on"
reset fresh; export OPENNVR_AIR_GAPPED=on OPENNVR_INSTALL_COUNT=on
configure_install_count >/dev/null 2>&1 </dev/null
if expect air "$(env_get AIR_GAPPED)" "on" && expect count "$(env_get INSTALL_COUNT)" "off"; then pass; fi

# ── the wiring ──
cd "$REPO_ROOT" || exit 1
start_test "prepare_environment asks the admin login and sets the count, and asks no email"
body=$(awk '/^prepare_environment\(\)/,/^}/' scripts/install.sh)
if echo "$body" | grep -q '^    configure_admin_account$' && echo "$body" | grep -q '^    configure_install_count$' \
   && ! grep -qE 'configure_release_notices|notices_post|/v1/subscribe|OPENNVR_NOTIFY_EMAIL' scripts/install.sh; then pass
else fail "wiring, or an email path left in scripts/install.sh"; fi

start_test ".env.example presets neither the count nor air-gapped, and documents both"
if tr -d '\r' < .env.example | grep -qx 'INSTALL_COUNT=' && tr -d '\r' < .env.example | grep -qx 'AIR_GAPPED='; then pass
else fail ".env.example must carry INSTALL_COUNT= and AIR_GAPPED= empty"; fi

start_test "the installer, the doc and updater/ping.py name the same fields and switches"
if grep -q 'INSTALL_COUNT=off' docs/WHAT_OPENNVR_SENDS.md && grep -q 'INSTALL_COUNT=off' scripts/install.sh \
   && grep -q 'AIR_GAPPED=on' docs/WHAT_OPENNVR_SENDS.md && grep -q 'AIR_GAPPED' server/updater/ping.py \
   && grep -q 'random' docs/WHAT_OPENNVR_SENDS.md && grep -q '"id", "version", "platform"\|{"id": ' server/updater/ping.py; then pass
else fail "docs/WHAT_OPENNVR_SENDS.md, install.sh and updater/ping.py disagree"; fi

start_test "the release-notice link is printed at the end of every start (bash and PowerShell)"
if grep -q 'opennvr.org/notify' start.sh && grep -q 'opennvr.org/notify' start.ps1; then pass
else fail "start.sh / start.ps1 Community & help lines lack the notices link"; fi

echo ""
echo "Ran $TESTS_RUN tests, $TESTS_FAILED failed"
[ "$TESTS_FAILED" -eq 0 ]
