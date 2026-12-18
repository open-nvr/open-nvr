# shellcheck shell=bash
# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# The host side of the OpenNVR updater: `./start.sh update`.
# (docs/design/auto-update-implementation-plan.md; the decisions live in
# server/updater, run inside a core image; this file only does what must
# happen on the host: git, docker pull/load/tag, backups, compose up.)
#
# Sourced by start.sh, which provides compose_args, run_up, get_env_var,
# write_env_var and the colours. start.sh runs with `set -e`; every step
# here that can fail is checked explicitly, so a failure after the switch
# always reaches the rollback instead of ending the script half-way.
#
#   ./start.sh update                 check, show the plan, ask, apply
#   ./start.sh update --to 0.1.9      a specific release instead of the latest
#   ./start.sh update --bundle F.tar  an offline bundle (air-gapped sites)
#   ./start.sh update --dry-run       check and show the plan only
#   ./start.sh update --yes           do not ask (for the scheduled runner)
#   ./start.sh update --adopt         take over a site not on a known release
#   ./start.sh update --accept-manual the release's manual steps are done
#   ./start.sh update --restore DIR   put a backup back (the escape hatch)
#   ./start.sh update --ref REF --unsigned
#                                     a branch or commit, for test sites only:
#                                     no signed manifest, see "a branch or
#                                     commit" below (with --dry-run, --yes)
#   ./start.sh update --from-queue    one tick of the runner (the timer runs it)
#   ./start.sh update --list-images   this site's images (for make-offline-bundle.py)
#   ./start.sh update --apps [--app ID [--yes]]   app releases from the registry
#                                     (see "apps from the registry" below)
#   ./start.sh auto-update enable|disable|status   that timer (asks for sudo
#                                     on Linux; `up` installs it unless
#                                     UPDATE_RUNNER=off in .env)
#
# Files: data/updates/ (plan, state, the installed and candidate manifests)
# and backups/<time>-<version>/ (database dump, two volumes, .env); both
# are git-ignored and private to this user.

UPD_DIR="data/updates"
UPD_BACKUPS="backups"
UPD_KEEP_BACKUPS="${OPENNVR_UPDATE_KEEP_BACKUPS:-3}"
# Small volumes whose contents are not in the database (plan F10).
UPD_VOLUMES="opennvr_jwt_keys opennvr_kai_c_state"

upd_say()  { echo -e "  $*"; }
upd_ok()   { echo -e "  ${GREEN}✓${NC} $*"; }
upd_warn() { echo -e "  ${YELLOW}!${NC} $*"; }
upd_fail() { echo -e "  ${RED}✗ $*${NC}" >&2; }

# KEY=value files written by the updater (values are plain tokens).
upd_kv() { grep -E "^$2=" "$1" 2>/dev/null | head -1 | cut -d= -f2-; }

upd_state() {
    # Append KEY=value lines to state.env (the last one wins when read).
    local kv
    for kv in "$@"; do echo "$kv" >> "$UPD_DIR/state.env"; done
}

# A run is over: its last step, and one line in history.log for the app.
upd_end() {
    local finished
    finished=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    upd_state "STEP=$1" "FINISHED=$finished"
    echo "$finished $(upd_kv "$UPD_DIR/state.env" FROM) $(upd_kv "$UPD_DIR/state.env" TO) $1" >> "$UPD_DIR/history.log"
}

# A service's running container, found through compose rather than by its
# container_name, so a stack started under another project name works too.
upd_cid() {
    # shellcheck disable=SC2086
    docker compose $ARGS ps -q "$1" 2>/dev/null | head -1
}

upd_project() {
    local p
    p=$(docker inspect "$(upd_cid opennvr-core)" --format '{{index .Config.Labels "com.docker.compose.project"}}' 2>/dev/null || true)
    [ -n "$p" ] || p="${COMPOSE_PROJECT_NAME:-$(basename "$PWD" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9_-')}"
    echo "$p"
}

# Run the updater in a core image. CORE_TAG in the environment wins over
# .env for compose's interpolation, so `upd_run 0.1.9 …` uses that image.
upd_run() {
    local tag="$1"; shift
    local user=()
    [ "$(uname -s)" = "Linux" ] && user=(--user "$(id -u):$(id -g)")
    local env_prefix=()
    [ -n "$tag" ] && env_prefix=(env "CORE_TAG=$tag")
    # A mirror (UPDATE_SOURCE_URL in .env), and extra trusted keys for
    # testing the whole flow with a release you signed yourself
    # (OPENNVR_UPDATE_EXTRA_KEYS=<keys.json> in the shell running this).
    local pass=() src
    # The shell's UPDATE_SOURCE_URL wins over the one in .env.
    src="${UPDATE_SOURCE_URL:-$(get_env_var UPDATE_SOURCE_URL)}"
    [ -n "$src" ] && pass+=(-e "UPDATE_SOURCE_URL=$src")
    if [ -n "${OPENNVR_UPDATE_EXTRA_KEYS:-}" ] && [ -f "$OPENNVR_UPDATE_EXTRA_KEYS" ]; then
        cp "$OPENNVR_UPDATE_EXTRA_KEYS" "$UPD_DIR/extra-keys.json"
        pass+=(-e "OPENNVR_UPDATE_EXTRA_KEYS=/work/extra-keys.json")
    fi
    # shellcheck disable=SC2086  # $ARGS is a word list by design (compose_args)
    COMPOSE_IGNORE_ORPHANS=True "${env_prefix[@]}" docker compose --progress quiet $ARGS run --rm --no-deps -T "${user[@]}" "${pass[@]}" \
        -v "$PWD:/repo:ro" -v "$PWD/$UPD_DIR:/work" \
        --entrypoint python opennvr-core -m updater "$@"
}

upd_running_images() {
    local ids
    ids=$(docker ps -q --filter "label=com.docker.compose.project=$PROJECT")
    [ -n "$ids" ] || return 0
    # shellcheck disable=SC2086
    docker inspect --format '{{.Name}} {{.Image}} {{.Config.Image}}' $ids
}

upd_dir_unwritable() {
    local owner me
    owner=$(stat -c %U "$UPD_DIR" 2>/dev/null || echo "another user")
    me=$(id -un)
    upd_fail "$UPD_DIR belongs to $owner, so $me cannot write the update lock and state there."
    echo "    Give the folder back to $me, then run the update again:" >&2
    echo "      sudo chown -R $me:$(id -gn) $UPD_DIR" >&2
}

upd_lock() {
    mkdir -p "$UPD_DIR"
    # Readable by core (mounted read-only into it for the app); it holds
    # manifests, plans and run state, no secrets: the backups are elsewhere.
    chmod 755 "$UPD_DIR" 2>/dev/null || true
    # A folder this user cannot write (Docker makes a missing bind-mount
    # source as root, e.g. after a bare `docker compose up`) made the lock
    # below fail, and that was taken for a stale lock: "Taking over a stale
    # update lock", then "data/updates/.lock/pid: No such file or directory".
    if [ ! -w "$UPD_DIR" ]; then
        upd_dir_unwritable
        exit 1
    fi
    if ! mkdir "$UPD_DIR/.lock" 2>/dev/null; then
        if [ ! -d "$UPD_DIR/.lock" ]; then
            upd_fail "Could not create the update lock $UPD_DIR/.lock."
            exit 1
        fi
        local pid
        pid=$(cat "$UPD_DIR/.lock/pid" 2>/dev/null || true)
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            upd_fail "Another update is running (pid $pid)."
            exit 1
        fi
        upd_warn "Taking over a stale update lock."
        # A lock left by another user (an update run with sudo) cannot be
        # written into either.
        if [ ! -w "$UPD_DIR/.lock" ]; then
            upd_fail "The stale lock $UPD_DIR/.lock belongs to $(stat -c %U "$UPD_DIR/.lock" 2>/dev/null || echo 'another user'). Remove it, then run the update again:"
            echo "      sudo rm -rf $UPD_DIR/.lock" >&2
            exit 1
        fi
    fi
    echo $$ > "$UPD_DIR/.lock/pid"
    trap 'rm -rf "$UPD_DIR/.lock"' EXIT
}

# ── backups ──────────────────────────────────────────────────────────

