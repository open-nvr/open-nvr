#!/usr/bin/env bash
# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Which ci.yml jobs a change needs. Reads the changed paths, one per line,
# on stdin; prints GitHub output lines (key=value) on stdout and a
# human-readable summary on stderr. `--all` ignores stdin and runs it all.
#
# The rules follow what each suite reads, not only where it lives:
#   - server tests read files from nearly every corner of the repo
#     (app/src, nginx, sdk, examples, detect-pipeline, kai-c, host-agent,
#     scripts, compose files, workflows), so the server job runs for any
#     change: in full for code, or only its docs tests when every changed
#     file is *.md or an image under docs/.
#   - sdk tests read docs/, examples/, detect-pipeline's bus.py and
#     server's tier0_track_consumer.py.
#   - every example installs sdk/ (a path dependency); camera-agent also
#     reads server/config/tasks.yml.
#   - the home-assistant tests read server/contract/.
#   - the nginx tests read nginx/, the compose files, start.sh / start.ps1
#     and scripts/acme.
# A path no rule knows runs everything, and so does a change to ci.yml or
# to this script. When a new suite reads across the tree, add its paths
# here: the nightly full run is what catches a rule that is missing.
set -euo pipefail

EXAMPLES=(
  abandoned-object alert-notifier camera-tamper drone-dispatch
  alerts-subscriber
  camera-agent footage-search garbage-dumping ppe-check gate-watch
  gate-controller gold-bar-desk home-assistant-relay inference-listener
  intrusion-detection license-plate-recognition line-crossing
  loitering-detection mavlink-bridge occupancy-counting package-delivery
  ros2-bridge seabed-survey smart-doorbell xray-screening
)

everything=false
docs_only=true
sdk=false ha=false kaic=false detect=false nginx=false frontend=false
declare -A ex=()
why=""

run_all() { everything=true; why=$1; }

is_example() {
  local e
  for e in "${EXAMPLES[@]}"; do [ "$e" = "$1" ] && return 0; done
  return 1
}

if [ "${1:-}" = --all ]; then
  run_all "${2:-asked for everything}"
else
  shopt -s nocasematch
  n=0
  while IFS= read -r f; do
    f=${f%$'\r'}
    [ -n "$f" ] || continue
    n=$((n + 1))

    case "$f" in
      *.md | docs/*.png | docs/*.jpg | docs/*.jpeg | docs/*.gif | docs/*.svg | docs/*.webp) ;;
      *) docs_only=false ;;
    esac

    case "$f" in
      .github/workflows/ci.yml | .github/ci-what-to-run.sh)
        run_all "$f changed" ;;

      server/contract/*)            ha=true ;;
      server/services/tier0_track_consumer.py) sdk=true ;;
      server/config/tasks.yml)      ex[camera-agent]=1 ;;
      server/*)                     ;;

      sdk/*)
        sdk=true
        for e in "${EXAMPLES[@]}"; do ex[$e]=1; done ;;

      examples/*/*)
        e=${f#examples/}; e=${e%%/*}
        sdk=true                        # the sdk tests read examples/
        is_example "$e" && ex[$e]=1 ;;  # weights builders, attendance: server only
      examples/*)                   ;;

      docs/*)                       sdk=true ;;
      integrations/home-assistant/*) ha=true ;;
      kai-c/*)                      kaic=true ;;
      detect-pipeline/detect_pipeline/bus.py) detect=true; sdk=true ;;
      detect-pipeline/*)            detect=true ;;
      app/*)                        frontend=true ;;

      nginx/* | docker-compose*.yml | start.sh | start.ps1 | scripts/acme/* \
        | tests/host-hardening/test_nginx_* | tests/host-hardening/test_acme.sh)
        nginx=true ;;

      # Read by the server tests only.
      scripts/* | tests/* | release/* | host-agent/* | tools/* | nats/* \
        | .github/* | mediamtx*.yml | bench/* | data/* | *.md \
        | .env.example | LICENSE | .gitignore | .dockerignore)
        ;;

      *) run_all "$f is not covered by a rule" ;;
    esac
  done
  shopt -u nocasematch
  [ "$n" -gt 0 ] || run_all "no changed files listed"
fi

if $everything; then
  docs_only=false sdk=true ha=true kaic=true detect=true nginx=true frontend=true
  for e in "${EXAMPLES[@]}"; do ex[$e]=1; done
fi

list=""
for e in "${EXAMPLES[@]}"; do
  [ -n "${ex[$e]:-}" ] && list="$list${list:+,}\"$e\""
done

cat <<EOF
docs_only=$docs_only
sdk=$sdk
home_assistant=$ha
kai_c=$kaic
detect_pipeline=$detect
nginx=$nginx
frontend=$frontend
examples=[$list]
EOF

{
  if $everything; then
    echo "Running everything: $why."
  else
    # `if`, not `a && b`: under set -e a false test ends the script.
    jobs=server
    if $docs_only; then jobs="$jobs (docs tests only)"; fi
    if $sdk; then jobs="$jobs, sdk"; fi
    if $ha; then jobs="$jobs, home-assistant"; fi
    if $kaic; then jobs="$jobs, kai-c"; fi
    if $detect; then jobs="$jobs, detect-pipeline"; fi
    if $nginx; then jobs="$jobs, nginx layout"; fi
    if $frontend; then jobs="$jobs, frontend"; fi
    if [ -n "$list" ]; then jobs="$jobs, examples: ${list//\"/}"; fi
    echo "Running: $jobs."
  fi
} >&2
