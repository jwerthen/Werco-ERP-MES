#!/usr/bin/env bash
# System packages and toolchains for Werco ERP-MES Cloud Agent VMs.
# Intended for environment.json baseInstall. Idempotent. Must terminate.
#
# Pins: Python 3.11 (CI PYTHON_VERSION), PostgreSQL 15 (CI e2e.yml postgres:15),
# Redis 7 (docker-compose redis:7), Node 22 when missing (CI NODE_VERSION).

set -euo pipefail

# baseInstall may start at /agent; always leave repo-relative assumptions behind.
cd /tmp

export DEBIAN_FRONTEND=noninteractive

werco_log() { printf '[werco-cloud-agent:base] %s\n' "$*"; }

werco_log "Refreshing apt indexes"
sudo apt-get update -qq

werco_log "Installing apt prerequisites"
sudo apt-get install -y --no-install-recommends \
  ca-certificates curl gnupg lsb-release software-properties-common \
  build-essential libpq-dev git \
  >/dev/null

# --- Python 3.11 (deadsnakes) -------------------------------------------------
if ! command -v python3.11 >/dev/null 2>&1; then
  werco_log "Adding deadsnakes PPA for Python 3.11"
  sudo add-apt-repository -y ppa:deadsnakes/ppa >/dev/null
  sudo apt-get update -qq
fi
werco_log "Ensuring Python 3.11 + venv/dev headers"
sudo apt-get install -y --no-install-recommends \
  python3.11 python3.11-venv python3.11-dev \
  >/dev/null
sudo ln -sfn "$(command -v python3.11)" /usr/local/bin/python3.11

if ! python3.11 -m pip --version >/dev/null 2>&1; then
  werco_log "Bootstrapping pip for Python 3.11"
  curl -fsSL https://bootstrap.pypa.io/get-pip.py -o /tmp/get-pip.py
  python3.11 /tmp/get-pip.py
fi
# Login shells must find pip without relying on ~/.bashrc (skipped when non-interactive).
if [[ -x "$HOME/.local/bin/pip3.11" ]]; then
  sudo ln -sfn "$HOME/.local/bin/pip3.11" /usr/local/bin/pip3.11
fi
if [[ -x "$HOME/.local/bin/pip" ]]; then
  sudo ln -sfn "$HOME/.local/bin/pip" /usr/local/bin/pip
fi
printf 'export PATH="/usr/local/bin:$HOME/.local/bin:$PATH"\n' | sudo tee /etc/profile.d/werco-cloud-agent.sh >/dev/null

# --- PostgreSQL 15 (PGDG) -----------------------------------------------------
if ! dpkg -s postgresql-15 >/dev/null 2>&1; then
  werco_log "Adding PGDG apt repo for PostgreSQL 15"
  curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    | sudo gpg --dearmor -o /usr/share/keyrings/postgresql.gpg
  echo "deb [signed-by=/usr/share/keyrings/postgresql.gpg] http://apt.postgresql.org/pub/repos/apt $(lsb_release -cs)-pgdg main" \
    | sudo tee /etc/apt/sources.list.d/pgdg.list >/dev/null
  sudo apt-get update -qq
fi
werco_log "Ensuring PostgreSQL 15 client + server"
sudo apt-get install -y --no-install-recommends \
  postgresql-15 postgresql-client-15 \
  >/dev/null

# --- Redis 7 ------------------------------------------------------------------
werco_log "Ensuring Redis server"
sudo apt-get install -y --no-install-recommends redis-server >/dev/null

# --- Node 22 (only if missing / wrong major) ----------------------------------
need_node=0
if ! command -v node >/dev/null 2>&1; then
  need_node=1
else
  node_major="$(node -v | sed -E 's/^v([0-9]+).*/\1/')"
  if [[ "$node_major" != "22" ]]; then
    need_node=1
  fi
fi
if [[ "$need_node" -eq 1 ]]; then
  NODE_VERSION="22.24.0"
  werco_log "Installing Node.js ${NODE_VERSION} into /usr/local"
  curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz" \
    | sudo tar -xJ -C /usr/local --strip-components=1 --no-same-owner
fi

# Runtime directory for secrets, venv, redis conf, logs
sudo mkdir -p /opt/werco-cloud-agent
sudo chown "$(id -u):$(id -g)" /opt/werco-cloud-agent

werco_log "Versions:"
python3.11 --version
node --version
npm --version
psql --version | head -1
redis-server --version | head -1
werco_log "base-install complete"
