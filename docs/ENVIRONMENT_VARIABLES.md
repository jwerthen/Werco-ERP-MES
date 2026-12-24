# Environment Variables Reference

This document describes all environment variables used by Werco ERP. Use this as a reference when configuring your development or production environment.

## Quick Start

1. Copy `.env.example` to `.env` in the project root
2. Copy `backend/.env.example` to `backend/.env`
3. Copy `frontend/.env.example` to `frontend/.env`
4. Fill in required values (marked with *)

## Backend Configuration

### Database

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `DATABASE_URL` | Yes* | - | Supabase Postgres connection string from Project Settings > Database. Format: `postgresql://user:password@host:port/database` |
| `DATABASE_PROVIDER` | No | `supabase` | Database provider label used by health checks and deployment validation |
| `SUPABASE_DATABASE_URL` | No | - | Supabase Postgres URL alias; overrides a non-Supabase `DATABASE_URL` if injected by the platform |
| `SUPABASE_POSTGRES_URL` | No | - | Supabase Postgres URL alias; overrides a non-Supabase `DATABASE_URL` if injected by the platform |
| `POSTGRES_URL` | No | - | Common Supabase/Vercel Postgres URL alias; overrides a non-Supabase `DATABASE_URL` when it points to Supabase |
| `POSTGRES_PRISMA_URL` | No | - | Common pooled Postgres URL alias; used when it points to Supabase |
| `POSTGRES_URL_NON_POOLING` | No | - | Common direct Postgres URL alias; used when it points to Supabase |
| `SUPABASE_URL` | No | - | Supabase project URL, used to derive the project ref when `DATABASE_URL` is omitted |
| `SUPABASE_PROJECT_REF` | No | - | Supabase project ref, used with `SUPABASE_DB_PASSWORD` to build a direct Postgres URL |
| `SUPABASE_DB_PASSWORD` | No | - | Supabase database password, used when `DATABASE_URL` is omitted |
| `SUPABASE_DB_HOST` | No | `aws-1-us-west-2.pooler.supabase.com` | Supabase database host override |
| `SUPABASE_DB_PORT` | No | `5432` | Supabase database port |
| `SUPABASE_DB_NAME` | No | `postgres` | Supabase database name |
| `SUPABASE_DB_USER` | No | `postgres` | Supabase database user |

### Connection Pool

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `DB_POOL_SIZE` | No | `5` | Number of persistent connections to maintain |
| `DB_MAX_OVERFLOW` | No | `10` | Max additional connections when pool is exhausted |
| `DB_POOL_TIMEOUT` | No | `30` | Seconds to wait for connection from pool |
| `DB_POOL_RECYCLE` | No | `1800` | Recycle connections after N seconds (default 30 min) |
| `DB_POOL_PRE_PING` | No | `true` | Test connections before use (handles stale connections) |

**Pool Sizing Guide:**
- **Development**: `pool_size=5, max_overflow=5` (10 max connections)
- **Production (small)**: `pool_size=10, max_overflow=10` (20 max connections)
- **Production (large)**: `pool_size=20, max_overflow=20` (40 max connections)

**Note:** Total max connections = `pool_size + max_overflow`. Ensure your PostgreSQL `max_connections` setting can accommodate this plus any other applications.

**Examples:**
```bash
# Supabase direct connection
DATABASE_URL=postgresql://postgres.meatfdvteugbeksckgqg:<your-supabase-db-pass>@aws-1-us-west-2.pooler.supabase.com:5432/postgres

# Supabase pooler/session connection, if provided by your project
DATABASE_URL=postgresql://postgres.<project-ref>:<your-supabase-db-pass>@<pooler-host>.pooler.supabase.com:5432/postgres

# Build from project settings instead of DATABASE_URL
SUPABASE_PROJECT_REF=meatfdvteugbeksckgqg
SUPABASE_DB_PASSWORD=<your-supabase-db-pass>
```

