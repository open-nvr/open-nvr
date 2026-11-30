#!/usr/bin/env bash
# The installer's admin login, release-notices and install-count prompts
# (scripts/install.sh, docs/WHAT_OPENNVR_SENDS.md).
#
# The rules these tests defend:
#   * nothing is sent, and nothing is asked, when no person is present: a
#     piped or scripted install behaves exactly as it did before;
#   * an address reaches OpenNVR only when a person typed one (or typed
#     "same"); Enter alone never subscribes anyone;
#   * "no" works the first time and is remembered, so nobody is asked twice;
#   * the count has no default: only y turns it on;
#   * the admin login typed at the prompt is never sent anywhere by itself.
set -u

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO_ROOT" || exit 1

TESTS_RUN=0
TESTS_FAILED=0
start_test() { TESTS_RUN=$((TESTS_RUN + 1)); printf "  [%2d] %s ... " "$TESTS_RUN" "$1"; }
pass() { echo "PASS"; }
fail() { echo "FAIL"; echo "      $1"; TESTS_FAILED=$((TESTS_FAILED + 1)); }

echo "Running installer notices tests"
echo ""

for fn in info ok warn ask_value explain configure_value env_get env_set installer_interactive looks_like_email \
          trim_lower configure_admin_account notices_post notices_subscribe configure_release_notices \
          configure_install_count; do
    eval "$(awk "/^${fn}\\(\\)/,/^}/" scripts/install.sh)"
    declare -F "$fn" >/dev/null || { echo "✗ could not extract $fn from scripts/install.sh" >&2; exit 1; }
done

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
PROJECT_ROOT="$WORK"
cd "$WORK" || exit 1

# curl is replaced by a recorder: what would have been sent lands in sent.log,
# and CURL_CODE is the HTTP status the service "answers" (000 = unreachable).
mkdir -p "$WORK/bin"
cat > "$WORK/bin/curl" <<'SH'
#!/usr/bin/env bash
data=""; url=""
while [ $# -gt 0 ]; do
    case "$1" in
        --data) data="$2"; shift 2 ;;
        -o|-w|--max-time|-X|-H) shift 2 ;;
        -*) shift ;;
        *) url="$1"; shift ;;
    esac
done
echo "$url $data" >> "$SENT_LOG"
[ "${CURL_CODE:-200}" = "000" ] && exit 7
printf '%s' "${CURL_CODE:-200}"
SH
chmod +x "$WORK/bin/curl"
export SENT_LOG="$WORK/sent.log"
PATH="$WORK/bin:$PATH"