upd_backup() {
    local dir="$1"
    mkdir -p "$dir" && chmod 700 "$dir" || return 1
    upd_say "Backing up the database ..."
    local db
    db=$(upd_cid db)
    [ -n "$db" ] || { upd_fail "the database container is not running"; return 1; }
    # Dumped inside the container and copied out: never through a pipe
    # that might re-encode a binary archive.
    docker exec "$db" sh -c 'pg_dump -U "$POSTGRES_USER" -Fc -d "$POSTGRES_DB" -f /tmp/opennvr-update.dump' || return 1
    docker cp "$db:/tmp/opennvr-update.dump" "$dir/db.dump" >/dev/null || return 1
    docker exec "$db" rm -f /tmp/opennvr-update.dump || true
    [ "$(head -c 5 "$dir/db.dump")" = "PGDMP" ] || { upd_fail "the database dump is not a valid archive"; return 1; }
    local v name image
    image=$(docker inspect "$(upd_cid opennvr-core)" --format '{{.Config.Image}}' 2>/dev/null) || return 1
    for v in $UPD_VOLUMES; do
        name=$(docker volume ls -q --filter "label=com.docker.compose.project=$PROJECT" --filter "label=com.docker.compose.volume=$v")
        [ -n "$name" ] || continue
        docker run --rm -v "$name:/v:ro" -v "$PWD/$dir:/b" --entrypoint tar "$image" czf "/b/$v.tgz" -C /v . || return 1
    done
    cp .env "$dir/env" || return 1
    chmod 600 "$dir"/* 2>/dev/null || true
    upd_ok "Backup in $dir ($(du -sh "$dir" 2>/dev/null | cut -f1))"
}

upd_restore() {
    # Put a backup back: the database (schema dropped first, so tables a
    # newer release added do not linger), the volumes and .env.
    local dir="$1" image="$2"
    [ -f "$dir/db.dump" ] || { upd_fail "$dir has no db.dump"; return 1; }
    upd_say "Restoring the database from $dir ..."
    # shellcheck disable=SC2086
    docker compose $ARGS stop opennvr-core >/dev/null 2>&1 || true
    local db
    db=$(upd_cid db)
    [ -n "$db" ] || { upd_fail "the database container is not running"; return 1; }
    docker cp "$dir/db.dump" "$db:/tmp/opennvr-restore.dump" >/dev/null || return 1
    docker exec "$db" sh -c '
        set -e
        export PGOPTIONS="-c client_min_messages=warning"
        psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -q \
            -c "DROP SCHEMA public CASCADE" -c "CREATE SCHEMA public"
        pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --exit-on-error /tmp/opennvr-restore.dump
        rm -f /tmp/opennvr-restore.dump' || return 1
    local v name
    for v in $UPD_VOLUMES; do
        [ -f "$dir/$v.tgz" ] || continue
        name=$(docker volume ls -q --filter "label=com.docker.compose.project=$PROJECT" --filter "label=com.docker.compose.volume=$v")
        [ -n "$name" ] || continue
        docker run --rm -v "$name:/v" -v "$PWD/$dir:/b:ro" --entrypoint sh "$image" \
            -c "find /v -mindepth 1 -delete && tar xzf /b/$v.tgz -C /v" || return 1
    done
    upd_ok "Database and volumes restored."
}

upd_prune_backups() {
    local keep="$UPD_KEEP_BACKUPS" old
    # Newest first; everything past the newest $keep goes.
    # shellcheck disable=SC2012
    old=$(ls -1dt "$UPD_BACKUPS"/*/ 2>/dev/null | tail -n +"$((keep + 1))")
    [ -n "$old" ] || return 0
    echo "$old" | while read -r d; do rm -rf "$d"; done
}

# ── getting the release onto the host (no downtime yet) ─────────────

upd_fetch_commit() {
    local tag="$1" commit="$2" bundle="$3"
    if [ -z "$tag" ]; then
        # An edge build: an untagged main commit, fetched by its hash, which
        # is the signed manifest's own (so nothing else can stand in for it).
        git fetch -q origin "$commit" || return 1
        git cat-file -e "$commit^{commit}" || return 1
        return 0
    fi
    if [ -n "$bundle" ]; then
        git fetch -q "$bundle/repo.bundle" "refs/tags/$tag:refs/tags/$tag" || return 1
    else
        git fetch -q origin "refs/tags/$tag:refs/tags/$tag" || return 1
    fi
    local got
    got=$(git rev-parse "$tag^{commit}" 2>/dev/null)
    if [ "$got" != "$commit" ]; then
        upd_fail "tag $tag is commit $got, but the signed manifest says $commit"
        return 1
    fi
}

upd_fetch_images() {
    local bundle="$1" ref digest accept repo id
    if [ -n "$bundle" ]; then
        upd_say "Loading the images from the bundle ..."
        docker load -q -i "$bundle/images.tar" >/dev/null || return 1
    fi
    while read -r ref digest accept; do
        [ -n "$ref" ] || continue
        repo="${ref%:*}"
        if [ -z "$bundle" ]; then
            upd_say "Pulling $ref ..."
            docker pull -q "$repo@$digest" >/dev/null || return 1
            docker tag "$repo@$digest" "$ref" || return 1
        fi
        id=$(docker image inspect --format '{{.Id}}' "$ref" 2>/dev/null || true)
        if [ -z "$id" ]; then
            # A delta bundle leaves out what the site should already have.
            upd_fail "$ref is neither in the bundle nor on this host: make a full bundle (no --since)"
            return 1
        fi
        case ",$accept," in
            *",$id,"*) ;;
            *) upd_fail "$ref is $id, not the image the release signed"; return 1 ;;
        esac
    done < "$UPD_DIR/images.txt"
    upd_ok "All release images are here and match the signed manifest."
}

# ── the switch, verification, rollback ───────────────────────────────

upd_up() {
    # start.sh's own `up`, without --remove-orphans (it would remove the
    # containers this site runs from overlays compose was not told about)
    # and rebuilding the images the release builds from its own files --
    # except from a bundle: an air-gapped site cannot build (that needs the
    # internet), and the bundle brings whatever it must use instead.
    # In a subshell: run_up exits on failure, and we must reach the rollback.
    ( KEEP_ORPHANS=1 UP_BUILD="${UPD_BUILD:-1}" run_up ) >"$UPD_DIR/up.log" 2>&1
}

upd_verify() {
    local manifest_dir="$1" cid
    upd_running_images > "$UPD_DIR/running.txt"
    # The release verifies itself, from inside the core container that is
    # running — not a one-off `compose run` container: on Compose 2.24 that
    # one randomly comes up on a single network (docker/compose#11533) and
    # then cannot reach the database, so a healthy rollback was reported as
    # "does not check out" on the Ventuno Q (2026-11-14). The running core
    # was re-attached by start.sh, and it IS the image under test. Core
    # mounts the state folder at /app/update-state. What verify says is
    # kept in verify-<candidate|installed>.log, which the app shows under a
    # failed run: the terminal line is gone by the time anyone asks why it
    # rolled back.
    cid=$(upd_cid opennvr-core)
    if [ -z "$cid" ] || [ "$(docker inspect -f '{{.State.Running}}' "$cid" 2>/dev/null)" != true ]; then
        echo "the core container is not running" > "$UPD_DIR/verify-$manifest_dir.log"
        upd_fail "the core container is not running"
        return 1
    fi
    local pass=()
    [ -f "$UPD_DIR/extra-keys.json" ] && pass+=(-e "OPENNVR_UPDATE_EXTRA_KEYS=/app/update-state/extra-keys.json")
    docker exec "${pass[@]}" "$cid" python -m updater verify --manifest-dir "/app/update-state/$manifest_dir" \
        --running /app/update-state/running.txt \
        --platform "$PLATFORM" --timeout "${OPENNVR_UPDATE_VERIFY_TIMEOUT:-300}" 2>&1 | tee "$UPD_DIR/verify-$manifest_dir.log"
    return "${PIPESTATUS[0]}"
}

upd_rollback() {
    local from_commit backup restore_db mode
    from_commit=$(upd_kv "$UPD_DIR/plan.env" FROM_COMMIT)
    restore_db=$(upd_kv "$UPD_DIR/plan.env" DB_RESTORE_ON_ROLLBACK)
    mode=$(upd_kv "$UPD_DIR/plan.env" ROLLBACK)
    backup=$(upd_kv "$UPD_DIR/state.env" BACKUP)
    upd_state STEP=rolling_back
    if [ "$mode" = "manual" ]; then
        upd_fail "This release changes data outside the database, so it is not rolled back automatically."
        upd_say "The stack is left as it is. Your backup: $backup"
        upd_say "To go back anyway: ./start.sh update --restore $backup"
        upd_end failed
        return 1
    fi
    upd_warn "Rolling back to $(upd_kv "$UPD_DIR/plan.env" FROM_VERSION) ..."
    git checkout -q -B opennvr-release "$from_commit" || { upd_end failed; return 1; }
    cp "$backup/env" .env || { upd_end failed; return 1; }
    ARGS=$(compose_args) || { upd_end failed; return 1; }
    local old_image
    old_image="ghcr.io/open-nvr/core:$(get_env_var CORE_TAG)"
    if [ "$restore_db" = "1" ]; then
        upd_restore "$backup" "$old_image" || { upd_end failed; return 1; }
    fi
    if ! upd_up; then
        upd_end failed
        upd_fail "The old version did not start either. See $UPD_DIR/up.log; backup: $backup"
        return 1
    fi
    # An adopted site never matched the installed manifest (--adopt waived
    # that), so after a rollback it is only required to come up, as it did.
    if [ "$(upd_kv "$UPD_DIR/plan.env" ADOPTED)" != 1 ]         && [ -f "$UPD_DIR/installed/release-manifest.json" ] && ! upd_verify installed; then
        upd_end failed
        upd_fail "Rolled back, but the old version does not check out healthy. Backup: $backup"
        return 1
    fi
    upd_end rolled_back
    upd_warn "Rolled back: the site runs $(upd_kv "$UPD_DIR/plan.env" FROM_VERSION) again, with its data."
    return 0
}

