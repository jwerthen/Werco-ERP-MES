#!/usr/bin/env bash
# Per-boot Cloud Agent start: local Postgres + Redis, DB bootstrap/seed,
# API (uvicorn), frontend (Vite on :3000), ARQ worker. Idempotent for forked agents.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=common.sh
source "$SCRIPT_DIR/common.sh"

werco_cd_repo
werco_ensure_runtime_dir
export PATH="/usr/local/bin:${HOME}/.local/bin:${PATH}"

if [[ ! -f "$WERCO_ENV_FILE" ]]; then
  bash "$SCRIPT_DIR/generate-secrets.sh"
fi
# shellcheck disable=SC1090
set -a
source "$WERCO_ENV_FILE"
set +a

# FORCE the local throwaway URL — never inherit a remote DATABASE_URL (Codex P1).
LOCAL_DATABASE_URL="$(werco_local_database_url)"
export DATABASE_URL="$LOCAL_DATABASE_URL"
werco_assert_local_database_url "$DATABASE_URL"
export ALLOW_NON_SUPABASE_DATABASE=true
export ENVIRONMENT=development
unset SUPABASE_DATABASE_URL SUPABASE_POSTGRES_URL SUPABASE_URL SUPABASE_PROJECT_REF \
  SUPABASE_DB_PASSWORD SUPABASE_DB_HOST SUPABASE_DB_USER POSTGRES_URL POSTGRES_PRISMA_URL \
  POSTGRES_URL_NON_POOLING POSTGRES_URL_NO_SSL DIRECT_URL POSTGRES_HOST POSTGRES_USER \
  POSTGRES_PASSWORD POSTGRES_DATABASE POSTGRES_DB PGHOSTADDR PGSERVICE 2>/dev/null || true

bash "$SCRIPT_DIR/ensure-services.sh" >/dev/null

# Bootstrap / migrate / seed when needed (no-op if already done).
if [[ -x "${WERCO_VENV}/bin/python" ]]; then
  bash "$SCRIPT_DIR/bootstrap-db.sh"
else
  werco_log "WARNING: venv missing — skipping DB bootstrap (run install.sh)"
fi

mkdir -p "$WERCO_RUNTIME_DIR/logs"

start_tmux() {
  local name="$1"
  local cmd="$2"
  local logfile="$WERCO_RUNTIME_DIR/logs/${name}.log"
  if tmux has-session -t "=$name" 2>/dev/null; then
    werco_log "tmux session '$name' already running"
    return 0
  fi
  werco_log "Starting tmux session '$name'"
  # Login shell so /etc/profile.d PATH applies; tee keeps a boot log.
  tmux new-session -d -s "$name" -c "$WERCO_REPO_ROOT" \
    "bash -lc $(printf '%q' "set -a; source '$WERCO_ENV_FILE'; set +a; export DATABASE_URL='$DATABASE_URL' ALLOW_NON_SUPABASE_DATABASE=true ENVIRONMENT=development; $cmd 2>&1 | tee -a '$logfile'")"
}

VENV_BIN="${WERCO_VENV}/bin"
if [[ -x "$VENV_BIN/uvicorn" ]]; then
  start_tmux "werco-api" \
    "cd '$WERCO_REPO_ROOT/backend' && exec '$VENV_BIN/uvicorn' app.main:app --host 0.0.0.0 --port $WERCO_API_PORT --reload"
  start_tmux "werco-worker" \
    "cd '$WERCO_REPO_ROOT/backend' && exec '$VENV_BIN/arq' app.worker.WorkerSettings"
else
  werco_log "WARNING: backend venv incomplete — API/worker not started"
fi

if [[ -d "$WERCO_REPO_ROOT/frontend/node_modules" ]]; then
  start_tmux "werco-frontend" \
    "cd '$WERCO_REPO_ROOT/frontend' && exec npm run dev -- --host 0.0.0.0 --port $WERCO_FRONTEND_PORT"
else
  werco_log "WARNING: frontend node_modules missing — UI not started"
fi

# Readiness wait (best-effort; start itself must exit for start-user.status=0)
werco_log "Waiting for API health on :$WERCO_API_PORT"
for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:${WERCO_API_PORT}/health" >/dev/null 2>&1; then
    werco_log "API is healthy"
    break
  fi
  sleep 1
done

werco_log "Waiting for frontend on :$WERCO_FRONTEND_PORT"
for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:${WERCO_FRONTEND_PORT}/" >/dev/null 2>&1; then
    werco_log "Frontend is responding"
    break
  fi
  sleep 1
done

werco_log "start complete (api :$WERCO_API_PORT, frontend :$WERCO_FRONTEND_PORT)"
tmux ls 2>/dev/null || true
