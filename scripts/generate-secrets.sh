#!/usr/bin/env bash
# ============================================================
# OpenNVR - Secrets Generator (Linux / macOS)
# ============================================================
# Fills in the secrets .env still lacks: a missing or empty value, or the
# public placeholder from .env.example. A secret that is already set is
# never changed, because the install depends on it: the database keeps
# its password, and camera passwords stay encrypted with the credential
# key. Values are never printed; they are only in .env (mode 600).
#
# Usage:
#   ./scripts/generate-secrets.sh          # show which would be filled
#   ./scripts/generate-secrets.sh --write  # fill them in .env
#
# Installation review (2026-12-02), P0-9: this used to print every
# generated value to the terminal (and so to scrollback and logs), and
# --write replaced all five, breaking a running install.
# ============================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
ENV_FILE="${OPENNVR_ENV_FILE:-$PROJECT_ROOT/.env}"
ENV_EXAMPLE="$PROJECT_ROOT/.env.example"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
GRAY='\033[0;37m'
NC='\033[0m'

WRITE_MODE=false
case "${1:-}" in
    --write) WRITE_MODE=true ;;
    "") ;;
    *) echo "usage: $0 [--write]" >&2; exit 2 ;;
esac

echo ""
echo -e "${CYAN}OpenNVR - secrets${NC}"
echo ""

if ! command -v openssl &>/dev/null; then
    echo -e "${RED}ERROR: openssl not found.${NC}"
    echo "  Ubuntu/Debian: sudo apt-get install openssl"
    echo "  macOS:         brew install openssl"
    exit 1
fi

# The same rule as the installer (scripts/install.sh is_missing_or_placeholder).
is_missing_or_placeholder() {
    [[ -z "$1" || "$1" =~ ^(dev_|insecure_|change_me|your_|changeme|placeholder|dummy|CKLghtP4rWz8J9vN2xQ5mT7yU8kF6bD3eH1aG4cS0wE=) ]]
}

# The value as compose reads it: no inline comment, no surrounding blanks.
env_value() {
    [ -f "$ENV_FILE" ] || return 0
    grep -E "^$1=" "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2- \
        | sed -E 's/[[:space:]]+#.*$//; s/^[[:space:]]+//; s/[[:space:]]+$//' | tr -d "\"'"
}

generate() {
    case "$1" in
        POSTGRES_PASSWORD)  openssl rand -hex 16 ;;
        SECRET_KEY)         openssl rand -hex 32 ;;
        # A Fernet key: 32 random bytes, urlsafe base64 with padding.
        CREDENTIAL_ENCRYPTION_KEY) openssl rand 32 | openssl base64 -A | tr '+/' '-_' ;;
        INTERNAL_API_KEY)   openssl rand -hex 16 ;;
        MEDIAMTX_SECRET)    openssl rand -hex 32 ;;
    esac
}

# Replace a key=value line, or append it. Pure shell, line by line: GNU and
# BSD sed disagree on `-i`, and a value may hold any character.
replace_env_var() {
    local key="$1" value="$2" file="$3" tmp found=false line
    tmp=$(umask 077; mktemp "${file}.tmp.XXXXXX")
    # The file is opened once, not per line: .env is a thousand lines, and
    # on a slow filesystem (WSL's /mnt) one open per line takes minutes.
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in
            "${key}="*)
                if [ "$found" = false ]; then
                    printf '%s=%s\n' "$key" "$value"
                    found=true
                fi
                ;;
            *) printf '%s\n' "$line" ;;
        esac
    done < "$file" > "$tmp"
    [ "$found" = true ] || printf '%s=%s\n' "$key" "$value" >> "$tmp"
    mv "$tmp" "$file"
}

KEYS="POSTGRES_PASSWORD SECRET_KEY CREDENTIAL_ENCRYPTION_KEY INTERNAL_API_KEY MEDIAMTX_SECRET"

if [ "$WRITE_MODE" = true ] && [ ! -f "$ENV_FILE" ]; then
    ( umask 077; cp "$ENV_EXAMPLE" "$ENV_FILE" )
    echo -e "${GREEN}✓ .env created from .env.example${NC}"
fi

missing=0
for key in $KEYS; do
    if ! is_missing_or_placeholder "$(env_value "$key")"; then
        printf '  %-27s %b\n' "$key" "${GRAY}already set, kept${NC}"
        continue
    fi
    missing=$((missing + 1))
    if [ "$WRITE_MODE" = true ]; then
        replace_env_var "$key" "$(generate "$key")" "$ENV_FILE"
        printf '  %-27s %b\n' "$key" "${GREEN}generated${NC}"
    else
        printf '  %-27s %b\n' "$key" "${YELLOW}missing or a placeholder${NC}"
    fi
done
[ -f "$ENV_FILE" ] && chmod 600 "$ENV_FILE" 2>/dev/null || true
echo ""

if [ "$missing" -eq 0 ]; then
    echo -e "${GREEN}✓ Every secret is set. Nothing to do.${NC}"
elif [ "$WRITE_MODE" = false ]; then
    echo -e "Fill them in .env: ${CYAN}./scripts/generate-secrets.sh --write${NC}"
    echo -e "${GRAY}(Values are never printed; secrets already set are never changed.)${NC}"
else
    echo -e "${GREEN}✓ $missing secret(s) written to .env.${NC} ${GRAY}They are not shown; .env is readable by you only.${NC}"
    echo -e "${YELLOW}Keep a backup of .env and never commit it.${NC}"
    echo -e "Start OpenNVR: ${CYAN}./start.sh up${NC}"
fi
echo ""