upd_finish() {
    upd_end succeeded
    rm -rf "$UPD_DIR/installed"
    mv "$UPD_DIR/candidate" "$UPD_DIR/installed"
    upd_prune_backups
    upd_ok "OpenNVR $(upd_kv "$UPD_DIR/plan.env" TO_VERSION) is running and healthy."
}

upd_switch_and_verify() {
    upd_state STEP=switching
    local commit
    commit=$(upd_kv "$UPD_DIR/plan.env" GIT_COMMIT)
    if ! git checkout -q -B opennvr-release "$commit"; then
        upd_fail "could not check out the release"
        upd_rollback; return 1
    fi
    local kv
    while IFS= read -r kv; do
        [ -n "$kv" ] && write_env_var "${kv%%=*}" "${kv#*=}"
    done < "$UPD_DIR/pins.env"
    if ! ARGS=$(compose_args); then
        upd_rollback; return 1
    fi
    upd_say "Starting the new version (log: $UPD_DIR/up.log) ..."
    if ! upd_up; then
        upd_fail "compose up failed"
        upd_rollback; return 1
    fi
    upd_state STEP=verifying
    if ! upd_verify candidate; then
        upd_rollback; return 1
    fi
    upd_finish
}

# ── apps from the registry ───────────────────────────────────────────
#
# docs/design/app-updates-from-registry.md. An app whose catalog entry says
# `updates: registry` is released by a tag in its own repository, with no
# change here. updater/apps.py finds newer releases (apps-check); the host
# checks each one's signature with cosign (apps-verified); updater/policy.py
# says when one is due (apps-due). Then one app at a time: pull (no
# downtime yet), stop it, back up its writable volumes, pin <APP>_IMAGE in
# .env to the digest, start it, wait until it is healthy. When it is not:
# stop it, put the volumes and the old .env value back, start it again, and
# never retry that release by itself (apps-failed.txt).
#
#   ./start.sh update --apps                     check now and list what is available
#   ./start.sh update --apps --app attendly      install its newest release now
#                                               (asks first; --yes does not)

UPD_APPS_BACKUPS="$UPD_BACKUPS/apps"
UPD_APPS_KEEP="${OPENNVR_APP_KEEP_BACKUPS:-2}"  # per app
# The image that checks signatures is itself pinned by digest.
UPD_COSIGN="ghcr.io/sigstore/cosign/cosign:v2.4.1@sha256:b03690aa52bfe94054187142fba24dc54137650682810633901767d8a3e15b31"

upd_apps_state() {
    local kv
    for kv in "$@"; do echo "$kv" >> "$UPD_DIR/apps-state.env"; done
}

upd_apps_step() { grep -E '^STEP=' "$UPD_DIR/apps-state.env" 2>/dev/null | tail -1 | cut -d= -f2; }

upd_apps_end() {
    local finished s="$UPD_DIR/apps-state.env"
    finished=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    upd_apps_state "STEP=$1" "FINISHED=$finished"
    echo "$finished $(upd_kv "$s" APP_ID) $(upd_kv "$s" FROM_VERSION) $(upd_kv "$s" VERSION) $1" >> "$UPD_DIR/apps-history.log"
}

# `<service> <image ref> <version label>` per running container of this
# project. The container's labels include its image's, so the release label
# (org.opencontainers.image.version) is read from what actually runs.
upd_apps_running() {
    local ids
    ids=$(docker ps -q --filter "label=com.docker.compose.project=$PROJECT")
    [ -n "$ids" ] || return 0
    # shellcheck disable=SC2086
    docker inspect --format '{{index .Config.Labels "com.docker.compose.service"}} {{.Config.Image}} {{index .Config.Labels "org.opencontainers.image.version"}}' $ids \
        | sed 's/<no value>//g'
}

# Each app's list of withdrawn releases (<image>:revocations), checked with
# cosign against the signer its catalog entry names, then read at the digest
# cosign checked. A list that does not check out stops that app's updates
# (apps-check reports it); an app that publishes none has nothing withdrawn.
upd_apps_revocations() {
    local id ref identity issuer code err
    upd_run "" apps-revocations-list </dev/null >/dev/null 2>&1 || return 0
    [ -s "$UPD_DIR/apps-revocations.txt" ] || return 0
    while read -r id ref identity issuer; do
        [ -n "$issuer" ] || continue
        code=0
        docker run --rm "$UPD_COSIGN" verify --certificate-oidc-issuer "$issuer" \
            --certificate-identity-regexp "$identity" "$ref" \
            > "$UPD_DIR/apps-rev-$id.json" 2> "$UPD_DIR/apps-rev-$id.err" </dev/null || code=$?
        if [ "$code" = 0 ]; then
            upd_run "" apps-revocations-record --id "$id" --result ok \
                --cosign-output "/work/apps-rev-$id.json" </dev/null >/dev/null 2>&1 || true
        else
            err=$(grep -v '^\s*$' "$UPD_DIR/apps-rev-$id.err" | tail -1 | cut -c1-300 || true)
            upd_warn "$id: its list of withdrawn releases did not check out: $err"
            upd_run "" apps-revocations-record --id "$id" --result failed \
                --message "${err:-cosign exited $code}" </dev/null >/dev/null 2>&1 || true
        fi
    done < "$UPD_DIR/apps-revocations.txt"
}

upd_apps_check() {
    upd_apps_running > "$UPD_DIR/apps-running.txt"
    upd_apps_revocations
    local code=0 now
    upd_run "" apps-check --running /work/apps-running.txt --platform "$PLATFORM" \
        --policy-file /repo/data/update-requests/policy.env </dev/null > "$UPD_DIR/apps-check.log" 2>&1 || code=$?
    now=$(date +%s)
    printf 'CHECKED_EPOCH=%s\nCODE=%s\n' "$now" "$code" > "$UPD_DIR/apps-check.env"
    [ "$code" = 0 ] || { upd_fail "Checking the apps failed; see $UPD_DIR/apps-check.log"; return 1; }
    upd_apps_verify
}

# Every release apps-check offered and cosign has not passed yet. A failure
# (wrong signer, no signature, Sigstore unreachable) is recorded with its
# reason and tried again on the next check.
upd_apps_verify() {
    local id ref identity issuer out code
    [ -s "$UPD_DIR/apps-verify.txt" ] || return 0
    while read -r id ref identity issuer; do
        [ -n "$issuer" ] || continue
        code=0
        out=$(docker run --rm "$UPD_COSIGN" verify --certificate-oidc-issuer "$issuer" \
            --certificate-identity-regexp "$identity" "$ref" 2>&1 >/dev/null </dev/null) || code=$?
        if [ "$code" = 0 ]; then
            upd_run "" apps-verified --id "$id" --digest "${ref#*@}" --result ok \
                --message "cosign verified the signature" </dev/null >/dev/null 2>&1
        else
            out=$(printf '%s\n' "$out" | grep -v '^\s*$' | tail -1 | cut -c1-300)
            upd_warn "$id ${ref#*@}: the signature did not check out: $out"
            upd_run "" apps-verified --id "$id" --digest "${ref#*@}" --result failed \
                --message "${out:-cosign exited $code}" </dev/null >/dev/null 2>&1
        fi
    done < "$UPD_DIR/apps-verify.txt"
}

# The app's own writable named volumes, as `<volume> <path>` lines. Read-only
# mounts (another service's certificates, say) are not the app's to restore.
upd_apps_volumes() {
    docker inspect --format '{{range .Mounts}}{{if and (eq .Type "volume") .RW}}{{.Name}} {{.Destination}};{{end}}{{end}}' "$1" \
        | tr ';' '\n' | { grep -v '^\s*$' || true; }
}

