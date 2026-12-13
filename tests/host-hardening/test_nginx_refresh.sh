#!/usr/bin/env bash
# Regression tests for refresh_nginx_config in start.sh (and its wiring in
# start.ps1). nginx copies its site config in when the container starts
# (nginx/15-opennvr-layout.sh); `compose up` leaves a running nginx alone
# when its image and mounts are unchanged, so an update's new
# nginx/opennvr.conf was never loaded. After every up, start.sh renders the
# config again inside the running container and reloads nginx.
#
#   1. with a stub docker: which docker calls are made, and when none are
#   2. the wiring: every `up -d` in start.sh and start.ps1 is followed by it
#   3. with Docker: a running nginx serves a route added to its config
#      only after the refresh (skipped without Docker)
set -u

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
START_SH="${REPO_ROOT}/start.sh"
START_PS1="${REPO_ROOT}/start.ps1"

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
CONTAINER=""
cleanup() {
    [ -n "$CONTAINER" ] && command docker rm -f "$CONTAINER" >/dev/null 2>&1
    rm -rf "$WORK"
}
trap cleanup EXIT

awk '/^refresh_nginx_config\(\) \{/{p=1} p{print} p && /^}/{exit}' "$START_SH" > "$WORK/fn.sh"
YELLOW=""; GRAY=""; NC=""
# shellcheck disable=SC1091
. "$WORK/fn.sh"

echo "Running nginx refresh tests"
echo ""

# ── 1. stub docker ──
# STUB_CID: what `compose ps -q nginx` prints; STUB_RUNNING: inspect's
# answer; STUB_FAIL: the exec sub-command that fails ("-t" or "-s").
docker() {
    echo "$*" >> "$WORK/calls.log"
    case "$1" in
        compose) [ -n "${STUB_CID:-}" ] && echo "$STUB_CID"; return 0 ;;
        inspect) echo "${STUB_RUNNING:-true}"; return 0 ;;
        exec)
            case "$*" in
                *"nginx ${STUB_FAIL:-none}"*) return 1 ;;
            esac
            return 0 ;;
    esac
    return 1
}
calls() { : > "$WORK/calls.log"; "$@"; }
execs() { grep '^exec ' "$WORK/calls.log" | sed 's/^exec [^ ]* //'; }

start_test "found function refresh_nginx_config in start.sh"
if grep -q '^refresh_nginx_config() {' "$WORK/fn.sh"; then pass; else fail "not found"; fi

start_test "no nginx container: nothing is run in one"
STUB_CID="" calls refresh_nginx_config "-f docker-compose.yml"; rc=$?
if [ "$rc" = 0 ] && [ -z "$(execs)" ]; then pass; else fail "rc=$rc, execs: $(execs)"; fi

start_test "a stopped nginx container is left alone"
STUB_CID=abc STUB_RUNNING=false calls refresh_nginx_config "-f docker-compose.yml"; rc=$?
if [ "$rc" = 0 ] && [ -z "$(execs)" ]; then pass; else fail "rc=$rc, execs: $(execs)"; fi

start_test "running nginx: layout re-rendered, then nginx -t, then reload, in order"
STUB_CID=abc calls refresh_nginx_config "-f docker-compose.yml"; rc=$?
want=$'sh /opt/opennvr-nginx/15-opennvr-layout.sh\nnginx -t\nnginx -s reload'
if [ "$rc" = 0 ] && [ "$(execs)" = "$want" ]; then pass; else fail "rc=$rc, execs: $(execs)"; fi

start_test "the compose project's own nginx is the one asked for"
if grep -q '^compose -f docker-compose.yml -p site ps -q nginx$' <(STUB_CID=abc calls refresh_nginx_config "-f docker-compose.yml -p site"; cat "$WORK/calls.log"); then pass
else fail "$(cat "$WORK/calls.log")"; fi

start_test "nginx -t fails: no reload, a warning, and the start goes on (rc 0)"
err=$(STUB_CID=abc STUB_FAIL=-t calls refresh_nginx_config "-f docker-compose.yml" 2>&1 >/dev/null); rc=$?
if [ "$rc" = 0 ] && ! execs | grep -q 'reload' && grep -q 'did not take the new config' <<<"$err"; then pass
else fail "rc=$rc, execs: $(execs), stderr: $err"; fi

start_test "reload fails: a warning, rc 0"
err=$(STUB_CID=abc STUB_FAIL=-s calls refresh_nginx_config "-f docker-compose.yml" 2>&1 >/dev/null); rc=$?
if [ "$rc" = 0 ] && grep -q 'did not take the new config' <<<"$err"; then pass; else fail "rc=$rc, stderr: $err"; fi
unset -f docker

# ── 2. wiring ──
start_test "run_up and run_build refresh nginx right after the post-up network repair"
n=$(grep -A1 -E '^\s*ensure_compose_networks "\$ARGS"$' "$START_SH" | grep -cE '^\s*refresh_nginx_config "\$ARGS"$')
if [ "$n" = 2 ]; then pass; else fail "found $n of 2"; fi

start_test "start.ps1: Invoke-Up and Invoke-Build call Update-NginxConfig after up -d"
n=0
for fn in Invoke-Up Invoke-Build; do
    body=$(tr -d '\r' < "$START_PS1" | awk -v f="$fn" '$0 ~ "^function "f" \\{" {p=1} p {print} p && /^}/ {exit}')
    up=$(grep -n 'up -d' <<<"$body" | head -1 | cut -d: -f1)
    ref=$(grep -n 'Update-NginxConfig -ComposeArgs \$ca' <<<"$body" | head -1 | cut -d: -f1)
    [ -n "$up" ] && [ -n "$ref" ] && [ "$ref" -gt "$up" ] && n=$((n + 1))
