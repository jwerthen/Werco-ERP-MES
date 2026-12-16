#!/usr/bin/env bash
# Idempotent Cloud Agent install: secrets, Python venv + hashed deps, frontend npm ci.
# Does NOT start long-running servers (that is start.sh).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=common.sh
source "$SCRIPT_DIR/common.sh"

werco_cd_repo
werco_ensure_runtime_dir
export PATH="/usr/local/bin:${HOME}/.local/bin:${PATH}"

werco_log "Repo root: $WERCO_REPO_ROOT"
werco_log "Python: $(python3.11 --version) | Node: $(node --version)"

bash "$SCRIPT_DIR/generate-secrets.sh"

# --- Backend venv + hashed lock ------------------------------------------------
if [[ ! -d "$WERCO_VENV" ]]; then
  werco_log "Creating venv at $WERCO_VENV"
  python3.11 -m venv "$WERCO_VENV"
fi
# shellcheck disable=SC1090
source "$WERCO_VENV/bin/activate"
python -m pip install --upgrade pip wheel setuptools
werco_log "Installing backend requirements-dev.lock (hashed)"
python -m pip install --require-hashes -r "$WERCO_REPO_ROOT/backend/requirements-dev.lock"

# Convenience symlink so agents can find the venv quickly
ln -sfn "$WERCO_VENV" "$WERCO_REPO_ROOT/.venv" 2>/dev/null || true
ln -sfn "$WERCO_VENV" "$WERCO_REPO_ROOT/backend/.venv" 2>/dev/null || true

# --- Frontend ------------------------------------------------------------------
werco_log "Installing frontend deps (npm ci)"
(
  cd "$WERCO_REPO_ROOT/frontend"
  npm ci
)

# Landing is optional for day-to-day ERP work; install when present for CI parity.
if [[ -f "$WERCO_REPO_ROOT/landing/package-lock.json" ]]; then
  werco_log "Installing landing deps (npm ci)"
  (
    cd "$WERCO_REPO_ROOT/landing"
    npm ci
  )
fi

# Pre-commit hooks (validity/secrets only) — best-effort.
if [[ -f "$WERCO_REPO_ROOT/.pre-commit-config.yaml" ]]; then
  werco_log "Installing pre-commit hooks"
  python -m pip install pre-commit >/dev/null
  (
    cd "$WERCO_REPO_ROOT"
    pre-commit install >/dev/null || true
  )
fi

werco_log "install complete"