upd_apps_backup() {
    local cid="$1" dir="$2" image="$3" name
    mkdir -p "$dir" && chmod 700 "$dir" || return 1
    upd_apps_volumes "$cid" > "$dir/volumes.txt" || return 1
    while read -r name _; do
        [ -n "$name" ] || continue
        docker run --rm -v "$name:/v:ro" -v "$PWD/$dir:/b" --entrypoint tar "$image" czf "/b/$name.tgz" -C /v . </dev/null || return 1
    done < "$dir/volumes.txt"
    cp .env "$dir/env" || return 1
    chmod 600 "$dir"/* 2>/dev/null || true
}

upd_apps_restore() {
    local dir="$1" image="$2" name
    while read -r name _; do
        [ -n "$name" ] && [ -f "$dir/$name.tgz" ] || continue
        docker run --rm -v "$name:/v" -v "$PWD/$dir:/b:ro" --entrypoint sh "$image" \
            -c "find /v -mindepth 1 -delete && tar xzf /b/$name.tgz -C /v" </dev/null || return 1
    done < "$dir/volumes.txt"
}

# Healthy: the container runs the image $2 names and its healthcheck says
# healthy; with no healthcheck, still running 30 s later.
upd_apps_healthy() {
    local svc="$1" ref="$2" want cid state i up=0
    want=$(docker image inspect --format '{{.Id}}' "$ref" 2>/dev/null || true)
    [ -n "$want" ] || return 1
    for ((i = 0; i < ${OPENNVR_APP_VERIFY_TIMEOUT:-300}; i += 5)); do
        cid=$(upd_cid "$svc")
        if [ -n "$cid" ]; then
            state=$(docker inspect --format '{{.Image}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$cid" 2>/dev/null || true)
            [ "${state%% *}" = "$want" ] || { upd_fail "$svc runs another image than $ref"; return 1; }
            case "${state#* }" in
                "running healthy") return 0 ;;
                "running none") up=$((up + 1)); [ "$up" -ge 6 ] && return 0 ;;
                "running unhealthy"|exited*|dead*) upd_fail "$svc is ${state#* }"; return 1 ;;
            esac
        fi
        sleep 5
    done
    upd_fail "$svc was not healthy within ${OPENNVR_APP_VERIFY_TIMEOUT:-300} s"
    return 1
}

upd_apps_image() { docker inspect "$(upd_cid opennvr-core)" --format '{{.Config.Image}}' 2>/dev/null || true; }

upd_apps_rollback() {
    local s="$UPD_DIR/apps-state.env" id key backup from_ref ver
    id=$(upd_kv "$s" APP_ID); key=$(upd_kv "$s" KEY); backup=$(upd_kv "$s" BACKUP)
    from_ref=$(upd_kv "$s" FROM_REF); ver=$(upd_kv "$s" VERSION)
    upd_apps_state STEP=rolling_back
    echo "$id $ver" >> "$UPD_DIR/apps-failed.txt"
    upd_warn "Going back to $id $(upd_kv "$s" FROM_VERSION) ..."
    # shellcheck disable=SC2086
    docker compose $ARGS stop "$id" >> "$UPD_DIR/apps-up.log" 2>&1 || true
    write_env_var "$key" "$(cat "$backup/env-value")"
    ARGS=$(compose_args) || { upd_apps_end failed; return 1; }
    if ! upd_apps_restore "$backup" "$(upd_apps_image)"; then
        upd_apps_end failed
        upd_fail "Could not put $id's data back. Backup: $backup"
        return 1
    fi
    # shellcheck disable=SC2086
    if ! docker compose $ARGS up -d --no-deps "$id" >> "$UPD_DIR/apps-up.log" 2>&1 || ! upd_apps_healthy "$id" "$from_ref"; then
        upd_apps_end failed
        upd_fail "The old $id did not come back healthy either. See $UPD_DIR/apps-up.log; backup: $backup"
        return 1
    fi
    upd_apps_end rolled_back
    upd_warn "Rolled back: $id runs $(upd_kv "$s" FROM_VERSION) again, with its data."
}

upd_apps_prune() {
    local old
    # shellcheck disable=SC2012
    old=$(ls -1dt "$UPD_APPS_BACKUPS/$1"-*/ 2>/dev/null | tail -n +"$((UPD_APPS_KEEP + 1))")
    [ -n "$old" ] || return 0
    echo "$old" | while read -r d; do rm -rf "$d"; done
}

upd_apps_apply() {
    local due="$UPD_DIR/apps-due.env" id key ref ver from from_ref cid backup
    id=$(upd_kv "$due" APP_ID); key=$(upd_kv "$due" IMAGE_KEY); ref=$(upd_kv "$due" IMAGE_REF)
    ver=$(upd_kv "$due" VERSION); from=$(upd_kv "$due" FROM_VERSION); from_ref=$(upd_kv "$due" FROM_REF)
    cid=$(upd_cid "$id")
    [ -n "$cid" ] || { upd_warn "$id is not running here; nothing to update."; return 0; }
    # The report is from the last check: if the app was changed since (by
    # hand, or by an update), it is checked again rather than overwritten.
    if [ "$(docker inspect --format '{{.Config.Image}}' "$cid" 2>/dev/null || true)" != "$from_ref" ]; then
        upd_say "$id no longer runs $from_ref; checking again."
        upd_apps_check || true
        return 0
    fi
    upd_say "Updating $id $from -> $ver ..."
    # 1. The new image onto the host first: the app is still running.
    docker pull -q "$ref" >/dev/null </dev/null || { upd_fail "Could not pull $ref; nothing changed."; return 1; }

    backup="$UPD_APPS_BACKUPS/$id-$(date +%Y%m%d-%H%M%S)-$from"
    : > "$UPD_DIR/apps-state.env"
    upd_apps_state "APP_ID=$id" "KEY=$key" "FROM_VERSION=$from" "VERSION=$ver" "FROM_REF=$from_ref" \
        "TO_REF=$ref" "BACKUP=$backup" "STARTED=$(date -u +%Y-%m-%dT%H:%M:%SZ)" STEP=stopping
    : > "$UPD_DIR/apps-up.log"
    # 2. Stopped before the backup: an app writing SQLite mid-copy leaves a
    #    backup that cannot be read back.
    # shellcheck disable=SC2086
    if ! docker compose $ARGS stop "$id" >> "$UPD_DIR/apps-up.log" 2>&1 \
       || ! upd_apps_backup "$cid" "$backup" "$(upd_apps_image)"; then
        # shellcheck disable=SC2086
        docker compose $ARGS start "$id" >> "$UPD_DIR/apps-up.log" 2>&1 || true
        upd_apps_end failed
        upd_fail "The backup of $id failed; it runs $from as before."
        return 1
    fi
    grep -E "^${key}=" .env | head -1 | cut -d= -f2- > "$backup/env-value"
    # 3. The switch.
    upd_apps_state STEP=switching
    write_env_var "$key" "$ref"
    if ! ARGS=$(compose_args); then upd_apps_rollback; return 1; fi
    # shellcheck disable=SC2086
    if ! docker compose $ARGS up -d --no-deps "$id" >> "$UPD_DIR/apps-up.log" 2>&1; then
        upd_fail "compose up failed for $id"
        upd_apps_rollback; return 1
    fi
    upd_apps_state STEP=verifying
    upd_apps_healthy "$id" "$ref" || { upd_apps_rollback; return 1; }
    upd_apps_end succeeded
    upd_apps_prune "$id"
    upd_ok "$id $ver is running and healthy."
}

# An app update interrupted part way (the host rebooted, say) is finished
# first: kept when the new release runs healthy, else rolled back. One
# stopped before its backup was complete only needs starting again.
upd_apps_resume() {
    local s="$UPD_DIR/apps-state.env" id
    id=$(upd_kv "$s" APP_ID)
    case "$(upd_apps_step)" in
        stopping)
            upd_warn "An update of $id stopped during its backup; starting it again."
            # shellcheck disable=SC2086
            docker compose $ARGS up -d --no-deps "$id" >> "$UPD_DIR/apps-up.log" 2>&1 || true
            upd_apps_end failed ;;
        switching|verifying)
            upd_warn "An update of $id was interrupted; checking it now."
            if upd_apps_healthy "$id" "$(upd_kv "$s" TO_REF)"; then upd_apps_end succeeded; else upd_apps_rollback; fi ;;
        rolling_back)
            upd_warn "A rollback of $id was interrupted; finishing it."
            upd_apps_rollback ;;
    esac
}