done
if [ "$n" = 2 ] && tr -d '\r' < "$START_PS1" | grep -q '^function Update-NginxConfig(\[string\[\]\]\$ComposeArgs) {'; then pass
else fail "found $n of 2 calls (or no Update-NginxConfig function)"; fi

# ── 3. a real nginx ──
if ! command -v docker >/dev/null 2>&1 || ! command docker info >/dev/null 2>&1; then
    echo ""
    echo "  (docker not available: skipping the live nginx test)"
    echo "Ran $TESTS_RUN, failed $TESTS_FAILED"
    [ "$TESTS_FAILED" -eq 0 ]
    exit $?
fi

IMAGE=$(awk '/^  nginx:/{f=1} f && /image:/{print $2; exit}' "$REPO_ROOT/docker-compose.yml")
[ -n "$IMAGE" ] || IMAGE=nginx:1.27-alpine
host_path() { if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s' "$1"; fi; }

mkdir -p "$WORK/site" "$WORK/certs"
cp -R "$REPO_ROOT"/nginx/. "$WORK/site/"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=refresh-test \
    -keyout "$WORK/certs/server.key" -out "$WORK/certs/server.crt" >/dev/null 2>&1 \
    || { echo "✗ openssl could not make a test cert" >&2; exit 2; }
chmod -R a+rX "$WORK"

# The production entrypoint, as docker-compose.yml runs it.
CONTAINER="opennvr-nginx-refresh-test-$$"
MSYS_NO_PATHCONV=1 command docker run -d --name "$CONTAINER" \
    -v "$(host_path "$WORK/site"):/opt/opennvr-nginx:ro" \
    -v "$(host_path "$WORK/certs"):/etc/nginx/certs:ro" \
    --entrypoint /bin/sh "$IMAGE" \
    -c '/bin/sh /opt/opennvr-nginx/15-opennvr-layout.sh; exec /docker-entrypoint.sh nginx -g "daemon off;"' >/dev/null
status() {
    command docker exec "$CONTAINER" sh -c \
        "printf 'GET $1 HTTP/1.0\r\nHost: t\r\n\r\n' | nc -w 3 127.0.0.1 80 | head -n 1" 2>/dev/null | tr -d '\r'
}
for _ in $(seq 1 30); do status / | grep -q HTTP && break; sleep 1; done

start_test "nginx is up with the release's config (a new route is not served yet)"
before=$(status /refresh-marker)
if grep -q ' 301 ' <<<"$before"; then pass; else fail "GET /refresh-marker: '$before'"; fi

# "The update": the checkout's nginx config gains a route on port 80.
awk '{print} /^    server_name _;$/ && !done {print "    location = /refresh-marker { return 204; }"; done=1}' \
    "$REPO_ROOT/nginx/opennvr.conf" > "$WORK/site/opennvr.conf"

start_test "a restart-free up: the running nginx still serves the old config"
if grep -q ' 301 ' <<<"$(status /refresh-marker)"; then pass; else fail "the new config was live before the refresh"; fi

docker() {
    if [ "$1" = compose ]; then echo "$CONTAINER"; return 0; fi
    MSYS_NO_PATHCONV=1 command docker "$@"
}
refresh_nginx_config "-f docker-compose.yml" 2>"$WORK/refresh.err"
unset -f docker

start_test "after refresh_nginx_config the new route is served, same container"
# `nginx -s reload` only signals the master; new workers take over a moment
# later, so ask for a few seconds before calling it a failure.
for _ in $(seq 1 20); do
    after=$(status /refresh-marker)
    grep -q ' 204 ' <<<"$after" && break
    sleep 0.5
done
if grep -q ' 204 ' <<<"$after" && [ ! -s "$WORK/refresh.err" ]; then pass
else fail "GET /refresh-marker: '$after'; stderr: $(cat "$WORK/refresh.err")"; fi

start_test "the edge still refuses /api/v1/internal/ after the refresh (https, through the stream layer)"
code=$(command docker exec "$CONTAINER" sh -c \
    "wget -q -S --no-check-certificate -O /dev/null https://127.0.0.1/api/v1/internal/x 2>&1 | grep -m1 'HTTP/' ; true" | tr -d '\r')
if grep -q ' 404' <<<"$code"; then pass
elif [ -z "$code" ]; then echo "SKIP (no https client in the image)"; TESTS_RUN=$((TESTS_RUN - 1))
else fail "GET /api/v1/internal/x: '$code'"; fi

start_test "a broken config: the running nginx keeps serving, the start goes on"
echo "this is not nginx;" >> "$WORK/site/opennvr.conf"
docker() {
    if [ "$1" = compose ]; then echo "$CONTAINER"; return 0; fi
    MSYS_NO_PATHCONV=1 command docker "$@"
}
refresh_nginx_config "-f docker-compose.yml" >/dev/null 2>&1; rc=$?
unset -f docker
if [ "$rc" = 0 ] && grep -q ' 204 ' <<<"$(status /refresh-marker)"; then pass
else fail "rc=$rc, GET /refresh-marker: '$(status /refresh-marker)'"; fi

echo ""
echo "Ran $TESTS_RUN, failed $TESTS_FAILED"
[ "$TESTS_FAILED" -eq 0 ]
