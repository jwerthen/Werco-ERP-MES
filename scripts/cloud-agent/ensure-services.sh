#!/usr/bin/env bash
# Start local Postgres 15 + Redis 7 with requirepass. Idempotent.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=common.sh
source "$SCRIPT_DIR/common.sh"

werco_ensure_runtime_dir

# Load REDIS_PASSWORD if secrets already exist.
if [[ -f "$WERCO_ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  set -a
  source "$WERCO_ENV_FILE"
  set +a
fi
REDIS_PASSWORD="${REDIS_PASSWORD:-changeme}"

# --- Postgres -----------------------------------------------------------------
pg_status="$(pg_lsclusters -h 2>/dev/null | awk -v v="$WERCO_PG_VERSION" -v c="$WERCO_PG_CLUSTER" '$1==v && $2==c {print $4; exit}')"
if [[ "${pg_status:-}" != "online" ]]; then
  werco_log "Starting PostgreSQL ${WERCO_PG_VERSION}/${WERCO_PG_CLUSTER}"
  sudo pg_ctlcluster "$WERCO_PG_VERSION" "$WERCO_PG_CLUSTER" start
fi

# Role + database (throwaway local only)
if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='${WERCO_DB_USER}'" | grep -q 1; then
  werco_log "Creating role ${WERCO_DB_USER}"
  sudo -u postgres psql -v ON_ERROR_STOP=1 \
    -c "CREATE USER ${WERCO_DB_USER} WITH PASSWORD '${WERCO_DB_PASSWORD}' SUPERUSER CREATEDB;"
else
  # Keep password in sync with the documented local value (idempotent for agents).
  sudo -u postgres psql -v ON_ERROR_STOP=1 \
    -c "ALTER USER ${WERCO_DB_USER} WITH PASSWORD '${WERCO_DB_PASSWORD}';" >/dev/null
fi

if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='${WERCO_DB_NAME}'" | grep -q 1; then
  werco_log "Creating database ${WERCO_DB_NAME}"
  sudo -u postgres psql -v ON_ERROR_STOP=1 \
    -c "CREATE DATABASE ${WERCO_DB_NAME} OWNER ${WERCO_DB_USER};"
fi

# Extensions used by the app / migrations (safe if already present).
sudo -u postgres psql -d "$WERCO_DB_NAME" -v ON_ERROR_STOP=1 \
  -c "CREATE EXTENSION IF NOT EXISTS pgcrypto;" >/dev/null

# Auth for local TCP (scram) — pg_hba usually already allows scram for host.
export DATABASE_URL="postgresql://${WERCO_DB_USER}:${WERCO_DB_PASSWORD}@127.0.0.1:5432/${WERCO_DB_NAME}"

# --- Redis --------------------------------------------------------------------
# Prefer a dedicated conf so we control requirepass without fighting distro defaults.
mkdir -p "${WERCO_RUNTIME_DIR}/redis-data"
cat >"$WERCO_REDIS_CONF" <<EOF
bind 127.0.0.1
port ${WERCO_REDIS_PORT}
protected-mode yes
requirepass ${REDIS_PASSWORD}
appendonly yes
dir ${WERCO_RUNTIME_DIR}/redis-data
maxmemory-policy noeviction
daemonize yes
pidfile ${WERCO_RUNTIME_DIR}/redis.pid
logfile ${WERCO_RUNTIME_DIR}/redis.log
EOF

if [[ -f "${WERCO_RUNTIME_DIR}/redis.pid" ]] && kill -0 "$(cat "${WERCO_RUNTIME_DIR}/redis.pid")" 2>/dev/null; then
  # Restart if password changed so requirepass matches local.env.
  if ! redis-cli -a "$REDIS_PASSWORD" -p "$WERCO_REDIS_PORT" ping 2>/dev/null | grep -q PONG; then
    werco_log "Restarting Redis (auth mismatch)"
    kill "$(cat "${WERCO_RUNTIME_DIR}/redis.pid")" 2>/dev/null || true
    sleep 1
    redis-server "$WERCO_REDIS_CONF"
  else
    werco_log "Redis already running with correct auth"
  fi
else
  # Stop any conflicting system redis on the same port (best-effort).
  if command -v redis-cli >/dev/null 2>&1; then
    if redis-cli -p "$WERCO_REDIS_PORT" ping 2>/dev/null | grep -q PONG \
      || redis-cli -a "$REDIS_PASSWORD" -p "$WERCO_REDIS_PORT" ping 2>/dev/null | grep -q PONG; then
      werco_log "Stopping conflicting Redis on port ${WERCO_REDIS_PORT}"
      redis-cli -p "$WERCO_REDIS_PORT" shutdown nosave 2>/dev/null || true
      redis-cli -a "$REDIS_PASSWORD" -p "$WERCO_REDIS_PORT" shutdown nosave 2>/dev/null || true
      sudo service redis-server stop 2>/dev/null || true
      sleep 1
    fi
  fi
  werco_log "Starting Redis with requirepass"
  redis-server "$WERCO_REDIS_CONF"
fi

if ! redis-cli -a "$REDIS_PASSWORD" -p "$WERCO_REDIS_PORT" ping 2>/dev/null | grep -q PONG; then
  echo "ERROR: Redis did not accept PING with configured password" >&2
  exit 1
fi

werco_log "Postgres and Redis are ready"
echo "$DATABASE_URL"