upd_apps() {
    local tick=0 app="" now=0 yes=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --tick) tick=1; shift ;;
            --app) app="$2"; shift 2 ;;
            --now) now=1; shift ;;
            --yes|-y) yes=1; shift ;;
            *) upd_fail "unknown option for --apps: $1"; exit 1 ;;
        esac
    done
    [ -f .env ] || { upd_fail "No .env here: run this from the OpenNVR folder."; exit 1; }
    upd_lock
    PROJECT=$(upd_project)
    ARGS=$(compose_args) || exit 1
    PLATFORM=$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}') || { upd_fail "Docker is not running."; exit 1; }
    upd_apps_resume

    local last epoch
    epoch=$(date +%s)
    last=$(upd_kv "$UPD_DIR/apps-check.env" CHECKED_EPOCH)
    if [ "$tick" = 0 ] || [ -z "$last" ] || [ $((epoch - last)) -ge "${OPENNVR_APPS_CHECK_EVERY:-21600}" ]; then
        # A core from before app updates has no apps-check. Recorded like a
        # check, so the runner asks again in six hours, not every minute.
        if ! upd_run "" apps-check --help </dev/null >/dev/null 2>&1; then
            printf 'CHECKED_EPOCH=%s\nCODE=unsupported\n' "$epoch" > "$UPD_DIR/apps-check.env"
            [ "$tick" = 1 ] || upd_fail "The running OpenNVR ($(get_env_var CORE_TAG)) predates app updates; update OpenNVR first."
            return 0
        fi
        [ "$tick" = 1 ] || upd_say "Checking the apps for new releases ..."
        upd_apps_check || return 1
        [ "$tick" = 1 ] || sed 's/^/  /' "$UPD_DIR/apps-check.log"
    fi
    # Nothing on offer: no updater container a minute.
    grep -q '"state": "available"' "$UPD_DIR/apps.json" 2>/dev/null || return 0
    [ "$tick" = 1 ] || [ -n "$app" ] || { upd_say "Install one with: ./start.sh update --apps --app <id>"; return 0; }
    # On offer but perhaps not due for hours (the window, this site's delay,
    # a major release waiting for a click): asked every five minutes at most.
    if [ "$tick" = 1 ]; then
        last=$(upd_kv "$UPD_DIR/apps-due-asked.env" ASKED_EPOCH)
        [ -z "$last" ] || [ $((epoch - last)) -ge 300 ] || return 0
        echo "ASKED_EPOCH=$epoch" > "$UPD_DIR/apps-due-asked.env"
    fi

    local due=(apps-due --policy-file /repo/data/update-requests/policy.env --local-time "$(date +%Y-%m-%dT%H:%M)")
    [ -n "$app" ] && due+=(--app "$app")
    [ "$now" = 1 ] || [ "$tick" = 0 ] && due+=(--now)
    upd_run "" "${due[@]}" </dev/null > "$UPD_DIR/apps-due.log" 2>&1 || {
        [ "$tick" = 1 ] || sed 's/^/  /' "$UPD_DIR/apps-due.log"
        return 0
    }
    if [ "$tick" = 0 ] && [ "$yes" != 1 ]; then
        echo ""
        upd_say "$(upd_kv "$UPD_DIR/apps-due.env" APP_ID) stops for about a minute; its data is backed up first,"
        upd_say "and if $(upd_kv "$UPD_DIR/apps-due.env" VERSION) does not come up healthy it goes back to $(upd_kv "$UPD_DIR/apps-due.env" FROM_VERSION) with its data."
        read -rp "  Update $(upd_kv "$UPD_DIR/apps-due.env" APP_ID) now? [y/N]: " answer
        [[ "$answer" =~ ^[Yy]$ ]] || { upd_say "Nothing changed."; return 0; }
    fi
    local code=0
    upd_apps_apply || code=$?
    # What runs now is not what the report says: refresh it, or the next
    # tick would offer the release just installed (or rolled back) again.
    upd_apps_check >/dev/null 2>&1 || true
    return "$code"
}

# ── entry points ─────────────────────────────────────────────────────

upd_restore_cmd() {
    local dir="$1"
    [ -d "$dir" ] || { upd_fail "no backup at $dir"; exit 1; }
    [ -f "$dir/db.dump" ] && [ -f "$dir/env" ] || { upd_fail "$dir is not a complete backup"; exit 1; }
    upd_lock
    PROJECT=$(upd_project)
    ARGS=$(compose_args) || exit 1
    # Everything checked before anything changes: a refusal must not leave
    # the backup's .env in place over a stack still running another release.
    [ -n "$(upd_cid db)" ] || { upd_fail "the database container is not running; start the stack first"; exit 1; }
    cp "$dir/env" .env || exit 1
    ARGS=$(compose_args) || exit 1
    upd_restore "$dir" "ghcr.io/open-nvr/core:$(get_env_var CORE_TAG)" || exit 1
    if [ -f "$dir/ref-from.env" ]; then
        # A backup taken by update --ref knows where the folder was.
        upd_ref_checkout "$(upd_kv "$dir/ref-from.env" FROM_COMMIT)" "$(upd_kv "$dir/ref-from.env" FROM_BRANCH)" \
            || upd_warn "Could not move the OpenNVR folder back; check out $(upd_kv "$dir/ref-from.env" FROM_COMMIT) yourself."
        ARGS=$(compose_args) || exit 1
        upd_ref_state STEP=restored
    else
        upd_say "Note: the OpenNVR folder is not moved back; check out the matching release yourself if needed."
    fi
    upd_up || { upd_fail "compose up failed; see $UPD_DIR/up.log"; exit 1; }
    upd_ok "Restored from $dir."
}

# ── the runner: one tick a minute, from the timer ────────────────────
#
# Leaves a heartbeat for the app; starts an "Update now" asked for in the
# app; otherwise, unless updates are off, checks for an update every few
# hours, and in auto mode installs it when updater/policy.py says it is due.

upd_queue() {
    # Nothing until this folder's setup is finished (installation review,
    # 2026-12-02, P0-7). An uninstall that could not remove the timer left it
    # firing every minute in the folder; the next clone there had no .env
    # yet, and the runner's `docker compose run` made Docker create
    # data/host-agent, data/net-hints and data/plugin-keys as root, so the
    # new install could not write them. An install still answering questions
    # (SETUP_STATE=in_progress) is not updated under it either. An older
    # .env with no SETUP_STATE counts as finished, as in setup_unfinished.
    upd_setup_finished || return 0
    mkdir -p "$UPD_DIR" data/update-requests
    chmod 755 "$UPD_DIR" 2>/dev/null || true
    # OFF_RELEASE=1: this runner brings a site that is not on a release to
    # the release by itself (below), so the app may say that it will.
    printf 'LAST_SEEN=%s\nOFF_RELEASE=1\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$UPD_DIR/runner.env"
    # Someone (or the last tick) is updating: nothing to do this minute.
    if [ -d "$UPD_DIR/.lock" ] && kill -0 "$(cat "$UPD_DIR/.lock/pid" 2>/dev/null)" 2>/dev/null; then
        return 0
    fi
    local req=data/update-requests/request.env policy=data/update-requests/policy.env id handled
    id=$(upd_kv "$req" ID)
    handled=$(cat "$UPD_DIR/last-request" 2>/dev/null || true)
    if [ -n "$id" ] && [ "$id" != "$handled" ]; then
        # Marked first: a request is tried once, never in a loop.
        echo "$id" > "$UPD_DIR/last-request"
        # Update anyway (ADOPT=1): asked for in the app on a site that does
        # not match a release; the release replaces what is there.
        if [ "$(upd_kv "$req" ADOPT)" = 1 ]; then
            run_update --to "$(upd_kv "$req" TO)" --yes --adopt
        else
            run_update --to "$(upd_kv "$req" TO)" --yes
        fi
        return
    fi
    # Update now for one app, asked for in the app: tried once, like a release.
    local app_req=data/update-requests/app-request.env app_id
    app_id=$(upd_kv "$app_req" ID)
    if [ -n "$app_id" ] && [ "$app_id" != "$(cat "$UPD_DIR/last-app-request" 2>/dev/null || true)" ]; then
        echo "$app_id" > "$UPD_DIR/last-app-request"
        ( upd_apps --app "$(upd_kv "$app_req" APP)" --now --yes ) || true
        return
    fi
    # Check now, asked for in the app: this tick looks for new releases of
    # OpenNVR and the apps instead of waiting for the six-hourly check. It
    # installs nothing by itself; an automatic install still waits for the
    # window. Marked first, like the requests above: tried once.
    local check_req=data/update-requests/check-request.env check_id force=0
    check_id=$(upd_kv "$check_req" ID)
    if [ -n "$check_id" ] && [ "$check_id" != "$(cat "$UPD_DIR/last-check-request" 2>/dev/null || true)" ]; then
        echo "$check_id" > "$UPD_DIR/last-check-request"
        force=1
    fi
    local mode last now
    mode=$(upd_kv "$policy" MODE)
    mode=${mode:-auto}  # nothing saved yet: the default, install releases by itself
    if [ "$mode" != off ]; then
        last=$(upd_kv "$UPD_DIR/check.env" CHECKED_EPOCH)
        now=$(date +%s)
        if [ "$force" = 1 ] || [ -z "$last" ] || [ $((now - last)) -ge "${OPENNVR_UPDATE_CHECK_EVERY:-21600}" ]; then
            ( run_update --dry-run ) || true
        fi
        if [ "$mode" = auto ] && [ "$(upd_kv "$UPD_DIR/check.env" CODE)" = 0 ]; then
            ARGS=$(compose_args) || return 1
            if upd_run "" due --policy-file /repo/$policy --local-time "$(date +%Y-%m-%dT%H:%M)"; then
                run_update --to "$(upd_kv "$UPD_DIR/plan.env" TO_VERSION)" --yes
                return
            fi
        fi
        # A site that is not on a release (the check refused, and left what
        # adopting would replace): brought to the release by itself once
        # its notice is over, unless the policy leaves such a site alone.
        # The notice is days long (OFF_RELEASE_DAYS in the policy, 7 unless
        # set; an urgent release waits one day at most), so `due` is only
        # asked after it. The same sum as updater/policy.py.
        local adopt_to adopt_from="" adopt_since adopt_days
        adopt_to=$(upd_kv "$UPD_DIR/adopt.env" VERSION)
        adopt_since=$(upd_kv "$UPD_DIR/adopt.env" SINCE_EPOCH)
        adopt_days=$(upd_kv "$policy" OFF_RELEASE_DAYS)
        case "$adopt_days" in ''|*[!0-9]*) adopt_days=7 ;; esac
        if [ "$(upd_kv "$UPD_DIR/adopt.env" URGENT)" = 1 ] && [ "$adopt_days" -gt 1 ]; then adopt_days=1; fi
        case "$adopt_since" in ''|*[!0-9]*) ;; *) adopt_from=$((adopt_since + adopt_days * 86400)) ;; esac
        if [ "$mode" = auto ] && [ "$(upd_kv "$UPD_DIR/check.env" CODE)" = 20 ] && [ -n "$adopt_to" ] \
            && [ "$(upd_kv "$policy" OFF_RELEASE)" != ask ] \
            && [ -n "$adopt_from" ] && [ "$(date +%s)" -ge "$adopt_from" ]; then
            ARGS=$(compose_args) || return 1
            if upd_run "" due --policy-file /repo/$policy --local-time "$(date +%Y-%m-%dT%H:%M)"; then
                run_update --to "$adopt_to" --yes --adopt
                return
            fi
        fi
    fi
    # Apps have their own mode (APPS_MODE, APP_<ID>_MODE; by default the
    # one above), which updater/policy.py applies.
    if [ "$force" = 1 ]; then
        ( OPENNVR_APPS_CHECK_EVERY=0; upd_apps --tick ) || true
    else
        ( upd_apps --tick ) || true
    fi
}

