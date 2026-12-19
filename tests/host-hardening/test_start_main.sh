#!/usr/bin/env bash
# `./start.sh --main`: a first install of main's newest commit.
#
# Why it exists: a fresh clone of main installed the last release's images,
# because .env.example pins CORE_TAG to the release; main's compose files and
# scripts then ran with images older than themselves. --main checks the
# folder out at origin/main and installs CORE_TAG=sha-<7>, the images CI
# built from exactly that commit.
#
# The rules these tests defend:
#   * nothing in the folder changes until both images are known to be on
#     GHCR (a 404 stops it, the checkout stays where it was);
#   * a folder behind origin/main is checked out at it, and main's own
#     start.sh carries on, handing the installer OPENNVR_INSTALL_CORE_TAG;
#   * it refuses a folder already set up (.env), changed tracked files, a
#     local main with commits origin's lacks, and extra arguments;
#   * the installer writes only a well-formed sha-<7> tag, and only into a
#     .env it has just created.
#
# The repository and GHCR are faked: a local bare "origin", and a `curl` on
# PATH that answers the token and manifest requests.
set -u

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"

TESTS_RUN=0
TESTS_FAILED=0
start_test() { TESTS_RUN=$((TESTS_RUN + 1)); printf "  [%2d] %s ... " "$TESTS_RUN" "$1"; }
pass() { echo "PASS"; }
fail() { echo "FAIL"; echo "      $1"; TESTS_FAILED=$((TESTS_FAILED + 1)); }

echo "Running start.sh --main tests"
echo ""

WORK=$(mktemp -d)
# An empty or missing temp dir would put every git command below in the
# caller's checkout.
if [ -z "$WORK" ] || [ ! -d "$WORK" ]; then
    echo "✗ mktemp -d gave no folder; refusing to run" >&2
    exit 1
fi
trap 'rm -rf "$WORK"' EXIT

