# Cloud Agents (Grok Build)

How to develop Werco ERP-MES inside a Cursor / Grok Build Cloud Agent VM. This environment is
configured so a fresh agent boots ready to install deps, run tests, migrate a **local** Postgres,
and run the full stack (API + Vite frontend + ARQ worker) with **zero** manual steps and **no**
connection to production Supabase / Railway / wercomfg.app.

Environment config lives in [`.cursor/environment.json`](../.cursor/environment.json). The
scripts under [`scripts/cloud-agent/`](../scripts/cloud-agent/) implement `baseInstall`,
`install`, and `start`.

## Hard rules

1. **Local database only.** Use the throwaway Postgres 15 that the start script runs inside the
   VM. `start.sh` / `bootstrap-db.sh` **force**
   `postgresql://werco_user:werco_local_dev@127.0.0.1:5432/werco_erp` and refuse anything else —
   an inherited remote `DATABASE_URL` is ignored. Do not put a Supabase URL or credential
   anywhere in the VM, PR, or chat.
2. **Stub outside services.** Leave `ANTHROPIC_API_KEY` and `SENTRY_DSN` empty. SMTP points at
   `127.0.0.1:1025` (nothing listens; nothing sends). Secrets
   (`SECRET_KEY`, `REFRESH_TOKEN_SECRET_KEY`, `WEBHOOK_ENCRYPTION_KEY`, `REDIS_PASSWORD`) are
   generated once into `/opt/werco-cloud-agent/local.env` at install time.
   `WEBHOOK_ENCRYPTION_KEY` is a Fernet key (url-safe base64 of 32 random bytes) made with the
   Python stdlib only. `generate-secrets.sh` runs `python3.11 -I -S` and never imports
   `cryptography`, so Ubuntu's system `cryptography` / `cffi` are not loaded before the venv exists.
3. **Never deploy.** Do not touch Railway, Vercel production, or wercomfg.app from a Cloud Agent
   unless the human explicitly asks for a production change outside this environment setup.

## What the environment runs

| Layer | Version / image | Notes |
| --- | --- | --- |
| OS | Ubuntu 24.04 | Grok Build default |
| Python | **3.11** | Matches CI `PYTHON_VERSION` |
| Node | **22** | Matches CI `NODE_VERSION` |
| Postgres | **15** (native, PGDG) | Matches CI `e2e.yml` `postgres:15-alpine` |
| Redis | **7** with `requirepass` | Matches `docker-compose.yml` |

Backend unit/API tests still run on **in-memory SQLite** the way CI's "Backend Tests" job does
(see `docs/DEVELOPMENT.md` → Testing → "Why the tests run on SQLite"). The local Postgres is for
Alembic, app boot, seed data, and optional Postgres verifiers — not for substituting the pytest
suite's engine.

## Boot lifecycle

1. **`baseInstall`** (`scripts/cloud-agent/base-install.sh`) — system packages: Python 3.11,
   PostgreSQL 15, Redis, build headers. Runs on environment builds; rarely changes.
2. **`install`** (`scripts/cloud-agent/install.sh`) — generate local secrets (once), create
   `/opt/werco-cloud-agent/venv`, `pip install --require-hashes -r requirements-dev.lock`,
   `npm ci` in `frontend/` (and `landing/`).
3. **`start`** (`scripts/cloud-agent/start.sh`) — start Postgres + Redis, bootstrap schema if
   needed (`create_all` → `alembic stamp 058_process_sheets` → `alembic upgrade head`), seed
   demo data + extras, then launch tmux sessions:
   - `werco-api` — uvicorn on `:8000`
   - `werco-frontend` — Vite on `:3000`
   - `werco-worker` — `arq app.worker.WorkerSettings`

If you need to re-run a phase by hand inside an already-booted VM:

```bash
bash scripts/cloud-agent/base-install.sh   # usually unnecessary after a build
bash scripts/cloud-agent/install.sh        # after dependency lock changes
bash scripts/cloud-agent/start.sh          # services + app (idempotent)
```

Logs: `/opt/werco-cloud-agent/logs/`. Secrets / redis conf: `/opt/werco-cloud-agent/`.