UPD_UNIT=/etc/systemd/system/opennvr-update
UPD_PLIST="$HOME/Library/LaunchAgents/org.opennvr.update.plist"

# Root only for the systemd files; start.sh itself refuses to run under sudo.
upd_root() { if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi; }

upd_runner_registered() {
    case "$(uname -s)" in
        Linux)  [ -f "$UPD_UNIT.timer" ] ;;
        Darwin) [ -f "$UPD_PLIST" ] ;;
        *)      return 1 ;;
    esac
}

# Called by `up`. The runner is on unless .env says UPDATE_RUNNER=off, so a
# fresh install and an existing site that upgrades both get it. On its own
# it only leaves a heartbeat: nothing is checked or installed until the
# update policy in the app says so (off by default, plan D6). On Linux the
# timer needs sudo once, so it is installed only at a terminal.
run_update_runner_refresh() {
    [ "$(get_env_var UPDATE_RUNNER)" != off ] || return 0
    case "$(uname -s)" in Linux|Darwin) ;; *) return 0 ;; esac
    upd_runner_registered && return 0
    if [ "$(uname -s)" = Darwin ] || { [ -t 0 ] && [ "${KEEP_ORPHANS:-}" != 1 ]; }; then
        upd_say "Installing the update runner, so OpenNVR Updates in the app can work"
        upd_say "(it installs releases by itself at night, with a backup and rollback; change that in the app, or opt out: ./start.sh auto-update disable)."
        ( run_auto_update enable ) || upd_warn "The update runner is not installed. Install it with: ./start.sh auto-update enable"
    else
        upd_warn "The update runner is not installed. Install it with: ./start.sh auto-update enable"
    fi
}

upd_setup_finished() {
    [ -f .env ] || return 1
    [ "$(get_env_var SETUP_STATE 2>/dev/null)" != in_progress ]
}

# ./start.sh auto-update enable|disable|status: the timer that runs the tick.
run_auto_update() {
    local unit="$UPD_UNIT" plist="$UPD_PLIST"
    case "${1:-status}:$(uname -s)" in
        enable:Linux)
            local run_as="${SUDO_USER:-$(id -un)}"
            local tmp
            tmp=$(mktemp -d) || exit 1
            cat > "$tmp/service" <<EOF
[Unit]
Description=OpenNVR update runner (one tick)
After=docker.service

[Service]
Type=oneshot
User=$run_as
WorkingDirectory=$PWD
ExecStart=$PWD/start.sh update --from-queue
EOF
            cat > "$tmp/timer" <<EOF
[Unit]
Description=OpenNVR update runner, every minute

[Timer]
OnBootSec=2min
OnUnitActiveSec=1min

[Install]
WantedBy=timers.target
EOF
            [ "$(id -u)" = 0 ] || upd_say "Installing the systemd timer needs sudo once:"
            if ! upd_root install -m 644 "$tmp/service" "$unit.service" \
               || ! upd_root install -m 644 "$tmp/timer" "$unit.timer"; then
                rm -rf "$tmp"; upd_fail "Could not write the systemd timer."; exit 1
            fi
            rm -rf "$tmp"
            upd_root systemctl daemon-reload && upd_root systemctl enable --now opennvr-update.timer || exit 1
            write_env_var UPDATE_RUNNER on
            upd_ok "The update runner checks in every minute, as $run_as. The update policy is set in the app."
            ;;
        disable:Linux)
            # The flag first: the next `up` must not put it back.
            write_env_var UPDATE_RUNNER off
            if [ -f "$unit.timer" ] || [ -f "$unit.service" ]; then
                [ "$(id -u)" = 0 ] || upd_say "Removing the systemd timer needs sudo:"
                upd_root systemctl disable --now opennvr-update.timer 2>/dev/null || true
                upd_root rm -f "$unit.service" "$unit.timer"; upd_root systemctl daemon-reload
            fi
            upd_ok "The update runner is off. Updates can still be run by hand: ./start.sh update"
            ;;
        enable:Darwin)
            mkdir -p "$(dirname "$plist")"
            cat > "$plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>org.opennvr.update</string>
  <key>ProgramArguments</key><array><string>$PWD/start.sh</string><string>update</string><string>--from-queue</string></array>
  <key>WorkingDirectory</key><string>$PWD</string>
  <key>StartInterval</key><integer>60</integer>
  <key>StandardOutPath</key><string>$PWD/$UPD_DIR/runner.log</string>
  <key>StandardErrorPath</key><string>$PWD/$UPD_DIR/runner.log</string>
</dict></plist>
EOF
            launchctl unload "$plist" 2>/dev/null || true
            launchctl load -w "$plist" || exit 1
            write_env_var UPDATE_RUNNER on
            upd_ok "The update runner checks in every minute. The update policy is set in the app."
            ;;
        disable:Darwin)
            write_env_var UPDATE_RUNNER off
            launchctl unload -w "$plist" 2>/dev/null || true
            rm -f "$plist"
            upd_ok "The update runner is off. Updates can still be run by hand: ./start.sh update"
            ;;
        status:*)
            local seen
            seen=$(upd_kv "$UPD_DIR/runner.env" LAST_SEEN)
            if [ -n "$seen" ]; then upd_say "The update runner last checked in at $seen (UTC)."
            elif upd_runner_registered; then upd_say "The update runner is installed but has not checked in yet."
            else upd_say "The update runner is not installed. Turn it on with: ./start.sh auto-update enable"; fi
            ;;
        *) upd_fail "usage: ./start.sh auto-update enable|disable|status (Linux and macOS)"; exit 1 ;;
    esac
}

# ── a branch or commit, unsigned (test sites only) ───────────────────
#
#   ./start.sh update --ref SRB-my-branch --unsigned
#   ./start.sh update --ref 6a003c75 --unsigned [--dry-run] [--yes]
#
# Only releases and main's edge builds have a signed manifest: the signing
# key belongs to the `release` environment, which only main may deploy to,
# so a branch can never sign one. This path puts a test site on any branch
# or commit without one, and says so: it runs only with --unsigned, only
# from a terminal (never the runner or the app), and trusts what CI built
# instead of a signature: the images tagged sha-<7> for that commit, each
# checked to carry that commit as its revision label before anything stops.
#
# The steps of a release update, without the manifest: fetch the commit and
# its images, back up (database, volumes, .env, and where the folder was),
# check the commit out, CORE_TAG=sha-<7>, up, then check that core reports
# that commit and the database is at its migrations' head. On failure it
# goes back to the backup by itself. It keeps its own record (ref.env,
# ref-history.log), apart from the release state the app shows.
#
# Afterwards the release updater refuses this site (the folder is not at
# the installed release's commit) until it goes back: ./start.sh update
# --restore <the backup it printed>, then ./start.sh update as before.

upd_ref_state() {
    local kv
    for kv in "$@"; do echo "$kv" >> "$UPD_DIR/ref.env"; done
}

# The full commit for a branch name or a commit hash (7-40 hex digits),
# fetched from origin first, so a site's shallow or one-branch clone works.
upd_ref_commit() {
    local ref="$1" c
    if [[ "$ref" =~ ^[0-9a-fA-F]{7,40}$ ]]; then
        if [ "${#ref}" = 40 ]; then
            git fetch -q origin "$ref" 2>/dev/null || true
        else
            git fetch -q origin '+refs/heads/*:refs/remotes/origin/*' 2>/dev/null || true
        fi
        if c=$(git rev-parse -q --verify "$ref^{commit}" 2>/dev/null); then
            echo "$c"; return 0
        fi
    fi
    git check-ref-format --branch "$ref" >/dev/null 2>&1 || return 1
    git fetch -q origin "refs/heads/$ref" 2>/dev/null || return 1
    git rev-parse -q --verify "FETCH_HEAD^{commit}"
}

# Back to a commit, on the branch the folder was on (or detached).
upd_ref_checkout() {
    local commit="$1" branch="$2"
    [ -n "$commit" ] || return 1
    if [ -n "$branch" ]; then
        git checkout -q -B "$branch" "$commit"
    else
        git checkout -q --detach "$commit"
    fi
}

