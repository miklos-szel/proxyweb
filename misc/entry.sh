#!/bin/bash
set -eu
umask 077
CONFIG="/app/config/config.yml"

# Load PROXYWEB_* / WEBSERVER_* variables from a .env file if present (or set
# PROXYWEB_ENV_FILE to a custom path). The file is parsed, never executed;
# one optional pair of surrounding quotes is stripped from each value.
env_file="${PROXYWEB_ENV_FILE:-/app/.env}"
if [[ -f "$env_file" ]]; then
    echo "Loading environment variables from ${env_file}"
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%$'\r'}"
        if [[ "$line" =~ ^(PROXYWEB_|WEBSERVER_)[A-Z0-9_]+= ]]; then
            name="${line%%=*}"
            value="${line#*=}"
            if [[ "$value" =~ ^\"(.*)\"$ || "$value" =~ ^\'(.*)\'$ ]]; then
                value="${BASH_REMATCH[1]}"
            fi
            export "$name=$value"
        fi
    done < "$env_file"
fi

# Generate a unique SECRET_KEY for Flask — only when the shipped placeholder
# is still in place. Restarting the container otherwise would invalidate every
# live session on every restart. The sed pattern is anchored to the specific
# placeholder line so a user accidentally typing 12345678901234567890 in an
# unrelated field (e.g. a comment or port) does not get clobbered.
# PROXYWEB_SECRET_KEY, when set, takes precedence over the file anyway.
# The value may be quoted in YAML ("..." or '...') and followed by a comment.
if [[ -w "$CONFIG" ]] && grep -Eq "^[[:space:]]+SECRET_KEY: [\"']?12345678901234567890[\"']?([[:space:]]+#.*)?[[:space:]]*$" "$CONFIG"; then
    secret_key=$(LC_ALL=C tr -dc 'a-zA-Z0-9' </dev/urandom | head -c 32 || true)
    # sed -i renames a temp file over config.yml, which fails on a single-file
    # bind mount: warn instead of aborting the start.
    sed -i -E "s|^([[:space:]]+SECRET_KEY:) [\"']?12345678901234567890[\"']?([[:space:]]+#.*)?[[:space:]]*$|\1 ${secret_key}|" "$CONFIG" \
        || echo "Could not replace the placeholder SECRET_KEY in ${CONFIG}; set PROXYWEB_SECRET_KEY instead." >&2
fi

# Never serve with the public placeholder key: anyone could forge a session.
# If it is still in effect (read-only config, single-file mount, or set
# explicitly), use a random key for this run; sessions then end on restart.
placeholder=12345678901234567890
if [[ "${PROXYWEB_SECRET_KEY:-}" == "$placeholder" ]] || { [[ -z "${PROXYWEB_SECRET_KEY:-}" ]] \
        && grep -Eq "^[[:space:]]+SECRET_KEY: [\"']?${placeholder}[\"']?([[:space:]]+#.*)?[[:space:]]*$" "$CONFIG"; }; then
    PROXYWEB_SECRET_KEY=$(LC_ALL=C tr -dc 'a-zA-Z0-9' </dev/urandom | head -c 48 || true)
    export PROXYWEB_SECRET_KEY
    echo "WARNING: the placeholder SECRET_KEY is still in effect; using a random key for this run." \
         "Set PROXYWEB_SECRET_KEY or make ${CONFIG} writable to keep sessions across restarts." >&2
fi

# The healthcheck runs outside this process, so a WEBSERVER_PORT from .env is
# invisible to it: record the port actually bound in the private state
# directory (never a fixed path in the shared /tmp). Each file is created
# exclusively and renamed into place, so a planted symlink is never followed
# and a failed write never leaves an empty file behind. /app/data is also
# written when PROXYWEB_STATE_DIR (maybe set only in .env) points elsewhere,
# as that is where the healthcheck looks without the variable.
for dir in "${PROXYWEB_STATE_DIR:-/app/data}" /app/data; do
    if mkdir -p "$dir" 2>/dev/null && tmp=$(mktemp "$dir/.proxyweb.port.XXXXXX" 2>/dev/null); then
        { echo "${WEBSERVER_PORT:-5000}" > "$tmp" && mv -f "$tmp" "$dir/proxyweb.port"; } 2>/dev/null \
            || rm -f "$tmp"
    fi
done

# The worker timeout must exceed the longest request: queries stop after
# PROXYWEB_QUERY_SECONDS (30) and a dump after 60 s; gunicorn's default 30 s
# killed the whole worker (and its other threads) mid-request. Heartbeat files
# go to /dev/shm: on a container's overlay /tmp they can stall the worker.
exec gunicorn --no-control-socket --chdir /app wsgi:app --workers "${WEBSERVER_WORKERS:-2}" \
    --threads "${WEBSERVER_THREADS:-2}" --bind "0.0.0.0:${WEBSERVER_PORT:-5000}" \
    --timeout "${WEBSERVER_TIMEOUT:-90}" --graceful-timeout 30 --worker-tmp-dir /dev/shm
