# CI/CD Pipeline Setup Guide

This document explains how to set up and use the GitHub Actions CI/CD pipeline for Werco ERP.

## Overview

The primary workflows covered here are:

1. **ci-cd.yml** - Main CI/CD pipeline (runs on push to main/develop)
2. **pr-check.yml** - Pull request checks (runs on PRs)
3. **e2e.yml** - Playwright E2E suite against a real, seeded full stack (PRs, nightly, manual; deliberately **non-blocking** — see below)
4. **dependency-audit.yml** - Blocking nightly/manual dependency audits for the backend, frontend, and landing site

## Pipeline Stages

### Pull Request Checks (pr-check.yml)

Triggered on: Pull requests to `main` or `develop`

| Stage | Description | Required |
|-------|-------------|----------|
| PR Summary | Records that frontend and backend gates live in `ci-cd.yml` | No |

> **There is no frontend or backend test job here, deliberately.** Until this
> change the workflow carried a `Frontend Checks` job that re-ran ESLint,
> TypeScript, and Jest — already required as `Frontend Linting` and
> `Frontend Tests` in `ci-cd.yml` — plus `npm run build`. The unique production
> build now runs in `Frontend Tests`. Until 2026-08-13 this workflow also
> carried a `Backend Checks` job that ran the whole backend pytest suite
> concurrently with `ci-cd.yml`'s `Backend Tests`. Nothing in `pr-check.yml` is
> a required status check. The backend gate is unchanged and still blocking —
> it just lives in `ci-cd.yml` only.
> `backend/tests/test_ci_workflow_gates.py::TestPrCheckDoesNotDuplicateTheBackendSuite`
> stops the backend duplicate growing back **and** asserts the `ci-cd.yml` gate
> still exists.

### Main CI/CD Pipeline (ci-cd.yml)

Triggered on: **Pull requests to `main`/`develop`, and pushes to `main`/`develop`.**
The PR run is where all five required status checks come from — including the backend
gate, since `pr-check.yml` deliberately has no backend job (see above). The deploy
stages are separately branch-gated to pushes, so a PR run does the full CI and no deploy.

| Stage | Description | Requires |
|-------|-------------|----------|
| Backend Lint | Hash-lock verification, Black, isort, Flake8, MyPy, Bandit | - |
| Backend Tests | Four pytest shards, then an aggregator that keeps the required check name `Backend Tests` and enforces the combined coverage floor | - |
| Frontend Lint | ESLint-config regressions, ESLint, three TypeScript programs | - |
| Frontend Tests | Jest tests, then the production Vite build | - |
| Landing Checks | Type-check optional React source and build the static HTML entry | - |
| Build | Docker images | All lint/test jobs and Landing Checks |
| Security Scan | Trivy, npm audit, pip-audit | Build |
| Deploy Staging | Railway deployment | Security (develop branch) |
| Deploy Production | Railway deployment, then post-deploy health verification | Security (main branch) |