### Security

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `SECRET_KEY` | Yes* | - | JWT signing key. Must be at least 32 characters. Generate with: `python -c "import secrets; print(secrets.token_urlsafe(64))"`. Also signs the display, signin, kiosk and long-lived **API** tokens — rotating it invalidates every API token at once (by design; re-mint them). It also keys the HMAC on the two-hour laser-nest parts `ai_read_token` (PR 6d), so a rotation voids any AI read not yet imported — read the PDF with AI again |
| `REFRESH_TOKEN_SECRET_KEY` | Yes* | - | Separate key for refresh tokens. Use different value from SECRET_KEY. It signs refresh tokens only, so rotating it signs every person out once (each refresh token is refused) while access, API, wallboard display and kiosk tokens keep working; the floor-PIN rollout relies on this ([DEPLOYMENT.md → migration 130](DEPLOYMENT.md#floor-pin-for-badge-sign-on-migration-130)) |
| `ALGORITHM` | No | `HS256` | JWT algorithm. Options: HS256, HS384, HS512 |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | No | `15` | Access token lifetime in minutes |
| `REFRESH_TOKEN_EXPIRE_DAYS` | No | `7` | Refresh token lifetime in days |
| `SESSION_ABSOLUTE_TIMEOUT_HOURS` | No | `168` | Session ceiling stamped into each refresh token at mint time. In practice this bounds an **idle** window, not total session life — see the note below |
| `ALLOW_DB_RESET` | No | `false` | Arms the destructive `POST /auth/reset-database`. **Leave unset in every real environment** — see the note below |

> **What `SESSION_ABSOLUTE_TIMEOUT_HOURS` actually bounds.** `create_refresh_token`
> (`app/core/security.py`) stamps an `absolute_timeout` claim of `utcnow() + this many hours` into
> every refresh token it mints, and `verify_refresh_token` rejects a token once that instant has
> passed. But `POST /auth/refresh` mints its replacement token through the same function, which
> recomputes the claim from the current time — there is no parameter to carry the original forward.
> **Every refresh therefore restarts the clock.** The effect is an *idle* timeout: a user who
> exercises the app at least once per window is never forced to re-authenticate, while a user who
> goes quiet for longer than the window must log in again. This has been the behavior since the
> setting was introduced; it was not changed when the default was raised.
>
> The default was raised `24` → `168` on 2026-07-29, making it equal to
> `REFRESH_TOKEN_EXPIRE_DAYS` (7 days) so the refresh window itself is the binding limit. The
> mechanism was kept rather than removed: **set this env var lower to re-arm a tighter cap** (e.g.
> `SESSION_ABSOLUTE_TIMEOUT_HOURS=24` restores the previous daily idle window) with no code change.
> A change here only affects **newly minted** tokens — users holding a token keep the value it was
> minted with until their next refresh or login.

> **`ALLOW_DB_RESET` and the db-reset route.** `POST /auth/reset-database` TRUNCATEs every table in
> the public schema with FK triggers disabled. It has no auth dependency: the only credential is an
> `X-Reset-Key` header matched against `SECRET_KEY` — which is *also* the JWT signing key, so this
> route turns any `SECRET_KEY` disclosure into total data destruction on top of token forgery. Two
> independent gates now stand in front of it:
>
> 1. **The route is only mounted when `ENVIRONMENT != "production"`.** On a production host it is
>    absent, not merely disabled — it 404s like any unknown path and never appears in the OpenAPI
>    schema. Setting `ALLOW_DB_RESET=true` in production does **not** bring it back.
> 2. Everywhere else it stays refused unless `ALLOW_DB_RESET=true`.
>
> The header comparison uses `hmac.compare_digest` (constant time). Deleting the endpoint outright
> is still the recommended end state; until then, keep `ALLOW_DB_RESET` unset.

### Rate Limiting

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `RATE_LIMIT_ENABLED` | No | `true` | Enable/disable rate limiting |
| `RATE_LIMIT_TIMES` | No | `100` | Max requests per window (global default limit) |
| `RATE_LIMIT_SECONDS` | No | `60` | Rate limit window in seconds (global default limit) |
| `RATE_LIMIT_EXEMPT_PATHS` | No | `/health,...` | Comma-separated paths exempt from rate limiting |

The global default (`RATE_LIMIT_TIMES`/`RATE_LIMIT_SECONDS`, default 100 per 60s) is the
fallback for all paths. Storage is keyed per client IP and backed by `REDIS_URL` when set,
otherwise in-process memory (per-worker; use Redis in production so limits are shared across
workers).

**Enforced stricter per-path limits.** Sensitive auth endpoints carry tighter limits that are
now actually enforced (previously declared but only the global default applied). Over-limit
requests get **HTTP 429** with a `Retry-After` header and body `{"detail": "Rate limit exceeded: <limit>"}`:

| Path | Limit |
|------|-------|
| `/api/v1/auth/login` | 5/minute |
| `/api/v1/auth/register` | 3/minute |
| `/api/v1/auth/register-public` | 3/minute |
| `/api/v1/auth/refresh` | 30/minute |
| `/api/v1/auth/employee-login` | 10/minute |
| `/api/v1/visitor-logs/station-login` | 5/minute |
| `/api/v1/scanner/resolve-action` | 60/minute |

These limits are not configurable by env var — they are defined in `backend/app/main.py`
(`AUTH_RATE_LIMITS` / `ENDPOINT_RATE_LIMITS`). Enforcement **fails open**: if the limiter
backend errors, the request is allowed (the global default limit still applies) and a warning
is logged. Blocked attempts emit a `logger.warning`.

`/api/v1/auth/employee-login` additionally carries a **per-IP failed-attempt throttle**
(`backend/app/core/login_throttle.py`, not env-configurable) as the compensating control for its
10/minute limit: 8 FAILED attempts from one IP within 15 minutes → 429 with a 15-minute cooldown.
Successful logins never count. Uses Redis when `REDIS_URL` is set (cross-worker), else an
in-process counter; a storage outage fails open with a logged
`employee_login_throttle_fail_open` warning.

### Request Body Size (JSON)

The `limit_json_body_size` middleware (`backend/app/main.py`) caps the size of every JSON-bodied
`POST`/`PUT`/`PATCH`, and it runs **before** route-level auth dependencies. That ordering is the
whole reason for the cap: without it an **unauthenticated** caller decides how many bytes the app
buffers into memory and hands to `json.loads`, and how large the resulting Python object graph
gets. General request-size hygiene, not a defense against any specific payload.

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `MAX_JSON_BODY_BYTES` | No | `262144` | Maximum size in bytes of an `application/json` request body the app will accept. Over the cap the request is **rejected with HTTP 413** (`{"detail": "Request body too large: … exceeds the …-byte limit for JSON requests."}`, CORS headers applied) before the route runs. `262144` = 256 KB |
| `MAX_SANITIZED_JSON_BODY_BYTES` | No | — | **Deprecated alias for `MAX_JSON_BODY_BYTES`, still honored.** The pre-rename name, kept so an environment that already sets it keeps taking effect. If both are set, `MAX_JSON_BODY_BYTES` wins. Migrate to the new name; the fallback goes away once no environment sets the old one |

Two gates enforce it: a `Content-Length` check **before** the body is buffered (so an oversized
request is never read into memory), and a `len(body)` re-check after the read, which catches
chunked transfer-encoding and a header that lies.

> **The "SANITIZED" in the old name is history.** This middleware used to also rewrite every JSON
> body with a `bleach`-stripped copy — mutating data *before* persistence. That was removed on
> 2026-07-30 along with the `bleach` dependency: it corrupted quality records (ASME Y14.5 notation
> like `2.500 <REF>` was silently stored as `2.500`) while protecting nothing, because the SPA
> renders no raw HTML and the one backend sink that interprets markup (reportlab `Paragraph`) now
> escapes at render. Only the size cap remains. See
> [SECURITY_ADVISORY_SUPPRESSIONS.md → bleach removed](SECURITY_ADVISORY_SUPPRESSIONS.md#bleach-removed--escape-at-the-sink-2026-07-30).

**What it does not gate.** Only JSON bodies — every label FastAPI parses as JSON, i.e.
`application/json` and any `application/*+json`, matched case-insensitively — with one exception: a
`text/plain` body on `POST /api/v1/errors/log` is capped too. That route parses `text/plain` as JSON,
because that is the label the SPA's `navigator.sendBeacon` body carries (see
[API.md → Request Size Limits](API.md#request-size-limits)). **`multipart/form-data` / `UploadFile`
paths are untouched** — every CSV/XLSX bulk import, RFQ package, laser-nest ZIP/PDF and PO source
document keeps its own per-endpoint limit (the 20 MB cap in `qms_standards.py`, the 50 MB
`LASER_UPLOAD_MAX_BYTES` in `work_orders.py`, `DOCUMENT_UPLOAD_MAX_BYTES` below). Inbound **carrier webhooks** are untouched too:
they skip this middleware entirely so their HMAC signature verifies against raw bytes.

> **Raising it is the operational knob.** 256 KB clears the largest realistic bodies measured — a
> 170-nest laser import (183 KB) and a 1000-line-item BOM create (201 KB) both fit. The known
> ceiling is a **BOM create above roughly 1300 line items**, which will `413`; that is the case to
> raise this for, and it is why the value is a setting rather than a constant (ops can raise it
> without a deploy). Raising it raises the peak memory an unauthenticated request can make a worker
> allocate, roughly linearly — the *quadratic* cost this warning used to carry was `bleach.clean`,
> which no longer runs. Prefer splitting an oversized import over widening the cap globally.

### Document Upload Size

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `DOCUMENT_UPLOAD_MAX_BYTES` | No | `52428800` | Maximum size in bytes of one file sent to `POST /api/v1/documents/upload` (the document library: Documents page, new revisions, part drawings, work-order / PO attachments, the manual laser-nest PDF, Hank chat attachments). Over it the route answers **413** (`File too large. Documents can be at most 50 MB.`, the figure following the setting) without reading the whole upload into memory. `52428800` = 50 MiB (owner decision 2026-12-10). Must be a positive integer; `0` or a negative value **fails boot**. Changing it needs a restart on the server; the upload dialogs also refuse an oversize file before sending, against a copy of the 50 MiB default (`DOCUMENT_UPLOAD_MAX_BYTES` in `frontend/src/utils/documentUploadPolicy.ts`), so changing the setting needs that constant changed and the frontend redeployed too. Applies to that route only; other upload routes keep their own caps. The same route also refuses a file whose extension is not on the allow-list (**415**), which is code, not configuration — see [API.md → Documents](API.md#documents) |

### MCP (Model Context Protocol) door and bridge

`backend/app/mcp/` serves the API to agents (Cursor, Claude Code, bots) as MCP tools — every tool
call dispatches back into this app **as the caller's own user** (bearer JWT; same RBAC, tenancy
and audit as the web app). See [docs/MCP.md](MCP.md). Two groups of variables: the **server**
settings below live in `Settings` and govern the Streamable HTTP door mounted on the API; the
**client** variables further down are read only by the stdio bridge (`python -m app.mcp`) on the
machine that runs it and are never part of the server's configuration.

**Server (`app/core/config.py`)**

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `WERCO_MCP_HTTP_ENABLED` | No | `false` | Mount the MCP door on the API. **Off by default** — with `false` nothing is mounted and the API is byte-identical to a build without the package. When `true`, a stateless Streamable HTTP endpoint is served at `WERCO_MCP_HTTP_PATH`; it is safe behind `WEB_CONCURRENCY>1` because no session state lives in a worker |
| `WERCO_MCP_HTTP_PATH` | No | `/mcp` | Where the door is served. Must be an absolute path; a trailing slash is stripped, and `/`, anything under `/api` (the API and its docs), `/health` and `/docs` are refused at startup — a door configured onto an existing route would never be reached while that route lost its JSON cap; `mount_mcp` re-checks the live route table and fails the boot if the path is already served. The door is an exact `Route` at this path (not a `Mount`), so only this exact path is exempt from `MAX_JSON_BODY_BYTES` and from the outer default rate limit |
| `WERCO_MCP_HTTP_RATE_LIMIT` | No | `300/minute` | Per-IP ceiling on the door **path** itself, enforced by the per-path limiter (`limits` grammar: `300/minute`, `10 per 5 seconds`; an unparseable value is refused at startup because the per-path middleware fails open). The door is exempt from the default limit so a tool call is charged once, on the inner route it dispatches; this bounds the requests that dispatch nothing inward (`tools/list`, `initialize`, rejected calls, unauthenticated 401 probes). Keep it above the default limit so it never binds a tool call |
| `WERCO_MCP_MAX_RESULT_CHARS` | No | `200000` | Characters of one tool result's text before it is truncated with a `[truncated: N of M chars …]` note (the structured payload is replaced by a marker when that happens) |
| `WERCO_MCP_MAX_BLOB_BYTES` | No | `5000000` | Bytes of a binary response (PDF / XLSX / CSV attachment) returned inline as a base64 blob; over it the tool answers with an error telling the caller to download the file from the UI |
| `WERCO_MCP_MAX_UPLOAD_BYTES` | No | `25000000` | Bytes of one MCP request envelope at the door — a nest PDF rides base64-encoded **inside** the JSON-RPC body, so `MAX_JSON_BODY_BYTES` is waived on the door path and this cap bounds it instead (**413** over it, before parsing). On the stdio bridge it bounds one decoded file argument |
| `WERCO_MCP_READ_ONLY_DENY_TAGS` | No | `Documents,Document Deliveries,Data Export,Users,Audit,Admin Settings,Carrier Integrations,Platform Administration,Company Management,API Tokens,Hank Intake` | Comma-separated OpenAPI tags a **read-only API token** (`api_tokens.scope = 'read_only'`, migration `119`) may never reach. Entries are whitespace-stripped and **case-sensitive** (`API Tokens`, not `API tokens`). Despite the `WERCO_MCP_` prefix it is enforced **twice**, and whether or not the door is enabled: by `get_current_user` on every `/api/v1` request (**403** `"Read-only API token cannot access this resource."`), and by the MCP door, which hides those tools from the token's `tools/list` and answers **403** when one is called by name. Full tokens and people are unaffected. **The API refuses to start** when an entry is not a live route tag, because a misspelled tag would silently deny nothing. Removing a tag widens what every read-only and AI-external token can read: treat a change as an access-control change. **API Tokens, Users, Audit, Documents and Data Export are a floor** (`READ_ONLY_DENY_TAG_FLOOR` in `app/core/config.py`): they are denied whatever this value says, so it can extend the list but an empty or truncated value cannot open them. See [MCP.md → 4.1](MCP.md#41-read-only-api-tokens) |

Rate limiting is two-tier. The door waives the app's **default** limit on its own path (registered
with the limiter's `exempt` mechanism) and keeps the **inner** route hit, keyed on the MCP caller's
IP, so a tool call is charged once and exactly like the SPA rather than at half rate; per-path limits
on the inner routes (the table above) still apply. The door **path** then carries its own ceiling,
`WERCO_MCP_HTTP_RATE_LIMIT`, for the requests that never reach an inner route.

**Client — the stdio bridge (`python -m app.mcp`)**

Read by `app/mcp/__main__.py` and `app/mcp/auth.py` only; not `Settings`, not the server. Set them
in the agent's launch config (`.cursor/mcp.json.example`), never in the server's `.env`. Names only
here — never paste a token or password into a committed file.

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `WERCO_ERP_URL` | No | — | Base URL of the deployed API (`https://<api-host>`, trailing slash stripped). **Set → REMOTE mode**: tools go over HTTPS to that deployment, and any *missing* `DATABASE_URL` / `SECRET_KEY` / `REFRESH_TOKEN_SECRET_KEY` / `ENVIRONMENT` / `RATE_LIMIT_ENABLED` is defaulted to a placeholder that is never used (the catalog still needs `app.main` importable). **Unset → IN-PROCESS mode**: tools dispatch into the local app object and the real environment (a `DATABASE_URL`, the real `SECRET_KEY`) is required — dev only |
| `WERCO_ERP_TOKEN` | No* | — | A static ERP bearer, used first when set: an **API token** (long-lived, revocable, Admin-minted via `POST /api-tokens/` or Admin → API Tokens — the recommended standing credential; it never 401s until revoked, so the refresh / login variables below are unnecessary with it) or a 15-minute **access** token. A read-only or AI-external API token narrows the bridge's tool listing from its own claims; the API refuses everything else regardless ([MCP.md → 4.1](MCP.md#41-read-only-api-tokens)) |
| `WERCO_ERP_REFRESH_TOKEN` | No* | — | A refresh token; on a 401 the bridge calls `POST /auth/refresh`, rotates the pair in memory, and retries the call once. A refresh token the server rejects is forgotten so the next attempt falls through to login |
| `WERCO_ERP_EMAIL` / `WERCO_ERP_PASSWORD` | No* | — | Login credentials; the bridge logs in through `POST /auth/login` at first use and re-logs-in after a 401 when no refresh token works. A dedicated user at the role the agent needs (e.g. *Werco Assistant* — the owner's assistant is an Admin) is recommended so agent writes are attributable |
| `WERCO_MCP_TRANSPORT` | No | `stdio` | `stdio` (what agents spawn) or `http` (a **dev-only** local Streamable HTTP server; same as `--transport http`) |
| `WERCO_MCP_HOST` / `WERCO_MCP_PORT` | No | `127.0.0.1` / `8765` | Bind address of the dev HTTP transport only |
| `LOG_LEVEL` | No | `INFO` | The bridge logs to **stderr** only (stdout is the MCP wire); this is the usual app variable, honoured here too |

\* At least one credential kind is needed for tool calls to succeed; with none set the bridge
starts, logs a warning, and answers every call with a 401-shaped error. `--print-catalog` needs no
credentials and no `WERCO_ERP_URL`.

> **API tokens — no new variables.** The long-lived, per-user API tokens that agents present
> ([API.md → API tokens](API.md#api-tokens-bots-and-mcp-clients)) introduce **no new environment
> variable**, server or client side: they are signed with the existing `SECRET_KEY` / `ALGORITHM`
> (**Security** above — rotating `SECRET_KEY` therefore invalidates every API token at once, by
> design), their lifetime and revocation live in the `api_tokens` table, and the `last_used_at`
> touch interval (5 minutes) and the 3650-day lifetime cap are code constants
> (`app/services/api_token_service.py`). On the client they go in `WERCO_ERP_TOKEN` (stdio bridge)
> or the door's `Authorization` header.

### CORS (Cross-Origin Resource Sharing)

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `CORS_ORIGINS` | Yes* | `http://localhost:3000,http://localhost:3001,http://localhost:5173,http://localhost:8000` | Comma-separated list of allowed origins. Default includes `http://localhost:5173` (the Vite dev server) so the SPA works in local dev |
| `CORS_ALLOW_CREDENTIALS` | No | `true` | Allow credentials in CORS requests |
| `CORS_ALLOW_METHODS` | No | `GET,POST,PUT,PATCH,DELETE,OPTIONS` | Allowed HTTP methods |
| `CORS_ALLOW_HEADERS` | No | `Authorization,Content-Type,...` | Allowed request headers |

**Production Example:**
```bash
CORS_ORIGINS=https://erp.werco.com,https://api.werco.com
```

### Trusted Hosts (HTTP Host header)

`TrustedHostMiddleware` validates the incoming HTTP `Host` header against an allowlist
and rejects anything else with **HTTP 400** — defense-in-depth against Host-header
poisoning (the Starlette CVE-2026-48710 class), which matters here because middleware
keys security decisions off `request.url.path` (CSRF exemptions, rate-limit selection,
the read-only platform-admin write guard).

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `ALLOWED_HOSTS` | Yes** | `*` | Comma-separated allowlist of `Host` values the API serves. `*` allows any host (validation **disabled** — dev only). Supports exact hosts (`api.werco.com`) and wildcard subdomains (`*.werco.com`); a port in the request `Host` is ignored when matching |

> **\*\* Production:** the default `*` disables Host validation (the app logs a startup
> warning when `ENVIRONMENT=production` and `ALLOWED_HOSTS=*`). **Set `ALLOWED_HOSTS` to
> the API's real hostnames in production** to enable it. A wildcard subdomain matches
> subdomains only, not the apex (`*.werco.com` does not match `werco.com`). `ALLOWED_HOSTS`
> also governs **WebSocket** upgrades, so the public host the SPA connects to must be listed
> or real-time updates silently fail. A missing/empty `Host` is also rejected with `400`.
>
> **⚠️ When you lock it down, you MUST also include the health-check probe hosts — otherwise
> the deploy's own health checks return `400`, the container is marked unhealthy, and the
> new release never goes live:**
> - **`localhost`** — the container `HEALTHCHECK` (`Dockerfile`, `Dockerfile.prod`, `docker-compose.prod.yml`) probes `http://localhost:8000/health…`, sending `Host: localhost`.
> - **`healthcheck.railway.app`** — Railway's health-check probe (the backend sets `healthcheckPath="/health"` in `railway.toml`). It is **not** covered by `*.up.railway.app` (different domain) — list it explicitly, or the deploy fails its health check.
> - The Railway public domain (`*.up.railway.app`) and/or your mapped custom domain — how clients actually reach the API.
>
> (The nginx `/health` location forwards the real client `Host`, so the `backend` upstream name does **not** need allowlisting.)

**Production Example (Railway):**
```bash
ALLOWED_HOSTS=api.werco.com,erp.werco.com,*.up.railway.app,healthcheck.railway.app,localhost
```

### Application

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `APP_NAME` | No | `Werco ERP` | Application name (shown in logs, emails) |
| `DEBUG` | No | `false` | Enable debug mode (never in production!) |
| `ENVIRONMENT` | No | `development` | Environment name: development, staging, production. Setting it to `production` is load-bearing, not cosmetic — see below. |
| `API_V1_PREFIX` | No | `/api/v1` | API route prefix |
| `PORT` | No | `8000` | Server port (Railway sets this automatically) |
| `APP_RELEASE` | No | (stamped by CI) | Commit SHA of the running build. **Set automatically by CI — do not set it by hand on Railway.** Reported to Sentry as the event `release` and by `GET /health/detailed` as `checks.application.release`. See [Monitoring](#monitoring--error-tracking) |
| `LOG_LEVEL` | No | `INFO` | Logging level: DEBUG, INFO, WARNING, ERROR |

> **`ENVIRONMENT=production` turns off the interactive API docs.** `app/main.py` derives
> `docs_url` / `redoc_url` / `openapi_url` from it, so `/api/docs`, `/api/redoc` **and**
> `/api/openapi.json` return **404** in production — no route is registered and the schema is
> never generated. `staging` and `development` keep all three. This is the only switch: there is
> no separate docs flag, so a production deployment that leaves `ENVIRONMENT` at its
> `development` default silently keeps the full endpoint inventory public. Verify after deploy
> with `curl -sS -o /dev/null -w '%{http_code}' https://<api-host>/api/openapi.json` → `404`.
> `ENVIRONMENT=production` additionally hard-fails startup unless `DEBUG` is false,
> `CORS_ORIGINS` is set without `localhost`, and the database is Supabase
> (`validate_production_settings` in `app/core/config.py`).

> **Not environment-configurable (intentional).** The work-order-completion finished-goods receipt
> location is **not** an env var — the warehouse (`MAIN`) and location (`FINISHED-GOODS`) are module
> constants (`FINISHED_GOODS_WAREHOUSE` / `FINISHED_GOODS_LOCATION` in
> `app/services/completion_inventory_service.py`). Likewise, **component backflush on completion** is
> not a global switch: it is a per-part database flag (`parts.backflush_components`, default `false`).
> **Since PR 4.5 (2026-07-27) it is settable — but only through `PUT /parts/{id}` / `PUT /materials/{id}`,
> behind a readiness refusal gate (409), and never on create or import.** It is still per-part, still
> default-off, and no production part has opted in, so the backflush leg still has not run in production.
> Corrects the previous text here, which said it was "not settable *anywhere* today". See
> `docs/MATERIAL_CONSUMPTION_PLAN.md` → "Exposing the flag (PR 4.5)" and `docs/API.md` → Parts → Part
> Schema. Neither the FG-receipt location nor this flag has an environment variable.
>
> The **operator-qualification gate** (Batch 11C / G5-B) adds **no** env var either: its minimum
> `SkillMatrix` skill level is the module constant `MIN_SKILL_LEVEL = 2` in
> `app/services/operator_qualification_service.py`, and the per-work-center certification requirement
> is the database column `work_centers.required_certification_type` (nullable; set on the work-center
> record). **Certificate of Conformance** issuance (G6-B) likewise has no env var — whether a CoC is
> required is driven by the per-shipment `cert_of_conformance` flag and the per-customer
> `customers.requires_coc` flag (default `true`), not by configuration.

### Seed Data (dev tooling)

`python -m scripts.seed_data` populates the demo company with well-known throwaway accounts
(`admin@werco.com` / `admin123`, sample users at `password123`) for local / dev / demo / CI /
E2E. **It is hard-disabled against a production database** so weak credentials never land in a
CUI environment (CMMC/AS9100D): the CLI seeder exits with an error when `ENVIRONMENT=production`
**or when the resolved database URL targets the Supabase production Postgres** (so a local shell
with `DATABASE_URL` pointed at prod refuses too), unless the override below is set. A production install is bootstrapped through the
empty-install first-user registration (`POST /api/v1/auth/register-public` on a database with
zero users, which creates the Werco company and an active Platform Admin), which enforces the
password-strength policy. There is no public company self-registration route.

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `SEED_ALLOW_PRODUCTION` | No | (unset → off) | **Dev tooling, discouraged.** Overrides the production guard so `python -m scripts.seed_data` runs even when `ENVIRONMENT=production` or the database target is Supabase (e.g. a throwaway sandbox). Accepts `1` / `true` / `yes`. |

### Labor Cost Rollup (work-order completion)

Batch-7 opt-in labor-hour + cost rollup. `LABOR_COST_ROLLUP_ENABLED` gates **all** automatic
cost/hours surfacing on work-order completion; it ships **OFF** so cost stays opt-in until shop-floor
labor check-in data is trusted. When **ON**, completing a work order rolls up `actual_hours` and
`actual_cost` (= labor + issued material + overhead), syncs a linked `JobCost` to `COMPLETED`, and the
`/analytics/cost-analysis` report computes labor/overhead at the resolved rate. When **OFF** (default),
completion does not auto-populate cost/hours and the cost-analysis report shows `$0` computed
labor/overhead (issued material is still shown — it is real inventory cost). The on-demand
`POST /job-costs/{id}/calculate` endpoint recomputes from time entries regardless of the flag.

The labor rate is resolved per work center from `WorkCenter.hourly_rate`, falling back to
`DEFAULT_LABOR_RATE` when a work center has no positive rate; the same shared resolver
(`app/services/labor_cost_service.py`) feeds both the completion rollup and the cost-analysis report,
so the two can never disagree. This replaces the old hardcoded `$45`/`$50` labor rates.

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `LABOR_COST_ROLLUP_ENABLED` | No | `false` | Install-wide **default** for the per-company flag `labor_cost_rollup_enabled`. A company with no override row keeps this value. |
| `REQUIRE_APPROVED_LABOR_FOR_COST` | No | `false` | Install-wide **default** for the per-company flag `require_approved_labor_for_cost`. A company with no override row keeps this value. |
| `AUTH_USER_CACHE_TTL_SECONDS` | No | `15` | TTL of the HMAC-signed `auth:user:{id}` / `auth:company:{id}` snapshot. The MAC covers `iat`, `exp`, the per-row generation, and the subject `kind` (`user` vs `company`). A verified hit skips the user and company primary-key read. The generation a hit must match lives in `auth_cache_generations`; rewriting Redis generation or epoch keys cannot restore a pre-invalidation identity. A missing or non-integer Redis generation is a miss. Password hashes, PIN hashes, and badge `employee_id` are never stored. Writes bump the database generation in the same transaction and delete the key after commit. If the Redis bump cannot complete, the row is marked untrusted and later fills cannot restore the old snapshot. If invalidation cannot finish at all, cache reads refuse Redis snapshots until recovery bumps `auth:epoch`. That recovery does not wait for an in-flight reconnect. When `REDIS_URL` is set, a Redis outage loads the live row and does not authorize from process memory. |
| `FEATURE_FLAG_CACHE_TTL_SECONDS` | No | `30` | TTL of the HMAC-signed per-company feature-flag cache. Unsigned JSON or a bad MAC is a miss. A write through `PUT /companies/me/feature-flags/{flag_key}` invalidates after commit. When Redis is healthy a missing key is a miss. |
| `DEFAULT_LABOR_RATE` | No | `75.0` | Fallback labor rate ($/hour) used when a work center has no positive `WorkCenter.hourly_rate`. **Placeholder — a finance owner should set the real shop rate.** |
| `DEFAULT_OVERHEAD_RATE` | No | `0.0` | Overhead/burden rate ($/hour) charged on actual labor hours when a work center carries no overhead rate. |

> **Note:** `LABOR_COST_ROLLUP_ENABLED` is the install-wide default. Per-company overrides live in
> `company_feature_flags` (migration `159`) and are resolved by
> `labor_cost_service.is_labor_cost_rollup_enabled(company_id)`. An Admin toggles a company with
> `PUT /companies/me/feature-flags/labor_cost_rollup_enabled`. The `no_labor_recorded` data-quality
> signal on completion fires **regardless** of this flag.

> **`REQUIRE_APPROVED_LABOR_FOR_COST` (Batch-11B / G5-A) is an approval *filter*, not a master
> switch.** It does not turn cost rollup on or off — that is `LABOR_COST_ROLLUP_ENABLED`'s job. It only
> changes **which** closed TimeEntries are counted once rollup is happening. When **ON**, the three
> labor-cost consumers — the job-costing recompute (`POST /job-costs/{id}/calculate`), the completion
> cost rollup, and the analytics OEE/labor leg — additionally require `TimeEntry.approved IS NOT NULL`,
> so un-approved shop-floor labor is excluded from cost until a supervisor/quality lead signs off via
> `POST /shop-floor/time-entries/{id}/approve` (sets `approved` / `approved_by`). When **OFF** (the
> default), every closed TimeEntry feeds the labor-cost legs exactly as before — byte-identical
> behavior. Like `LABOR_COST_ROLLUP_ENABLED` it is resolved per company through
> `labor_cost_service.is_approved_labor_required(company_id)`, with the setting as the default
> when the company has no override row.

### Shop-Floor Dashboard Reconcile (work-order completion read path)

Batch-9 (rank 12) bound on the `GET /api/v1/shop-floor/dashboard` reconcile-on-read scan. The dashboard
reconciles open (RELEASED / IN_PROGRESS / ON_HOLD) work orders from durable shop-floor evidence on every
load; that scan was previously unbounded and write-amplifying as the open-WO set grew. It is now capped
to the most-recently-touched (`ORDER BY updated_at DESC`) N open WOs — those are the most likely to carry
new completion evidence. Reconcile is **best-effort and idempotent**, so any WO beyond the cap is still
reconciled when opened in its detail / operations-list views; nothing is permanently stranded.

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `SHOP_FLOOR_DASHBOARD_RECONCILE_LIMIT` | No | `250` | Max number of open work orders the dashboard read path reconciles per request (the most-recently-touched first). Bounds the reconcile cost/write-amplification on a large open-WO set. |
| `ANDON_SLA_LEAD_MINUTES` | No | `1.5` | Minutes an OPEN Andon call may wait before escalating to tier 1 (lead). Multiplied by severity in `andon_sla.py`. |
| `ANDON_SLA_SUPERVISOR_MINUTES` | No | `5` | Additional minutes after the lead window before tier 2 (supervisor). |
| `ANDON_SLA_MANAGER_MINUTES` | No | `15` | Additional minutes after the supervisor window before tier 3 (manager). |

> **Note:** when a single dashboard run **fills this cap exactly**, the handler logs a **WARNING**
> ("the shop has outgrown read-path reconcile") — that is the operational signal that the open-WO set has
> grown past what read-path reconcile should carry. Raising this value increases per-request reconcile
> cost; the **durable fix is the deferred ARQ reconcile job** (move reconcile off the read path
> entirely), not an ever-higher cap. See `docs/WORK_ORDER_COMPLETION_REMEDIATION.md` → Rank 12.

> **Saved dashboard layouts — no new variables.** Per-user dashboard layouts (migration 118) added
> **no environment variable, secret or cron**; layouts are saved per employee and company in the
> database. Since 2026-12-16 the SPA no longer reads or writes them: the dashboard
> ([docs/DASHBOARD.md](DASHBOARD.md)) is one fixed page, and its section refresh floors are constants
> in the frontend source, not settings.

### Realtime WebSocket pushes

Writes push `work_order_update` / `shop_floor_update` / `dashboard_update` events to the writing
company's open sockets (`docs/API.md` → Real-time Updates → Event delivery). Every listening tab
refetches on a push. This switch turns all pushes off without a code change.

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `REALTIME_BROADCAST_ENABLED` | No | `false` | Arms every realtime push (`app.core.realtime.safe_broadcast`). Ships **off**; set `true` on the deploy to turn pushes on. When `false`, no write queues a push. Dashboard, Work Orders and Work Order Detail keep refreshing on their 30-second timers; Scheduling and Analytics refresh only on load. Writes are unaffected. |

> **Why it ships off.** Until 2026-11-05 a defect dropped every company-scoped push, so production ran
> with no pushes from 2026-06-07. The fix makes about 85 call sites deliverable again, and the
> refetch load they cause has never been measured, so the fix deploys dark: with the default `false`,
> production keeps running exactly as it has since June, minus the cross-tenant leak (which is closed
> whether pushes are on or off). **To turn pushes on**, set `REALTIME_BROADCAST_ENABLED=true` on the
> Railway API service at a time someone can watch it. Changing a Railway variable restarts the
> service but needs no code deploy, and setting it back to `false` is the rollback. While it is on,
> watch DB CPU, pool checkouts, p95 latency, and the `Realtime broadcast ... dropped` /
> `... failed` and `WebSocket delivery authorization unavailable` WARNING lines.

### Redis (cache, rate limiting, AND the ARQ job queue)

One Redis serves three things: the response cache, the slowapi rate-limit storage, and the
ARQ background-job queue. **`REDIS_URL` is the single source of truth for all three.**

The Redis server must use **`maxmemory-policy noeviction`** because the shared store
contains durable job payloads, queue indexes and leases. Both Compose configurations
set this explicitly; managed Redis must be configured separately. At its memory limit,
Redis preserves existing keys and rejects new writes, so monitor capacity and enqueue
failures. The cache handles rejected cache writes, but new jobs may still fail to enqueue.
Separate database numbers do not isolate server-wide eviction. No `CACHE_REDIS_URL`
setting or second Redis service is introduced. See
[Docker queue retention](DOCKER_PRODUCTION.md#redis-queue-retention-and-memory-pressure).

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `REDIS_URL` | No | - | Full Redis connection URL. **Takes precedence over the individual settings** — for the cache, the limiter, *and* the job queue |
| `REDIS_HOST` | No | `localhost` | Redis server hostname — fallback, used only when `REDIS_URL` is unset |
| `REDIS_PORT` | No | `6379` | Redis server port — fallback |
| `REDIS_DB` | No | `0` | Redis database number — fallback |
| `REDIS_PASSWORD` | No | - | Fills in a password when neither source supplied one (docker-compose passes this to the worker without a URL). A password inside `REDIS_URL` always wins |

**Examples:**
```bash
# Using URL (recommended)
REDIS_URL=redis://localhost:6379/0

# With password
REDIS_URL=redis://:password@localhost:6379/0

# Railway Redis
REDIS_URL=redis://default:xxx@xxx.railway.internal:6379

# TLS
REDIS_URL=rediss://default:xxx@host:6380/0
```

> **This table was wrong until 2026-08, and the wrongness was load-bearing.** `REDIS_URL`
> did *not* take precedence for the job queue: `app/core/queue.py` read only
> `REDIS_HOST`/`REDIS_PORT`/`REDIS_DB` and had no password field at all. Anyone who
> provisioned from this table — i.e. set `REDIS_URL` and nothing else, exactly the shape
> Railway hands you — got a queue pointed at `localhost:6379`. **Every enqueue failed with
> ConnectionRefused, nothing was ever queued, and no background job or cron ever ran** —
> while `/health/ready` reported `redis: healthy` throughout, because it pings
> `REDIS_URL`. Both sides now resolve through the same function; `/health/ready` also
> reports `job_queue_redis.source` so you can see which setting won, and the worker refuses
> to start rather than drain the wrong (empty) Redis. See `docs/WORKER_SERVICE.md`.

**Setting both is a misconfiguration, not belt-and-braces.** If `REDIS_URL` and the
host/port/db trio name different instances, `REDIS_URL` wins and the trio is dead config.
The API and the worker each log a warning at startup, and `/health/ready` reports
`job_queue_redis.config_warnings > 0`. Set one.

> **`REDIS_URL=redis://localhost:6379/0` still reports `"status": "configured"`.** The status
> reflects *which setting won*, not whether the host is reachable — and a single-box
> self-host with Redis on loopback is legitimate, so it is not refused. But inside a Railway
> container nothing listens there. In `production`/`staging` this raises a startup warning and
> `job_queue_redis.config_warnings > 0`; **check the host, not just the status.**

### Background worker (ARQ)

Read by the worker process only (`arq app.worker.WorkerSettings`). See
`docs/WORKER_SERVICE.md` (reference) and `docs/WORKER_DEPLOYMENT_RUNBOOK.md` (procedure).

The worker's release check adds no operator-set variable or secret. At startup, and
every 30 seconds after, `app/core/worker_runtime.py` writes a credential-free identity —
`release` (the image's `APP_RELEASE`), `instance_id`, `deployment_id` (Railway's
`RAILWAY_DEPLOYMENT_ID`, supplied by Railway; do not set it) and `observed_at` — to Redis
key `werco:worker:runtime:<instance_id>` with a 90-second TTL, and logs it as
`worker_runtime_ready` only after that write succeeds. The release gate
`.github/scripts/verify_worker_release.py` passes only on a fresh identity from the active
SUCCESS deployment matching the release SHA. It does not depend on `WORKER_CRON_JOBS`, so
`none` is a valid selection for a verified release.

The retired quote-nesting runtime (removed in `3e17456e`, 2026-09-16) took its fixed Node
and solver-bundle paths and its `relay_quote_nesting_runs_job` cron with it; no variable,
cron or runtime path supports it any more. Naming that job in `WORKER_CRON_JOBS` is now an
unknown name, which stops the worker at startup. Its tables (migrations `101`, `102`, `103`
and `105`) are retained history with no reader or writer, and need no configuration.

Physical-piece observations are database evidence, not deployment variables. Additive
migration `104_stock_piece_observations` follows `103_nesting_spacing_policies` and
creates no seed records. The register adds no secret, environment variable, cron,
dependency or runtime/profile override; existing database configuration and inventory
permissions apply. Recording or withdrawing an observation does not mark a piece
available, reserve it or award quote credit. Do not introduce service
variables to claim physical verification or bypass the explicit observation workflow.

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `WORKER_CRON_JOBS` | No | all | Which scheduled jobs the worker registers. Unset or `all` → every cron (19 of them; the Andon SLA cron `escalate_andon_sla_job` was added with Lean Phase 2a). `none` → no crons; the worker still drains enqueue-driven jobs (notifications, webhooks, labels, completion signals, Hank PDF intake). A comma-separated list of job names arms **exactly** those (allowlist). A `-` prefix **excludes** a job from the full set (denylist): `all,-run_mrp_review_job`. The two shapes may not be mixed. **An unrecognised name is a hard startup error, not a silent skip — a negated one included.** `none` is the correct value for a first-ever boot — several crons write or email in bulk on their first run. Full syntax below |
| `TZ` | No | UTC | Container timezone. **Does not move any cron**: since 2026-11-23 `WorkerSettings.timezone` pins arq's cron zone to America/Chicago in code (`app.core.worker_schedule.SHOP_TIMEZONE`), so `hour=6` fires at 06:00 Central, daylight saving included, whatever `TZ` is. `TZ` affects only log timestamps and other local-time reads in the process |

#### `WORKER_CRON_JOBS` syntax

Parsed by `select_cron_jobs` in `backend/app/worker.py`, at import — a bad value kills the
container loudly instead of quietly running the wrong schedule overnight.

There are exactly **two shapes**: name the crons you want (allowlist), or start from
everything and subtract the ones you don't (denylist, `-` prefix).

| Value | Result |
|---|---|
| unset / empty / `all` | Every cron in `ALL_CRON_JOBS`. **The default — it changes nothing about what was declared.** |
| `none` | No crons. The worker still drains enqueue-driven jobs. |
| `check_low_stock_job,poll_tracking_job` | **Only** those two, in the order listed. |
| `all,-run_mrp_review_job` | Every cron **except** the MRP review pass. |
| `-run_mrp_review_job` | Identical — a spec made only of exclusions implies `all` as its base. |
| `-cron:run_mrp_review_job` | Identical again. Both spellings work for exclusions exactly as they already do for inclusions: arq names crons `cron:<coroutine name>` and the startup log prints **that** form, so whichever one you copied has to work. |
| `-a,-b` | Subtracts both. Excluding every cron is legal and simply means `none`. |

**Why the `-` form exists.** Turning one cron off with an allowlist means listing all the
others — which **freezes the set**. A cron added to `ALL_CRON_JOBS` in a later release then
silently never registers on that worker: "I enabled the cron and nothing happened", the exact
failure this selector exists to eliminate, just delayed until the next deploy. A denylist
subtracts from whatever the release declares, so new crons arrive armed.

**Hard errors** (all `ValueError` at import, all naming what they saw):

- **An unknown name — positive *or* negated.** Excluding a cron that does not exist means the
  exclusion is not doing what you think and the job you meant to silence is **still armed**, so
  it is refused for the same reason an unknown inclusion is. The message lists every known job.
- **Mixing inclusions with exclusions** — `poll_tracking_job,-run_mrp_review_job` reads
  either as "only the tracking poll" or as "everything except MRP", and those differ by most of
  the schedule. It is refused rather than guessed. `all` is the one positive token allowed
  alongside exclusions, because there it is the explicit base.
- **`none` together with an exclusion** — there is nothing to subtract from.
- **`all` or `none` used as one token among others, with nothing excluded** —
  `all,poll_tracking_job` has always been refused (`all` is a keyword only on its own or as the
  base of a subtraction; combined with a name it is as ambiguous as the mixing case above), and
  so has the trailing-comma slip `all,`. Both now get their own message naming the comma,
  instead of being reported as an unknown *cron job* called `all` — which used to read as
  "'all' is unknown; use 'all'". Write `all` alone, or list the names you want.
- **A value that is punctuation only** — `,` or `,,` names no cron at all. Refused rather than
  read as `all` or `none`: it used to fall through and arm **zero** crons while logging exactly
  what a deliberate `none` logs, so nothing distinguished a mangled value from an intended one.

Whitespace around names and commas is ignored, and so is whitespace **between a `-` and the
name it negates** (`" all , -x "` and `"all, - x"` both work). `all`/`none` match
case-insensitively; **job names are case-sensitive** (`-CHECK_LOW_STOCK_JOB` is an unknown-name
error, not a match). Duplicates collapse rather than erroring — the same name twice, or once in
each spelling (`-<job>` together with `-cron:<job>`), excludes it once.

**Turning the MRP review cron off** — the motivating case, and a supported permanent
configuration:

```
WORKER_CRON_JOBS=all,-run_mrp_review_job
```

This disables the **schedule**, not the capability: `run_mrp_review_job` stays in
`WorkerSettings.functions` and can still be enqueued for a one-off run. Note also that the
crons fire on **shop time (America/Chicago), pinned in code**, so the 06:00 MRP cron is 06:00
Central whatever `TZ` is. Admin Settings → System Health (`GET /admin/system-health`) shows which
crons the running worker armed under the current value. See `docs/WORKER_DEPLOYMENT_RUNBOOK.md` §6.4 for the full procedure and what
MRP does and does not still do with the cron off.

**Labor AI (migration `137`, 2026-12-05) adds three crons and no environment variable.** On an
allowlist, append `labor_ai_sweep_job` (every 15 minutes, at :02 / :17 / :32 / :47),
`learn_labor_standards_job` (01:45) and `labor_ai_daily_summary_job` (06:20) only after the
worker's startup log shows the new build knows them — the old build treats them as unknown names and
refuses to start. Take them out again **before** rolling the worker back. Their behavior is governed
by the per-company Labor AI settings in the database (Admin → Labor AI), not by configuration, and
they make no Anthropic call, so `allow_ai_egress` does not affect them. Labor AI supervisor
alerts are in-app only (2026-12-22); no environment variable turns Labor AI email on or off.
`SMTP_*` still governs every other notification email. See
`docs/DEPLOYMENT_RUNBOOK.md` → Labor AI and `docs/LABOR_AI.md`.

The worker also needs the API's `DATABASE_URL`, `SECRET_KEY`, `REFRESH_TOKEN_SECRET_KEY`,
`REDIS_URL`, `SMTP_*`, `SENTRY_DSN`, `FRONTEND_BASE_URL` (notification email deep links),
`WEBHOOK_ENCRYPTION_KEY`, `INTEGRATION_ENCRYPTION_KEY`, `STORAGE_BACKEND` + its credentials,
and — only if the monthly audit-archive cron is armed — an `AUDIT_ARCHIVE_DIR` on **durable**
storage. In `production`/`staging` the worker **refuses to start** when its Redis resolves to
the localhost default, rather than silently draining an empty queue.

### Email (SMTP)

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `SMTP_HOST` | No | `smtp.gmail.com` | SMTP server hostname |
| `SMTP_PORT` | No | `587` | SMTP server port (587 for TLS, 465 for SSL) |
| `SMTP_USER` | No | - | SMTP username/email |
| `SMTP_PASSWORD` | No | - | SMTP password or app-specific password |
| `SMTP_FROM` | No | `noreply@werco.com` | From email address |
| `SMTP_FROM_NAME` | No | `Werco ERP System` | From display name |
| `FRONTEND_BASE_URL` | No | `""` (empty) | Base URL used to build **absolute** deep links + the "Manage notifications" footer in outbound emails, and the hire invite link returned by `POST /users/` / `POST /users/{id}/invite` (e.g. `https://app.werco.com`). Empty by default → **both** the "Open in Werco" button and the footer are omitted, the notification keeps its relative `link` for in-app use only, and an invite URL is the relative `/invite/<token>`. No trailing slash. |

**Gmail Setup:**
1. Enable 2FA on your Google account
2. Generate an App Password at https://myaccount.google.com/apppasswords
3. Use the app password as `SMTP_PASSWORD`

> **`SMTP_*` are now live `Settings`, not dead config.** As of the notification foundation (PR 1),
> `EmailService` reads `settings.SMTP_HOST/PORT/USER/PASSWORD/FROM/FROM_NAME` — previously these
> six fields existed on `Settings` but the email path read `os.getenv` directly, so setting them
> had no effect (fixed defect §9.3). With SMTP unset, email sends log a skip and return without
> raising (so unconfigured dev doesn't spam ARQ retries); a real transport failure now propagates
> so the job retries and records the outcome. Eight previously-missing templates plus deep links
> now actually send — **verify SPF/DKIM/DMARC on the `SMTP_FROM` domain** before enabling in prod
> (deliverability checklist in [docs/NOTIFICATIONS.md](NOTIFICATIONS.md)).
>
> **Setting this makes deep links permanent.** Once `FRONTEND_BASE_URL` is set, every emailed
> "Open in Werco" button is an absolute URL sitting in someone's mailbox forever, so a route the
> backend emits can never be un-emitted. That is why the emittable paths live in a guarded registry
> (`app/services/notification_links.py`) and why `App.tsx` keeps permanent redirects for the
> historical shapes — see
> [docs/NOTIFICATIONS.md → Deep links must resolve](NOTIFICATIONS.md#deep-links-must-resolve).
>
> **SMS egress kill switch — no env var.** The Twilio egress gate is the per-company **database**
> column `Company.allow_sms_egress` (Boolean, non-null, **default OFF** for every tenant), the same
> fail-closed pattern as `allow_ai_egress` / `allow_carrier_egress` / `allow_print_egress` — it is a
> DB flag, not configuration. Setting the `TWILIO_*` variables below is necessary but **not
> sufficient**: the per-company switch (Admin Settings → SMS Privacy) and a per-user opt-in + phone
> number are both still required. See **SMS (Twilio)** below.

> **Visitor sign-in tablet — no new variables.** The visitor sign-in feature
> ([docs/VISITOR_SIGNIN.md](VISITOR_SIGNIN.md)) introduces **no new environment variables**. The
> host check-in email reuses this existing `SMTP_*` block (internal SMTP to the company's own
> employee only), and the scoped station signin token reuses the existing JWT signing keys
> (`SECRET_KEY` / `ALGORITHM` under **Security** above) — the same keys that sign access, refresh, and
> wallboard display tokens.

### SMS (Twilio)

Credentials for the notification **SMS channel** (see
[docs/NOTIFICATIONS.md → SMS channel](NOTIFICATIONS.md#sms-channel-twilio)). All optional and empty
by default. Set them on the **Railway backend service** (and the worker service, if it runs
separately — `send_sms_job` executes there); they are **never committed** —
`backend/.env.example` ships the names with empty values only.

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `TWILIO_ACCOUNT_SID` | Conditional³ | `""` | Twilio account SID (`AC…`). Required for **either** auth mode — in API-key mode it identifies the account the key acts on |
| `TWILIO_API_KEY_SID` | Conditional³ | `""` | API-key SID (`SK…`) — **preferred** auth mode. Revocable per key without rotating the account credential |
| `TWILIO_API_KEY_SECRET` | Conditional³ | `""` | Secret paired with `TWILIO_API_KEY_SID` |
| `TWILIO_AUTH_TOKEN` | Conditional³ | `""` | Legacy account auth token — the **fallback** auth mode, used only when the two API-key values are not both set |
| `TWILIO_MESSAGING_SERVICE_SID` | Conditional³ | `""` | Messaging service SID (`MG…`) — **preferred** sender; carries the pool / compliance registration |
| `TWILIO_FROM_NUMBER` | Conditional³ | `""` | Sending number in E.164 (e.g. `+15125550100`). Used only when no messaging service SID is set |
| `SMS_DEFAULT_REGION` | No | `US` | Region used to parse a phone number typed **without** a country code. Stored numbers are always normalized to E.164 |

> ³ **Valid combinations.** SMS is considered configured only when **credentials AND a sender**
> resolve (`sms_service.sms_configured()`):
>
> - **Credentials** — `TWILIO_ACCOUNT_SID` **+** (`TWILIO_API_KEY_SID` **and**
>   `TWILIO_API_KEY_SECRET`) — *preferred*; **or** `TWILIO_ACCOUNT_SID` **+** `TWILIO_AUTH_TOKEN`.
>   API-key mode wins whenever both API-key values are present.
> - **Sender** — `TWILIO_MESSAGING_SERVICE_SID` **or** `TWILIO_FROM_NUMBER`
>   (messaging service takes precedence).
>
> A partial set (e.g. an account SID with neither an API key pair nor an auth token) counts as
> **unconfigured**.

> **SMS is inert without these — and inert *with* them until two DB switches are on.** Unconfigured,
> `send_sms` logs and returns a `skipped` result **without raising** (the same posture as
> unconfigured SMTP), so dev/test never spams ARQ retries and delivery rows read
> `skipped: not_configured`. Configured, sending still requires the per-company
> `Company.allow_sms_egress` kill switch (Admin-only, default OFF) **and** a per-user opt-in plus a
> saved phone number. The full turn-on sequence and the "no SMS arrived" checklist are in
> [docs/NOTIFICATIONS.md](NOTIFICATIONS.md) → Operational.

> **Never commit or paste credential values.** Rotate by issuing a new Twilio API key and updating
> `TWILIO_API_KEY_SID` / `TWILIO_API_KEY_SECRET` — the preferred mode exists precisely so the
> account-level `TWILIO_AUTH_TOKEN` does not have to be rotated. The client is a process-level
> singleton built on first use, so a credential change takes effect on redeploy/restart.

### File Storage

Persistent document bytes — quality-document uploads, **purchased shipping labels /
Bills of Lading** from the carrier integration, **RFQ package files**, and **uploaded
PO source documents** — go through the shared storage service
(`app/services/storage_service.py`) with two backends selected by `STORAGE_BACKEND`:

- **`local`** (default) — today's on-disk behavior, byte-for-byte: files under the
  resolved `UPLOAD_DIR` (or repo-relative `uploads/...`), and the stored reference is
  the filesystem path.
- **`s3`** — AWS S3 or any S3-compatible store (Railway buckets, Cloudflare R2 via
  `S3_ENDPOINT_URL`). Stored references are `s3://{bucket}/{key}` with tenant-prefixed,
  never-user-controlled keys (`{company_id}/documents/...`, `{company_id}/shipping/...`,
  `{company_id}/rfq_packages/...`, `{company_id}/purchase_orders/...`).

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `STORAGE_BACKEND` | No | `local` | Backend for **new** document writes: `local` or `s3`. With `s3`, the app **refuses to boot** unless `S3_BUCKET_NAME`, `AWS_ACCESS_KEY_ID`, and `AWS_SECRET_ACCESS_KEY` are all set (fail-fast, validated at startup) |
| `S3_BUCKET_NAME` | Conditional² | `werco-erp-documents` | Bucket for document storage (s3 backend) |
| `AWS_ACCESS_KEY_ID` | Conditional² | - | Object-storage access key (AWS or any S3-compatible store) |
| `AWS_SECRET_ACCESS_KEY` | Conditional² | - | Object-storage secret key |
| `AWS_REGION` | No | `us-east-1` | Region passed to the S3 client |
| `S3_ENDPOINT_URL` | No | - | Endpoint URL for S3-**compatible** stores (Railway buckets, Cloudflare R2). Leave unset/empty for AWS S3 |
| `UPLOAD_DIR` | No | `/app/uploads` | (local backend) Primary directory for document / label / BOL files. **In production point this at a mounted, backed-up volume** (or it lives only in the container's ephemeral filesystem). |
| `UPLOAD_DIR_FALLBACK` | No | `./uploads` | (local backend) Fallback directory used when `UPLOAD_DIR` is not writable (resolved to an absolute path). |

> ² **Required when `STORAGE_BACKEND=s3`** — missing values abort startup with a clear
> error rather than silently dropping documents.

> **⚠️ Record retention (AS9100D / CMMC): `local` mode on a volume-less host loses every
> stored document on redeploy.** Production Railway has **no persistent volume**, so the
> container filesystem — and every quality document, label/BOL, RFQ file, and PO source
> document on it — is discarded on each deploy. On such hosts set `STORAGE_BACKEND=s3`
> (or mount a durable volume at `UPLOAD_DIR`).

> **Switching to s3 is safe for existing rows but does not migrate files.** Stored
> references are dispatched **per-row** (`s3://...` → object storage, anything else →
> local path), so legacy local-path rows remain readable after flipping
> `STORAGE_BACKEND=s3` — *provided the local files still exist*. Existing local files
> are **not** copied to the bucket automatically; on hosts where local files are already
> ephemeral, only documents written after the switch are durable.

> **Which backend is the API actually using?** The Setup Wizard's **Document Storage**
> panel (`/setup`) and `GET /health/detailed` → `checks.storage` report the API process's
> backend and, for `local`, whether `UPLOAD_DIR` sits on a mounted volume. Neither
> describes the worker. See [API.md → Detailed health](API.md#detailed-health-document-storage)
> and [DATABASE_BACKUP.md → Uploaded documents](DATABASE_BACKUP.md#uploaded-documents).

**Railway bucket example** (S3-compatible; the CLI provides the endpoint + keys):
```bash
railway bucket create werco-erp-documents
railway bucket credentials      # prints the endpoint URL + access/secret key pair

STORAGE_BACKEND=s3
S3_BUCKET_NAME=werco-erp-documents
S3_ENDPOINT_URL=<endpoint from `railway bucket credentials`>
AWS_ACCESS_KEY_ID=<access key from `railway bucket credentials`>
AWS_SECRET_ACCESS_KEY=<secret key from `railway bucket credentials`>
AWS_REGION=us-east-1
```

### Monitoring & Error Tracking

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `SENTRY_DSN` | No | - | Sentry DSN for error tracking. Unset = Sentry is off entirely (no init, no events) |
| `SENTRY_TRACES_SAMPLE_RATE` | No | `0.1` | Fraction (0.0–1.0) of requests captured as Sentry **performance transactions**. **This is not an error-capture setting** — see below |
| `APP_RELEASE` | No | (stamped by CI) | Commit SHA of the running build, reported as the Sentry event `release` and as `checks.application.release` on `GET /health/detailed`. **Set automatically by CI** — see below |

> **`SENTRY_TRACES_SAMPLE_RATE` governs performance transactions only — never error
> capture.** Errors are governed by a *different* Sentry setting (`sample_rate`), which
> this app leaves at the SDK default of `1.0`, so **100% of exceptions are reported at
> any value of `SENTRY_TRACES_SAMPLE_RATE`, including `0.0`.** Lowering it loses latency
> traces, nothing else.
>
> The default is `0.1` rather than `1.0` because the API is polled continuously by two
> 30-second clients that produce no useful trace data — Railway's platform health check
> (`/health`) and the shop-floor wallboard — which is ~5,800 transactions/day before a
> single human touches the app. Transaction volume consumes the same Sentry
> quota/on-demand budget that errors are billed against, and once that is exhausted
> Sentry rate-limits *incoming events*: over-sampling traces is how you end up silently
> losing the error reports Sentry was turned on for. Raise it temporarily (e.g. `1.0`)
> while chasing a specific latency regression, then put it back.
>
> A value outside `0.0`–`1.0` is **rejected at startup**. Sentry reads anything `>= 1.0`
> as "sample everything", so `SENTRY_TRACES_SAMPLE_RATE=10` written meaning "10 percent"
> would otherwise do the exact opposite of what was intended.

> **`APP_RELEASE` is set by CI, not by hand.** The production deploy job in
> `.github/workflows/ci-cd.yml` writes the commit SHA to `backend/RELEASE` immediately
> before `railway up` uploads the backend, and the Dockerfile's `COPY . .` carries that
> file into the image; `app/core/config.py` reads it into `APP_RELEASE` at startup. The
> stamp therefore travels **inside the artifact** and cannot drift from the code running
> around it — deliberately *not* a Railway service variable, which is set independently
> of the build and would keep advertising the SHA CI last attempted even after a failed
> deploy or a rollback to an older image. Setting the environment variable explicitly
> overrides the file (useful for non-Railway deployments); unset and unstamped — local
> dev, Docker Compose, tests — it is simply `null` everywhere it is reported.
>
> **Do not add `backend/RELEASE` to `.gitignore` — and do not commit it either.**
> `railway up` honors `.gitignore` when choosing what to upload, so ignoring the file
> silently stops shipping it; committing it (easy to do by accident, since a manual
> deploy leaves the untracked file behind) pins one SHA that then goes stale and
> misreports every build that does not overwrite it. Guard tests in
> `backend/tests/test_sentry_observability_config.py` fail on either.
>
> **Verifying a deploy** is now one call:
> ```bash
> curl -s https://<api-host>/health/detailed | jq -r '.checks.application.release'
> ```
> Compare it to the SHA on `main`. (The neighboring `version` field is a hardcoded
> `1.0.0` kept for backward compatibility with existing monitors; it has never
> distinguished one deploy from another.)

> **What Sentry never receives.** `init_sentry` (`app/core/observability.py`, used by the API and
> the worker) keeps credentials out of Sentry in four layers, outermost last:
>
> 1. **A key denylist.** `sentry_sdk.init` gets an `EventScrubber` with `recursive=True`, whose
>    denylist is the SDK default (passwords, tokens, authorization headers, cookies, ...) plus
>    `SENTRY_EXTRA_DENYLIST`: `pin`, `new_pin` and `floor_pin` (a floor PIN, and a station or
>    visitor-tablet PIN); the password names the default misses (`plain_password`, `new_password`,
>    `current_password`, `admin_password`, `default_password`); and the hash names `stored_hash`,
>    `hashed`, `hashed_password`, `floor_pin_hash` and `password_hash`, because the bcrypt hash of a
>    4–6 digit PIN *is* the PIN to anyone who can run bcrypt a million times; and the hire-invite
>    locals `invite_token` and `invite_url` (`token` is already on the SDK default list, but the
>    SDK matches keys exactly, so `invite_token` would otherwise slip through). A key is matched
>    exactly (case-insensitive) at any depth of a request body, an `extra` or a frame's local
>    variables. The floor-PIN request fields are also declared `repr=False`.
> 2. **A `before_send` hook on every event** (`scrub_sentry_event`, also `before_send_transaction`)
>    for what a key list cannot see, because the credential sits *inside a value*:
>    - frame variables: it drops the raw request-body locals (`body_bytes`, `body`, `raw_body`,
>      `json_body`, `request_body`, `content`, which hold the body as a repr string such as
>      `b'{"employee_id": "0042", "pin": "2580"}'`), any variable whose **name** is a credential
>      key (`invite_token`, `access_token`) or is on `SENTRY_EXTRA_DENYLIST` (`invite_url`),
>      and any variable whose repr is an object carrying a credential field (a request model
>      such as `UserCreate(..., password='...')` on `POST /users/`), and
>      replaces any variable holding a bcrypt hash with `[Filtered]`;
>    - every remaining string, in the frame variables, the exception values, the top-level
>      message, `logentry` (message, formatted string and params), every breadcrumb's message and
>      data, the extras and the request data, goes through `scrub_text`.
> 3. **`scrub_text`** masks the value of every `key=value`, `key: value`, `'key': 'value'` or
>    `"key": "value"` whose key is a credential name (`password`, `pin`, `secret`, `token`,
>    `api_key` and their variants, including any name ending in one, such as `access_token`,
>    `admin_password` or `station_pin`, but not one that merely contains it, such as `token_type`),
>    keeping the key; removes bcrypt hashes; cuts SQLAlchemy's `[parameters: ...]` and Postgres's
>    `Failing row contains (...)`, which prints the whole failing row, `hashed_password` and
>    `floor_pin_hash` included; and replaces a hire-invite token in `/auth/invites/<token>` or the
>    SPA path `/invite/<token>` with `[REDACTED]` (case-insensitive, so `/Invite/<token>` is
>    covered), including `request.url`, the transaction name,
>    span descriptions, `contexts.trace.description`, and a Referer header.
> 4. **Credential routes** (every `/auth/` path, the floor-PIN routes, the password reset and change,
>    and the visitor-tablet and crew-station PIN sign-ins and PIN writes): the event loses **every**
>    frame variable and the request data entirely.
>
> Layers 2 and 3 are what cover the password **create** route too (`POST /users/`), which is not
> on the credential-route list. The application's own
> log lines that can carry a database error (the audit writer, the auth event logger) log only the
> exception's class and, for a database error, the driver error's class and SQLSTATE
> (`describe_exception`), never its text, so a logged failure cannot reach Sentry as a breadcrumb
> carrying a row. It is not a setting: it applies whenever `SENTRY_DSN` is set, and
> `backend/tests/test_sentry_observability_config.py` and `test_sentry_credential_events.py` pin it.
>
> **Debugging note: SQL errors carry no parameter values.** The database engine is created with
> `hide_parameters=True` (`app/db/database.py`), so a failed statement's message, in logs and in
> Sentry alike, shows the SQL and `[SQL parameters hidden due to hide_parameters=True]` instead of
> the values: a failed `UPDATE users SET floor_pin_hash=...` would otherwise carry the PIN's hash.
> The audit writer's and the auth event logger's error lines go further and show only the
> exception class, the driver error class and the SQLSTATE (for example `IntegrityError
> [NotNullViolation] (SQLSTATE 23502)`), and Sentry cuts `Failing row contains (...)` from any
> message. When chasing a data-dependent SQL error, reproduce it locally with the parameters logged
> by your own code, not by turning this off in a deployed environment.

### External Services

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `ANTHROPIC_API_KEY` | No | - | Anthropic API key for the AI features (PO/quote + BOM document extraction, AI routing generation, QMS clause extraction, Hank chat and smart PDF intake, `/search/nl` intent parsing, and the laser-nest parts-table AI read of a nest PDF with no text layer — task `laser_nest_parts_ai_read`, pinned to the Default tier, no per-task override variable). Every call goes through the shared client `app/services/llm_client.py`, which records per-call usage telemetry to the tenant-scoped `ai_usage_events` table (read via `GET /api/v1/ai-usage/summary` / the Admin Settings → AI Usage & Cost tab) |
| `ANTHROPIC_COPILOT_MODEL` | No | `claude-opus-5-5` | Per-task model override for Hank chat (task `copilot_chat`). With automatic selection, unset/blank/`auto` uses Claude Opus 5.5 at every conversation length. An explicit task model takes precedence over global selection; global forced models/tiers still apply when the task override is absent |
| `ANTHROPIC_HANK_INTAKE_MODEL` | No | (Default tier) | Per-task model override for saved Hank PDF extraction (`hank_document_intake`). Defaults to Sonnet for layout-aware extraction; document length or a larger structured-output budget alone does not select Opus. Set consistently on API and worker |
| `ANTHROPIC_NL_SEARCH_MODEL` | No | (router auto) | Per-task model override for the `/search/nl` natural-language intent parse (task `nl_search`). Unset: pinned to the Fast tier (Haiku) |
| `ANTHROPIC_LASER_NEST_MODEL` | No | (router auto) | Per-task model override for laser-nest PDF field extraction (task `laser_nest_extraction`, see [docs/API.md](API.md) → Laser Nests). Covers both extraction passes — the verification pass (`feature="laser_nest_verification"`) runs under the same task — but **not** the multi-page segmentation pass (task `laser_nest_segmentation`, no per-task override; tier-level overrides apply). Unset: the native-PDF (vision) path routes to the Default tier (Sonnet); the flattened-text fallback (>20 MB or unreadable PDFs) picks by complexity, escalating for OCR'd or large sheets. Pin a different tier here to override |
| `ANTHROPIC_SHEET_STOCK_MODEL` | No | (router auto) | Per-task model override for sheet-stock disambiguation on laser-nest preview (task `sheet_stock_disambiguation`, see [docs/API.md](API.md) → Laser Nests → "Sheet-stock suggestions on preview"). Unset: the **Default tier (Sonnet)**, pinned explicitly in the router rather than scored — the prompt is a short shortlist with no PDF and would otherwise score down to the Fast tier, and this is the hardest judgment in the feature (the metallurgy-and-size call the deterministic matcher refused to make). The leg only **re-ranks** a shortlist the deterministic matcher already gated — it cannot add a candidate and cannot set `auto_fill_part_id` — so pinning a cheaper or costlier model here changes ordering quality, never what may be tied. Skipped entirely when the company's `allow_ai_egress` is off, and any failure leaves the deterministic order untouched |
| `WEBHOOK_ENCRYPTION_KEY` | Conditional¹ | - | Fernet key for encrypting outbound-webhook secrets at rest. Also the **fallback** for `INTEGRATION_ENCRYPTION_KEY` when that is unset. |
| `INTEGRATION_ENCRYPTION_KEY` | Conditional¹ | (falls back to `WEBHOOK_ENCRYPTION_KEY`) | Fernet key that encrypts **integration secrets at rest** — carrier-account API keys and inbound-webhook signing secrets (see [docs/SHIPPING_CARRIER_INTEGRATION.md](SHIPPING_CARRIER_INTEGRATION.md)) **and the ProxyBox thermal-printer API key** (see [docs/THERMAL_LABEL_PRINTING.md](THERMAL_LABEL_PRINTING.md)). **Reused, not new** for thermal printing. Resolution order: `INTEGRATION_ENCRYPTION_KEY` → `WEBHOOK_ENCRYPTION_KEY` → (dev/test only) an ephemeral generated key. |

> ¹ **Required to *use* carrier integration in `production`/`staging`** — not for boot. The app and Alembic migrations start fine without a key. But because carrier API keys / inbound-webhook secrets are encrypted at rest with it (CMMC SC-28), in prod/staging **creating or using a carrier account — or verifying an inbound carrier webhook — fails loudly** until at least one of `INTEGRATION_ENCRYPTION_KEY` / `WEBHOOK_ENCRYPTION_KEY` is set (a loud startup WARNING is logged while it's absent). The ephemeral-generated-key fallback exists **only** in dev/test — a generated key does not survive a restart and differs per worker/replica, which would leave stored secrets permanently undecryptable, so it is refused outright in prod/staging rather than used silently.

> **Removed 2026-11-05: the AI auto-execute variables.** `AI_AUTO_EXECUTE_ENABLED`,
> `AI_AUTO_EXECUTE_MIN_CONFIDENCE`, `AI_AUTO_EXECUTE_FALLBACK_MIN_CONFIDENCE`,
> `AI_AUTO_EXECUTE_MAX_BATCH`, `AI_AUTO_EXECUTE_LLM_TIMEOUT` (never documented here) and
> `ANTHROPIC_AUTO_EXECUTE_MODEL` configured the always-on agent that applied Action Inbox
> recommendations without a person. Owner ruling 3 removed that agent (nothing AI-driven executes
> without a named person clicking Accept & apply; see
> [AI_ALWAYS_ON.md → Phase 5](AI_ALWAYS_ON.md#phase-5--claude-auto-execute-retired-2026-11-05)),
> so these variables are **ignored**. The nightly `aggregate_ai_learning_job` logs one WARNING
> naming any that are still set. Delete them from the API and worker services once the release
> that removed the agent is serving on both — see
> [DEPLOYMENT_RUNBOOK.md → Wave 2 rollout](DEPLOYMENT_RUNBOOK.md#wave-2-rollout) for the order.

> **Generating a Fernet key.** `WEBHOOK_ENCRYPTION_KEY` and `INTEGRATION_ENCRYPTION_KEY`
> are **Fernet** keys (not `secrets.token_urlsafe` like `SECRET_KEY`). Generate one with:
> ```bash
> python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
> ```
> A single-secret deployment can leave `INTEGRATION_ENCRYPTION_KEY` unset and rely on
> `WEBHOOK_ENCRYPTION_KEY`; use a dedicated `INTEGRATION_ENCRYPTION_KEY` to rotate carrier
> secrets independently of webhook secrets.

<a id="werco-copilot-read-only-ai-chat"></a>

<a id="hank-read-only-ai-chat"></a>

### Hank chat and tasks

Tuning knobs for `POST /api/v1/copilot/chat` (see [API → Hank](API.md#hank-ai-shop-teammate)). All
optional; the defaults are the shipped behavior. The Hank rename retains every `COPILOT_*`
variable. Its separate PDF filing form uses the existing document route
without an LLM call. Deterministic shift briefings and direct reviewed task forms also need
no Anthropic key or additional setting; task persistence requires schema migration108.
Preparing a task through chat still uses the configured chat model and company AI-egress gate.
Opt-in work-order follow-ups also work without an LLM and reuse migration108. Scheduled
checks use the existing worker selector: production rollout explicitly changes `none` to
`WORKER_CRON_JOBS=check_hank_watches_job`, enabling only the new five-minute check and keeping
all other schedules disabled. This is an existing variable, not a new setting. The PM due and
overdue alerts (2026-11-20) are a new cron, `check_maintenance_due_job`, that such an allowlist
does not pick up: add it, `WORKER_CRON_JOBS=check_hank_watches_job,check_maintenance_due_job`
(the current production value is not verified here; read it first). See
[PM due and overdue alerts](DEPLOYMENT.md#pm-due-and-overdue-alerts). Deploy
matching API/worker/frontend releases; see [Hank follow-up deployment](DEPLOYMENT.md#hank-follow-up-worker).
Manual **Check now** remains available when scheduling is disabled.
Personal preferences require additive migration 109 after 108 and matching API/worker/frontend
releases, with no new variable or cron. They are saved per employee/company in the database;
they are not environment configuration. The worker reads the current alert choice when
finishing a follow-up. See [preference deployment](DEPLOYMENT.md#hank-personal-preferences).

Smart document intake, handoffs and approved routine runs add migration110 with no
new variable, secret or cron. Intake uses existing shared storage/Redis and
`ANTHROPIC_API_KEY` through the model router and company `allow_ai_egress` gate.
Its `process_hank_intake_file_job` is request-driven and remains available when
`WORKER_CRON_JOBS=none`; disabling cron does not disable submitted extraction jobs.
The model call has a 90-second timeout with no SDK retries; PDF parsing has a
20-second wall deadline, 15-second CPU limit and a 512 MB Linux address-space cap.
API and worker need the same release and access to the same durable source storage.
Direct operational reports/forms, handoffs and routines do not require Anthropic.
Chat can attach up to five analyzed intake PDFs by ID. Their owner/company access is
checked before the model call; bounded evidence lookups reuse saved extraction and
receiving matches use deterministic database queries. No PDF bytes are resent for chat.
Chat uses automatic five-minute conversation caching alongside its explicit stable
tool/system cache breakpoint. The forced-final call retains the stable prefix cache
but does not write a new conversation cache. Usage telemetry records actual cache
creation/read tokens; savings depend on repeated-prefix traffic, not merely enabling
the setting. Other LLM features retain their existing cache policy.
Optional voice input requires already-available local browser speech recognition;
there is no backend speech service or automatic remote fallback.

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `COPILOT_RATE_LIMIT_PER_MINUTE` | No | `20` | Per-user request budget per minute (Redis sliding window when `REDIS_URL` is set, otherwise an in-process window; on top of the app-wide per-IP limits). Excess returns 429 |
| `COPILOT_MAX_TOOL_ROUNDS` | No | `8` | Tool-use rounds per chat turn before the model is forced to answer from gathered data (`truncated: true` in the response) |
| `COPILOT_MAX_OUTPUT_TOKENS` | No | `8192` | Output-token cap for the forced-final answer, shared by Opus 5.5 thinking and visible text. An explicitly set legacy value also supplies the tool-call cap unless `COPILOT_MAX_TOOL_OUTPUT_TOKENS` is set |
| `COPILOT_MAX_TOOL_OUTPUT_TOKENS` | No | `8192` | Output-token cap while tools are available, providing room for structured receiving proposals. Actual generated tokens are billed, not this ceiling. Does not itself escalate the model tier. A truncated tool response is never executed |
| `COPILOT_LLM_TIMEOUT_SECONDS` | No | `90` | Upstream Anthropic timeout per model call (seconds) |

### ProxyBox Thermal-Label Printing

HTTP timing knobs for the 4×6 thermal **receiving label** sent to a ProxyBox Zero
(pbxz.io) bridge → Westinghouse WHTP203e printer (see
[docs/THERMAL_LABEL_PRINTING.md](THERMAL_LABEL_PRINTING.md)). All optional; the
defaults are the shipped behavior. The per-company connection details (base URL /
target / API key / egress toggle) live on `CompanyPrintProfile`, **not** here.

The ProxyBox API key is **Fernet-encrypted at rest** with the same
`INTEGRATION_ENCRYPTION_KEY` (falling back to `WEBHOOK_ENCRYPTION_KEY`) used for
carrier secrets — **no new encryption key is required**. In `production`/`staging`,
storing or using a ProxyBox key fails loudly until one of those keys is set (CMMC
SC-28), exactly as for carrier secrets.

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `PROXYBOX_TIMEOUT_SECONDS` | No | `30.0` | Per-request httpx timeout for the ProxyBox bridge |
| `PROXYBOX_POLL_INTERVAL_SECONDS` | No | `1.0` | Cadence for polling `GET /jobs/{id}` for a terminal print-job state |
| `PROXYBOX_MAX_WAIT_SECONDS` | No | `30.0` | Max wait for a terminal job state; on timeout the print returns a non-failed `timeout` result (the job may still print) rather than erroring |

### Audit Log Hash Chain (CMMC AU-3.3.8)

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `AUDIT_HASH_CHAIN_ENABLED` | No | `true` | Master switch for the `audit_logs` SHA-256 hash chain. `true` (the default) is the historical behavior: advisory-locked `MAX+1` sequence allocation, `previous_hash` linked to the prior row, and a content hash per row. `false` **pauses** the chain — rows are still written with the same content, but `sequence_number` comes from a lock-free Postgres sequence, `previous_hash` is `NULL`, and `integrity_hash` is the `LEGACY_CHAIN_PAUSED` placeholder the verifier skips. |

> ⚠️ **Pausing is not fully reversible.** Rows written while paused can never be made verifiable
> retroactively, and gap-based deletion detection is permanently lost across that window. The
> database immutability triggers (migrations `008`/`060`) are unaffected by this setting and remain in
> force. While paused, and permanently for a company once any of its entries has been written while
> paused (a paused span never becomes verifiable), the QMS auto-evidence *Audit Trail* row reports the
> pause and, for a company with any audit entries, suggests `partial`, not `compliant`; a company with
> none gets `not_assessed` (`docs/API.md` → QMS Standards & Audit Readiness). Read `docs/AUDIT_LOG_RETENTION_RUNBOOK.md` →
> **Pausing the hash chain** before setting it to `false`; migration `077` must be applied first (it
> creates the sequence the paused allocator uses).

### Audit Log Retention / Archival (CMMC AU-3.3.8)

Audit logs are immutable (database triggers block UPDATE/DELETE) and are **never row-deleted** by
maintenance jobs. The monthly `archive_aged_audit_logs_job` worker cron exports audit rows past their
retention window to cold storage instead. See `docs/AUDIT_LOG_RETENTION_RUNBOOK.md`.

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `AUDIT_ARCHIVE_ENABLED` | No | `true` | Master switch for the audit archival job. When `false`, the job archives nothing. |
| `AUDIT_ARCHIVE_DIR` | No | `/var/lib/werco/audit-archive` | Cold-storage destination for exported audit segments (NDJSON). **In production point this at a mounted, backed-up volume** (or object-store mount); the worker must have write access. |
| `AUDIT_RETENTION_DAYS_DEFAULT` | No | `1095` | Fallback retention window (days) used when a company has no active `security_audit_record` retention policy. 1095 = 3 years. |
| `AUDIT_ARCHIVE_MAX_ROWS_PER_RUN` | No | `50000` | Safety cap on rows exported per company per run; large backlogs drain over successive runs. |

**Note:** the retention window is normally driven by each company's `security_audit_record`
`RetentionPolicy` (seeded by migration 030); `AUDIT_RETENTION_DAYS_DEFAULT` is only the fallback.
Physical removal of aged rows from the online DB, if ever needed, is a deliberate DBA partition-drop —
never an automated delete and never by disabling the immutability triggers.

## Frontend Configuration

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `REACT_APP_API_URL` | Yes* | `http://localhost:8000/api/v1` | Backend API URL (include /api/v1 suffix) |
| `NODE_ENV` | No | `development` | Environment: development, production, test |

**Important:** All frontend environment variables must be prefixed with `REACT_APP_` to be accessible in the browser. They are injected at build time via `vite.config.ts` (`define`).

The Vite dev server runs on **http://localhost:5173** (`npm start` / `npm run dev`). `REACT_APP_API_URL` defaults to `http://localhost:8000/api/v1` when unset (see `src/services/api.ts`), so a plain `frontend/.env` is optional for local dev. The backend's default `CORS_ORIGINS` already allows `http://localhost:5173`.

**Examples:**
```bash
# Local development
REACT_APP_API_URL=http://localhost:8000/api/v1

# Production
REACT_APP_API_URL=https://api.werco.com/api/v1
```

## E2E Testing

For Playwright E2E tests, export these in the shell that runs `npx playwright test` —
nothing loads `frontend/.env` into the Playwright process (`frontend/.env.example`
documents the canonical values).
The `E2E_*_EMAIL` / `E2E_*_SECRET` pairs must match **actual seeded users** from
`backend/scripts/seed_data.py`, otherwise login-based tests fail:

| Variable | Required | Value for the seed | Description |
|----------|----------|--------------------|-------------|
| `E2E_BASE_URL` | No | `http://localhost:5173` | Base URL Playwright targets (Vite dev server) |
| `E2E_API_URL` | No | `http://localhost:8000/api/v1` | Backend API base for Node-side calls in specs (scaffolding seeds, reachability probes) |
| `E2E_ADMIN_EMAIL` | Yes* | `admin@werco.com` | Admin user email for tests |
| `E2E_ADMIN_SECRET` | Yes* | `admin123` | Admin user password for tests |
| `E2E_MANAGER_EMAIL` | Yes* | `jsmith@werco.com` | Manager user email for tests |
| `E2E_MANAGER_SECRET` | Yes* | `password123` | Manager user password for tests |
| `E2E_OPERATOR_EMAIL` | Yes* | `bwilliams@werco.com` | Operator user email for tests |
| `E2E_OPERATOR_SECRET` | Yes* | `password123` | Operator user password for tests |
| `E2E_KIOSK_STATION_ID` | No | (unset) | Kiosk station id for crew-station tests |
| `E2E_KIOSK_PIN` | No | (unset) | That station's unlock PIN |
| `E2E_BADGE_A` / `E2E_BADGE_B` | No | (unset) | Two operator badge codes for crew sign-in |

\* Required to run against a `seed_data.py`-seeded backend. **Subtlety:** the code
defaults in `frontend/e2e/fixtures.ts` are `manager@werco.com` / `operator@werco.com`
(and empty passwords), and the seed does **not** create those users — so the email
overrides above are required both locally and in CI, not optional niceties.

**Notes:**
- Run the suite with the backend rate limiter disabled — set `RATE_LIMIT_ENABLED=false`
  on the API process. The suite logs in many times and otherwise trips the auth-login
  limit (5/min) and gets `429`s.
- `E2E_BASE_URL` defaults to `http://localhost:5173` (also wired into
  `frontend/playwright.config.ts` `baseURL` and `webServer.url`).
- In CI (`.github/workflows/e2e.yml`) all of these are set inline in the workflow to the
  throwaway dev-seed values above — they are not repository secrets (ephemeral CI
  database, disposable credentials).
- The `E2E_KIOSK_*` / `E2E_BADGE_*` vars are optional everywhere: without them the
  station flows in `e2e/crew-station-kiosk.spec.ts` self-skip (the admin-modal test still
  runs). They are deliberately unset in CI until the seed provisions a kiosk station +
  badges (known follow-up).

## Backend AI Eval Harness

Golden-fixture evals for the LLM extraction pipelines live in `backend/tests/evals/` and are
excluded from the default pytest run via the `evals` marker (see `backend/tests/evals/README.md`).
Offline mode (the default) scores stored golden outputs — **no API key, no network**.

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `RUN_LIVE_EVALS` | No | - | Set to `1` to make `pytest -m evals tests/evals` re-run each eval case against the **real Anthropic API** (billable) instead of scoring stored outputs. Live mode also requires `ANTHROPIC_API_KEY`; if either is unset, the live-gated tests are skipped and only offline scoring runs. |

## Docker Compose Variables

When using Docker Compose, set these in `.env` at the project root:

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `DB_PASSWORD` | No | (default) | PostgreSQL password - change this! |
| `SECRET_KEY` | Yes* | - | JWT signing key |
| `ANTHROPIC_API_KEY` | No | - | For AI features |

## Railway Deployment

Railway automatically provides:
- `DATABASE_URL` - PostgreSQL connection string
- `REDIS_URL` - Redis connection string (if Redis service added)
- `PORT` - Port for the application

Set these manually in Railway dashboard:
- `SECRET_KEY` - Generate a secure random key
- `REFRESH_TOKEN_SECRET_KEY` - Different secure random key
- `CORS_ORIGINS` - Your frontend URL(s)
- `ALLOWED_HOSTS` - Comma-separated hostnames the API serves (enables Host-header validation; see [Trusted Hosts](#trusted-hosts-http-host-header)). On Railway you **must** include `healthcheck.railway.app` and `localhost` (the health-check probes) alongside your public domain / `*.up.railway.app`, or the deploy's health check returns `400` and the release never goes live
- `STORAGE_BACKEND=s3` + `S3_BUCKET_NAME` / `S3_ENDPOINT_URL` / `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` / `AWS_REGION` - Railway has **no persistent volume**, so the default `local` document storage loses files on every redeploy; see [File Storage](#file-storage)
- `REACT_APP_API_URL` - Your backend URL (for frontend service)
- `TWILIO_*` / `SMS_DEFAULT_REGION` - **Only if using the notification SMS channel.** Set on the backend service (and the worker service, if separate); see [SMS (Twilio)](#sms-twilio). Leave unset to keep SMS off

## Security Best Practices

1. **Never commit `.env` files** - They're in `.gitignore` for a reason
2. **Use strong secrets** - Generate with `secrets.token_urlsafe(64)`
3. **Different secrets per environment** - Don't share keys between dev/staging/prod
4. **Rotate secrets periodically** - Especially after team member departures
5. **Use environment-specific CORS** - Don't use `*` in production
6. **Disable DEBUG in production** - Set `DEBUG=false`
7. **Set `ALLOWED_HOSTS` in production** - Lock the Host-header allowlist to your real hostnames; don't leave it at `*`

## Generating Secrets

```bash
# Python (recommended)
python -c "import secrets; print(secrets.token_urlsafe(64))"

# OpenSSL
openssl rand -base64 48

# Node.js
node -e "console.log(require('crypto').randomBytes(48).toString('base64'))"
```

## Troubleshooting

### "Invalid DATABASE_URL"
Ensure the URL format is correct: `postgresql://user:password@host:port/database`

### "CORS Error"
Add your frontend URL to `CORS_ORIGINS`. Include protocol (http/https).

### "401 Unauthorized" on all requests
Check that `SECRET_KEY` matches between token generation and validation.

### "Redis connection failed"
Verify `REDIS_URL` or individual Redis settings. Redis is optional but recommended.

### "Email not sending"
For Gmail, ensure you're using an App Password, not your account password.

### "413 Request body too large" on a large JSON save
A JSON body exceeded `MAX_JSON_BODY_BYTES` (default 256 KB; the old
`MAX_SANITIZED_JSON_BODY_BYTES` name still works). In practice this means a very large BOM create
(above roughly 1300 line items). Raise the value on the backend service — but read the sizing note
under [Request Body Size](#request-body-size-json) first, and prefer splitting the import. File
uploads are **not** affected by this setting; a 413 on an upload is that endpoint's own cap (20 MB
QMS standards, 50 MB `LASER_UPLOAD_MAX_BYTES`; every AI document route's cap is listed in
[API.md → AI document uploads](API.md#ai-document-uploads)). A 413 from the **MCP door** (`/mcp`) is a different
cap — `WERCO_MCP_MAX_UPLOAD_BYTES` (default 25 MB) on the whole JSON-RPC envelope; see
[MCP](#mcp-model-context-protocol-door-and-bridge).

### Every MCP tool call answers 401
On the HTTP door the caller's token is missing, an expired (15 min) access token, a **revoked or
expired API token** (or one whose user was deactivated), or kiosk-scoped — the client must send a
fresh one; for an API token that means an Admin mints a new one (`POST /api-tokens/`), nothing
renews it. On the stdio bridge no `WERCO_ERP_TOKEN` / `WERCO_ERP_REFRESH_TOKEN` /
`WERCO_ERP_EMAIL`+`WERCO_ERP_PASSWORD` is set, or the login/refresh failed; the bridge logs
`Credentials configured: …` on stderr at startup. See [docs/MCP.md → Troubleshooting](MCP.md#13-troubleshooting).

### The API will not start: "WERCO_MCP_READ_ONLY_DENY_TAGS names tag(s) no API route carries"
An entry in `WERCO_MCP_READ_ONLY_DENY_TAGS` matches no route's OpenAPI tag. The usual causes are a
case slip (`API tokens` for `API Tokens`) or a tag a router no longer uses. The boot check refuses
it on purpose, because a misspelled entry would deny nothing to every read-only token. Fix the
value to the exact tag, or unset the variable to get the default. `python -m app.mcp
--print-catalog` lists each tool's `tag`; run it without the bad value, since it boots the same app.