# The images CORE_TAG picks on this site (core, detect-pipeline, and the
# accelerated or camera-agent variants an overlay adds), named under tag $1.
upd_ref_images() {
    local tag="$1" probe="opennvr-ref-probe" with without
    # shellcheck disable=SC2086
    with=$(CORE_TAG="$tag" docker compose $ARGS config --images 2>/dev/null | sort -u) || return 1
    # shellcheck disable=SC2086
    without=$(CORE_TAG="$probe" docker compose $ARGS config --images 2>/dev/null | sort -u) || return 1
    comm -23 <(echo "$with") <(echo "$without")
}

# Core reports the commit, and the database is at the head of the
# migrations that image carries. Run inside the running core container,
# from a file (no quoting through `docker exec`); prints the reason it is
# not there yet and exits non-zero. scripts/update-host.ps1 has a copy.
upd_ref_check_py() {
    cat <<'PY'
import json, os, sys, urllib.request
want = sys.argv[1]
try:
    with urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=5) as r:
        health = json.load(r)
except Exception as exc:
    sys.exit("core is not healthy yet (%s)" % exc)
if health.get("commit") != want:
    sys.exit("core reports commit %s, not %s" % (health.get("commit"), want))
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
heads = sorted(ScriptDirectory("/app/server/migrations").get_heads())
engine = create_engine(os.environ["DATABASE_URL"])
with engine.connect() as conn:
    at = sorted(row[0] for row in conn.execute(text("SELECT version_num FROM alembic_version")))
engine.dispose()
if at != heads:
    sys.exit("the database is at migration %s, not %s" % (", ".join(at) or "none", ", ".join(heads)))
print("core runs %s, database at %s" % (want[:12], ", ".join(heads)))
PY
}

upd_ref_verify() {
    local commit="$1" cid out until
    until=$(( $(date +%s) + ${OPENNVR_UPDATE_VERIFY_TIMEOUT:-300} ))
    upd_ref_check_py > "$UPD_DIR/ref-check.py"
    upd_say "Waiting for core to come up on ${commit:0:12} ..."
    while :; do
        cid=$(upd_cid opennvr-core)
        if [ -n "$cid" ] && docker cp "$UPD_DIR/ref-check.py" "$cid:/tmp/opennvr-ref-check.py" >/dev/null 2>&1 \
           && out=$(docker exec "$cid" python /tmp/opennvr-ref-check.py "$commit" 2>&1); then
            echo "$out" > "$UPD_DIR/verify-ref.log"
            upd_ok "$out"
            return 0
        fi
        [ -n "$cid" ] || out="the core container is not running"
        if [ "$(date +%s)" -ge "$until" ]; then
            echo "$out" > "$UPD_DIR/verify-ref.log"
            upd_fail "$(echo "$out" | tail -n 1)"
            return 1
        fi
        sleep 5
    done
}

# After a failed switch: the backup back, the folder back, the old stack up.
upd_ref_back() {
    local backup="$1" from_commit="$2" from_branch="$3"
    upd_ref_state STEP=rolling_back
    upd_warn "Going back to ${from_commit:0:12} with the backup in $backup ..."
    upd_ref_checkout "$from_commit" "$from_branch" || { upd_fail "could not check out ${from_commit:0:12}"; return 1; }
    cp "$backup/env" .env || return 1
    ARGS=$(compose_args) || return 1
    upd_restore "$backup" "ghcr.io/open-nvr/core:$(get_env_var CORE_TAG)" || return 1
    upd_up || { upd_fail "The old version did not start either. See $UPD_DIR/up.log; backup: $backup"; return 1; }
    upd_ok "Back on ${from_commit:0:12}, with the data from before."
}

upd_ref() {
    local ref="$1" unsigned="$2" dry="$3" yes="$4"
    if [ "$unsigned" != 1 ]; then
        upd_fail "--ref installs a build that no release key has signed; add --unsigned to say that is meant."
        upd_say "It is for test sites only. A real site takes releases: ./start.sh update"
        exit 1
    fi
    upd_lock
    PROJECT=$(upd_project)
    ARGS=$(compose_args) || exit 1
    local step
    step=$(grep -E '^STEP=' "$UPD_DIR/ref.env" 2>/dev/null | tail -1 | cut -d= -f2)
    case "$step" in
        switching|verifying|rolling_back)
            upd_fail "A switch to $(upd_kv "$UPD_DIR/ref.env" REF) was interrupted."
            upd_say "Put the backup back first: ./start.sh update --restore $(upd_kv "$UPD_DIR/ref.env" BACKUP)"
            exit 1 ;;
    esac
    local changed
    changed=$(git status --porcelain --untracked-files=no)
    if [ -n "$changed" ]; then
        upd_fail "The OpenNVR folder has changes git would have to overwrite:"
        printf '%s\n' "$changed" | sed 's/^/    /' >&2
        upd_say "Save and undo them first (they are yours: nothing here touches them)."
        exit 1
    fi
    [ -n "$(upd_cid db)" ] || { upd_fail "the database container is not running; start the stack first"; exit 1; }

    upd_say "Finding $ref ..."
    local commit
    commit=$(upd_ref_commit "$ref") || { upd_fail "$ref is neither a branch on origin nor a commit git can find."; exit 1; }
    local tag="sha-${commit:0:7}" from_commit from_branch
    from_commit=$(git rev-parse HEAD)
    from_branch=$(git symbolic-ref -q --short HEAD || true)
    if [ "$from_commit" = "$commit" ] && [ "$(get_env_var CORE_TAG)" = "$tag" ]; then
        upd_ok "This site already runs $ref (${commit:0:12})."
        return 0
    fi

    # 1. Everything onto the host first: nothing has stopped yet.
    local images img rev
    images=$(upd_ref_images "$tag") || { upd_fail "compose config failed"; exit 1; }
    [ -n "$images" ] || { upd_fail "No image on this site follows CORE_TAG; nothing to switch."; exit 1; }
    while read -r img; do
        [ -n "$img" ] || continue
        upd_say "Pulling $img ..."
        if ! docker pull -q "$img" >/dev/null; then
            upd_fail "$img is not on the registry. Has CI finished for ${commit:0:12}?"
            exit 1
        fi
        rev=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$img" 2>/dev/null)
        if [ "$rev" != "$commit" ]; then
            upd_fail "$img was built from ${rev:-an unknown commit}, not $commit; nothing changed."
            exit 1
        fi
    done <<< "$images"
    upd_ok "Images for ${commit:0:12} are here, and each was built from that commit."

    echo ""
    upd_warn "UNSIGNED: $ref (${commit:0:12}) has not been signed as a release. For test sites only."
    upd_say "From ${from_branch:-a detached checkout} at ${from_commit:0:12}, CORE_TAG $(get_env_var CORE_TAG) -> $tag."
    upd_say "Migrations run on start, so going back later means restoring the backup taken now."
    [ "$dry" = 1 ] && { upd_say "Dry run: nothing changed."; return 0; }
    if [ "$yes" != 1 ]; then
        [ -t 0 ] || { upd_fail "No terminal to ask on; add --yes."; exit 1; }
        read -rp "  Switch this site to $ref now? [Y/n]: " answer
        [[ -z "$answer" || "$answer" =~ ^[Yy]$ ]] || { upd_say "Nothing changed."; return 0; }
    fi

    # 2. Back up, then switch.
    local backup
    backup="$UPD_BACKUPS/$(date +%Y%m%d-%H%M%S)-before-$tag"
    : > "$UPD_DIR/ref.env"
    upd_ref_state "REF=$ref" "COMMIT=$commit" "FROM_COMMIT=$from_commit" "FROM_BRANCH=$from_branch" \
        "BACKUP=$backup" "STARTED=$(date -u +%Y-%m-%dT%H:%M:%SZ)" STEP=backing_up
    if ! upd_backup "$backup"; then
        upd_ref_state STEP=failed
        upd_fail "The backup failed; nothing changed."
        exit 1
    fi
    printf 'FROM_COMMIT=%s\nFROM_BRANCH=%s\n' "$from_commit" "$from_branch" > "$backup/ref-from.env"
    chmod 600 "$backup/ref-from.env" 2>/dev/null || true

    upd_ref_state STEP=switching
    local ok=1
    git checkout -q -B opennvr-ref "$commit" || { upd_fail "could not check out ${commit:0:12}"; ok=0; }
    if [ "$ok" = 1 ]; then
        write_env_var CORE_TAG "$tag"
        if ARGS=$(compose_args); then
            upd_say "Starting $ref (log: $UPD_DIR/up.log) ..."
            upd_up || { upd_fail "compose up failed"; ok=0; }
        else
            ok=0
        fi
    fi
    if [ "$ok" = 1 ]; then
        upd_ref_state STEP=verifying
        upd_ref_verify "$commit" || ok=0
    fi
    local result
    if [ "$ok" = 1 ]; then
        result=succeeded
        upd_ok "This site runs $ref (${commit:0:12}), unsigned."
        upd_say "To go back: ./start.sh update --restore $backup"
    elif upd_ref_back "$backup" "$from_commit" "$from_branch"; then
        result=rolled_back
    else
        result=failed
        upd_fail "Going back failed too. Backup: $backup (./start.sh update --restore $backup)"
    fi
    upd_ref_state "STEP=$result" "FINISHED=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) ${from_commit:0:12} $ref ${commit:0:12} $result" >> "$UPD_DIR/ref-history.log"
    [ "$result" = succeeded ]
}

