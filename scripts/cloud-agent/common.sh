#!/usr/bin/env bash
# Shared helpers for Werco ERP-MES Cloud Agent environment scripts.
# Sourced by base-install.sh, install.sh, and start.sh.

set -euo pipefail

WERCO_RUNTIME_DIR="${WERCO_RUNTIME_DIR:-/opt/werco-cloud-agent}"
WERCO_ENV_FILE="${WERCO_ENV_FILE:-$WERCO_RUNTIME_DIR/local.env}"
WERCO_VENV="${WERCO_VENV:-$WERCO_RUNTIME_DIR/venv}"
WERCO_PG_VERSION="${WERCO_PG_VERSION:-15}"
WERCO_PG_CLUSTER="${WERCO_PG_CLUSTER:-main}"
WERCO_DB_NAME="${WERCO_DB_NAME:-werco_erp}"
WERCO_DB_USER="${WERCO_DB_USER:-werco_user}"
WERCO_DB_PASSWORD="${WERCO_DB_PASSWORD:-werco_local_dev}"
WERCO_REDIS_CONF="${WERCO_REDIS_CONF:-$WERCO_RUNTIME_DIR/redis.conf}"
WERCO_REDIS_PORT="${WERCO_REDIS_PORT:-6379}"
WERCO_API_PORT="${WERCO_API_PORT:-8000}"
WERCO_FRONTEND_PORT="${WERCO_FRONTEND_PORT:-3000}"

# Repo root: works in this agent VM (/workspace) and in environment builds
# (/agent/repos/Werco-ERP-MES). Prefer an explicit WERCO_REPO_ROOT when set.
werco_detect_repo_root() {
  if [[ -n "${WERCO_REPO_ROOT:-}" && -d "$WERCO_REPO_ROOT/backend" ]]; then
    printf '%s\n' "$WERCO_REPO_ROOT"
    return 0
  fi
  local candidate
  for candidate in \
    "/agent/repos/Werco-ERP-MES" \
    "/workspace" \
    "$(cd "$(dirname "${BASH_SOURCE[1]:-${BASH_SOURCE[0]}}")/../.." && pwd)"; do
    if [[ -d "$candidate/backend" && -d "$candidate/frontend" ]]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  echo "ERROR: could not locate Werco-ERP-MES repository root" >&2
  return 1
}

werco_cd_repo() {
  local root
  root="$(werco_detect_repo_root)"
  cd "$root" || exit $?
  export WERCO_REPO_ROOT="$root"
}

werco_ensure_runtime_dir() {
  if [[ ! -d "$WERCO_RUNTIME_DIR" ]]; then
    if mkdir -p "$WERCO_RUNTIME_DIR" 2>/dev/null; then
      :
    else
      sudo mkdir -p "$WERCO_RUNTIME_DIR"
      sudo chown "$(id -u):$(id -g)" "$WERCO_RUNTIME_DIR"
    fi
  fi
}

werco_log() {
  printf '[werco-cloud-agent] %s\n' "$*"
}

werco_have_cmd() {
  command -v "$1" >/dev/null 2>&1
}

# Canonical throwaway local Postgres URL. Never inherit DATABASE_URL from the
# ambient environment — a Cloud Agent VM must not touch Supabase / production.
werco_local_database_url() {
  printf 'postgresql://%s:%s@127.0.0.1:5432/%s\n' \
    "$WERCO_DB_USER" "$WERCO_DB_PASSWORD" "$WERCO_DB_NAME"
}

# Refuse unless the URL is explicitly the local throwaway Postgres.
werco_assert_local_database_url() {
  local url="${1:-}"
  local expected
  expected="$(werco_local_database_url)"
  if [[ "$url" != "$expected" ]]; then
    echo "ERROR: refusing non-local DATABASE_URL (got '${url%%@*}@…')." >&2
    echo "Cloud Agent scripts only use ${expected}." >&2
    return 1
  fi
  case "$url" in
    *supabase*|*wercomfg*|*railway*|*amazonaws.com*|*pooler.*)
      echo "ERROR: DATABASE_URL looks remote/hosted; refusing." >&2
      return 1
      ;;
  esac
}
