#!/usr/bin/env bash
# Regression tests for Postgres memory sizing thresholds in scripts/install.sh.
# Real Linux/Windows hosts report slightly under nominal RAM (e.g., 7.6 GB on an
# 8 GB machine, 15.5 GB on a 16 GB machine), so integer floor division yields
# 7 and 15 respectively.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO_ROOT"

calc_pg() {
    local pg_ram_gb="$1" pg_shared="256MB" pg_cache="1GB"
    # Extract the exact if/elif block from scripts/install.sh
    local block
    block=$(awk '/^        if \(\( pg_ram_gb >= 15 \)\); then/,/^        fi$/' scripts/install.sh)
    eval "$block"
    printf '%s|%s' "$pg_shared" "$pg_cache"
}

check() {
    local label="$1" gb="$2" expected="$3" got
    got="$(calc_pg "$gb")"
    if [[ "$got" != "$expected" ]]; then
        echo "FAIL [$label] ram_gb=$gb expected=$expected got=$got" >&2
        exit 1
    fi
    echo "PASS [$label] ram_gb=$gb -> $got"
}

check "4GB host (3.8GB floor)"   3  "128MB|512MB"
check "8GB host (7.6GB floor)"   7  "512MB|2GB"
check "16GB host (15.5GB floor)" 15 "1GB|4GB"
check "32GB host (31.3GB floor)" 31 "1GB|4GB"
check "unknown RAM (0GB)"        0  "256MB|1GB"