## Seed login (demo tenant)

Created by `python -m scripts.seed_data` plus `scripts/cloud-agent/seed_demo_extras.py`
(late/blocked work orders and sample NCRs).

| Role | Email | Password |
| --- | --- | --- |
| Admin (superuser) | `admin@werco.com` | `admin123` |
| Manager | `jsmith@werco.com` | `password123` |
| Supervisor | `mjohnson@werco.com` | `password123` |
| Operator | `bwilliams@werco.com` | `password123` |
| Quality | `sjones@werco.com` | `password123` |
| Operator | `dwilson@werco.com` | `password123` |

Company: **Werco Manufacturing** (`werco`). Extras include `WO-CLOUD-LATE-001`,
`WO-CLOUD-BLOCKED-001`, and `NCR-CLOUD-001`…`003`.

These passwords are intentionally weak demo credentials and are **refused** against production /
Supabase by the seed script.

## Commands — match CI exactly

Run from the directories shown. Prefer the Cloud Agent venv:

```bash
source /opt/werco-cloud-agent/venv/bin/activate   # or backend/.venv
```

### Backend (`backend/`)

```bash
# Full suite (SQLite in-memory; same as ci-cd "Backend Tests")
pytest

# Single file / test
pytest tests/test_work_orders.py --no-cov
pytest tests/test_work_orders.py::test_create_work_order --no-cov

# Lint / format / type / security (ci-cd.yml Backend Linting)
black --check --diff --config=.black app tests
isort --check-only --diff --settings-path=.isort.cfg app tests
flake8 app --max-line-length=120
mypy app --config-file=mypy.ini
bandit -r app -s B101 -ll

# Migrations against the local Postgres (after start.sh has bootstrapped once)
alembic upgrade head
alembic current
```

Optional Postgres fidelity checks (need the local DB up; same family as `e2e.yml`):

```bash
export DATABASE_URL=postgresql://werco_user:werco_local_dev@127.0.0.1:5432/werco_erp
export ALLOW_NON_SUPABASE_DATABASE=true
python -m scripts.verify_fresh_bootstrap_postgres   # uses a scratch DB; safe
```

### Frontend (`frontend/`)

```bash
npm test
npm run lint -- --max-warnings=0
npm run type-check
npm run build
```

### Landing (`landing/`)

```bash
npm run type-check
npm run build
```

### Pre-commit (repo root)

```bash
pre-commit run --all-files
```

## App URLs

| Service | URL |
| --- | --- |
| Frontend | http://localhost:3000 |
| API | http://localhost:8000 |
| OpenAPI | http://localhost:8000/docs |
| Health | http://localhost:8000/health |

## PR expectations for Cloud Agents

1. Open a PR against **`main`** (feature branch under `cursor/…`).
2. **CI must be green**: both `ci-cd` and `pr-check` workflows.
3. PR body must include:
   - a short **summary** of the change,
   - a **test plan** listing the exact commands you ran and their results,
   - **screenshots** (or a short recording) for any UI change.
4. The repo **definition of done** still applies (see `CLAUDE.md`):
   - tests added/updated for changed behavior,
   - docs updated when API / RBAC / env vars / deploy steps change,
   - compliance review for auth, tenancy, deletion, or audit-writing paths,
   - new tables get RLS (and the migration guards that CI enforces).

## Troubleshooting

- **`ALLOW_NON_SUPABASE_DATABASE`**: must be `true` for the local URL. `start.sh` / `bootstrap-db.sh`
  set it; if you export env by hand, include it.
- **Bare `alembic upgrade head` on an empty DB fails** — use `scripts/cloud-agent/bootstrap-db.sh`
  (or the documented `create_all` → stamp `058_process_sheets` → upgrade path).
- **Redis auth errors**: Redis is started with `requirepass` from `local.env`. Rebuild secrets only
  by deleting `/opt/werco-cloud-agent/local.env` and re-running install/start (destroys the old
  password; restart Redis via `ensure-services.sh`).
- **Port in use after fork**: `start.sh` skips existing tmux sessions (`werco-api`,
  `werco-frontend`, `werco-worker`).