run_update() {
    local to="" bundle_file="" dry=0 yes=0 extra=() restore="" ref="" unsigned=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --to) to="$2"; shift 2 ;;
            --bundle) bundle_file="$2"; shift 2 ;;
            --dry-run) dry=1; shift ;;
            --yes|-y) yes=1; shift ;;
            --adopt) extra+=(--adopt); shift ;;
            --accept-manual) extra+=(--accept-manual); shift ;;
            --channel) extra+=(--channel "$2"); shift 2 ;;
            --restore) restore="$2"; shift 2 ;;
            --ref) ref="$2"; shift 2 ;;
            --unsigned) unsigned=1; shift ;;
            --from-queue) upd_queue; return ;;
            --apps) shift; upd_apps "$@"; return ;;
            --list-images)
                # For scripts/make-offline-bundle.py: what this site runs.
                ARGS=$(compose_args) || exit 1
                # shellcheck disable=SC2086
                docker compose $ARGS config --images
                return ;;
            *) upd_fail "unknown option: $1"; exit 1 ;;
        esac
    done
    [ -f .env ] || { upd_fail "No .env here: run this from the OpenNVR folder."; exit 1; }
    # Git's own words: "not a git repository" and "dubious ownership" (the
    # folder belongs to another user, e.g. under sudo) need different fixes.
    local git_err
    if ! git_err=$(git rev-parse --git-dir 2>&1 >/dev/null); then
        upd_fail "git cannot use this OpenNVR folder:"
        printf '%s\n' "$git_err" | sed 's/^/    /' >&2
        exit 1
    fi
    if [ -n "$restore" ]; then upd_restore_cmd "$restore"; return; fi
    if [ -n "$ref" ]; then
        if [ -n "$to" ] || [ -n "$bundle_file" ] || [ "${#extra[@]}" -gt 0 ]; then
            upd_fail "--ref goes alone (with --unsigned, --dry-run, --yes): it takes no release options."
            exit 1
        fi
        upd_ref "$ref" "$unsigned" "$dry" "$yes"
        return
    fi
    [ "$unsigned" = 0 ] || { upd_fail "--unsigned is only for --ref: releases are always signed."; exit 1; }

    upd_lock
    PROJECT=$(upd_project)
    ARGS=$(compose_args) || exit 1
    PLATFORM=$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>/dev/null) || {
        report_docker_unavailable || upd_fail "Docker did not answer 'docker version'."
        exit 1
    }

    # An update that was interrupted after the switch is finished first.
    local step
    step=$(grep -E '^STEP=' "$UPD_DIR/state.env" 2>/dev/null | tail -1 | cut -d= -f2)
    case "$step" in
        switching|verifying)
            upd_warn "An update to $(upd_kv "$UPD_DIR/plan.env" TO_VERSION) was interrupted; checking it now."
            if upd_verify candidate; then upd_finish; else upd_rollback || exit 1; fi
            return ;;
        rolling_back)
            upd_warn "A rollback was interrupted; finishing it."
            upd_rollback || exit 1
            return ;;
    esac

    # A switch to a branch (update --ref) that stopped half-way is put back
    # by hand from its backup; a release update over it would build on it.
    case "$(grep -E '^STEP=' "$UPD_DIR/ref.env" 2>/dev/null | tail -1 | cut -d= -f2)" in
        switching|verifying|rolling_back)
            upd_fail "A switch to $(upd_kv "$UPD_DIR/ref.env" REF) was interrupted."
            upd_say "Put the backup back first: ./start.sh update --restore $(upd_kv "$UPD_DIR/ref.env" BACKUP)"
            exit 1 ;;
    esac

    # The running release must carry the updater: one from before it has
    # neither this command's other half nor its rules.
    if ! upd_run "" --help >/dev/null 2>&1; then
        upd_fail "The running OpenNVR ($(get_env_var CORE_TAG)) predates the updater."
        upd_say "Move to the first release that has it by hand, once:"
        upd_say "DOCKER_QUICKSTART.md, \"Upgrading to a new release\". After that, ./start.sh update works."
        exit 1
    fi

    # Facts only the host can see, for the updater's preflight.
    git status --porcelain --untracked-files=no | cut -c4- > "$UPD_DIR/changed.txt"
    # shellcheck disable=SC2086
    docker compose $ARGS config --images > "$UPD_DIR/site-images.txt" 2>/dev/null || { upd_fail "compose config failed"; exit 1; }
    local bundle=""
    if [ -n "$bundle_file" ]; then
        [ -f "$bundle_file" ] || { upd_fail "no bundle at $bundle_file"; exit 1; }
        rm -rf "$UPD_DIR/bundle" && mkdir -p "$UPD_DIR/bundle"
        upd_say "Unpacking $bundle_file ..."
        tar -xf "$bundle_file" -C "$UPD_DIR/bundle" || { upd_fail "the bundle could not be unpacked"; exit 1; }
        bundle="$UPD_DIR/bundle"
        extra+=(--bundle /work/bundle)
        UPD_BUILD=0
    fi
    [ -n "$to" ] && extra+=(--to "$to")

    upd_say "Checking for an update ..."
    local code=0
    upd_run "" check --platform "$PLATFORM" --head "$(git rev-parse HEAD)" \
        --changed-files /work/changed.txt --site-images /work/site-images.txt \
        --core-image-id "$(docker inspect --format '{{.Image}}' "$(upd_cid opennvr-core)" 2>/dev/null || true)" \
        "${extra[@]}" || code=$?
    case "$code" in
        0) ;;
        10) return 0 ;;
        *) exit "$code" ;;
    esac
    [ "$dry" = 1 ] && { upd_say "Dry run: nothing changed."; return 0; }

    local from to_v tag commit
    from=$(upd_kv "$UPD_DIR/plan.env" FROM_VERSION)
    to_v=$(upd_kv "$UPD_DIR/plan.env" TO_VERSION)
    tag=$(upd_kv "$UPD_DIR/plan.env" GIT_TAG)
    commit=$(upd_kv "$UPD_DIR/plan.env" GIT_COMMIT)
    if [ "$yes" != 1 ]; then
        echo ""
        upd_say "The stack restarts the services that change (about a minute). A backup is taken first,"
        upd_say "and if $to_v does not come up healthy the site goes back to $from with its data."
        upd_say "Anything recorded or changed during the update is lost if it rolls back."
        read -rp "  Update OpenNVR $from -> $to_v now? [y/N]: " answer
        [[ "$answer" =~ ^[Yy]$ ]] || { upd_say "Nothing changed."; return 0; }
    fi

    # A mirror (UPDATE_SOURCE_URL) that serves bundles, as one made by
    # scripts/make-offline-bundle.py --mirror-dir does: this platform's
    # bundle brings the release's files and images, so an air-gapped
    # network needs no registry. Without one, images come from registries.
    local src_url="${UPDATE_SOURCE_URL:-$(get_env_var UPDATE_SOURCE_URL)}"
    if [ -z "$bundle" ] && [ -n "$src_url" ]; then
        local url="${src_url%/}/v$to_v/opennvr-${PLATFORM//\//-}-offline.tar"
        upd_say "Fetching the bundle from the mirror ..."
        if curl -fsSL -o "$UPD_DIR/mirror-bundle.tar" "$url"; then
            rm -rf "$UPD_DIR/bundle" && mkdir -p "$UPD_DIR/bundle"
            tar -xf "$UPD_DIR/mirror-bundle.tar" -C "$UPD_DIR/bundle" || { upd_fail "the mirror's bundle could not be unpacked"; exit 1; }
            rm -f "$UPD_DIR/mirror-bundle.tar"
            bundle="$UPD_DIR/bundle"
            UPD_BUILD=0
        else
            upd_say "No bundle for $PLATFORM on the mirror; images come from their registries."
        fi
    fi

    # 1. Everything onto the host first: nothing has stopped yet.
    upd_fetch_commit "$tag" "$commit" "$bundle" || { upd_fail "Could not get the release's files; nothing changed."; exit 1; }
    upd_fetch_images "$bundle" || { upd_fail "Could not get the release's images; nothing changed."; exit 1; }

    # 2. Back up, then switch.
    : > "$UPD_DIR/state.env"
    chmod 600 "$UPD_DIR/state.env" 2>/dev/null || true
    local backup
    backup="$UPD_BACKUPS/$(date +%Y%m%d-%H%M%S)-$from"
    upd_state "FROM=$from" "TO=$to_v" "STARTED=$(date -u +%Y-%m-%dT%H:%M:%SZ)" STEP=backing_up "BACKUP=$backup"
    if ! upd_backup "$backup"; then
        upd_end failed
        upd_fail "The backup failed; nothing changed."
        exit 1
    fi
    upd_switch_and_verify || exit 1
}