reset() {  # $1: fresh|existing, then .env lines
    local kind="$1"; shift
    : > .env; : > "$SENT_LOG"
    local line; for line in "$@"; do echo "$line" >> .env; done
    [ "$kind" = fresh ] && FRESH_ENV=true || FRESH_ENV=false
    unset OPENNVR_NOTIFY_EMAIL OPENNVR_INSTALL_COUNT OPENNVR_NOTIFY_URL CURL_CODE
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
start_test "fresh install: the email typed is the login, lower-cased, and is not sent"
reset fresh
configure_admin_account >/dev/null 2>&1 <<<"  Asha@Example.COM "
if expect username "$(env_get DEFAULT_ADMIN_USERNAME)" "asha@example.com" \
   && expect email "$(env_get DEFAULT_ADMIN_EMAIL)" "asha@example.com" && expect sent "$(sent)" ""; then pass; fi

start_test "fresh install: junk and Enter are asked again; \"admin\" gives the plain login"
reset fresh
long="$(printf 'x%.0s' $(seq 1 60))@example.com"
out=$(printf '\nnot-an-email\n%s\nadmin\n' "$long" | configure_admin_account 2>&1)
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

# ── release notices ──
start_test "a typed address is sent once, as the installer, and recorded"
reset fresh
out=$(configure_release_notices 2>&1 <<<"Asha@Example.com")
if expect sent "$(sent)" 'https://updates.opennvr.org/v1/subscribe {"email":"asha@example.com","source":"installer"}' \
   && expect state "$(env_get RELEASE_NOTICES)" "subscribed" \
   && echo "$out" | grep -q "confirmation link"; then pass; fi

start_test "Enter alone subscribes nobody: it asks again, and \"no\" ends it"
reset fresh "DEFAULT_ADMIN_EMAIL=asha@example.com"
configure_release_notices >/dev/null 2>&1 <<EOF2


junk
no
EOF2
if expect sent "$(sent)" "" && expect state "$(env_get RELEASE_NOTICES)" "declined"; then pass; fi

start_test "\"same\" uses the admin email, and only when there is a real one"
reset fresh "DEFAULT_ADMIN_EMAIL=asha@example.com"
configure_release_notices >/dev/null 2>&1 <<<"same"
first=$(sent)
reset fresh "DEFAULT_ADMIN_EMAIL=admin@opennvr.local"
out=$(configure_release_notices 2>&1 <<EOF2
same
no
EOF2
)
if expect sent "$first" 'https://updates.opennvr.org/v1/subscribe {"email":"asha@example.com","source":"installer"}' \
   && expect sent-local "$(sent)" "" && ! echo "$out" | grep -q 'opennvr.local'; then pass; fi

start_test "the admin email is never sent without being asked for"
reset fresh "DEFAULT_ADMIN_EMAIL=asha@example.com"
configure_release_notices >/dev/null 2>&1 <<<"no"
if expect sent "$(sent)" ""; then pass; fi

start_test "an answer is remembered: no second question on a later run"
reset existing "RELEASE_NOTICES=declined"
out=$(configure_release_notices 2>&1 <<<"asha@example.com")
if expect sent "$(sent)" "" && expect out "$out" ""; then pass; fi

start_test "no terminal: nothing asked, nothing sent, nothing recorded"
reset fresh "DEFAULT_ADMIN_EMAIL=asha@example.com"; export OPENNVR_INSTALLER_INTERACTIVE=0
out=$(configure_release_notices 2>&1 <<<"asha@example.com"; configure_install_count 2>&1 <<<"y")
if expect sent "$(sent)" "" && expect out "$out" "" && expect state "$(env_get RELEASE_NOTICES)" "" \
   && expect count "$(env_get INSTALL_COUNT)" ""; then pass; fi

start_test "input ending mid-prompt counts as no for both questions"
reset fresh
configure_release_notices >/dev/null 2>&1 </dev/null
configure_install_count >/dev/null 2>&1 </dev/null
if expect sent "$(sent)" "" && expect state "$(env_get RELEASE_NOTICES)" "declined" \
   && expect count "$(env_get INSTALL_COUNT)" "off"; then pass; fi

start_test "an unreachable service is said plainly and the install carries on"
reset fresh; export CURL_CODE=000
out=$(configure_release_notices 2>&1 <<<"asha@example.com"); rc=$?
if expect rc "$rc" "0" && expect state "$(env_get RELEASE_NOTICES)" "" \
   && echo "$out" | grep -q "nothing was sent" && echo "$out" | grep -q "opennvr.org/notify"; then pass
else fail "output: $out"; fi

start_test "a script can ask for notices, or refuse them, in the environment"
reset fresh; export OPENNVR_INSTALLER_INTERACTIVE=0 OPENNVR_NOTIFY_EMAIL="Ops@Example.org" OPENNVR_NOTIFY_URL="https://mirror.example/"
configure_release_notices >/dev/null 2>&1 </dev/null
first=$(sent); state1=$(env_get RELEASE_NOTICES)
reset fresh; export OPENNVR_INSTALLER_INTERACTIVE=0 OPENNVR_NOTIFY_EMAIL=no
configure_release_notices >/dev/null 2>&1 </dev/null
if expect sent "$first" 'https://mirror.example/v1/subscribe {"email":"ops@example.org","source":"installer"}' \
   && expect state "$state1" "subscribed" && expect sent-no "$(sent)" "" \
   && expect state-no "$(env_get RELEASE_NOTICES)" "declined"; then pass; fi

# ── the install count ──
start_test "the count has no default: Enter and junk are asked again, y turns it on"
reset fresh
configure_install_count >/dev/null 2>&1 <<EOF2

maybe
Y
EOF2
on=$(env_get INSTALL_COUNT)
reset fresh
configure_install_count >/dev/null 2>&1 <<<"n"
if expect on "$on" "on" && expect off "$(env_get INSTALL_COUNT)" "off" && expect sent "$(sent)" ""; then pass; fi

start_test "the count's answer is remembered, and a script can set it"
reset existing "INSTALL_COUNT=off"
out=$(configure_install_count 2>&1 <<<"y")
kept=$(env_get INSTALL_COUNT)
reset fresh; export OPENNVR_INSTALLER_INTERACTIVE=0 OPENNVR_INSTALL_COUNT=on
configure_install_count >/dev/null 2>&1 </dev/null
if expect kept "$kept" "off" && expect out "$out" "" && expect scripted "$(env_get INSTALL_COUNT)" "on"; then pass; fi

# ── the wiring ──
cd "$REPO_ROOT" || exit 1
start_test "prepare_environment asks all three, and .env.example presets neither answer"
body=$(awk '/^prepare_environment\(\)/,/^}/' scripts/install.sh)
if echo "$body" | grep -q '^    configure_admin_account$' && echo "$body" | grep -q '^    configure_release_notices$' \
   && echo "$body" | grep -q '^    configure_install_count$' \
   && ! grep -qE '^(INSTALL_COUNT|RELEASE_NOTICES)=' .env.example; then pass
else fail "wiring or .env.example preset"; fi

start_test "the prompt and the doc name the same three fields and the same switch"
if grep -q 'INSTALL_COUNT=off' docs/WHAT_OPENNVR_SENDS.md && grep -q 'INSTALL_COUNT=off' scripts/install.sh \
   && grep -q 'random' docs/WHAT_OPENNVR_SENDS.md && grep -q '"id", "version", "platform"\|{"id": ' server/updater/ping.py; then pass
else fail "docs/WHAT_OPENNVR_SENDS.md, install.sh and updater/ping.py disagree"; fi

echo ""
echo "Ran $TESTS_RUN tests, $TESTS_FAILED failed"
[ "$TESTS_FAILED" -eq 0 ]
