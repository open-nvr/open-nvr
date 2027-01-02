#!/bin/bash
set -e

# Fix permissions on mounted volumes (run as root)
# The shared_frames volume may be mounted with root ownership
# We need to ensure opennvr user can write to it
if [ -d "/app/AI-adapters/AIAdapters/frames" ]; then
    echo "Fixing permissions on frames directory..."
    chown -R opennvr:opennvr /app/AI-adapters/AIAdapters/frames 2>/dev/null || true
fi

# The opennvr_jwt_keys volume may be mounted with root ownership on first
# use — the backend (running as opennvr) must be able to write the
# MediaMTX signing keypair there.
if [ -d "/app/keys" ]; then
    chown -R opennvr:opennvr /app/keys 2>/dev/null || true
fi

# KAI-C adapter-registration state volume (#371) — first mount is
# root-owned; KAI-C (running as opennvr under supervisord) must be able
# to write its receipts file there or persistence silently degrades to
# the old restart-amnesia behaviour (it WARNs, but still).
if [ -d "/app/kai-c-state" ]; then
    chown -R opennvr:opennvr /app/kai-c-state 2>/dev/null || true
fi

# Where core leaves update requests for the host's updater
# (services/update_status.py). Only this folder: the updater's own state
# is mounted read-only and stays the host user's.
if [ -d "/app/update-requests" ]; then
    chown opennvr:opennvr /app/update-requests 2>/dev/null || true
fi

# KAI-C's audit log (kai_c/audit.py) defaults to
# /var/log/opennvr/kai-c-audit.jsonl and creates the directory on first
# write — which, as the opennvr user under a root-owned /var/log, it
# cannot. Every registration, inference and refusal was then logged as
# "audit-log write failed: Permission denied" and dropped: the audit
# trail the product is sold on was empty on a stock image. Root creates
# it here, before gosu hands off.
mkdir -p /var/log/opennvr 2>/dev/null || true
chown opennvr:opennvr /var/log/opennvr 2>/dev/null || true

# Apps-bus users file (opennvr_nats_auth volume, shared with nats-apps).
# nats-apps runs as root and creates the directory root:root 755 when it
# seeds users.conf, so core (uid opennvr) could never replace the seed
# with the real per-app users: every app's own NATS user stayed unknown
# to the bus and it refused them all ("authentication error - User
# <app>"). Core writes atomically (tempfile + rename in this directory),
# so it needs to own the directory, not just the file.
if [ -d "/var/lib/opennvr/nats" ]; then
    chown -R opennvr:opennvr /var/lib/opennvr/nats 2>/dev/null || true
fi

# Plugin bootstrap tokens (services/pro_features.py): core writes one per
# plugin, /app/plugin-keys/<app id>/token, at startup. On Linux, when the
# host folder ./data/plugin-keys does not exist yet, Docker creates it for
# the bind mount as root:root 755, so core (uid opennvr) could not write a
# token and the plugin, which needs one to register the first time, never
# registered: its page stayed "Not installed" with the container running.
if [ -d "/app/plugin-keys" ]; then
    chown -R opennvr:opennvr /app/plugin-keys 2>/dev/null || true
fi

# Recordings tree: MediaMTX used to run as root, so segment dirs it created
# under the shared mount were root-owned — unlinkable by the backend
# (uid 1000), which broke retention aging and the camera hard-delete purge
# (#243). MediaMTX now runs as uid 1000 too (docker-compose user:), so new
# files are fine; this migrates whatever an older stack left behind. Scoped
# to files NOT already owned by opennvr, so on a healthy tree it is a
# metadata-only scan, not a full re-chown.
#
# It must never hold up boot, and it used to. On a mount where ownership
# does not stick (NFS with root_squash, SMB/CIFS, NTFS through Docker
# Desktop, exFAT), every file stays "not opennvr" forever, so every start
# walked and re-chowned the whole archive before supervisord ran. Core sat
# on this line until its healthcheck marked it unhealthy, and a big
# archive on a slow disk does the same even when chown works. So: probe
# once, skip the walk where chown cannot work, and otherwise walk in the
# background.
if [ -d "/app/recordings" ]; then
    _probe="/app/recordings/.opennvr-chown-probe.$$"
    if touch "$_probe" 2>/dev/null \
        && chown opennvr:opennvr "$_probe" 2>/dev/null \
        && [ "$(stat -c %U "$_probe" 2>/dev/null)" = "opennvr" ]; then
        rm -f "$_probe"
        # The folder itself, now: the write check below runs while the walk
        # is still going, and on a folder Docker created as root it raced
        # the walk and reported "not writable" about one start in twelve.
        chown opennvr:opennvr /app/recordings 2>/dev/null || true
        echo "Fixing ownership of non-opennvr files in recordings tree (in the background)..."
        (
            find /app/recordings ! -user opennvr -exec chown opennvr:opennvr {} + 2>/dev/null || true
            echo "Recordings tree ownership fix finished."
        ) &
    else
        rm -f "$_probe" 2>/dev/null || true
        echo "Recordings mount does not keep file ownership; skipping the ownership fix."
    fi
