# Cloud Agent scripts

Idempotent helpers used by [`.cursor/environment.json`](../../.cursor/environment.json).

| Script | Phase | Purpose |
| --- | --- | --- |
| `base-install.sh` | `baseInstall` | Python 3.11, Postgres 15, Redis 7, Node 22 if needed |
| `install.sh` | `install` | Secrets, venv + hashed pip lock, `npm ci` |
| `start.sh` | `start` | Postgres/Redis, bootstrap+seed, API/frontend/worker tmux |
| `ensure-services.sh` | (internal) | Start local Postgres + Redis with requirepass |
| `generate-secrets.sh` | (internal) | One-time throwaway secrets → `/opt/werco-cloud-agent/local.env` (stdlib Fernet key; no system `cryptography`) |
| `bootstrap-db.sh` | (internal) | `create_all` → stamp `058` → `upgrade head` → seed |
| `seed_demo_extras.py` | (internal) | Late/blocked WOs + sample NCRs on top of `scripts.seed_data` |

See [`docs/CLOUD_AGENTS.md`](../../docs/CLOUD_AGENTS.md) for agent-facing instructions.