Backend lint/tests install `requirements-dev.lock` with `--require-hashes`; the lint
job runs `python scripts/lock_dependencies.py --check` using the locked uv 0.13.6
compiler. Runtime images and E2E install `requirements.lock`. MyPy enforces five
previously suppressed correctness categories in `app.schemas.*`,
`app.db.tenant_filter`, and `app.services.pdf_text`; other modules keep the existing
baseline. Frontend lint enforces Hook ordering globally and effect dependencies in
shared `components/ui`. See [Development Guide](DEVELOPMENT.md#dependency-updates).

`Landing Checks` is a prerequisite for Docker builds. It runs `npm ci`,
`npm run type-check`, and `npm run build` in `landing/`; it does not replace the
shipped static `index.html` with the optional React source. Adding this workflow job
does not change remote branch-protection settings.

CI's backend test shards also set `RUN_DOCKER_HYGIENE_TESTS=1`: five synthetic Docker
context builds and two Redis memory-pressure tests run in addition to the fast
configuration checks. No real repository credentials or database files enter those
contexts. Local opt-in instructions are in the Development Guide.

The suite already runs under pytest-xdist (`-n auto` in `backend/pytest.ini`) on
in-memory SQLite. A single GitHub-hosted runner still took about 40–50 minutes
for ~21k tests. CI now splits that suite across four shards
(`backend/scripts/pytest_shard.py`). Each shard keeps pytest-xdist. The required
check named `Backend Tests` is an aggregator: it always runs, waits for every
shard, fails unless every shard succeeded, combines the shard coverage data, and
enforces `pytest.ini`'s `--cov-fail-under`. Shard jobs pass `--cov-fail-under=0`
because a slice of the suite cannot meet the suite-wide floor.

`ci-cd.yml` and `pr-check.yml` cancel a superseded **pull request** run of the
same workflow on the same PR. Pull-request runs share a concurrency group keyed
on the PR number. Pushes to `main` / `develop` and `workflow_dispatch` runs,
including production deploys, each get a unique group keyed on `github.run_id`.
That is required because GitHub keeps only one pending run per group and cancels
an older queued run when a newer run joins it, even when `cancel-in-progress` is
false. A shared ref group would therefore cancel a queued push or deploy.
Non-PR runs must not cancel an in-progress or a queued run. Job-level
`production-deploy` concurrency is unchanged and still serializes the production
deploy jobs themselves.

The build stage also requires `backend/Dockerfile.worker` and a non-root,
network-disabled solver smoke. Its manifest artifact binds the compiled shared
TypeScript kernel and pinned Node 22.23.2 runtime. On production releases touching
the backend, shared nesting library, compiler/lockfile or worker infrastructure,
the existing enabled worker deploy path is required before mutation. After the API
release/migration gate, worker upload must be followed by verification of an active
SUCCESS deployment and a fresh matching post-Redis heartbeat before Vercel promotion.
`.github/scripts/worker_release_scope.py` also makes shared-kernel changes defer from
the standalone frontend workflow. Unrelated UI/CSS releases keep that fast path.
Neither the receipt string nor logs without live platform state prove availability.

> **Production auto-deploys from `main`.** A push to `main` (only reachable through a
> merged PR — see Branch Protection below) runs full CI and then deploys to production
> with **no manual approval gate**. The `production` GitHub environment no longer carries
> a required-reviewer rule; the compensating controls are (a) a deployment-branch policy on
> the `production` environment that allows **only `main`** to deploy, and (b) post-deploy
> checks that **fail the job unless the new commit is actually serving** —
> `Verify production is serving this commit` (`ci-cd.yml`) and `Verify the deployed bundle
> is this commit` (`deploy-frontend-production.yml`). Both poll the running service for the
> release SHA the run stamped into the artifact, via `.github/scripts/verify_release.py`.
> Rollback is re-adding the reviewer rule (and/or redeploying a known-good commit).
> _(Governance change 2026-06-22; checks strengthened 2026-08-04 — they previously curl'd
> `/health`, which the **previous** container answers just as happily, so they proved the
> site was up and never that the deploy had landed. See
> [DEPLOYMENT_RUNBOOK.md](DEPLOYMENT_RUNBOOK.md#change-control--production-deploy-model).)_

### E2E Tests (e2e.yml)

Triggered on: PRs to `main`/`develop` (paths-filtered to `backend/**`, `frontend/**`, and
the workflow itself), nightly at 09:00 UTC (3am CST / 4am CDT), and manual dispatch.

The single `Playwright E2E` job boots the full stack inside the runner and runs the
browser suite (`frontend/e2e/*.spec.ts`) against it:

1. `postgres:15-alpine` service container
2. the `scripts/verify_*_postgres.py` verifiers (migrations, fresh bootstrap, the audit-deadlock
   victim), run right after the backend install and **before** Node, `npm ci` and the Playwright
   browser install, so a broken frontend or browser toolchain cannot skip them (order pinned by
   `backend/tests/test_ci_workflow_gates.py`; see
   [DEVELOPMENT.md](./DEVELOPMENT.md) → Database Migrations for what each covers)
3. `python -m scripts.seed_data` — creates the schema and seeds the default company,
   users, work centers, parts, and work orders the specs expect
4. uvicorn with `ENVIRONMENT=test` and `RATE_LIMIT_ENABLED=false` (load-bearing:
   `/api/v1/auth/login` is rate-limited to 5/min and nearly every spec logs in through
   the UI from one IP — with limits on, the suite 429s immediately)
5. Vite dev server (`playwright.config.ts` leaves `webServer` undefined when `CI` is set;
   the workflow boots the app itself)
6. `npx playwright test`

**Credentials are not secrets.** The `E2E_*` env vars are set inline in the workflow to
the throwaway dev-seed users (`admin@werco.com`/`admin123`, `jsmith@werco.com` and
`bwilliams@werco.com` with `password123`) against an ephemeral CI database. The email
overrides are required — `frontend/e2e/fixtures.ts` defaults to `manager@werco.com` /
`operator@werco.com`, which the seed does **not** create. See
[ENVIRONMENT_VARIABLES.md](./ENVIRONMENT_VARIABLES.md) → E2E Testing.

**Pinned runner image (`ubuntu-24.04`, not `ubuntu-latest`).** `npx playwright install
--with-deps` supports only the OS images on Playwright's own support matrix. When GitHub
rolled `ubuntu-latest` to 26.04 (~2026-11-08), Playwright 1.58 refused to install Chromium
and every run, the nightly included, died at the install step without running a test. To
move to a newer image, bump `@playwright/test` to a release that supports it **in the same
change**. `backend/tests/test_ci_workflow_gates.py` fails any workflow job that runs
`playwright install` on a `*-latest` label.

**Intentionally non-blocking.** The job is a separate workflow, not a required status
check, so failures stay visible on PRs without blocking merges until the suite's flake
behavior in CI is known. Promotion path: add the "Playwright E2E" job to the `main`
branch-protection ruleset (github-manager owns that policy change).

**Artifacts:** the Playwright HTML report is always uploaded as `playwright-report`
(14-day retention; download from the run's Artifacts section and open `index.html`).
Backend and Vite server logs upload as `server-logs` on failure only.

**Known follow-up:** the crew-station kiosk station tests self-skip —
`E2E_KIOSK_STATION_ID` / `E2E_KIOSK_PIN` / `E2E_BADGE_A` / `E2E_BADGE_B` are deliberately
unset until the seed provisions a kiosk station + badges (the spec's admin-modal test
still runs).

## Required Secrets

Configure these in GitHub Repository Settings > Secrets and variables > Actions:

### Required Secrets

| Secret | Description | How to Get |
|--------|-------------|------------|
| `RAILWAY_TOKEN` | Railway API token | Railway Dashboard > Account Settings > Tokens |

### Required Variables

Configure in GitHub Repository Settings > Secrets and variables > Actions > Variables:

| Variable | Description | Example |
|----------|-------------|---------|
| `STAGING_URL` | Staging frontend URL | `https://werco-frontend-staging.up.railway.app` |
| `STAGING_API_URL` | Staging API URL | `https://werco-api-staging.up.railway.app` |
| `PRODUCTION_URL` | Production frontend URL | `https://werco-frontend-production.up.railway.app` |
| `PRODUCTION_API_URL` | Production API URL | `https://werco-api-production.up.railway.app` |

## Setup Instructions

### 1. Create Railway Token

```bash
# Login to Railway
railway login

# Generate a token (or use Railway Dashboard)
railway tokens create
```

Save this token as `RAILWAY_TOKEN` in GitHub Secrets.

### 2. Configure GitHub Secrets

1. Go to your GitHub repository
2. Navigate to Settings > Secrets and variables > Actions
3. Click "New repository secret"
4. Add `RAILWAY_TOKEN` with your Railway token

### 3. Configure GitHub Variables

1. In the same settings page, click "Variables" tab
2. Add each of the required variables listed above

### 4. Configure Branch Protection (`main` ruleset)

`main` is protected by a repository **ruleset** (Settings > Rules > Rulesets), enforced as
of 2026-06-22:

- [x] Require a pull request before merging — **0 required approvals** (hands-off /
      merge-when-green; changes still land only via a PR, not a direct push)
- [x] Require status checks to pass before merging (the CI deploy/build checks)
- [x] Block force-pushes (non-fast-forward) and branch deletion
- [x] Repo-admin bypass for emergencies (documented break-glass)

Net effect: every commit that reaches `main` — and therefore every commit that
auto-deploys to production — has passed CI in a PR. Direct pushes to `main` are
PR-gated for non-admins.

### 5. Configure Environments

1. Go to Settings > Environments
2. Create `staging` and `production` environments
3. For `production`:
   - **No required reviewers** — production deploys run automatically on push to `main`
     (removed 2026-06-22; see "Production auto-deploys from `main`" above). Re-adding a
     required reviewer here is the documented rollback if a manual gate is needed again.
   - Set the deployment branch policy to allow **only `main`** to deploy.

## Workflow Triggers

### Automatic Triggers

| Event | Workflow | Action |
|-------|----------|--------|
| PR to main/develop | ci-cd.yml | Full CI — the five required checks (Backend Linting, Backend Tests, Frontend Linting, Frontend Tests, Security Scanning); no deploy |
| PR to main/develop | pr-check.yml | Summary only; frontend and backend gates live in ci-cd.yml |
| PR to main/develop (backend/frontend paths) | e2e.yml | Playwright E2E against seeded full stack (non-blocking) |
| Push to develop | ci-cd.yml | Full CI + deploy to staging |
| Push to main | ci-cd.yml | Full CI + deploy to production |
| Nightly, 09:00 UTC | e2e.yml | Playwright E2E against seeded full stack |

### Manual Triggers

You can manually trigger the CI/CD pipeline:

1. Go to Actions tab in GitHub
2. Select "CI/CD Pipeline"
3. Click "Run workflow"
4. Select branch and deploy target

"E2E Tests" supports the same `workflow_dispatch` flow (steps 1–3, selecting "E2E Tests").

## Local Development Integration

### Pre-commit Hooks

Pre-commit checks file validity, merge conflicts, large files, and private keys.
Lint, formatting, typing, and test gates are CI-owned and run separately:

```bash
# Install the locked development tools first (from the repository root)
python -m pip install --require-hashes -r backend/requirements-dev.lock

# Install hooks
pre-commit install

# Run manually
pre-commit run --all-files
```

### Running Checks Locally

```bash
# Backend
cd backend
python -m pip install --require-hashes -r requirements-dev.lock
python scripts/lock_dependencies.py --check
black --check --config=.black app tests
isort --check-only --settings-path=.isort.cfg app tests
flake8 app --max-line-length=120
mypy app --config-file=mypy.ini
bandit -r app -s B101 -ll
pytest tests/ -v --cov=app

# Frontend
cd ../frontend
npm ci
npm run lint -- --max-warnings=0
npm run type-check
npm test
npm run build

# Landing site
cd ../landing
npm ci
npm run type-check
npm run build
npm run audit:ci
```

## Troubleshooting

### Pipeline Failed: Backend Tests

1. Check the shard logs (`Backend Tests shard N/4`) and the `Backend Tests` aggregator
2. Run tests locally: `pytest tests/ -v`
3. Common issues:
   - Missing environment variables
   - In-memory SQLite fixture/bootstrap errors (the separate E2E workflow uses PostgreSQL)
   - Missing dependencies
   - The aggregator fails the combined coverage floor even when every shard is green
   - `tests/test_prompt_drift_guard.py` fails in one of two ways:
     - a prompt, tool schema, request layout or default model changed without a version
       bump, a prompt `CHANGELOG.md` line and an **appended** `prompt_lock.json` entry;
     - an existing lock entry was edited.

     Each shard checks out with `fetch-depth: 2` and exports `PROMPT_LOCK_BASE_REF=HEAD^1`, the
     first parent of the tested commit (on a pull request, the base-branch commit the PR was
     merged onto). If that ref does not resolve, the append-only check fails in CI rather
     than skipping. See [DEVELOPMENT.md](DEVELOPMENT.md) → Testing → Prompt-drift guard.

### Pipeline Failed: Frontend Build

1. Check build output in logs
2. Run locally: `npm run build`
3. Common issues:
   - TypeScript errors
   - Missing dependencies
   - Environment variable issues

### Deployment Failed

1. Check Railway token is valid
2. Verify service names match your Railway setup
3. Check Railway logs for deployment errors

### Security Scan Warnings

Security scans may show warnings that don't fail the build:
- `npm audit` findings below **high** severity (the frontend gate blocks only
  high/critical), plus a non-fatal warning for any stale allowlist entry
- `pip-audit --require-hashes -r requirements-dev.lock` for Python packages
  (scoped to the app's dependency set), plus `--ignore-vuln PYSEC-2026-1325` for
  the one accepted backend suppression — there is no backend allowlist file, so
  that flag and
  [Security Advisory Suppressions](SECURITY_ADVISORY_SUPPRESSIONS.md) are its
  only record

Review these periodically and update dependencies.

`npm run audit:ci` exits nonzero on any unallowlisted frontend high/critical advisory.
The copy in `ci-cd.yml` is advisory (`continue-on-error`); the separate nightly/manual
`dependency-audit.yml` enforces it. That workflow also runs the landing site's
`npm audit --audit-level=high` gate and the backend hash-lock audit. The frontend
allowlist is currently empty following the September 13 dependency cleanup. See
[Security Advisory Suppressions](SECURITY_ADVISORY_SUPPRESSIONS.md).

## Customization

### Adjusting Coverage Requirements

The backend floor lives in **`backend/pytest.ini`** (`addopts` → `--cov-fail-under`,
currently **78**, against ~94% actual on the full suite). That file is the source of
truth. CI shards pass `--cov-fail-under=0` because a slice cannot meet the suite
floor; the `Backend Tests` aggregator combines shard coverage and enforces the
`pytest.ini` value via `.github/scripts/enforce_backend_coverage.py`.

A CLI `--cov-fail-under` **overrides** `addopts`. Any workflow value other than the
shard `0` must equal `pytest.ini`'s floor:
`backend/tests/test_ci_workflow_gates.py` asserts that, and that the floor is never
lowered. The frontend equivalent is `frontend/jest.config.js` →
`coverageThreshold.global` (statements 52 / branches 43 / functions 38 / lines 52),
pinned by the same test file. Jest still runs with `--coverage` so those thresholds
apply.

### Adding Slack Notifications

Add to the `notify` job:

```yaml
- name: Slack Notification
  uses: 8398a7/action-slack@v3
  with:
    status: ${{ job.status }}
    fields: repo,message,commit,author
  env:
    SLACK_WEBHOOK_URL: ${{ secrets.SLACK_WEBHOOK }}
```

### Promoting E2E Tests to a Required Check

E2E tests already run in CI via `e2e.yml` (see "E2E Tests (e2e.yml)" above) but are
intentionally not a required status check. Once the suite has demonstrated stable
(non-flaky) behavior in CI, promote it by adding the "Playwright E2E" job to the required
status checks in the `main` branch-protection ruleset (Settings > Rules > Rulesets).

## Cost Considerations

GitHub Actions is free for public repositories. For private repos:

- Free tier: 2,000 minutes/month
- Average pipeline run: ~5-10 minutes
- Estimated runs: 200-400/month with free tier

## Related Documentation

- [Deployment Runbook](./DEPLOYMENT_RUNBOOK.md)
- [Development Guide](./DEVELOPMENT.md)
- [Production Checklist](./PRODUCTION_CHECKLIST.md)