fi

# Can the recorder write there at all? MediaMTX and core both run as this
# uid. On a NAS share that does not let it write (an NFS export whose
# squash/mapping leaves uid 1000 without rights, #1444) every segment
# failed one by one with nothing saying why. Say it once, here, where
# `docker logs` shows it. Checked as the opennvr user, not as root: root
# writing fine is exactly what hid this. Never stops the start: live view
# and everything else still work.
recordings_writable_check() {
    [ -d "/app/recordings" ] || return 0
    _wprobe="/app/recordings/.opennvr-write-probe.$$"
    if gosu opennvr sh -c 'touch "$1" && rm -f "$1"' sh "$_wprobe" 2>/dev/null; then
        return 0
    fi
    rm -f "$_wprobe" 2>/dev/null || true
    _uid="$(id -u opennvr 2>/dev/null || echo 1000)"
    echo "ERROR: the recordings folder is not writable by uid ${_uid}, the user OpenNVR and its recorder run as." >&2
    echo "ERROR: nothing can be recorded until it is. RECORDINGS_PATH in .env names the folder on the host." >&2
    echo "ERROR:   On a local disk:  sudo chown -R ${_uid}:${_uid} <RECORDINGS_PATH>" >&2
    echo "ERROR:   On a NAS (NFS):   the share must let uid ${_uid} write; see DOCKER_QUICKSTART.md, \"Recordings on a NAS (NFS)\"." >&2
    return 0
}
recordings_writable_check

# ──────────────────────────────────────────────────────────────────────
# ISSUE-29: Surface the first-time setup token banner to docker logs.
# ──────────────────────────────────────────────────────────────────────
# Supervisord redirects the backend's stdout to a log file
# (/app/logs/opennvr-backend.log) — see supervisord.conf
# [program:opennvr-backend] stdout_logfile. As a result, print()
# output from server/services/first_time_setup_service.py:maybe_arm()
# never reaches the container's stdout (PID 1), which is what
# `docker compose logs opennvr-core` reads.
#
# start.sh's print_first_time_setup_token() greps docker logs for
# the banner. Without this forwarder the banner IS minted correctly
# in the DB-pending-admin case but is invisible to the operator —
# start.sh prints "First-time setup is already complete" even when
# the token is sitting unread in the backend log file.
#
# The background tail follows the backend log from EOF and, on every
# line matching the banner header, prints it plus the next 6 lines to
# stdout. This matches start.sh's grep contract:
#     grep -A 6 "first-time setup token" | tail -7
# so what surfaces here is exactly the 7-line block start.sh expects
# to read and forward to the operator's terminal.
(
    mkdir -p /app/logs
    touch /app/logs/opennvr-backend.log
    chown opennvr:opennvr /app/logs/opennvr-backend.log
    tail -n 0 -F /app/logs/opennvr-backend.log \
      | grep --line-buffered -A 6 "first-time setup token"
) &

# ──────────────────────────────────────────────────────────────────────
# #547: Surface startup failures to docker logs.
# ──────────────────────────────────────────────────────────────────────
# The forwarder above solves ONE line of output. Everything else a
# process writes to stderr — including the traceback that kills it —
# lands in a file inside the container and reaches nobody.
#
# That is not hypothetical. In #547 the backend died at import on every
# install: `docker logs opennvr_core` showed only supervisord restarting
# it in a loop, the container reported "Started", and the published port
# still accepted TCP because Docker binds it whether or not anything is
# listening. The actual ValidationError sat in
# /app/logs/opennvr-backend-error.log, which an operator has to already
# know about to look in. The reporter found it; most would have filed
# "doesn't work" or walked away.
#
# The project had noticed twice and worked around it twice rather than
# fixing it — tests/e2e/harness/evidence.py collects these files
# specially because "grepping core's Docker output returns nothing,
# every time", and tests/host-hardening/ carries the banner forwarder
# above. Two workarounds for one missing pipe.
#
# Volume is not a concern, which is worth stating because it is the
# obvious objection. uvicorn's LOGGING_CONFIG sends the ACCESS logger to
# stdout and only the default logger — startup, warnings, tracebacks —
# to stderr. So this carries the lines an operator needs and not one
# line per HTTP request.
#
# The files stay exactly as they were: this tees, it does not move.
# evidence.py still collects them, supervisord still rotates them.
for _log in /app/logs/opennvr-backend-error.log /app/logs/kai-c-error.log; do
    _tag="$(basename "$_log" -error.log)"
    (
        mkdir -p /app/logs
        touch "$_log"
        chown opennvr:opennvr "$_log"
        tail -n 0 -F "$_log" | sed -u "s|^|[$_tag] |"
    ) &
done

# Switch to opennvr user and run supervisord
exec gosu opennvr /usr/bin/supervisord -c /etc/supervisor/conf.d/supervisord.conf