# ── Fakes ─────────────────────────────────────────────────
# curl: the token request gets a token; a manifest request gets the status
# in $FAKE_GHCR_STATUS (200 published, 404 not yet).
mkdir -p "$WORK/bin"
cat > "$WORK/bin/curl" <<'SH'
#!/usr/bin/env bash
for a in "$@"; do
    case "$a" in
        *ghcr.io/token*) echo '{"token":"t0k"}'; exit 0 ;;
        *ghcr.io/v2/*)   echo "$a" >> "$FAKE_GHCR_LOG"; printf '%s' "${FAKE_GHCR_STATUS:-200}"; exit 0 ;;
    esac
done
exit 7
SH
chmod +x "$WORK/bin/curl"

# The origin: two commits on main, the real start.sh, and an installer that
# only reports what it was handed.
git init -q -b main "$WORK/src"
(
    cd "$WORK/src" || exit 1
    git config user.email t@example.invalid; git config user.name t
    mkdir -p scripts
    cp "$REPO_ROOT/start.sh" start.sh
    cat > scripts/install.sh <<'SH'
#!/usr/bin/env bash
echo "INSTALLER CORE_TAG=${OPENNVR_INSTALL_CORE_TAG:-unset} HEAD=$(git rev-parse HEAD)"
SH
    chmod +x start.sh scripts/install.sh
    echo "CORE_TAG=0.1.13" > .env.example
    git add -A; git commit -q -m release
    git tag v0.1.13
    echo "# newer" >> .env.example
    git add -A; git commit -q -m newer
)
git clone -q --bare "$WORK/src" "$WORK/origin.git"
MAIN_HEAD=$(git -C "$WORK/origin.git" rev-parse main)
MAIN_TAG="sha-${MAIN_HEAD:0:7}"

# A site folder cloned from origin and checked out at the release tag.
new_site() {
    rm -rf "$WORK/site"
    git clone -q "$WORK/origin.git" "$WORK/site"
    git -C "$WORK/site" config user.email t@example.invalid
    git -C "$WORK/site" config user.name t
    git -C "$WORK/site" checkout -q --detach v0.1.13
}
run_main() {   # extra args after --main; output in $out, status in $rc
    : > "$WORK/ghcr.log"
    out=$(cd "$WORK/site" && PATH="$WORK/bin:$PATH" FAKE_GHCR_LOG="$WORK/ghcr.log" \
          OPENNVR_LOG_FILE=/dev/null ./start.sh --main "$@" 2>&1 </dev/null)
    rc=$?
}

# ── 1. Not on GHCR yet: nothing changes ───────────────────
start_test "an unpublished sha-<7> stops it before the checkout moves"
new_site
FAKE_GHCR_STATUS=404 run_main
head=$(git -C "$WORK/site" rev-parse HEAD)
if [ "$rc" -ne 0 ] && [ "$head" = "$(git -C "$WORK/site" rev-parse v0.1.13)" ] \
   && grep -q "core:$MAIN_TAG is not published yet" <<<"$out" && [ ! -f "$WORK/site/.env" ]; then pass
else fail "rc=$rc head=$head out: $out"; fi
export FAKE_GHCR_STATUS=200

# ── 2. The normal path ────────────────────────────────────
start_test "a folder behind main is checked out at origin/main"
new_site
run_main
head=$(git -C "$WORK/site" rev-parse HEAD)
branch=$(git -C "$WORK/site" symbolic-ref -q --short HEAD || echo detached)
if [ "$rc" -eq 0 ] && [ "$head" = "$MAIN_HEAD" ] && [ "$branch" = main ]; then pass
else fail "rc=$rc head=$head branch=$branch out: $out"; fi

start_test "main's own start.sh hands the installer CORE_TAG=sha-<7> of that commit"
if grep -q "INSTALLER CORE_TAG=$MAIN_TAG HEAD=$MAIN_HEAD" <<<"$out"; then pass
else fail "out: $out"; fi

start_test "both core and detect-pipeline were looked up under that tag"
if grep -q "open-nvr/core/manifests/$MAIN_TAG" "$WORK/ghcr.log" \
   && grep -q "open-nvr/detect-pipeline/manifests/$MAIN_TAG" "$WORK/ghcr.log"; then pass
else fail "lookups: $(cat "$WORK/ghcr.log")"; fi

start_test "a folder already at main goes straight to the installer"
run_main
if [ "$rc" -eq 0 ] && grep -q "INSTALLER CORE_TAG=$MAIN_TAG" <<<"$out" \
   && ! grep -q "Checked out main" <<<"$out"; then pass
else fail "rc=$rc out: $out"; fi

# ── 3. Refusals ───────────────────────────────────────────
start_test "a folder already set up (.env) is pointed at update --ref"
new_site
echo "CORE_TAG=0.1.13" > "$WORK/site/.env"
run_main
if [ "$rc" -ne 0 ] && grep -q "update --ref main --unsigned" <<<"$out" \
   && [ "$(git -C "$WORK/site" rev-parse HEAD)" = "$(git -C "$WORK/site" rev-parse v0.1.13)" ]; then pass
else fail "rc=$rc out: $out"; fi

start_test "changed tracked files are listed and left alone"
new_site
echo "# mine" >> "$WORK/site/.env.example"
run_main
if [ "$rc" -ne 0 ] && grep -q ".env.example" <<<"$out" && grep -q "# mine" "$WORK/site/.env.example"; then pass
else fail "rc=$rc out: $out"; fi

start_test "a local main with commits origin's lacks is not reset"
new_site
git -C "$WORK/site" checkout -q main
echo "# local work" >> "$WORK/site/.env.example"
git -C "$WORK/site" commit -qam "local work"
local_main=$(git -C "$WORK/site" rev-parse main)
git -C "$WORK/site" checkout -q --detach v0.1.13
run_main
if [ "$rc" -ne 0 ] && grep -q "local branch main has commits" <<<"$out" \
   && [ "$(git -C "$WORK/site" rev-parse main)" = "$local_main" ]; then pass
else fail "rc=$rc out: $out"; fi

start_test "--main takes no other arguments"
new_site
run_main up
if [ "$rc" -ne 0 ] && grep -q -- "--main goes alone" <<<"$out"; then pass
else fail "rc=$rc out: $out"; fi

# ── 4. The installer's side ───────────────────────────────
# The real prepare_environment, with the questions it asks stubbed out.
installer_env() {   # $1: OPENNVR_INSTALL_CORE_TAG ("" = unset); $2: .env before (or "")
    rm -rf "$WORK/inst"; mkdir -p "$WORK/inst"
    printf 'CORE_TAG=0.1.13\nADAPTER_TAG=0.1.13\n' > "$WORK/inst/.env.example"
    [ -n "$2" ] && printf '%s\n' "$2" > "$WORK/inst/.env"
    (
        cd "$WORK/inst" || exit 1
        PROJECT_ROOT="$WORK/inst"
        ok() { :; }; warn() { :; }; die() { echo "die: $*"; exit 1; }
        ensure_secret_value() { :; }; report_secrets() { :; }; ensure_plain_value() { :; }
        configure_admin_account() { :; }; configure_value() { :; }; detect_timezone() { echo UTC; }
        configure_install_count() { :; }
        random_password() { echo x; }; random_hex() { echo x; }; random_fernet() { echo x; }
        DEFAULT_RECORDINGS="$WORK/inst/recordings"
        eval "$(awk '/^env_get\(\)/,/^}/' "$REPO_ROOT/scripts/install.sh")"
        eval "$(awk '/^env_set\(\)/,/^}/' "$REPO_ROOT/scripts/install.sh")"
        eval "$(awk '/^prepare_environment\(\)/,/^}/' "$REPO_ROOT/scripts/install.sh")"
        if [ -n "$1" ]; then export OPENNVR_INSTALL_CORE_TAG="$1"; else unset OPENNVR_INSTALL_CORE_TAG; fi
        prepare_environment >/dev/null
        grep -E '^(CORE_TAG|ADAPTER_TAG)=' .env | tr '\n' ' '
    )
}

start_test "the installer writes sha-<7> into the .env it creates; adapters keep the release"
got=$(installer_env sha-1a2b3c4 "")
if [ "$got" = "CORE_TAG=sha-1a2b3c4 ADAPTER_TAG=0.1.13 " ]; then pass; else fail "got: $got"; fi

start_test "without --main the release pin stays"
got=$(installer_env "" "")
if [ "$got" = "CORE_TAG=0.1.13 ADAPTER_TAG=0.1.13 " ]; then pass; else fail "got: $got"; fi

start_test "a tag that is not sha-<7 hex> is ignored"
got=$(installer_env 'main;touch pwned' "")
if [ "$got" = "CORE_TAG=0.1.13 ADAPTER_TAG=0.1.13 " ] && [ ! -e "$WORK/inst/pwned" ]; then pass; else fail "got: $got"; fi

start_test "an existing .env is never re-pinned"
got=$(installer_env sha-1a2b3c4 "CORE_TAG=0.1.12")
if [ "$got" = "CORE_TAG=0.1.12 " ]; then pass; else fail "got: $got"; fi

echo ""
echo "  $TESTS_RUN run, $TESTS_FAILED failed"
[ "$TESTS_FAILED" -eq 0 ]
