# Werco ERP - Deployment Runbook

**Version**: 1.0.0  
**Last Updated**: 2026-01-09  
**Environment**: Railway (Primary), Self-hosted (Optional)

> **Scope.** This runbook covers the two long-standing services, `werco-api` and
> `werco-frontend`. It does **not** cover the ARQ background worker (`werco-worker`), which
> now uses the gated worker steps in the main CI/CD pipeline. Its original cutover —
> pre-flight checks, per-cron effects, staged rollout, and rollback — is
> [`WORKER_DEPLOYMENT_RUNBOOK.md`](WORKER_DEPLOYMENT_RUNBOOK.md). Two differences matter if
> you ever deploy the worker by hand: it is deployed from the **repo root**, not `backend/`,
> and it has **no healthcheck** (it serves no HTTP).

> **Vercel frontend.** The ERP at `wercomfg.app` deploys to its existing Vercel
> project. This runbook's Railway frontend commands and release checks apply to
> `werco-frontend` on Railway; they do not establish that a build is serving on
> `wercomfg.app`. Use
> [DEPLOYMENT.md → Existing ERP frontend: Fabrication Quoting](DEPLOYMENT.md#existing-erp-frontend-fabrication-quoting)
> for the estimator's deployment scope and checks. The retired Material Nesting route
> `/nest` now only redirects to `/fabrication-quotes`.

> **Retired quote-nesting runtime.** Commit `3e17456e` (2026-09-16) removed the
> Material Nesting estimator, its Node solver worker and every `/quote-nesting` API.
> A release no longer builds a nesting worker bundle or checks a manifest, Node identity
> or nesting heartbeat, and there is nothing to verify for saved runs, spacing policies,
> stock exclusions, compensated envelopes or original-DXF attachments. The worker's
> release gate is now the generic heartbeat described in
> [DEPLOYMENT.md → Existing ERP frontend: Fabrication Quoting](DEPLOYMENT.md#existing-erp-frontend-fabrication-quoting).
> Migrations `101_quote_nesting_drafts`, `102_quote_nesting_runs`,
> `103_nesting_spacing_policies` and `105_nesting_cad_sources` still run in the normal
> chain and their tables are kept as historical records with no reader or writer. On an
> ordinary application rollback do not run their downgrades: each one drops that history.

> **Piece observations.** Apply additive `104_stock_piece_observations` after
> `103_nesting_spacing_policies` in the API before frontend promotion. The PostgreSQL
> operations gate must verify both Alembic and model-bootstrap guards, RLS and table/
> sequence privilege revocation, plus real API tenant, idempotency and version races.
> Verify **Warehouse → Inventory → Piece observations**: explicit record, revision
> history and withdrawal with existing inventory permissions. This is an advisory
> register; it changes no inventory balance, availability, reservation, nesting input,
> certification eligibility or quote credit. There are no seeds, new secrets,
> dependencies, environment settings, crons or solver/profile changes. Keep the existing
> exact-release/runtime gates. On application rollback retain migration104, piece and
> observation records and audit history; do not invoke its destructive downgrade.

---

**Hank task storage.** Deploy additive `108_hank_tasks` after 107 in the API before
promoting the task-action frontend. The table starts empty; no production record
or task is seeded. Verify RLS and table/sequence revokes from `PUBLIC`, `anon`, and
`authenticated` on PostgreSQL, as well as the model-bootstrap equivalents. No new
secret or environment setting is introduced. Keep previews/receipts on ordinary
application rollback: the schema downgrade drops task history without undoing
completed ERP actions. See [Hank task storage](DEPLOYMENT.md#hank-task-storage).

**Hank follow-ups.** Reuse migration108 and release a matching API/worker/frontend
set. Scheduled checks require changing the worker's existing production
`WORKER_CRON_JOBS=none` to **`check_hank_watches_job`**, preserving every other disabled
cron. No new variable or secret is introduced. Verify exact active release, fresh
generic heartbeat, the one selected five-minute cron, and **18 of 19** suppressed
crons (17 of 19 once `check_maintenance_due_job` is added). Verify one opted-in watch's check timestamp and owner-only in-app outcome;
heartbeat health alone does not prove checks ran. **Check now** works independently
of scheduling. Restore `none` to suspend scheduled checks while retaining evidence.
See [Hank follow-up worker](DEPLOYMENT.md#hank-follow-up-worker).

**Hank personal preferences.** Apply additive **109_hank_preferences** after 108
before releasing the matching API/worker/frontend set. It seeds no rows and adds
no environment variable or cron; retain the Hank-only schedule. Verify save/reset,
current-company scoping, stale-version rejection and muted follow-up receipts.
Retain preference storage on application rollback. A deliberate 109 downgrade drops
only personal choices, preserving tasks/watch history. Suspend scheduled checks
before reverting to a worker that ignores saved alert muting, or retain a compatible
release. See [Hank personal preferences](DEPLOYMENT.md#hank-personal-preferences).

**Hank workflow expansion.** Apply **110_hank_workflows** after 109 before the
matching API/worker/frontend release. The empty intake, handoff and routine tables
retain the same RLS/revoke protections and seed no approved work. Verify shared
durable storage/Redis and registration of request-driven `process_hank_intake_file_job`;
no new cron or environment variable is needed, and the existing Hank-only cron
allowlist stays unchanged. Test upload/review/file recovery and participant/routine
access; retain tables and file evidence on application rollback. See
[Hank workflows and document intake](DEPLOYMENT.md#hank-workflows-and-document-intake).

**Consumables checkout.** Apply additive **112_consumable_checkouts** after
**111_continuous_improvement** before serving the matching API and frontend.
It creates the empty employee-checkout register, request/ledger uniqueness,
history indexes, deny-by-default PostgreSQL RLS, public/client table and sequence
revokes, and immutable UPDATE/DELETE guards. Matching model DDL protects
`create_all` bootstraps. There are no new environment variables or worker jobs,
and no automatic item, employee, opening-balance or paper-history import.

Verify **Warehouse → Consumables** in a test company: issue to an active employee,
confirm stock/ledger/history agree, replay the same request without another
deduction, refuse unavailable/insufficient stock, and check read-only access plus
Admin/Manager CSV export and its audit. Confirm Central date filters and that
checkout audit failure rolls back all effects. The migration suite covers a
disposable SQLite bootstrap upgrade/downgrade/reupgrade and compiles PostgreSQL
security DDL; it does not substitute for deployment verification on PostgreSQL.

Retain the additive table when rolling back application code. A deliberate
migration downgrade removes employee checkout history and retry receipts, while
existing inventory movements remain; preserve that history before considering a
production downgrade. See [Consumables setup and operation](CONSUMABLES.md) for
the attendant workflow. A code change alone does not deploy or initialize this
feature in production.

**Data API revoke parity.** **113_data_api_revoke_parity** applies after **112** through
the normal API boot migration path, with no deploy ordering and no matching
frontend/worker release. It is a catalog-only ACL change: it revokes
`mrp_supply_links`, `user_workspace_records` and their id sequences from `PUBLIC`,
and from `anon`/`authenticated` where those roles exist. No rows are read or written
and no table is rewritten; the app connects as the owning role, which the revoke does
not affect. It is very likely a no-op in prod for `FROM PUBLIC`. Its downgrade is a
deliberate no-op that never re-grants. Applied revision `093` also gained role-existence
checks in place; a database that already ran it is unaffected. See
[SUPABASE_SECURITY.md → Data API revoke parity](SUPABASE_SECURITY.md#data-api-revoke-parity-migration-113).

**Work-order dispatch plan (Dispatch Board v2).** Apply additive **114_wo_dispatch_rank**
after **113** through the normal API boot migration path (`start.sh` / `Dockerfile.prod` run
`alembic upgrade head` before the server starts). It adds the nullable
`work_orders.dispatch_rank` (no default, no backfill — metadata-only on PostgreSQL) and two
indexes, `ix_work_orders_company_dispatch_rank` and
`ix_operational_events_company_entity_time`. It creates no table and no RLS, revoke or role
statement, writes no row, and adds no environment variable, secret, cron or worker job.

- **The migration ships with the code, never after it.** The new API reads and writes
  `dispatch_rank`, so it must never serve against an un-migrated database. The old API never
  touches the column, so the migration may land ahead of it. The boot path already gives this
  order: the new image migrates before it serves. The worker loads the same models, so deploy it
  after the API, which is the order CI already uses.
- **What the migration locks, and for how long.** Alembic runs every pending revision in one
  transaction, and PostgreSQL holds each lock until that transaction commits. 114 splits its work
  around a commit so the expensive step locks nothing:
  - Inside the transaction, `ADD COLUMN` takes an ACCESS EXCLUSIVE lock on `work_orders`. That
    lock blocks reads as well as writes, but it covers only the `ADD COLUMN` and the small
    `ix_work_orders_company_dispatch_rank` build, both quick. The migration first runs
    `SET LOCAL lock_timeout = '5s'`. If a long transaction is holding `work_orders`, the
    migration fails after 5 seconds instead of making every `work_orders` query queue behind it.
    The new container then fails to start, the old deployment keeps serving, and redeploying is
    safe.
  - The migration then commits, which releases the `work_orders` lock. It builds
    `ix_operational_events_company_entity_time` with `CREATE INDEX CONCURRENTLY IF NOT EXISTS`,
    outside any transaction. A concurrent build blocks neither reads nor operational-event writes,
    however large the table has grown. It does wait for transactions that were already running
    to finish, so a long-running transaction delays the boot rather than the floor.
  - An interrupted concurrent build (a failed statement, or the boot killed by its health-check
    timeout) leaves an INVALID index. 114 is recorded as applied only after the build succeeds, so
    the next boot runs it again: the column and the `work_orders` index are already there and are
    skipped, and the migration checks `pg_index.indisvalid`, drops the INVALID index concurrently
    and builds it again.
  - Building the events index out of band first is no longer needed, even mid-shift. It is still
    harmless, because the migration skips a valid index:

    ```sql
    -- optional; autocommit: CONCURRENTLY cannot run inside a transaction block
    CREATE INDEX CONCURRENTLY ix_operational_events_company_entity_time
        ON operational_events (company_id, entity_type, entity_id, occurred_at);
    ```
- **Old and new versions overlap briefly.** The Vercel frontend can reach the old API for a short
  time after merge. During that window:
  - the Dispatch Board's Work orders view shows a retryable error, because the old API returns 404
    for it (the Machines view keeps working);
  - floor screens show no dispatch strip, because the notice fields are absent;
  - the old run-order schema ignores the new optional `expected_operation_ids`.
- **Verify after deploy:**
  - In a test company, add a released work order to the plan on `/dispatch`.
  - Confirm its jobs move to the front of each machine queue on the kiosk and in the Machines view.
  - Reorder the plan. A kiosk at an affected machine should show the RUN NEXT strip within one
    poll.
  - Check that the Audit Log shows one `dispatch_board` row for the save.
- **Rollback.** On an ordinary application rollback, keep the column and both indexes. Older code
  ignores `dispatch_rank`, so the queues fall back to the pre-plan order. Two things carry over:
  - Operations ordered inside a planned work order keep their `run_order` values, and the old sort
    reads those as machine ranks.
  - Redeploying the feature restores the stored plan. Clear the plan on the board first if it is no
    longer wanted.

  Downgrading 114 drops the column and both indexes and discards the plan. That is advisory data;
  the audit rows recording each change survive. The downgrade is not part of an ordinary rollback.
  See [API.md → Work-order dispatch plan](API.md).

**Customer name and code unique per company.** Apply **115_customers_unique_per_company** after
**114** through the normal API boot migration path. It replaces the global unique indexes
`ix_customers_name` / `ix_customers_code` (built by `create_all`; no earlier migration touched this
table) with plain indexes of the same names, and adds `uq_customers_company_name` /
`uq_customers_company_code` on `(company_id, name)` / `(company_id, code)`. It also drops any named
single-column unique constraint on either column if one exists. It creates no table and no RLS,
revoke or role statement, writes no row, and adds no environment variable, secret, cron or worker
job.

- **The upgrade cannot fail on data.** The new keys are strictly looser than the global ones, so
  every existing row satisfies them. No pre-flight dedup is needed.
- **Locks.** Adding each constraint takes an ACCESS EXCLUSIVE lock on `customers` (a small table,
  read by every customer picker). The migration first runs `SET LOCAL lock_timeout = '5s'`, so a
  long transaction holding `customers` fails the boot after 5 seconds instead of queueing every
  picker read behind it. The old deployment keeps serving and redeploying is safe.
- **Order.** Safe before or after the application: old code never relied on cross-company
  uniqueness. The boot path migrates before the new API serves.
- **Shipped with the same release (no migration involved):** customer edit is now Admin / Manager
  only, and customer create is Admin / Manager / Supervisor (the work-order create roles, so New
  Work Order's inline customer create keeps working for Supervisors). The Customers page still
  shows Add / Edit to every role, so tell Operator, Quality, Shipping and Viewer users that saving
  a new customer now fails with `Insufficient permissions`, and Supervisors that editing an
  existing customer does. See [RBAC → Customers](RBAC_PERMISSIONS.md#customers).
- **Verify after deploy:**
  - `SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'customers';` shows
    `ix_customers_name` and `ix_customers_code` without `UNIQUE`, plus the two `uq_customers_company_*`
    indexes.
  - As an Admin in a test company, create a customer with a supplied code that the company already
    uses. Expect **400** `Customer code already exists`, and confirm a successful create leaves one
    `customer` `CREATE` row in the Audit Log.
- **Rollback.** On an ordinary application rollback, keep the per-company constraints; older code
  works against them. The downgrade restores the global unique indexes only while no two customer
  rows share a name or code. Once two companies hold the same name or code it raises before any DDL,
  reporting how many values collide (never the values themselves). Resolving those collisions is an
  operator data decision; the migration will not pick which company's customer to rename.
  See [API.md → Customers](API.md#customers).

**Business numbers and codes unique per company.** Apply **116_business_keys_per_company** after
**115** through the normal API boot migration path. It re-keys eight columns from global to
per-company uniqueness: `ncrs.ncr_number`, `cars.car_number`, `fais.fai_number`,
`customer_complaints.complaint_number`, `return_material_authorizations.rma_number`,
`equipment.equipment_id`, `tools.tool_id` and `downtime_reason_codes.code`. For each it replaces the
global unique index `ix_<table>_<column>` with a plain index of the same name, and adds
`uq_<table>_company_<column>` on `(company_id, <column>)`. It also drops any named single-column
unique constraint on the column if one exists. It creates no table and no RLS, revoke or role
statement, writes no row, and adds no environment variable, secret, cron or worker job.

- **The upgrade cannot fail on data.** Each new key is strictly looser than the global one it
  replaces, so every existing row satisfies it. No pre-flight dedup is needed.
- **Locks.** Adding each constraint and dropping each index takes an ACCESS EXCLUSIVE lock on that
  table. The eight tables are small (tens to hundreds of rows), but the boot runs every pending
  revision in one transaction, so all eight locks are held until it commits. The migration first
  runs `SET LOCAL lock_timeout = '5s'`, so a long transaction holding any of the eight fails the
  boot after 5 seconds instead of queueing every NCR, FAI, gauge and tool read behind it. The old
  deployment keeps serving and redeploying is safe.
- **Order.** Safe to apply before the application: old code never relied on cross-company
  uniqueness. The new complaint and RMA numbering does rely on it. Against the old global indexes a
  company's next number can be one another company already holds, and that create returns **500**.
  The boot path migrates before the new API serves, so this matters only if migrations are run by
  hand.
- **What changes.** NCR, CAR and FAI numbers (`NCR-` / `CAR-` / `FAI-YYYYMMDD-NNN`) were already
  allocated per company, so a second company's first record of the day drew a number another
  company held and failed with **500** on every NCR, CAR and FAI writer. That stops. Equipment IDs,
  tool IDs and downtime reason codes are user-entered: a same-company duplicate is still **400**
  (`Equipment ID already exists`, `Tool ID already exists`, `Reason code already exists`), and
  another company's identical value is now accepted instead of refused.
- **Shipped with the same release (no migration involved):** complaint (`CC-YYYY-NNNN`) and RMA
  (`RMA-YYYY-NNNN`) numbers are now one sequence per company, allocated under a per-company
  advisory lock, so two companies may both hold `CC-2026-0001`. Existing numbers are not
  renumbered. Each company continues from its own highest existing number, so gaps left by the old
  shared sequence remain.
- **Verify after deploy:**
  - This query returns eight rows. `plain_index` must read `CREATE INDEX` (not
    `CREATE UNIQUE INDEX`), `company_unique` must read `CREATE UNIQUE INDEX … (company_id, <column>)`,
    and `constraint_type` must be `u`. A NULL means that object is missing.

    ```sql
    SELECT t.tbl || '.' || t.col AS business_key,
           ix.indexdef           AS plain_index,
           uq.indexdef           AS company_unique,
           con.contype           AS constraint_type
    FROM (VALUES ('ncrs', 'ncr_number'), ('cars', 'car_number'), ('fais', 'fai_number'),
                 ('customer_complaints', 'complaint_number'),
                 ('return_material_authorizations', 'rma_number'),
                 ('equipment', 'equipment_id'), ('tools', 'tool_id'),
                 ('downtime_reason_codes', 'code')) AS t(tbl, col)
    LEFT JOIN pg_indexes ix
           ON ix.schemaname = 'public' AND ix.indexname = 'ix_' || t.tbl || '_' || t.col
    LEFT JOIN pg_indexes uq
           ON uq.schemaname = 'public' AND uq.indexname = 'uq_' || t.tbl || '_company_' || t.col
    LEFT JOIN pg_constraint con
           ON con.conname = 'uq_' || t.tbl || '_company_' || t.col
          AND con.conrelid = ('public.' || t.tbl)::regclass
    ORDER BY 1;
    ```

  - In a test company, create an NCR and an FAI. Confirm they save with `NCR-YYYYMMDD-NNN` and
    `FAI-YYYYMMDD-NNN` numbers, and that each leaves one `CREATE` row (`ncr`, `fai`) in the Audit
    Log. Both writers are required-audited, so a missing row means the create rolled back.
  - In the same company, create equipment with an ID the company already uses. Expect **400**
    `Equipment ID already exists`.
- **Rollback.** On an ordinary application rollback, keep the per-company constraints; older code
  works against them. It numbers complaints and RMAs from the shared sequence again, which starts
  past the highest number any company holds and so cannot collide. The downgrade restores the
  eight global unique indexes only while no value in any of the eight columns is shared by two
  rows. It counts all eight columns before any DDL, and if any value is shared it raises, reporting
  `N table.column value(s)` per affected column (never the values themselves). Every generated
  number is now per company, so on a multi-company install the first same-day NCR, CAR or FAI, or
  the next complaint or RMA, in a second company is likely to create such a collision; treat the
  downgrade as one-way there. Resolving collisions is an operator data
  decision: renumbering an NCR, CAR or FAI rewrites the identifier a quality record was issued
  under, and the migration will not pick which company's record to change.
  See [API.md → Customer Complaints & RMA](API.md#customer-complaints--rma).

**MRP skips retired BOM components (Unit Change Log PR 14).** Apply **148_mrp_run_skipped_lines** after
**147_bom_label_normalized_unique** through the normal API boot migration path. It adds two columns to
the existing `mrp_runs` table: `total_skipped_lines INTEGER NOT NULL DEFAULT '0'` and
`skipped_lines JSON NULL`. Each column is guarded on its own. There is no new table (RLS on `mrp_runs`
is unchanged since `059`), no Supabase role named, no backfill and no data read or written. Every
earlier run reads a count of 0 and an empty list. Both adds are metadata-only on PostgreSQL but hold
an ACCESS EXCLUSIVE lock on the small `mrp_runs` table until the migration commits.
`SET LOCAL lock_timeout = '5s'` bounds lock acquisition; a timeout leaves the database at `147`.
There is no pre-flight query.

No environment variable, secret, cron or worker configuration change, and no role change. The worker
runs the same backend code. Once it is on the new code, an MRP run it makes (the REVIEW cron, where
enabled, or an enqueued run) writes the report too. A worker still on older code keeps planning
retired components until it is updated.

**Behavior change:** an MRP run (manual, cron or AUTO_DRAFT) no longer plans demand for a BOM line
whose component part is deleted, inactive (a NULL `is_active` counts) or not in the company. It does
not recurse under such a line, and it records the line in the run's skip report. An open work order
whose own part is deleted has no BOM exploded and is reported once; one whose part is only inactive
still plans. An AUTO_DRAFT pass refuses a retired part on the action's `error_message`. So the first
run after deploy can show fewer requirements and actions than the last one before it.

No notification changes. No new route, so the MCP tool counts are unchanged; the `create_mrp_run` and
`get_latest_mrp_run` responses gain `total_skipped_lines`. Deploy the **API first**, then the
frontend: the SPA reads the new fields as optional, so against an older API it shows no tile and no
list. See [API.md → MRP → Retired components](API.md#retired-components-mrp).

- **Verify.** On PostgreSQL:

    ```sql
    SELECT column_name, data_type, is_nullable, column_default FROM information_schema.columns
     WHERE table_name = 'mrp_runs' AND column_name IN ('total_skipped_lines', 'skipped_lines');
    -- total_skipped_lines integer NO '0'; skipped_lines json YES (null default)
    ```

  Then, in a test company:
  1. Give a test assembly (e.g. `ZZ-900-TEST-A`) an open work order whose BOM has one live component
     and one component deactivated with `POST /parts/{id}/deactivate`.
  2. Run MRP. Only the live component is planned.
  3. The MRP page shows **Skipped: retired components (1)**, and the run's details list the inactive
     line with reason *Inactive part*.
  4. Reactivate the part and run again. The component is planned and the skip count is 0.
- **Rollback.** For a code rollback, `railway run --service werco-api alembic stamp
  147_bom_label_normalized_unique` before redeploying a pre-148 API image, and leave the columns in
  place. Older code ignores them, and a later re-upgrade is a guarded no-op. Older code plans retired
  components again. `alembic downgrade 147_bom_label_normalized_unique` drops both columns and loses
  the skip report of every run made since the upgrade.

**Normalize and lock BOM revision labels (Unit Change Log PR 12a).** Apply
**147_bom_label_normalized_unique** after **146_part_change_carried_from** through the normal API boot
migration path. It adds one unique expression index to the existing `boms` table,
`uq_boms_company_part_revision_norm` on `(company_id, part_id, upper(trim(revision)))`: deleted BOMs
count, NULL labels do not collide, and the raw `uq_boms_company_part_revision` from `144` stays. No new
table (RLS on `boms` is unchanged since `059`), no Supabase role named, no business row written, and
**no backfill**: existing labels are left exactly as stored. The index is built in the migration's one
transaction (not `CONCURRENTLY`). On PostgreSQL it first takes `LOCK TABLE boms IN SHARE MODE` (the
same lock `CREATE UNIQUE INDEX` takes) so its duplicate pre-flight and the build see the same rows; that
blocks BOM writes, not reads, for the pre-flight and the build, and the table is small.
`SET LOCAL lock_timeout = '5s'` bounds lock acquisition (a timeout leaves the
database at `146`). No environment variable, secret, cron or worker change, and no role change.
**Behavior change:** new BOM labels (`POST /bom/`, `POST /bom/import`, the legacy `POST /bom/import/commit`,
a `PUT /bom/{id}` rename) are stored stripped and upper-cased, **422** when blank or over 20 characters
(over 20 was a 500); `"revision": null` on `PUT /bom/{id}` is ignored instead of storing NULL and
answering 500; a rename that only changes case or spaces writes nothing; a rename locks the part, is
**404** on a deleted part, and its label-taken **409** now uses the copy verbs' text (*"Part … already
has a BOM at revision … (a deleted one counts: restore it)."*). `POST /bom/{id}/release` now locks the
BOM row, and a Unit Setup re-run into an existing draft locks the assembly part before the BOM. No new
route, so the MCP tool counts are unchanged (810 generated, 826 in all). The frontend needs no deploy
for this change; deploy the API alone.

- **Pre-flight (REQUIRED, before merging or deploying).** The migration refuses to build the index if
  any part already has two BOMs whose labels match after `upper(trim(…))`, and a refusing migration stops
  the API boot (`start.sh` runs under `set -e`). So a person runs this read-only query against the
  production database first (Supabase SQL editor; it returns ids and counts only):

    ```sql
    BEGIN READ ONLY;
    -- 1. Would the index build fail? (spaces-only trim, what the index uses)
    SELECT company_id, part_id, upper(trim(revision)) AS norm_label, count(*) AS n,
           array_agg(id ORDER BY id) AS bom_ids, array_agg(is_deleted ORDER BY id) AS deleted
    FROM boms WHERE revision IS NOT NULL
    GROUP BY company_id, part_id, upper(trim(revision)) HAVING count(*) > 1;
    -- 2. Same with all-whitespace trimming (Python .strip() semantics)
    SELECT company_id, part_id, count(*)
    FROM boms WHERE revision IS NOT NULL
    GROUP BY company_id, part_id, upper(regexp_replace(revision, '^\s+|\s+$', '', 'g')) HAVING count(*) > 1;
    -- 3. Census: labels not in normalized form / failing the 1-5 alnum pattern / NULL / over 20 chars
    SELECT count(*) AS total,
           count(*) FILTER (WHERE revision IS NULL) AS null_labels,
           count(*) FILTER (WHERE revision <> upper(trim(revision))) AS not_normalized,
           count(*) FILTER (WHERE revision !~ '^[A-Za-z0-9]{1,5}$') AS fails_pattern
    FROM boms;
    -- 4. Parts with more than one BOM row (only possible after 144)
    SELECT count(*) FROM (SELECT 1 FROM boms GROUP BY company_id, part_id HAVING count(*) > 1) t;
    ROLLBACK;
    ```

  Query **1 must return no rows**. Queries 2-4 are information only: a row from query 2 that query 1
  did not return is a legacy label with a tab or other non-space whitespace at an end; the index cannot
  see it and the migration will not refuse it, but note the BOM ids. Query 3's `not_normalized` and
  `fails_pattern` counts are legacy labels that stay as stored (expected, not an error).
- **If query 1 returns rows.** Do not deploy. Each row names a company, a part and the BOM ids that
  share one label up to case and spaces (`deleted` says which are soft-deleted). Which BOM changes is a
  person's decision, made through the audited verbs, never by SQL on `boms`: rename a **draft** one to an
  unused label (`PUT /bom/{id}` with a new `revision`, on the code currently deployed), or, when one of
  the pair is a deleted BOM, restore it and rename it, or rename the live one. A released BOM cannot be
  renamed; unrelease it first (Admin / Manager) if it really must change. Re-run query 1 until it is
  empty, then deploy. If the migration refuses anyway (a twin created in between), the API does not boot
  on the new image: its log names the group count and the BOM ids (no part numbers, no labels). Roll back
  to the previous image (the database is still at `146`; nothing was created), resolve the twins as
  above, and redeploy.
- **Offline SQL.** Offline mode (`alembic upgrade … --sql`) cannot query the database, so it **skips** the
  in-migration pre-flight and only renders the `CREATE UNIQUE INDEX`. Whoever applies rendered SQL must
  run query 1 first.
- **Verify.** On PostgreSQL:

    ```sql
    SELECT indexname, indexdef FROM pg_indexes
     WHERE tablename = 'boms' AND indexname = 'uq_boms_company_part_revision_norm';
    -- one UNIQUE index on (company_id, part_id, upper(<trim of revision>))
    ```

  (The trim shows as `btrim((revision)::text)` or `TRIM(BOTH FROM (revision)::text)` depending on the
  PostgreSQL version; either is correct.) In a test company, on a test part (e.g. `ZZ-100-TEST-A`) with
  a draft BOM at `A`: `PUT /bom/{id}` with `"revision": " b "` answers **200** and the BOM reads `B`;
  `"revision": null` answers **200** and the label is unchanged; a 21-character label answers **422**.
  On a part with two BOM rows (one made by a copy verb), renaming the draft one to the other's label in
  lower case answers **409** naming the part and label, and nothing is saved.
- **Rollback.** For a code rollback, `railway run --service werco-api alembic stamp
  146_part_change_carried_from` before redeploying a pre-147 API image and leave the index in place:
  older code stores labels as typed, and the index then refuses (as a 500 on that older code) only a
  label that would duplicate another of the same part up to case and spaces, which its own probe
  already refused as 409 on the rename and copy doors. A later re-upgrade is a guarded no-op.
  `alembic downgrade 146_part_change_carried_from` drops the index; labels already stored normalized
  stay normalized.

**Flag and refuse dead BOM component lines (Unit Change Log PR 12b).** **No migration**: the head
stays **146_part_change_carried_from** (no column, index or CHECK; the next free number stays 147, which
PR 12a takes). No environment variable, secret, cron or worker change, and no role change. **Behavior
change:** a BOM line whose component part is deleted, inactive (a NULL `is_active` counts) or not in
the company now refuses `POST /bom/{id}/release` and `POST /bom/{id}/activate` **409** with a sentence
naming the lines, for every part; there is no override. This includes a legacy BOM that is unreleased
and released again. `POST /bom/` and `POST /bom/{id}/items` refuse a deleted component with their
existing not-found answer (400 / 404) and an inactive one **409**, and `POST /bom/` refuses a deleted
parent part **404**. The importers keep binding an inactive part but add one `warnings` entry per such
line. The two copy verbs never refuse and list dead lines in a new `dead_component_lines` response
field; `component_part` on BOM reads gains `is_deleted` / `is_active`. **An already active BOM with a
dead line is untouched**: it stays active and keeps building, and only shows the warning. MRP is
unchanged. Deploy the **API first**, then the frontend: the SPA reads the new fields as optional, so
against an older API it shows no chips and no copy warning. No new route, so the MCP tool counts are
unchanged (810 generated, 826 in all); the generated `create_bom`, `add_bom_item` and `release_bom`
tools now return these refusals.

- **Verify.** In a test company, give a test part (e.g. `ZZ-100-TEST-A`) a draft BOM with two lines,
  then deactivate one component (`POST /parts/{id}/deactivate` with a reason). The BOM screen shows an
  amber *Inactive part* chip on that line and a count banner; **Release** answers **409** naming the
  line, and the BOM stays draft. Reactivate the part (`POST /parts/{id}/activate`) and release again: **200**. Adding a line for an
  inactive part through the BOM item editor answers **409**.
- **Rollback.** A code rollback to the previous image is safe: the schema is unchanged and nothing was
  written by the checks. Older code stops refusing and stops flagging.

**Carry open changes on every revision change (Unit Change Log PR 11).** **No migration**: the head
stays **146_part_change_carried_from** (no column, CHECK, event kind or index; the next free number
stays 147). No environment variable, secret, cron or worker change. **Behavior change:** every door
that moves a part's revision — Part Detail → **New revision** (`POST /parts/{id}/revision`, the MCP
tool `create_new_revision`), **New customer revision**, and the Record change component bump — now
sends the part's open all-units engineering changes (`recorded`, whatever revision they were recorded
at) to `needs_reconfirmation` in the same transaction, one event and one required audit row each.
Before this release only a new customer revision did, and only for changes at the revision being
left. So the first revision change of a part after deploy also picks up open changes a plain bump
left behind earlier, and each moved change loses its floor "changed — verify" badge on open work
orders (jobs still on the old revision included) until engineering answers it on the Change Log
tab's re-confirmation checklist. Owner decision Q2 (B): a **full API token** (an MCP agent) that
calls `create_new_revision` on a part with anything to carry is now refused **403**
`API_TOKEN_REVISION_CARRY` and nothing is written; with nothing to carry it works as before. A
customer revision's audit rows now come bump row, carried rows, then the BOM `CREATE` row (content
unchanged). Deploy the **API first**, then the frontend: the three revision dialogs read the new
`GET /parts/{id}/revision-carry-preview`, which an older API answers **404** (the dialogs then show
a fallback sentence and the revision change still works). One generated MCP read tool is added
(`get_revision_carry_preview`): 810 generated, 826 in all; 334 generated in the read-only catalog;
66 excluded routes, unchanged.

- **Verify.** In a test company with a test part (e.g. `ZZ-100-TEST-A`) that has one open all-units
  engineering change: as an Admin, open Part Detail → **New revision**. The dialog states that one
  open change will move to "needs re-confirmation"; save with a reason. Expect a **warning** toast,
  the change on the Change Log tab's re-confirmation checklist, and in the Audit Log the
  `part_revision_bump` row (its `extra_data.carried_forward_entry_ids` naming the change) followed
  by one `STATUS_CHANGE` row on `part_change_entry` with `bump_source: revision_door`. A full API
  token calling `POST /parts/{id}/revision` on a part with an open all-units change answers **403**
  and the part's revision is unchanged.
- **Rollback.** A code rollback to the previous image is safe: the schema is unchanged. Entries
  already moved stay `needs_reconfirmation` and are answered with the existing reconfirm verb, which
  older code serves; older code simply stops carrying on a plain revision change.

**Carry a change to same-as parts (Unit Change Log PR 10b).** Apply **146_part_change_carried_from**
after **145_part_same_as** through the normal API boot migration path. It alters one existing table,
`part_change_entries`: a nullable `carried_from_entry_id` column (NULL on every existing row; no
backfill), a plain self-FK `fk_part_change_entries_carried_from` with no `ON DELETE`, the CHECK
`ck_part_change_entries_carried_from` (`carried_from_entry_id IS NULL OR component_part_id IS NOT
NULL`, which every existing row passes) and the partial unique index
`uq_part_change_entries_company_carried_from` on `(company_id, carried_from_entry_id,
component_part_id) WHERE carried_from_entry_id IS NOT NULL`. No new table (RLS on the table is
unchanged since `142`), no Supabase role named, no business row read or written; `part_change_events`
and the audit chain are untouched. The `ADD COLUMN` takes ACCESS EXCLUSIVE on `part_change_entries`
and, the revision being one transaction, holds it until the migration commits (reads and writes of
that table wait); the CHECK, the FK and the index (not `CONCURRENTLY`) each scan the table.
`SET LOCAL lock_timeout = '5s'` bounds lock acquisition (a timeout leaves the database at `145`);
the table is small. No environment
variable, secret, cron or worker change. Deploy the **API first** (it runs the migration, and the new
code reads the column), then the frontend: the change-entry detail's **Carry to same-as parts** button
calls `POST /part-change-log/{id}/carry`, which an older API answers **404**, and the dialog reads
`bom_is_active` from `GET /parts/{id}/where-used`, which an older API leaves out (the dialog then
disables no unit on that ground and leaves the active-BOM check to the server's **409**). The carry is not an MCP tool (`catalog.PART_CHANGE_JUDGMENT_OPERATIONS`); counts
unchanged at 809 generated, 825 in all; 66 excluded routes.

- **Verify.** On PostgreSQL:

    ```sql
    SELECT column_name, is_nullable FROM information_schema.columns
     WHERE table_name = 'part_change_entries' AND column_name = 'carried_from_entry_id';
    -- one row, is_nullable = YES
    SELECT indexname, indexdef FROM pg_indexes
     WHERE tablename = 'part_change_entries'
       AND indexname IN ('uq_part_change_entries_company_carried_from',
                         'uq_part_change_entries_company_request_key');
    -- both rows, each with its WHERE ... IS NOT NULL predicate
    ```

  In a test company with two test parts linked as same-as on different units (e.g. `ZZ-100-TEST-A`
  on unit `TU-1000-A` and a sibling on a second test unit whose active BOM lists it): as an Admin,
  record an all-units engineering change on the first, open it, **Carry to same-as parts**, pick the
  sibling and its unit, give a reason. Expect a new `recorded` entry on the second unit with a
  "carried from CL-…" chip, the source unchanged, and an Audit Log `CREATE` row on
  `part_change_entry` carrying `carried_from_entry_id`. Carrying it again answers `already_carried`
  and writes nothing. An API token on the carry route answers **403**.
- **Rollback.** For a code rollback, `railway run --service werco-api alembic stamp
  145_part_same_as` before redeploying a pre-146 API image and leave the column in place: older code
  ignores it, and a later re-upgrade is a guarded no-op that keeps every link. `alembic downgrade
  145_part_same_as` drops the index, CHECK, FK and column: the copies stay as ordinary `recorded`
  entries, and only their link to the source is lost from the row (the copies' `recorded` events and
  audit rows still carry `carried_from_entry_id`).

**Same-as part groups (Unit Change Log PR 10a).** Apply **145_part_same_as** after
**144_bom_per_revision** through the normal API boot migration path. It creates two new, empty,
tenant-scoped tables, `part_same_as_groups` and `part_same_as_members` (with
`uq_part_same_as_members_company_part`, `ix_part_same_as_members_company_group`, the CHECKs
`ck_part_same_as_groups_version` / `ck_part_same_as_members_reason`, and plain FKs with no
`ON DELETE` to `parts`, `users` and the group), enables RLS on both (deny-by-default, zero policies)
and revokes the Supabase roles and `PUBLIC`. No existing table is altered, no row is read or written,
and nothing is backfilled: no link is ever made automatically. The FKs take SHARE ROW EXCLUSIVE on
`parts`, `users` and `companies` for the instant of each `CREATE`, under `SET LOCAL lock_timeout =
'5s'` (a timeout leaves the database at `144`). No environment variable, secret, cron or worker
change. Deploy the **API first** (it runs the migration), then the frontend: the Part Detail
**Related** tab's **Same as** section and the Change Log / Nests "Include same-as parts" toggles call
`GET` / `POST /parts/{id}/same-as…` and send `include_same_as` / `include_component`, which an older
API answers **404** (the section) or ignores (the parameters). The two writes are not MCP tools
(`catalog.PART_SAME_AS_OPERATIONS`); the two reads add two generated tools (809 generated, 825 in
all; 65 excluded routes).

- **Verify.** On PostgreSQL:

    ```sql
    SELECT tablename, rowsecurity FROM pg_tables
     WHERE tablename IN ('part_same_as_groups', 'part_same_as_members');
    -- both rows, rowsecurity = true
    SELECT conname FROM pg_constraint
     WHERE conrelid = 'public.part_same_as_members'::regclass AND contype = 'u';
    -- uq_part_same_as_members_company_part
    ```

  In a test company with two test manufactured parts on different units (e.g. `TU-1000-A-29-2`
  on unit `TU-1000-A` and `TU-2000-B-31-2` on unit `TU-2000-B`): as an Admin, Part Detail → Related →
  **Same as** → **Link** one to the other with a reason. Expect both to list each other, and the Audit
  Log to show `CREATE` rows on `part_same_as_group` and `part_same_as_member`. An API token on the
  link route answers **403**. Unlink one with a reason: the group is dissolved (`DELETE` rows).
- **Rollback.** For a code rollback, `railway run --service werco-api alembic stamp
  144_bom_per_revision` before redeploying a pre-145 API image and leave the tables in place: older
  code ignores them, and a later re-upgrade is a guarded no-op that keeps every link. `alembic
  downgrade 144_bom_per_revision` is **lossy**: it drops both tables and every link (the audit rows
  stay on the hash chain, so the links can be reconstructed from them). While a part is a member, its
  hard delete is refused **400** until it is unlinked; soft delete and deactivate are unaffected.

**Copy a BOM to the part's current revision (Unit Change Log PR 9).** **No migration**: the head
stays **144_bom_per_revision** (145 was still free at PR 9; PR 10a takes it, above). No environment variable, secret, cron or worker
change. Deploy the **API first**, then the frontend: the Part Detail BOM revision strip's **Copy BOM
Rev X to Rev Y** and the Record change dialog's sub-assembly offer call the new
`POST /parts/{id}/bom-revision-copy`, which an older API answers **404** (in the Record change dialog
that is a warning toast after the change is saved; nothing is lost). The route is not an MCP tool
(`catalog.BOM_REVISION_OPERATIONS`), so the MCP tool counts are unchanged; the excluded-route count
goes up by one. The same release makes `PUT /bom/{id}`'s revision-rename probe compare trimmed and
case-folded, so a rename that differs only in case or spaces from another BOM of the part is now
**409**.

- **Verify.** In a test company with a test part (e.g. `ZZ-200-TEST-B`) that has an active BOM: as an
  Admin, move the part to a new revision with Part Detail → **New revision**, then on the BOM tab
  click **Copy BOM Rev X to Rev Y** with a reason. Expect a new BOM at the part's revision that is
  **draft and inactive**, with the same line count; the old BOM stays active; the Audit Log shows one
  `CREATE` on `bom` with `event: bom_revision_copy`. A second copy answers **409**, and an API token
  on the route answers **403**.
- **Rollback.** A code rollback to the previous image is safe: the schema is unchanged, and a BOM
  made by the copy is an ordinary draft, inactive BOM row that 7b code already handles.

**New customer revision and BOM activation (Unit Change Log PR 7b).** **No migration**: the head
stays **144_bom_per_revision**, so deploy 144 first (above). No environment variable, secret, cron or
worker change; API and frontend ship together, API first as usual (the Part Detail BOM revision strip
calls `POST /parts/{id}/customer-revision` and `POST /bom/{id}/activate`, which an older API answers
**404**). Neither route is an MCP tool, so the MCP catalog count is unchanged.

- **Verify.** In a test company with a test part that has an active, released BOM: as an Admin, Part
  Detail → BOM → **New customer revision** creates a draft, inactive BOM at the new label and moves the
  part's revision; release that BOM, then **Activate** it, and confirm the old BOM shows inactive and
  still released. An API token on either route answers **403**.
- **Rollback.** A code rollback to the PR 7a image is safe: the schema is unchanged, and 7a code reads
  the active BOM and each work order's pin. Once any part holds a second BOM row, rolling back **below
  144** is no longer clean: `alembic downgrade 143_laser_nest_parts` refuses (above), and a pre-144
  image would run against parts with more than one `boms` row, which its one-BOM-per-part code never
  expected. Roll back to the PR 7a image instead.

**BOM per revision and the work-order BOM pin.** Apply **144_bom_per_revision** after
**143_laser_nest_parts** through the normal API boot migration path. On `boms` it drops the global
unique on `part_id` (found by key in `pg_constraint`; `boms_part_id_key` is the expected name) and
adds `uq_boms_company_part_revision` (`UNIQUE (company_id, part_id, revision)`) and the partial unique
index `uq_boms_company_part_active` (`(company_id, part_id) WHERE is_active`). On `work_orders` it adds
the nullable `bom_id` column, the FK `fk_work_orders_bom_id` and the index `ix_work_orders_bom_id`.
No table is created and no row is read or written; existing work orders keep `bom_id` NULL (they
follow the part's active BOM, as before) and no BOM `revision` is backfilled. `ALTER TABLE boms` takes
ACCESS EXCLUSIVE on a small table; the FK and the plain (not `CONCURRENTLY`) index take SHARE ROW
EXCLUSIVE / SHARE on `work_orders` for an all-NULL column, under `SET LOCAL lock_timeout = '5s'` (a
timeout leaves the database at `143`). No environment variable, secret, cron or worker change. Deploy
the API (runs the migration) before or with the code that ships it: new code stamps and reads
`work_orders.bom_id`. No frontend dependency.

- **Verify.** On PostgreSQL:

    ```sql
    SELECT conname FROM pg_constraint
     WHERE conrelid = 'public.boms'::regclass AND contype = 'u';
    -- uq_boms_company_part_revision (and no boms_part_id_key)
    SELECT indexname, indexdef FROM pg_indexes
     WHERE tablename IN ('boms', 'work_orders')
       AND indexname IN ('uq_boms_company_part_active', 'ix_work_orders_bom_id');
    -- the first ends WHERE is_active
    ```

  In a test company, create a work order for a test part that has an active BOM and confirm its
  `work_orders.bom_id` is that BOM's id; a work order created before the deploy stays NULL.
- **Behavior change.** None visible at 7a: `POST /bom/` and the BOM imports still refuse a second BOM per
  part (PR 7b's `POST /parts/{id}/customer-revision` and, since PR 9, `POST /parts/{id}/bom-revision-copy` are the doors that make one). The pin is recorded and read (reconcile, material requirements, cost, backflush, MRP), but
  with one BOM per part it always names the BOM those readers already used. See
  [API.md → BOM per revision](API.md#bom-per-revision).
- **Rollback.** For a code rollback, `railway run --service werco-api alembic stamp
  143_laser_nest_parts` before redeploying a pre-144 API image and leave the schema in place: older
  code ignores the column and keys, and a later re-upgrade is a guarded no-op that keeps every pin.
  `alembic downgrade 143_laser_nest_parts` **refuses before any DDL** when any part has more than one
  `boms` row (any company, deleted rows included), naming only the count; otherwise it drops every
  pin and restores the global unique.

**Part change log.** Apply **142_part_change_log** after **141_wo_company_part_idx** through the
normal API boot migration path. It creates two new, empty tenant tables, `part_change_entries` and the
append-only `part_change_events` (RLS enabled, Supabase roles and `PUBLIC` revoked, and on PostgreSQL
the function `part_change_events_refuse_mutation()` with triggers refusing `UPDATE`, `DELETE` and
`TRUNCATE` on the events). It reads and writes no existing row. The new foreign keys take a brief
SHARE ROW EXCLUSIVE lock on `parts`, `bom_items`, `laser_nests`, `laser_nest_revisions`, `documents`,
`work_orders`, `engineering_change_orders` and `users` while the tables are created, under `SET LOCAL
lock_timeout = '5s'` (a timeout leaves the database at `141`). No environment
variable, secret, cron or worker change. Deploy the API (runs the migration) before the frontend; the
part page's new **Change Log** tab and Overview counts call `GET /parts/{id}/change-log`, which an
older API does not have.

- **Verify.** On PostgreSQL:

    ```sql
    SELECT relname, relrowsecurity FROM pg_class
     WHERE relname IN ('part_change_entries', 'part_change_events');   -- both true
    SELECT tgname FROM pg_trigger
     WHERE tgrelid = 'public.part_change_events'::regclass AND NOT tgisinternal;
    -- trg_part_change_events_no_update_delete, trg_part_change_events_no_truncate
    ```

  In a test company, record an engineering change on a test part from its **Change Log** tab and
  confirm it shows as `CL-…` with one `CREATE` row (`part_change_entry`) in the Audit Log.
- **Behavior change.** A part, work order or document that a change-log entry names can no longer be
  hard-deleted (both part doors **400**, work order and document **409**); soft delete is unaffected.
- **Rollback.** For a code rollback, `railway run --service werco-api alembic stamp
  141_wo_company_part_idx` before redeploying a pre-142 API image and leave the tables in place: older
  code ignores them, and a later re-upgrade is a guarded no-op that keeps every entry. `alembic
  downgrade 141_wo_company_part_idx` is **lossy**: it drops both tables and every change-log row (the
  audit rows stay on the chain). See [API.md → Part change log](API.md#part-change-log).

**Part workspace tabs and document upload limits.** Apply additive **141_wo_company_part_idx** after
**140_engineering_authorization** through the normal API boot migration path. It adds one non-unique
index, `ix_work_orders_company_part` on `work_orders(company_id, part_id)`, and nothing else: no
column, table, constraint or row write. On PostgreSQL it is built `CREATE INDEX CONCURRENTLY IF NOT
EXISTS` in an autocommit block, so it blocks neither reads nor writes; an INVALID leftover from an
interrupted build is dropped and rebuilt on the next boot. One new optional setting,
`DOCUMENT_UPLOAD_MAX_BYTES` (default 50 MiB), caps `POST /documents/upload`; leave it unset unless an
existing document workflow uploads larger files, and see `docs/ENVIRONMENT_VARIABLES.md`. That route
also starts refusing **415** a file whose extension is not on the allow-list (`docs/API.md` →
Documents). No secret, cron or worker change. Deploy the API (runs the migration) before the
frontend; the new Part workspace tabs call `GET /parts/{id}/where-used` and the new list filters, which
an older API does not have.

Rollback: the index is harmless to older code. To roll the schema back, `alembic downgrade
140_engineering_authorization` drops it (`DROP INDEX CONCURRENTLY IF EXISTS`); otherwise
`railway run --service werco-api alembic stamp 140_engineering_authorization` before redeploying a
pre-141 API image and leave the index in place. See [API.md → Parts](API.md#parts).

**Laser nest replacement.** Apply **138_laser_nest_revisions** after **137_labor_ai** through the
normal API boot migration path. It adds `laser_nests.revision` (`String(10) NOT NULL`, server default
`'A'`; no `UPDATE` is issued, so every existing nest reads `A`) under `SET LOCAL lock_timeout = '5s'`
(a timeout leaves the database at `137`), and creates the tenant table `laser_nest_revisions` (RLS
enabled, Supabase roles revoked) with PostgreSQL triggers that refuse `UPDATE`, `DELETE` and
`TRUNCATE` on it. Its nullable `cnc_number_at_replacement` column (`String(100)`, no default, no
backfill) is guarded on its own, so a database that ran an earlier build of `138` gains it on the
next boot. No environment variable, secret, cron or worker change. Deploy the API (runs the
migration) before the frontend.

Rollback: keep the schema — from a checkout of this release run
`railway run --service werco-api alembic stamp 137_labor_ai` before redeploying a pre-138 API image;
older code ignores the new column and table. (Pre-138 code does not check `laser_nest_revisions` before
deleting a document, so `DELETE /documents/{id}` on a PDF only a change record names fails at the
foreign key with a **500** instead of the **409**; nothing is lost.) The **downgrade is lossy**: it drops
every replacement record (each replacement's audit row stays on the hash chain). See
[API.md → Laser Nests](API.md#laser-nests).

**Labor AI.** Apply **137_labor_ai** after **136_wo_template_plan_snapshot** through the normal API
boot migration path. It creates four tenant tables (`labor_ai_settings`, `labor_ai_state`,
`labor_time_standards`, `labor_ai_decisions`; RLS enabled, Supabase roles revoked) and adds nullable
provenance columns to `time_entries` (four) and `work_order_operations` (three), with no default and
**no backfill**; the column adds run under `SET LOCAL lock_timeout = '5s'`, and a timeout leaves the
database at `136`. **No settings row is seeded**: a company with none reads the defaults, which have
automatic approve and close **off** (shadow) — operator prompts, supervisor alerts and estimate fill
are on. No environment variable or secret is added. Deploy order:
1. API (runs the migration), then the worker, then the frontend.
2. The release adds three worker crons (shop time, America/Chicago): `labor_ai_sweep_job` (:02 / :17 /
   :32 / :47), `learn_labor_standards_job` (01:45) and `labor_ai_daily_summary_job` (06:20). Production
   runs `WORKER_CRON_JOBS` as an allowlist (last noted as `none`; **read the current value** on
   `werco-worker` → Variables first), and an allowlist never picks up a new cron. Only **after** the new
   worker's startup log names all three — in the `cron jobs SUPPRESSED by WORKER_CRON_JOBS=…` list or as
   armed `cron:<name>` lines — append them to whatever allowlist is there and redeploy the worker. Until
   then nothing learns or sweeps on a schedule; **Admin → Labor AI → Run now** works without them.
3. After deploy, an Admin runs **Run now** once (learn, fill blank estimates, sweep — it sends no
   notifications), then watches the shadow results on Labor Review and the preview for about a week
   before turning automatic approve or close on. Turning automatic close on never closes a clock that
   was already due before it was turned on (the backlog guard); people clear that backlog.
4. Labor AI supervisor alerts are in-app only (2026-12-22). Deploying the API and worker is enough
   to stop Labor AI email: no environment variable and no database setting re-enables it. In-app
   digests, the daily summary, and the paused alert keep firing. Queued Labor AI emails are
   suppressed at send.

Rollback: **remove the three names from `WORKER_CRON_JOBS` before redeploying an older worker** — an
unknown name is a hard startup error. Keep the schema: from a checkout of this release run
`railway run --service werco-api alembic stamp 136_wo_template_plan_snapshot` before redeploying a
pre-137 API image; older code ignores the new tables and columns. The **downgrade is lossy** (drops the
ledger, learned standards, estimate provenance and prompt answers; every automatic action's audit row
stays on the hash chain). See [LABOR_AI.md](LABOR_AI.md).

**Customer-supplied parts.** Apply **134_part_customer_supplied** after
**133_maintenance_log_provenance** through the normal API boot migration path. It adds
`parts.customer_supplied` (`boolean NOT NULL`, server default `false`; no backfill on PostgreSQL, so
every existing part reads `false` and no MRP run changes until a person flags a part). A flagged part
creates no MRP demand (owner decision 2026-11-22). Under `SET LOCAL lock_timeout = '5s'` the column
add is metadata-only but briefly takes ACCESS EXCLUSIVE on `parts`; a timeout leaves the database at
`133`. No environment variable, secret, cron or worker job is added. Deploy the worker with or after
the API (new code selects the column on every part load) and the API before the frontend (an older
API drops the field the new **Customer-supplied** checkbox sends). On an application rollback keep
the migration: from a checkout of this release run `railway run --service werco-api alembic stamp
133_maintenance_log_provenance` before redeploying a pre-134 image. The **downgrade is lossy**: it drops
every flag. Full notes and verification are in
[Customer-supplied parts](DEPLOYMENT.md#customer-supplied-parts-migration-134).

**PM due and overdue alerts.** This release adds the worker cron **`check_maintenance_due_job`**
(06:15 daily shop time, America/Chicago, pinned in code since 2026-11-23; it judges each
company's own day), which sends `maintenance.due` (once per cycle within 7 days of the due date; a cycle restarts
when the record changes) and `maintenance.overdue` (recurring), in-app only, to each company's
Maintenance department plus its Admins.
No migration, secret or environment variable is added. **Owner action at deploy:** production runs
`WORKER_CRON_JOBS` as an allowlist (last documented as `check_hank_watches_job`; **the current value
is not verified** — read it on `werco-worker` → Variables first), and an allowlist never picks up a
new cron, so the job never fires until it is added: set
**`WORKER_CRON_JOBS=check_hank_watches_job,check_maintenance_due_job`** (or append the name to
whatever allowlist is there) and redeploy the worker. Count the first run's overdue alerts first.
Verify the worker's startup log lists `cron:check_maintenance_due_job -> next run …` (and `17 of 19
cron jobs SUPPRESSED` for the two-job value since the Andon SLA cron; `16 of 18` after Labor AI; `13 of 15` before). Before rolling the worker back to an older image,
remove the name: an unknown name is a hard startup error. Counts, verification and stop steps are in
[PM due and overdue alerts](DEPLOYMENT.md#pm-due-and-overdue-alerts).

**Maintenance log provenance.** Apply **133_maintenance_log_provenance** after
**132_maintenance_pm_integrity** through the normal API boot migration path; no pre-deploy check is
needed. It adds the nullable `maintenance_logs.api_token_id` (no default, no foreign key, no
backfill), which records that a standing API token filed an entry and is served as
`filed_via_api_token`, and the index `ix_maintenance_logs_maintenance_wo_id`. Under
`SET LOCAL lock_timeout = '5s'` the column add is metadata-only and the index build holds writes on
the small `maintenance_logs` table until the boot commits; a timeout leaves the database at `132`.
No environment variable, secret, cron or worker job is added. Deploy the worker with or after the
API (new code selects the column on every log read) and the API before the frontend (the
work-order detail view reads the new `GET /maintenance/work-orders/{id}/logs`). In this release
`POST /maintenance/log` also refuses a free-text, `started` or `completed` `event_type` (**422**),
so tell anyone scripting log entries. On an application rollback keep the migration: from a
checkout of this release run `railway run --service werco-api alembic stamp
132_maintenance_pm_integrity` before redeploying a pre-133 image. The **downgrade is lossy only for
provenance** (the audit rows' `extra_data.credential` keeps it). Full notes and verification are in
[Maintenance log provenance](DEPLOYMENT.md#maintenance-log-provenance-migration-133).

**PM record integrity.** Apply **132_maintenance_pm_integrity** after **131_document_access**
through the normal API boot migration path. It adds the nullable `maintenance_work_orders.schedule_checklist_snapshot`
(no backfill: existing work orders keep reading their schedule's live checklist until they complete)
and the partial unique index `uq_maintenance_work_orders_open_schedule` on `(company_id,
schedule_id)` over the open statuses, the database backstop for one open work order per PM
schedule. **The upgrade fails, naming the work orders, if any schedule already holds two open work
orders** (owner decision 2026-11-20: fail and fix by hand); the boot then rolls back to `131` and the
old deployment keeps serving. **Run this read-only check before deploying:**

```sql
SELECT company_id, schedule_id, array_agg(wo_number ORDER BY id), count(*)
  FROM maintenance_work_orders
 WHERE schedule_id IS NOT NULL
   AND status::text IN ('SCHEDULED','OVERDUE','IN_PROGRESS','ON_HOLD')
 GROUP BY 1, 2 HAVING count(*) > 1;
SELECT DISTINCT status::text FROM maintenance_work_orders;  -- confirm uppercase member names
```

The first should return no rows; the second only uppercase member names (`SCHEDULED`, `OVERDUE`,
`IN_PROGRESS`, `ON_HOLD`, `COMPLETED`, `CANCELLED`). **Remedy** if the first returns rows: cancel or
complete the extra work order on each listed schedule in the app (audited), then redeploy; never
with SQL. Under `SET LOCAL lock_timeout = '5s'` the column add is metadata-only and the index build
holds writes on the small `maintenance_work_orders` table until the boot commits; a timeout leaves
the database at `131`. No environment variable, secret, cron or worker job is added. Deploy the
worker with or after the API (new code selects the new column on every maintenance work-order load)
and the API before the frontend (the new Complete dialog omits unchanged `notes`, which the old API
treats as a wipe). On an application rollback keep the migration: from a checkout of this release
run `railway run --service werco-api alembic stamp 131_document_access` before redeploying a pre-132
image. The **downgrade is lossy**: it drops every checklist snapshot. Full notes and verification
are in [PM record integrity](DEPLOYMENT.md#pm-record-integrity-migration-132).

**Restricted and export-controlled documents.** Apply **131_document_access** after
**130_floor_pin** through the normal API boot migration path. It adds `documents.access_level`
(`standard` default, CHECK `ck_documents_access_level`, index `ix_documents_access_level`) and
`users.export_authorized` / `_at` / `_by` (FK `fk_users_export_authorized_by`), with no backfill:
every document stays `standard` and nobody is authorized, so behavior is unchanged until Quality
flags documents. On local SQLite it rebuilds both tables and refuses, changing nothing, when
`PRAGMA foreign_keys` is ON (the app and `alembic/env.py` leave it off). Under
`SET LOCAL lock_timeout = '5s'` both tables are held ACCESS EXCLUSIVE until the boot commits,
`users` first, then `documents`; a timeout leaves the database at `130`. No environment variable,
secret, cron or worker job is added. Deploy the worker with or after the API (new code selects the
new `users` columns on every sign-in) and the API before the frontend. **Owner order after the
deploy:** (1) an Admin grants export authorization (**Users → Export-authorized → Grant**) to the
right people FIRST, operators who run ITAR / EAR jobs included (a grant counts only in its own
company; deactivation revokes it); (2) Quality runs **Documents → Access review**; (3) flag
documents with **Change access**, which sets every revision of a document at once. A document
flagged `export_controlled` while nobody is authorized cannot be opened by anyone. On an application rollback keep the
columns: from a checkout of this release run `railway run --service werco-api alembic stamp
130_floor_pin` before redeploying a pre-131 image, and keep that window short, because the old code
has no access gate and every signed-in user can open every document, export-controlled ones
included. The **downgrade is lossy** and not a rollback step: it drops every level and grant.
Verification steps and the full notes are in
[Restricted and export-controlled documents](DEPLOYMENT.md#restricted-and-export-controlled-documents-migration-131).

**Floor PIN for badge sign-on.** Apply **130_floor_pin** after **129_owned_property** through the
normal API boot migration path. It is a catalog-only change with no backfill: five columns on
`users` (`floor_pin_hash`, `floor_pin_set_at`, `floor_pin_failed_attempts` NOT NULL default `0`,
`floor_pin_locked_until`, and `floor_pin_reset_required` NOT NULL default `false`) and `require_floor_pin` (NOT NULL default `false`) on `companies`, each
metadata-only on PostgreSQL 11+, with no rewrite, no index and no `UPDATE`. Nobody has a PIN and
every company is off after it, so badge sign-on is unchanged. Under `SET LOCAL lock_timeout = '5s'`
it takes a brief ACCESS EXCLUSIVE lock on `users` (read by every authenticated request), then on
`companies`; a timeout fails the boot back at `129` and redeploying is safe. No environment
variable, secret, cron or worker job is added. Deploy the worker with or after the API (new code
selects the new columns on every user and company load) and the API before the frontend. On a
local SQLite database only, the upgrade re-spells the text `'false'` SQLite's `ADD COLUMN` left on
existing companies as `0`, so the ORM does not read every company as requiring PINs; PostgreSQL gets
no `UPDATE`. Owner order: (1) set people's PINs first (Users → **Floor PIN** column, where *Not
set* shows who has none; an Admin, or a Manager for Operator / Supervisor / Shipping / Viewer
accounts only; a promotion into Admin, Manager or Quality clears the person's PIN and refuses
their badge with "Your role changed. Ask an Admin to set a new floor PIN." until an Admin sets a new
one). (2) **Before turning the policy on for the first time, rotate
`REFRESH_TOKEN_SECRET_KEY`** on `werco-api` and `werco-worker` (`railway variables set
REFRESH_TOKEN_SECRET_KEY=<new value> --service werco-api`, and the same for the worker). This signs
everyone out once. It is needed because a badge session signed in before this deploy carries no
`amr`: the policy cannot see it as a badge session and does not end it, a desk Employee-ID session
that refreshes at least weekly could survive it indefinitely, and its writes carry no
`auth_methods`, so they read like password sessions. API, wallboard and crew-station tokens are
signed with `SECRET_KEY` and keep working. (3) Then turn on Admin Settings → **Employee ID Sign-in**
(Admin). Wrong PINs add up until a correct one, and every 5th starts a longer lock (15 minutes,
2 hours, 24 hours, 48 hours, 96 hours, then 7 days); every lock expires on its own, a lock of 24
hours or more alerts the Admins in-app (`floor_pin.lockout`), and Users lists the locked PINs.
**Unlock** lifts a lock early and keeps the PIN. On the public sign-in, 60 net wrong PINs from one
address in 15 minutes (correct PINs are refunded) pause PIN sign-in from that address for 15
minutes; behind one NAT that is the whole building's desks and solo kiosks, while badges without a
PIN, password sign-in and crew stations keep working. For a leaked
PIN, **set a new PIN**: that ends every badge + PIN session of the person at its next request.
Deactivating the user only pauses such a session, and reactivating revives its refresh tokens. On an
application rollback keep the migration: before
redeploying a pre-130 image, from a checkout of this release run
`railway run --service werco-api alembic stamp 129_owned_property`. While the older code runs, sign-on
is badge-only again (no PIN step, whatever the policy says), and after rolling forward the rotation in
step (2) is needed again. The **downgrade is lossy** and not a
rollback step: it discards every PIN, PIN lock, promotion reset flag and company policy. Full notes, the owner runbook and
verification are in
[Floor PIN for badge sign-on](DEPLOYMENT.md#floor-pin-for-badge-sign-on-migration-130).

**Customer- and supplier-owned property.** Apply **129_owned_property** after **128_po_flowdown**
through the normal API boot migration path. It adds `ownership` (`NOT NULL`, server default
`'company'`), `owner_customer_id` and `owner_vendor_id`, two CHECKs and two FKs (to `customers` and
`vendors`, no `ON DELETE`) to `inventory_items`, `tools` and `po_receipts`, plus an ownership index on
the first two, with no backfill: every existing row becomes `company` with no owner, which is what it
meant before, so company stock behaves as it did. On PostgreSQL 11+ the column adds are
metadata-only (no rewrite, no NOT NULL scan). Under `SET LOCAL lock_timeout = '5s'` each table is
ACCESS EXCLUSIVE until the boot commits (`inventory_items`, `tools`, then `po_receipts`; all small),
each CHECK scans its table once, and the FKs briefly take SHARE ROW EXCLUSIVE on `customers` and
`vendors`. No environment variable, secret, cron or worker job is added. Deploy the worker with or
after the API (new code selects the columns on every inventory, tool and PO receipt load) and the API
before the frontend (an older API silently ignores the ownership fields, so customer material
received in that window would be filed as company stock). A company `POST /receiving/deliveries`
retried across the deploy still replays: its fingerprint leaves out company-default ownership fields.
On an application rollback keep the columns: before redeploying a pre-129 image, from a checkout of
this release run `railway run --service werco-api alembic stamp 128_po_flowdown`, and roll the
frontend back with it. The **downgrade is lossy** and not a rollback step: it discards who owns every
owned stock row, tool and PO receipt. **While stamped back, the old code treats owned rows as company
stock: it FIFO-draws them, merges receipts into them and counts them in inventory value, and an owned
receipt it accepts out of inspection lands as company stock**, so export the owned rows first
(`GET /inventory/?ownership=customer` / `supplier`, or the inventory export's `ownership` column) and
keep the window short. Verification steps and the full notes are in
[Customer- and supplier-owned property](DEPLOYMENT.md#customer--and-supplier-owned-property-migration-129).

**Purchase-order quality flow-down.** Apply **128_po_flowdown** after **127_ncr_car_records**
through the normal API boot migration path. It is purely additive: two new tenant tables
(`po_flowdown_profiles`, `po_quality_clauses`) with RLS enabled and revokes from `PUBLIC` / `anon` /
`authenticated` as in model bootstrap, and two nullable JSON columns on `purchase_orders`
(`quality_clause_codes`, `flowdown_snapshot`), with no backfill: nothing prints until a person turns
the block on in **Purchasing → Quality flow-down**, and a PO issued before 128 never prints one.
Under `SET LOCAL lock_timeout = '5s'` the new foreign keys briefly take SHARE ROW EXCLUSIVE on
`companies` and `users`, and each column add a brief ACCESS EXCLUSIVE lock on `purchase_orders`. No
environment variable, secret, cron or worker job is added. Deploy the worker with or after the API
(new code selects the new columns on every PO load) and the API before the frontend. Every PO's
email fingerprint changes once at this deploy: a PO email preview prepared before it is refused at
Send with a 409 asking for a fresh preview, and re-opening the composer for an already-emailed PO
prepares a new preview instead of the "already sent" replay (harmless; nothing is sent unless someone
clicks Send). On an
application rollback keep the migration: before redeploying a pre-128 image, from a checkout of this
release run `railway run --service werco-api alembic stamp 127_ncr_car_records`. The **downgrade is
lossy** and not a rollback step: it discards every issued PO's frozen flow-down record. Verification
steps and the full notes are in
[Purchase-order quality flow-down](DEPLOYMENT.md#purchase-order-quality-flow-down-migration-128).

**NCR and CAR evidence columns.** Apply **127_ncr_car_records** after **126_qms_company_id** through
the normal API boot migration path. It adds nullable NCR columns (action taken, customer concession,
re-verification, disposition stamp) and CAR columns (effectiveness result and stamp, effectiveness due,
human-factors and similar-nonconformity reviews), with two CHECKs and three FKs to `users`. There is no
backfill and no table rewrite. Under `SET LOCAL lock_timeout = '5s'` the FKs briefly take SHARE ROW
EXCLUSIVE on `users`. No environment variable, secret, cron or worker job is added. Tell Quality first:
open NCRs and corrective CARs now need the new evidence to close. On an application rollback keep the
columns: run `railway run --service werco-api alembic stamp 126_qms_company_id` before redeploying a
pre-127 image (the downgrade discards recorded evidence). Full notes are in
[NCR and CAR evidence columns](DEPLOYMENT.md#ncr-and-car-evidence-columns-migration-127).

**QMS `company_id` repair.** Apply **126_qms_company_id** after **125_work_order_comments** through
the normal API boot migration path. It adds the `company_id` column (`integer NOT NULL`, FK
`<table>_company_id_fkey`, index `ix_<table>_company_id`) that production's `qms_standards`,
`qms_clauses` and `qms_clause_evidence` lack, and no-ops on any database that has it. Production's
three tables are empty, so nothing is backfilled; elsewhere a row takes its creator's, standard's or
clause's company, or the only company, and a multi-company database with an unattributable row fails
the boot (rolled back to `125`) with the ids rather than guess. Under `SET LOCAL lock_timeout = '5s'`
the FK briefly takes SHARE ROW EXCLUSIVE on `companies`. No environment variable, secret, cron or
worker job is added. On an application rollback keep the column: before redeploying a pre-126 image,
from a checkout of this release run `railway run --service werco-api alembic stamp
125_work_order_comments`. The downgrade leaves the column in place by design. Verification and the
full notes are in [QMS `company_id` repair](DEPLOYMENT.md#qms-company_id-repair-migration-126).

**Work-order comments, mentions and watchers.** Apply **125_work_order_comments** after
**124_maintenance_assets** through the normal API boot migration path. It is purely additive: three
new tenant tables (`comments`, `comment_mentions`, `entity_watchers`) with RLS enabled and revokes
from `PUBLIC` / `anon` / `authenticated` as in model bootstrap, no change to any existing table and
no backfill. Under `SET LOCAL lock_timeout = '5s'` the new foreign keys briefly take a SHARE ROW
EXCLUSIVE lock on `users` and `companies` until the boot transaction commits; a timeout fails the
boot (in a boot that also ran 121, see 121 below). No environment variable, secret, cron or worker
job is added. Deploy the worker with the API — an older worker marks the two comment notification
events handled without notifying anyone — and the API before the frontend. On an application
rollback keep the migration: before redeploying a pre-125 image, from a checkout of this release run
`railway run --service werco-api alembic stamp 124_maintenance_assets`. The **downgrade is lossy**
and not a rollback step: it drops every comment thread and watch list (their audit rows remain).
Verification steps and the full notes are in
[Work-order comments, mentions and watchers](DEPLOYMENT.md#work-order-comments-mentions-and-watchers-migration-125).

**Approved Supplier List, equipment assets and maintenance downtime.** Apply **123_vendor_asl** after
**122_car_form_quote_rev**, then **124_maintenance_assets**, through the normal API boot migration
path. 123 adds nullable ASL columns, a CHECK and an index to `vendors` and `parts.supply_scope`, with no backfill (every vendor reads "not
on the ASL" until the ASL import or **Update approval** records a status). 124 creates
`maintenance_assets` (RLS, revokes from `PUBLIC` / `anon` / `authenticated` as in model bootstrap),
adds `asset_id` with a one-target CHECK to the three maintenance tables (making `work_center_id`
nullable), and adds `downtime_events.maintenance_work_order_id` and `maintenance_adopted` (NOT NULL
DEFAULT false). Both run `SET LOCAL lock_timeout = '5s'` and lock those tables until the boot
transaction commits; a timeout fails the boot, and in a boot that also ran 121 the database is left
at `120_production_calendar` rather than where it started (121's autocommit step committed 119 and
120 first), so stamp back before an older image restarts (see 121 below). No environment variable,
secret, cron or worker job is added. Ship the migration with or ahead of the API, and the API before the frontend.
On an application rollback keep both migrations: before redeploying a pre-123 image, from a checkout
of this release run `railway run --service werco-api alembic stamp 122_car_form_quote_rev`, or its boot
cannot find `124` and fails `/health`. Old code cannot start or complete an
asset-targeted maintenance work order (the CHECK refuses its log insert) and does not resolve
maintenance-opened downtime events. A 124 downgrade refuses while any maintenance row targets an asset;
a 123 downgrade drops every recorded ASL value. Verification steps and the full rollback notes are in
[Approved Supplier List, equipment assets and maintenance downtime](DEPLOYMENT.md#approved-supplier-list-equipment-assets-and-maintenance-downtime-migrations-123-and-124).

**CAR form fields and quote line revisions (P2.1 / P2.4).** Apply additive **122_car_form_quote_rev** after
**121_job_cost_subcontract** through the normal API boot migration path. It adds 21 nullable columns
(four named foreign keys, one index, one CHECK) to `cars` and `quote_lines.part_revision`, with no
backfill, no table and no RLS, revoke or role statement. Each `ALTER` takes a brief ACCESS EXCLUSIVE
lock under `SET LOCAL lock_timeout = '5s'`; a timeout fails the boot, and in a boot that also ran
121 it leaves the database at `120_production_calendar` (stamp back before an older image restarts —
see 121 below). No environment variable, secret, cron or worker job is added. Migrate before or
with the API, and deploy the API before or with the worker: new code on an un-migrated database
fails every CAR and quote-line load.
- **User-visible at deploy.** Every existing quote line lacks a drawing revision, so Send, quote
  email and the PDF of a quote not yet issued answer **409** until each line's Rev (or `N/A`) is
  entered on a draft or pending quote. A sent, accepted or converted quote still reprints as issued.
  Quote email previews prepared before the deploy fail at send with **409** and must be previewed
  again; a delivery still `sending` / `unknown` at the deploy that is later accepted or reconciled
  leaves its quote's status unchanged ("its workflow status was retained"), so mark that quote sent
  by hand. The PDF's FOB term is read from the company address.
- **Verify after deploy:** a CAR's **Print CAR** and **Record quality approval** (a second approval
  is **409**; `car` APPROVE row in the Audit Log), a draft quote refused at Send until its Revs are
  entered, and an FAI customer approval followed by the FAI **Log** view and an Admin/Manager export
  (`fai` EXPORT row).
- **Rollback: stamp to `121`, do not downgrade.** Keep the columns; older code never reads them.
  Before redeploying an older image, from a checkout of this release run
  `railway run --service werco-api alembic stamp 121_job_cost_subcontract`, or its boot cannot find
  `122` and fails `/health`. The downgrade drops every recorded CAR form field, Quality Manager
  approval and quote-line revision. See
  [CAR form fields, quote line revisions and the FAI log](DEPLOYMENT.md#car-form-fields-quote-line-revisions-and-the-fai-log-migration-122).

**Job cost subcontract (P1.3).** Apply additive **121_job_cost_subcontract** after
**120_production_calendar** through the normal API boot migration path: one NOT NULL DEFAULT 0
column on `job_costs` and, where the native `costentrytype` enum exists, its `SUBCONTRACT` label. No
backfill, no environment variable, no worker job. Before rolling back to a pre-121 image, re-key any
`SUBCONTRACT` cost entries to `other` through the API — older code cannot load them (see
`DEPLOYMENT.md` → Job cost subcontract element). **121 splits its boot in two:** its enum-label
step commits every revision the same boot applied before it, so a boot that fails at or after 121
leaves the database at `120_production_calendar`, not where it started, and an older image then
cannot start (`Can't locate revision identified by '120_production_calendar'`). Before that image
restarts, stamp back to its head (`alembic stamp 119_api_token_scope`, or `118_dashboard_layouts`
for an image before 119); the next forward boot re-runs 119 and 120 as guarded no-ops
([DEPLOYMENT.md → Job cost subcontract element](DEPLOYMENT.md#job-cost-subcontract-element-migration-121)).

**Production calendar (P1.2).** Apply additive **120_production_calendar** after
**119_api_token_scope** through the normal API boot
migration path: four empty tenant tables plus the nullable `oee_records.shift_id` FK + index, no
backfill, no seeded calendar, RLS/revokes as for every new table. Deploy-time behavior change: every
tenant's day boundaries for OEE, the OEE cron, reports, downtime filters, job-cost labor dates and
analytics move from UTC dates to company-local (production) days. Once the calendar is saved, the
wallboard TODAY bar and the dashboard's "Operations Completed Today" reset at the production-day start
(05:00 for Werco) instead of Central midnight. Post-deploy steps (owner): save
Werco's calendar (`docs/API.md` → Production calendar & shifts, worked example), run the
working-calendar sync dry run, review the per-work-center diff, commit. Verify with
`GET /production-calendar/resolve?at=2026-11-18T07:30:00Z&work_center_id=<WLD-01>` → production day
2026-11-17, shift `W2`. No environment variable, secret or new worker job.

**Company-local dates and export datetime cells (P1.1).** No migration, environment variable or
worker job, but consumer-visible on deploy: every `/exports/*` datetime cell changes from naive UTC
(`2026-01-15 23:30:00`) to company-local ISO-8601 with its offset (`2026-01-15T17:30:00-06:00`);
calendar-date filters (the work-order and inventory-transaction exports, `GET /job-costs/`, analytics
periods, `/reports/ship-otd`) select company-local days instead of UTC dates, and a reversed range is
**422**; about 30 JSON response models that emitted zone-less datetimes now carry the `Z` (same
instant). Tell anyone with a script or spreadsheet that parses an export — see `docs/API.md` →
Spreadsheet Exports → Date filters and datetime cells.

**Saved dashboard layouts.** Apply additive **118_dashboard_layouts** after
**117_operation_short_declared** through the normal API boot migration path. It creates the empty
per-company, per-user `dashboard_layouts` table and seeds no rows, so every role keeps the default
dashboard until someone saves a layout. PostgreSQL RLS and table/sequence revokes from `PUBLIC`,
`anon` and `authenticated` match model bootstrap. No environment variable, secret, cron or worker
job is added. Deploy order is free: the frontend treats a 404 (or 405) from `GET /dashboard/layout`
as "not deployed yet", renders the default dashboard and hides **Customize**. Verify a save, a
reload in another browser, a stale-tab 409 (edit mode open in two tabs, **Done** with a change in
each — Customize re-reads the layout on entry, so a tab merely left open does not conflict), a
reset, and `dashboard_layout` rows in the Audit Log.
Keep the table on ordinary application rollback; a deliberate 118 downgrade drops every saved
layout (users fall back to the default; the audit rows remain). **Since 2026-12-16 the SPA no
longer uses these routes** (the dashboard is one fixed page with no Customize); the backend is
unchanged until a later removal PR, and the verify steps above apply only to an older frontend. See
[Saved dashboard layouts](DEPLOYMENT.md#saved-dashboard-layouts).

## Table of Contents

1. [Quick Reference](#quick-reference)
2. [Pre-Deployment Checklist](#pre-deployment-checklist)
   - [Wave 2 rollout](#wave-2-rollout) (owner rulings of 2026-11-05; one-off steps)
3. [Standard Deployment](#standard-deployment)
4. [Hotfix Deployment](#hotfix-deployment)
5. [Rollback Procedures](#rollback-procedures)
6. [Database Operations](#database-operations)
7. [Health Checks & Verification](#health-checks--verification)
8. [Troubleshooting Guide](#troubleshooting-guide)
9. [Emergency Contacts](#emergency-contacts)

---

## Quick Reference

### URLs
| Environment | Frontend | Backend API | Health Check |
|-------------|----------|-------------|--------------|
| Production | https://werco-frontend-production.up.railway.app | https://werco-api-production.up.railway.app | /health |
| Staging | (configure if needed) | (configure if needed) | /health |

### Commands Cheat Sheet
```powershell
# Deploy backend (stamp the commit first so /health/detailed can name the build,
# then delete the stamp — it is untracked on purpose and must not get committed)
cd backend; git rev-parse HEAD | Out-File -Encoding ascii RELEASE; railway up --service werco-api . --path-as-root; Remove-Item RELEASE

# What commit is production actually running?
(Invoke-RestMethod "https://werco-api-production.up.railway.app/health/detailed").checks.application.release

# Deploy frontend
cd frontend; railway up --service werco-frontend . --path-as-root

# View logs
railway logs --service werco-api
railway logs --service werco-frontend

# Health check
curl https://werco-api-production.up.railway.app/health/ready
```

### Critical Environment Variables
| Variable | Description | Required |
|----------|-------------|----------|
| `SECRET_KEY` | JWT signing key (64+ chars) | Yes |
| `DATABASE_URL` | PostgreSQL connection | Auto (Railway) |
| `CORS_ORIGINS` | Frontend URL(s) | Yes |
| `ALLOWED_HOSTS` | HTTP `Host`-header allowlist. Default `*` disables validation; lock to your real hostnames in prod. On Railway **must** include `healthcheck.railway.app` and `localhost` (health-check probes) or the deploy fails its health check — see [Trusted Hosts](ENVIRONMENT_VARIABLES.md#trusted-hosts-http-host-header) | Recommended |
| `ENVIRONMENT` | production/staging/development | Yes |
| `SENTRY_DSN` | Error tracking | Recommended |
| `WERCO_MCP_HTTP_ENABLED` | Serve the API to agents as MCP tools at `/mcp` (see [Enabling the MCP door](#enabling-the-mcp-door-optional)). Default `false` = nothing mounted | Optional |

### Enabling the MCP door (optional)

[docs/MCP.md](MCP.md). **No new service** — the door is a route on the existing backend service.

1. Set `WERCO_MCP_HTTP_ENABLED=true` on the **backend** Railway service (`railway variables set
   WERCO_MCP_HTTP_ENABLED=true --service werco-api`); leave `WERCO_MCP_HTTP_PATH` at its default
   `/mcp` unless the path is taken. Redeploy (a variable change triggers one).
2. It is **stateless by construction**, so the existing `uvicorn --workers ${WEB_CONCURRENCY:-2}`
   command in `backend/Dockerfile` needs no change and no sticky sessions: every `POST /mcp` is
   self-contained, and consecutive calls may land on different workers.
3. Verify: `curl -s -o /dev/null -w "%{http_code}\n" -X POST https://<api-host>/mcp` must answer
   **401** (the door is up and refusing an unauthenticated caller); before the change it answers
   **404**. The startup log line `MCP door serving at /mcp` confirms the lifespan armed it. A
   **503** `MCP door is not running` means the route is mounted but the lifespan never ran.
4. Hand agents an **API token** for a dedicated user (e.g. *Werco Assistant*): an Admin mints it
   at **Admin → API Tokens** or with `POST /api/v1/api-tokens/`
   ([API.md → API tokens](API.md#api-tokens-bots-and-mcp-clients)),
   it never expires unless issued with a lifetime, and it is revoked with a reason. No server-side
   secret is involved — it is signed with the existing `SECRET_KEY`, so rotating that key revokes
   every API token at once. A normal 15-minute access token also works, but then the client must
   renew it itself. An agent that only reads gets a **read-only** token. An **outside AI service**
   such as Claude's custom connector gets a read-only, **AI-external** token bound to a Viewer
   user. That token is refused at the door until the company's AI egress is turned on, which only
   happens after the empowered official clears it. Follow
   [EXPORT_CONTROL_AI_EGRESS.md → Hand-back](EXPORT_CONTROL_AI_EGRESS.md#8-hand-back-connecting-claude-after-p0-ships).
   Narrowed tokens need migration `119_api_token_scope`
   ([DEPLOYMENT.md](DEPLOYMENT.md#read-only-and-ai-external-api-tokens-migration-119)).

Turning it off is the same variable set back to `false` plus a redeploy; nothing else is left
behind. The caps (`WERCO_MCP_MAX_UPLOAD_BYTES` 25 MB envelope, `WERCO_MCP_MAX_RESULT_CHARS`,
`WERCO_MCP_MAX_BLOB_BYTES`) and the read-only deny list (`WERCO_MCP_READ_ONLY_DENY_TAGS`, which
also governs direct `/api/v1` calls) are documented in
[ENVIRONMENT_VARIABLES.md → MCP](ENVIRONMENT_VARIABLES.md#mcp-model-context-protocol-door-and-bridge).

---

## Change Control & Production Deploy Model

**Production auto-deploys from `main`. There is no manual approval gate.** _(Governance
change effective 2026-06-22.)_

The change-control path is:

1. **All changes reach `main` through a pull request with passing CI.** `main` is
   protected by a repository ruleset: a PR is required before merge (hands-off /
   merge-when-green — **0 required human approvals**), the CI status checks must pass,
   and force-pushes and branch deletion are blocked. Repo admins retain a documented
   break-glass bypass for emergencies. Direct pushes to `main` are PR-gated for
   non-admins.
2. **A push to `main` triggers the production deploy automatically** via GitHub Actions
   (`ci-cd.yml` / `deploy-frontend-production.yml`) — no human approval step. The
   `production` GitHub environment previously carried a required-reviewer rule; that rule
   has been **removed**. Two compensating controls remain:
   - a **deployment-branch policy** on the `production` environment that allows **only
     `main`** to deploy; and
   - **post-deploy checks that fail the job unless the new commit is actually serving**
     — `Verify production is serving this commit` (`ci-cd.yml`) and `Verify the deployed
     bundle is this commit` (`deploy-frontend-production.yml`). Both poll the running
     service for the release SHA this run stamped (see item 4) via
     `.github/scripts/verify_release.py`, so they cannot pass on a deploy that never
     landed. They replaced a `curl /health` loop that the **previous** container answered
     just as happily — it proved the site was up, never that the deploy had landed.
3. **Rollback:** redeploy a known-good commit (see [Rollback
   Procedures](#rollback-procedures)); to reinstate a manual gate, re-add the required
   reviewer on the `production` environment.
4. **The deployed commit is stamped into the artifact.** The `Stamp release SHA into the
   backend artifact` step writes `$GITHUB_SHA` to `backend/RELEASE` immediately **before**
   `railway up` uploads the backend; the Dockerfile copies it into the image, and the app
   reads it into `APP_RELEASE` at startup. That value is reported to Sentry as the event
   `release` and by `/health/detailed` as `checks.application.release`, so a running
   container can always name the commit it was built from — see [Health Check
   Endpoints](#health-check-endpoints). It is deliberately **not** a Railway service
   variable: a variable is set independently of the build and would keep advertising the
   SHA CI last attempted even after a failed deploy or a rollback to an older image.

   The frontend carries the same stamp: `Stamp release SHA into the frontend artifact`
   writes `$GITHUB_SHA` to `frontend/public/release.txt`, Vite copies `public/` into the
   build output verbatim, and nginx serves it at `/release.txt`. Neither marker may be
   gitignored (`railway up` honors `.gitignore`) or committed (a committed SHA goes stale
   and lies); `test_ci_workflow_gates.py` and `test_sentry_observability_config.py` hold
   both rules.

5. **`railway up`'s exit status is advisory, and that is deliberate.** On **2026-08-04**
   two consecutive production deploys (PRs #198 and #203) were reported RED while the
   code shipped fine: the CLI uploaded, Railway built and released the new image, and
   then the CLI exited 1 with `Failed to stream build logs: Failed to retrieve build log`
   about 66 s later. Because a failed step skips the rest of the job, that also skipped
   the frontend deploy, the worker deploy, `verify_launch`, and the GitHub Release —
   production ran two commits that the release history denied, and `deploy-892` sat
   mislabelled as "Latest".

   The deploy steps therefore carry `continue-on-error: true`, and the job is gated on
   evidence instead:
   - **`Confirm Railway accepted the <service> upload`** — greps the teed CLI output for
     the `Build Logs:` URL, which is printed only once an upload is accepted and a build
     queued. This fails **fast** on a bad token or project ID, instead of waiting out the
     release poll.
   - **`Verify production is serving this commit`** — the real gate (item 2).

   Diagnosing a red deploy: if the receipt step passed but verification timed out, the
   upload reached Railway and the **build or container start** failed — open the
   `Build Logs:` URL from the deploy step. If the receipt step failed, the upload itself
   was rejected — check `RAILWAY_TOKEN` / `RAILWAY_PROJECT_ID`.

   `ci-cd.yml`'s `deploy-staging` job is **not** covered by any of this. It fires on
   `develop` (unused — every PR merges to `main`), stamps nothing, and keeps the older
   `curl /health` check, so it carries the same latent false-failure. Give it the same
   treatment if `develop` is ever revived.

The manual `railway up` commands below remain valid for **break-glass / out-of-band**
deploys (e.g. when a CI deploy job itself is broken). They are not the routine path —
merging a green PR to `main` is. A manual deploy skips CI's release stamp, so write the
SHA to `backend/RELEASE` yourself before `railway up` (the commands below do) or accept a
`null` release on that build.

---

## Pre-Deployment Checklist

### Before Every Deployment

- [ ] All tests passing locally
- [ ] Change merged to `main` via a PR with passing CI (the `main` ruleset enforces this;
      0 human approvals are required — merge-when-green)
- [ ] Git status clean (no uncommitted changes)
- [ ] Current branch is `main`
- [ ] Restore point confirmed (for DB changes) — see [DATABASE_BACKUP.md → Before a risky change](DATABASE_BACKUP.md#before-a-risky-change)
- [ ] Team notified of deployment

### For Database Migrations

- [ ] Migration tested locally
- [ ] Rollback migration available
- [ ] Restore point confirmed before migration ([DATABASE_BACKUP.md](DATABASE_BACKUP.md#before-a-risky-change))
- [ ] Deployment window scheduled (if needed)

### Verification Commands
```powershell
# Verify clean git status
git status

# Verify on main branch
git branch --show-current

# Run tests
cd backend; python -m pytest tests/ -v
cd frontend; npm test
```

---

## Wave 2 rollout

One-off steps for the PRs that implement the owner rulings of 2026-11-05. They merge in this
order: AI governance (ruling 3) first, then the floor gates (ruling 2), then the short-count
completion rule (ruling 1). Each PR appends its own steps below, in merge order. **Production
auto-deploys from `main`** ([Change Control](#change-control--production-deploy-model)), so every
"before merging" step must be finished before that PR's merge button is clicked.

### 1. AI governance — remove AI auto-execute (ruling 3)

Ruling 3: nothing AI-driven executes without a named person clicking Accept. Until this PR serves,
production runs an always-on agent that applies Action Inbox recommendations (priority changes,
blocker escalations, draft POs and NCRs) with no person involved. It runs at the end of the
nightly `aggregate_ai_learning_job` (05:30, worker time zone) and of every
`POST /api/v1/ai/aggregate`, which any Admin, Manager or Supervisor can call, including an agent
through MCP. It is **on by default**, and it keeps running even with company AI egress off (it
falls back to a confidence threshold). See
[AI_ALWAYS_ON.md → Phase 5](AI_ALWAYS_ON.md#phase-5--claude-auto-execute-retired-2026-11-05).

**Before merging (an operator, not code):**

1. On Railway, set `AI_AUTO_EXECUTE_ENABLED=false` on **both** `werco-api` and `werco-worker`.
   The old code reads it at import, so each service must restart; saving a Railway variable
   redeploys the service. One service is not enough: the API runs the agent for
   `POST /ai/aggregate`, the worker for the nightly job.
2. Confirm the agent has stopped. After both services have restarted, the next nightly worker
   log line `AI learning aggregation complete: {…}` must show `'auto_executed': 0`. This
   read-only query must also show no `last_auto_executed` after the time you set the variable:

   ```sql
   SELECT company_id,
          COUNT(*)        AS auto_executed_total,
          MAX(acted_at)   AS last_auto_executed
     FROM ai_recommendations
    WHERE status = 'accepted'
      AND status_reason = 'Auto-executed by Claude always-on agent'
    GROUP BY company_id;
   ```

   Keep the result. Those rows, and the audit rows the agent wrote, are attributed to a borrowed
   Admin / Manager / Supervisor account, not to a person who decided. Any "who approved" review
   must exclude them.

**Merging deploys the API and the worker together, and must.** The release changes `backend/`,
so the CI run that deploys `werco-api` also deploys `werco-worker` from the same commit. It fails
with "This release changes the worker, but its reviewed production deploy path is disabled"
unless the `DEPLOY_WORKER_PRODUCTION` repository variable is `true`. Do not run either service on
the new commit alone. An old worker image still contains the agent. That agent also picks up
`apply_on_accept` cards, which this release mints for a person's click. Keep
`AI_AUTO_EXECUTE_ENABLED=false` on both services until both serve this release.

**After the deploy:**

1. Check that `Verify production is serving this commit` and `Verify the active worker has this
   release and a fresh heartbeat` both passed in the CI run.
2. After the next nightly run, the worker's `AI learning aggregation complete:` summary has **no**
   `auto_executed` key and has `closed_target_recommendations_staled`. The first run after the
   deploy can retire a backlog of cards whose blocker is closed or whose work order is finished
   or deleted.
3. Only then **delete** the retired variables from both services: `AI_AUTO_EXECUTE_ENABLED`,
   `AI_AUTO_EXECUTE_MIN_CONFIDENCE`, `AI_AUTO_EXECUTE_FALLBACK_MIN_CONFIDENCE`,
   `AI_AUTO_EXECUTE_MAX_BATCH`, `AI_AUTO_EXECUTE_LLM_TIMEOUT` and `ANTHROPIC_AUTO_EXECUTE_MODEL`.
   The new code ignores them, and the nightly job logs one `Ignoring retired setting(s) …`
   WARNING while any is still set. Deleting `AI_AUTO_EXECUTE_ENABLED` any earlier would re-arm the
   agent in an old image, because it defaults to on.
4. Tell the floor leads what changed: with company AI egress **off** (the default), no one can
   Accept & apply. Cards show what they would do, and a person who could apply one can
   **Mark handled**. Operators, Quality users (except on NCR cards) and API tokens can no longer
   close action cards with Accept. Agents cannot apply recommendations at all.

**Rollback:** rolling back to an image older than this PR **re-arms the agent** unless
`AI_AUTO_EXECUTE_ENABLED=false` is set on that service. Set it before redeploying the older
commit. This PR has no migration of its own, but once `117` (item 3) has been applied, an older
image cannot boot until the database is stamped back to `116` — see
[Rollback Backend](#rollback-backend-railway).

### 2. Floor gates — draft and on-hold work orders refuse every start (ruling 2)

No migration and no environment variable. After this deploy, clock-in, both operation-start verbs and completing a
READY operation refuse **409** on a work order that is DRAFT or ON_HOLD (so does a hand-set
`status: in_progress`, or a `quantity_complete` raise on a not-started operation, through
`PUT /api/v1/work-orders/operations/{id}`), and a held work order goes
back to the floor through **Resume Work Order** (`POST /api/v1/work-orders/{id}/resume`), which
resumes to DRAFT when no release is on record. Before deploying, run these two **read-only** queries against
production (Supabase SQL editor; status enum labels are stored uppercase) and have a supervisor
clear what they find. Operators already clocked in are not affected: clock-out, production reports
and completing an IN_PROGRESS operation stay allowed on a held job.

1. **Draft or held jobs that still carry floor work.** These become un-joinable the moment the
   deploy lands. Release each DRAFT one (Work Order detail → **Release**) or, after the deploy,
   resume each held one.

   ```sql
   SELECT wo.company_id, wo.id, wo.work_order_number, wo.status,
     count(DISTINCT op.id) FILTER (WHERE op.status IN ('READY','IN_PROGRESS')) AS ready_or_running_ops,
     count(DISTINCT te.id) FILTER (WHERE te.clock_out IS NULL) AS open_time_entries
   FROM work_orders wo
   LEFT JOIN work_order_operations op ON op.work_order_id = wo.id AND op.company_id = wo.company_id
   LEFT JOIN time_entries te ON te.work_order_id = wo.id AND te.company_id = wo.company_id
   WHERE wo.is_deleted = false AND wo.status IN ('DRAFT','ON_HOLD')
   GROUP BY wo.company_id, wo.id, wo.work_order_number, wo.status
   HAVING count(DISTINCT op.id) FILTER (WHERE op.status IN ('READY','IN_PROGRESS')) > 0
       OR count(DISTINCT te.id) FILTER (WHERE te.clock_out IS NULL) > 0
   ORDER BY wo.company_id, wo.work_order_number;
   ```

2. **Held jobs with no release record.** These resume to **DRAFT** (their un-worked READY
   operations return to PENDING) and then need a **Release** click. Expect older laser nest
   packages, MRP auto-released work orders and work orders released through a raw `PUT` here.

   ```sql
   SELECT company_id, id, work_order_number, work_order_type, updated_at
   FROM work_orders
   WHERE is_deleted = false AND status = 'ON_HOLD' AND released_at IS NULL AND released_by IS NULL
   ORDER BY company_id, work_order_number;
   ```

3. **Training handouts.** The onboarding markdown (`docs/onboarding/02-operator-shop-floor.md`,
   `04-planner-supervisor-manager.md`) describes the new "Not released" / "WO on hold" refusals and
   Start / Hold / Resume Work Order, but the committed PDFs in `docs/onboarding/pdf/` were **not**
   regenerated — no generator in the repo produces them (they are Chrome print-to-PDF renders of the
   markdown; `docs/onboarding/generate_onboarding_pdfs.py` builds only `quick-reference/`). Before
   handing the operator or supervisor guide to anyone after this deploy, re-print those two PDFs from
   the current markdown (once, after the short-count PR if it ships in the same window).

See `docs/API.md` → Work Orders → "Draft and on-hold work orders refuse every start".

### 3. Short count at operation completion (ruling 1)

One migration, no environment variable. After this deploy a short count at operation completion is reported as scrap with a reason
or the operation stays open: `POST /api/v1/shop-floor/operations/{id}/complete` closes at the good
the floor recorded and refuses **409** (writing nothing) while units are unaccounted, the office
operation complete and force-complete apply the same rule, and an API token may not close work short
or report scrap anywhere (**403**; owner decision 2026-11-07).

1. **Migration `117_operation_short_declared`** (down-revision `116_business_keys_per_company`) adds
   one nullable `Float` column, `work_order_operations.quantity_short_declared` — no default, no
   backfill, no index, no RLS or grant change. It runs at **API boot** (`alembic upgrade head` in the
   API image's start command, before uvicorn) and is a metadata-only change on Postgres, safe online.
   The worker image never migrates, so deploy the **API before or with the worker**: a worker on the
   new code against a database that has not run `117` would select a column that does not exist yet.
   Every existing row reads `NULL` ("never declared"), so clock-out, reconcile-on-read and the
   work-order header behave exactly as before on existing data.

   **Rollback: stamp to `116`, do not downgrade.** Once `117` has run, no older image can boot —
   the floor-gates and AI governance images included — because its `alembic upgrade head` cannot
   find `117`: uvicorn never starts and the rollback deploy fails `/health` (Railway keeps the
   current deployment serving). Before redeploying one, from a checkout of **this** release run
   `railway run --service werco-api alembic stamp 116_business_keys_per_company`. The column and
   every declared short stay, and the next forward deploy re-runs `117` as a guarded no-op that
   keeps them. Pre-117 code neither reads nor maintains the column, so after rolling forward again
   review the declarations on any operation whose counts were changed while the old image served
   (the export query is in the migration's docstring). The downgrade
   (`alembic downgrade 116_business_keys_per_company`) is **not** a rollback step: it drops the
   column and every short declared since the deploy. The rule for every migration is under
   [Rollback Backend](#rollback-backend-railway).

2. **Optional, read-only diagnostic — and the supervisor follow-up it finds.** Operations closed
   short before the rule existed (COMPLETE with good + scrap below their target, on a work order
   still open). The legacy operation itself reads exactly as before (no declaration, so no credit),
   but the **open later operations of the same work order can no longer close at what physically
   reached them**: they still owe the full target, and ruling 1 refuses to close them short without
   scrap. **Do not have the floor scrap units that never reached them.** Which supervisor remedy
   fits depends on whether the missing units ever existed — compare the good the legacy stage passed
   on with the query's `order_floor` (the largest good + scrap any whole-order stage of that work
   order recorded, which is as low as `PUT /work-orders/{id}` lets `quantity_ordered` go):
   - **`order_floor` equals the legacy stage's good** (no stage recorded more, and the legacy stage
     scrapped nothing): the missing units were never started, so lower `quantity_ordered` to that
     good (restated per-operation targets follow it). No screen edits a work order's quantity, so
     this is `PUT /api/v1/work-orders/{id}` with `quantity_ordered` and the current `version` (the MCP
     `update_work_order` tool fronts it), sent under a person's own sign-in: a standing API token is
     refused **403** lowering an order once work is recorded, which it always is here.
   - **`order_floor` is above it** — an earlier stage recorded more (the usual legacy case: Op 10 at
     10 good, Op 20 closed at 8) or the legacy stage scrapped some: those units existed and were
     lost, so lowering the order would misstate them as never started, and it is refused **409**
     anyway. Force-complete the work order at the work-order grain (`POST /work-orders/{id}/complete`)
     with the work-order scrap and a reason covering the shortfall. The screens offer it only on
     released or in-progress work, so the route depends on the query's `wo_status`:
     - **IN_PROGRESS** — Work Order page → **Complete** (the header button renders only in this
       status), or the Work Orders list → click the row → **Complete work order** in the operations
       popup.
     - **RELEASED** — the operations popup's **Complete work order**, or **Start** on the Work Order
       page and then **Complete**.
     - **ON_HOLD** — **Resume Work Order** first: the popup's button is disabled on a held job and
       Start refuses one. With a release record it resumes to IN_PROGRESS (the legacy COMPLETE
       operation counts as work done); with none it resumes to **DRAFT** (floor-gates item 2 above
       lists those) — continue as for DRAFT.
     - **DRAFT** — **Release** on the Work Order page first (neither screen offers Complete on a
       draft), then continue as for RELEASED.

     Either way the verb refuses **409** while any of the job's operations is itself on hold —
     **Clear hold** on that operation's row first.

   ```sql
   SELECT wo.company_id, wo.work_order_number, wo.status AS wo_status,
          op.id AS operation_id, op.sequence, op.operation_number,
          CASE WHEN op.component_quantity > 0 THEN op.component_quantity
               ELSE wo.quantity_ordered END AS target,
          op.quantity_complete, op.quantity_scrapped,
          (SELECT MAX(COALESCE(m.quantity_complete, 0) + COALESCE(m.quantity_scrapped, 0))
             FROM work_order_operations m
            WHERE m.work_order_id = wo.id AND m.company_id = wo.company_id
              AND m.component_part_id IS NULL
              AND COALESCE(NULLIF(m.component_quantity, 0), wo.quantity_ordered) = wo.quantity_ordered
          ) AS order_floor
   FROM work_order_operations op
   JOIN work_orders wo ON wo.id = op.work_order_id AND wo.company_id = op.company_id
   WHERE wo.is_deleted = false
     AND wo.status NOT IN ('COMPLETE','CLOSED','CANCELLED')
     AND wo.work_order_type <> 'laser_cutting'
     AND op.status = 'COMPLETE'
     AND COALESCE(op.quantity_complete, 0) + COALESCE(op.quantity_scrapped, 0)
         < CASE WHEN op.component_quantity > 0 THEN op.component_quantity ELSE wo.quantity_ordered END
   ORDER BY wo.company_id, wo.work_order_number, op.sequence;
   ```

3. **During the deploy window — nothing to hold; reload the floor devices.** The pipeline already
   releases this API-first: `ci-cd.yml` deploys `werco-api` and waits until it serves this commit
   before it deploys the Railway frontend and the worker, and it promotes the public Vercel website
   only after the live API reports a compatible release (`.github/scripts/promote_vercel.py`, which
   also refuses to run while the Vercel project assigns its domains automatically). So a NEW floor
   client never meets the OLD API (which would answer every Complete **422** for the missing
   `quantity_complete`), and no manual Vercel hold is needed. The exposure is the reverse: a kiosk or
   tablet still running the OLD bundle against the new API sends `{"quantity_complete": <target>}`
   after a short clock-out; it now gets the *"…exceeds the n good recorded…"* 409 and the operator
   sees *"Clocked out, but completing failed"*. The operation is left open, which is what the rule
   requires — reload every kiosk and floor tablet after the deploy. An MCP agent or script that relied on a partial floor
   `/complete` now gets 409, and any standing API token that closed work short, booked good above
   the floor's count, edited operation or work-order header counts, corrected a count through either
   reduce-production verb, changed a scrap reason, lowered an order after work was recorded (labor
   alone counts), or re-imported a nest package over nest operations with recorded work now gets 403. So does any standing API token that reported scrap — through clock-out, a production
   report (incl. scrap → NCR and the Hank `report_production` task), either close verb,
   force-complete, or a `PUT` that raises `quantity_scrapped` (owner decision 2026-11-07: only a
   person declares scrap). Its good-only reports, zero-scrap clock-outs (with no reason) and
   full-count closes are unchanged. A clock-out carrying a NaN / infinite quantity is now **400** for
   everyone (it used to commit and then 500), and raising a COMPLETE laser nest's `planned_runs`, or
   raising a COMPLETE operation's scrap past what is still unaccounted, is **409**.
   One deliberate read-path change on old data: a work order whose operations all completed but whose
   header sits ABOVE its order is lowered to the order at the next reconciling read (and its
   finished-goods receipt posts at the order) — the header is now clamped to `quantity_ordered`. To
   see any before the deploy: `SELECT company_id, work_order_number, quantity_ordered,
   quantity_complete FROM work_orders WHERE is_deleted = false AND status NOT IN
   ('COMPLETE','CLOSED','CANCELLED') AND quantity_complete > quantity_ordered;`.

4. **Training handouts.** The onboarding markdown (`docs/onboarding/02-operator-shop-floor.md`,
   `04-planner-supervisor-manager.md`) now also covers the short-count flow (SHORT, report as scrap,
   CLOCK OUT · KEEP OPEN, office Save progress / Reopen). Re-print the two PDFs in
   `docs/onboarding/pdf/` from the current markdown once, after this deploy, as the floor-gates
   item 3 ("Training handouts") above says — they are not generated from the repo. The generated quick-reference role cards
   (`docs/onboarding/quick-reference/`, built by `docs/onboarding/generate_onboarding_pdfs.py`) do
   not mention the short-count flow yet; update the kiosk and crew-station card content in that
   script and regenerate before handing them out.

See `docs/API.md` → Work Orders → "Short count at completion".

---

## Standard Deployment

### Step 1: Prepare
```powershell
cd C:\Users\jmw\Desktop\Werco-ERP

# Pull latest changes
git pull origin main

# Verify clean status
git status
```

### Step 2: Deploy Backend
```powershell
cd backend

# Stamp the commit into the artifact so /health/detailed and Sentry can name it.
# CI does this automatically; a manual deploy must do it explicitly or the build
# reports release=null. Must run BEFORE `railway up` uploads the directory.
# (Out-File -Encoding ascii, not `>` -- Windows PowerShell 5.1 redirects as UTF-16.)
git rev-parse HEAD | Out-File -Encoding ascii RELEASE

# Deploy to Railway
railway up --service werco-api . --path-as-root

# Remove the stamp once it is uploaded. RELEASE is deliberately NOT gitignored (see
# Change Control), so leaving it behind lets a stray `git add -A` commit a SHA that
# then goes stale and misreports every later unstamped build.
Remove-Item RELEASE

# Verify launch readiness (config sanity checks)
railway run --service werco-api python -m scripts.verify_launch

# Wait for deployment (usually 2-5 minutes)
# Monitor build logs in Railway dashboard or:
railway logs --service werco-api
```

### Step 3: Verify Backend
```powershell
# Basic health check
curl https://werco-api-production.up.railway.app/health

# Detailed health check (includes DB connectivity)
curl https://werco-api-production.up.railway.app/health/ready

# Expected response for /health/ready:
# {
#   "status": "healthy",
#   "timestamp": "2026-01-09T...",
#   "checks": {
#     "database": {"status": "healthy", "latency_ms": ...},
#     "app": {"status": "healthy"}
#   }
# }
```

### Step 4: Deploy Frontend
```powershell
cd ../frontend

# Stamp the commit so /release.txt can name the build, exactly as CI does. Skipping this
# is survivable -- /release.txt then falls through nginx's SPA rule and returns
# index.html, i.e. "unknown release" -- but it means this build cannot be identified
# later. Must run BEFORE `railway up` uploads the directory.
git rev-parse HEAD | Out-File -Encoding ascii -NoNewline public/release.txt

# Deploy to Railway
railway up --service werco-frontend . --path-as-root

# Remove the stamp once uploaded. public/release.txt is deliberately NOT gitignored (so
# `railway up` ships it) and must never be committed (a committed SHA would go stale).
Remove-Item public/release.txt

# Monitor deployment
railway logs --service werco-frontend

# Confirm the running bundle is the commit you just deployed
(Invoke-WebRequest "https://werco-frontend-production.up.railway.app/release.txt").Content
```

### Step 5: Verify Frontend
1. Open browser to https://werco-frontend-production.up.railway.app
2. Verify login page loads
3. Test login with known credentials
4. Navigate to key pages (Dashboard, Parts, Work Orders)
5. Check browser console for errors

### Step 6: Post-Deployment
```powershell
# Check for errors in Sentry (if configured)
# Review Railway logs for any warnings/errors
railway logs --service werco-api --tail 50
```

---

## Hotfix Deployment

For urgent fixes that bypass normal release process.

### Step 1: Create Hotfix Branch
```powershell
git checkout main
git pull origin main
git checkout -b hotfix/description-of-fix
```

### Step 2: Make Fix
```powershell
# Make necessary changes
# Test locally
cd backend; python -m pytest tests/ -v
```

### Step 3: Commit and Push
```powershell
git add -A
git commit -m "hotfix: description of fix"
git push origin hotfix/description-of-fix
```

### Step 4: Merge to Main (via PR)
Open a PR from the hotfix branch and merge it once CI is green — `main` is PR-gated by the
ruleset, so a direct `git push origin main` is rejected for non-admins:
```powershell
gh pr create --base main --head hotfix/description-of-fix --fill
# merge once CI status checks pass (0 approvals required — merge-when-green)
gh pr merge --squash --auto
```
Repo admins may use the documented break-glass bypass if CI itself is broken and the fix
cannot wait.

### Step 5: Deploy
Merging to `main` **auto-deploys to production** (see [Change Control & Production Deploy
Model](#change-control--production-deploy-model)); the GitHub Actions deploy + post-deploy
health checks run automatically. Use the manual `railway up` steps in [Standard
Deployment](#standard-deployment) only for an out-of-band / break-glass deploy.

### Step 6: Cleanup
```powershell
git branch -d hotfix/description-of-fix
git push origin --delete hotfix/description-of-fix
```

---

## Rollback Procedures

### Rollback Backend (Railway)

> **An older image cannot boot against a newer schema — stamp first, don't downgrade.** The API
> image runs `alembic upgrade head` before uvicorn (`backend/Dockerfile`'s `CMD`, `backend/start.sh`
> under `set -e`). If the database is already at a revision the older image does not ship, that
> command fails (*"Can't locate revision identified by …"*), uvicorn never starts, and the rollback
> deploy fails `/health` — Railway keeps the current deployment serving, so nothing goes down, but
> the rollback never takes effect. Both options below hit this, the dashboard redeploy included.
> So before redeploying an image older than the database, from a checkout of the **current**
> release (its Alembic knows the newer revisions; the older image's cannot read past them):
>
> ```powershell
> railway run --service werco-api alembic current            # where the database is
> railway run --service werco-api alembic stamp <revision>    # the newest revision the older image ships
> ```
>
> `<revision>` is the head revision of the commit being redeployed (`alembic heads` in a checkout
> of it — the newest-numbered file in its `backend/alembic/versions/`), for example
> `116_business_keys_per_company` to go back past the Wave 2 short-count release. A
> stamp rewrites only `alembic_version`: the additive tables, columns and their rows stay, which is
> this runbook's standing "keep additive schema on application rollback" rule, and the next forward
> deploy re-runs those revisions, which are required to be idempotent (existence-guarded, and
> `tests/test_migration_fresh_bootstrap.py` runs the chain over an already-built schema) — read a
> revision's docstring before stamping past one that backfills or rewrites rows. A downgrade is not
> part of an ordinary rollback: it drops what the revision added (see
> [Rollback Database Migration](#rollback-database-migration) and the change's own notes, e.g.
> Wave 2 item 3 for `117`).

**Option 1: Redeploy Previous Commit**
```powershell
# Find previous working commit
git log --oneline -10

# Checkout previous commit
git checkout <commit-hash>

# Deploy
cd backend
# Stamp the rolled-back commit, so /health/detailed reports what is ACTUALLY running
# rather than the SHA of the bad deploy this is replacing.
git rev-parse HEAD | Out-File -Encoding ascii RELEASE
railway up --service werco-api . --path-as-root

# Remove the stamp once uploaded — it is untracked and survives the checkout below,
# where a stray `git add -A` would commit a SHA that then goes stale.
Remove-Item RELEASE

# Return to main
git checkout main
```

**Option 2: Railway Dashboard**
1. Open Railway dashboard
2. Navigate to werco-api service
3. Go to "Deployments" tab
4. Click on previous successful deployment
5. Click "Redeploy"

> **Option 2 cannot restamp — and does not need to.** Redeploying a previous image from
> the dashboard replays the artifact as built, so `/health/detailed` reports the release
> that image was stamped with: the commit actually running. That is exactly the property
> that made the file-based stamp preferable to a service variable, which would still be
> advertising the SHA of the bad deploy you just rolled back.

### Rollback Frontend (Railway)

Same process as backend, use:
```powershell
cd frontend
railway up --service werco-frontend . --path-as-root
```

### Rollback Database Migration

```powershell
# Connect to Railway and run Alembic downgrade
railway run --service werco-api alembic downgrade -1

# Or downgrade to specific revision
railway run --service werco-api alembic downgrade <revision>
```

### Full System Rollback

If both backend and frontend need rollback:

1. **Stop traffic** (if possible via Railway settings)
2. **Rollback backend** to previous version
3. **Verify backend health**: `/health/ready`
4. **Rollback frontend** to matching version
5. **Verify full system** functionality
6. **Resume traffic**

---

## Database Operations

### Backup and Restore

Production's database is Supabase Postgres, backed up by Supabase. The backup options,
the restore drill into a scratch project, how to check the copy, and what a database
restore does not bring back (uploaded documents, Redis) are in
[DATABASE_BACKUP.md](DATABASE_BACKUP.md). The PowerShell `db-backup` / `db-restore`
scripts are retired; do not use them.

### Run Database Migrations

The warehouse/import workflow release adds migrations
`099_recoverable_import_batches` and `100_receiving_supplier_followup` after
`098_runtime_metrics`. Upgrade the API database before serving the matching
frontend: receiving queries now include supplier promises and certificate links.
New tables retain deny-by-default RLS and explicitly revoke Data API access to
tables and sequences. The disposable PostgreSQL CI check exercises 095–100 with
inherited grants and two upgrade/downgrade cycles.

For rollback, keep these additive tables and columns while rolling back application
code. Dropping them after use would remove import/retry receipts, certificate links
and supplier follow-up history. Test downgrades are for disposable databases;
production rollback must preserve those records. Vercel credential setup and public
domain promotion remain the separate release prerequisite described in
[release coordination](ux-operations/release-coordination.md).

```powershell
# Via Railway
railway run --service werco-api alembic upgrade head

# Check current revision
railway run --service werco-api alembic current

# View migration history
railway run --service werco-api alembic history
```

### Database Connection (Direct)
```powershell
# Get connection URL from Railway
railway variables get DATABASE_URL --service werco-api

# Connect using psql (if installed)
psql "postgresql://..."
```

---

## Health Checks & Verification

### Health Check Endpoints

| Endpoint | Purpose | Expected Status |
|----------|---------|-----------------|
| `/health` | Basic liveness | 200, `{"status": "healthy"}` |
| `/health/live` | Container alive | 200, `{"status": "alive"}` |
| `/health/ready` | Ready for traffic | 200 (or 503 if unhealthy) |
| `/health/detailed` | Full system info | 200, includes versions, the deployed commit (`checks.application.release`) and the document storage backend (`checks.storage`, see [DATABASE_BACKUP.md → Uploaded documents](DATABASE_BACKUP.md#uploaded-documents)) |

> **"Is commit X actually deployed?" — one call.** The CI deploy job stamps the commit
> SHA into the artifact (see [Change Control](#change-control--production-deploy-model)),
> and the API reports it back:
> ```bash
> curl -s https://werco-api-production.up.railway.app/health/detailed \
>   | jq -r '.checks.application.release'
> ```
> Compare with `git rev-parse origin/main`. `null` means the running build carries no
> stamp — expected for a break-glass manual `railway up` that skipped the stamping step
> below, and for any image built before this was introduced. The sibling `version` field
> is a hardcoded `1.0.0` kept for existing monitors; it never distinguished deploys.

### Automated Health Check Script
```powershell
$apiUrl = "https://werco-api-production.up.railway.app"

# Basic check
$health = Invoke-RestMethod "$apiUrl/health"
if ($health.status -eq "healthy") {
    Write-Host "Basic health: OK" -ForegroundColor Green
} else {
    Write-Host "Basic health: FAILED" -ForegroundColor Red
}

# Readiness check
$ready = Invoke-RestMethod "$apiUrl/health/ready"
if ($ready.status -eq "healthy") {
    Write-Host "Readiness: OK (DB latency: $($ready.checks.database.latency_ms)ms)" -ForegroundColor Green
} else {
    Write-Host "Readiness: FAILED - $($ready | ConvertTo-Json)" -ForegroundColor Red
}
```

### Manual Verification Checklist

- [ ] Health endpoint returns 200
- [ ] Login page loads
- [ ] Can log in with valid credentials
- [ ] Dashboard displays data
- [ ] Can create/edit/delete records
- [ ] No console errors in browser
- [ ] No Sentry alerts triggered

---

## Troubleshooting Guide

### Deployment Failed

**Symptoms**: Railway build fails, service not starting

**Steps**:
1. Check build logs: `railway logs --service werco-api`
2. Look for error messages (missing dependencies, syntax errors)
3. Verify `requirements.txt` / `package.json` is complete
4. Check Dockerfile exists and is valid

**Common Fixes**:
```powershell
# Missing dependency
# Add to requirements.txt and redeploy

# Build cache issues (Railway)
# Go to Railway dashboard > Service > Settings > Clear build cache
```

### Backend Not Responding

**Symptoms**: 502 Bad Gateway, connection refused

**Steps**:
1. Check if service is running: `railway status`
2. Check health endpoint: `curl .../health`
3. View logs: `railway logs --service werco-api --tail 100`
4. Check DATABASE_URL is set

**Common Fixes**:
```powershell
# Restart service via Railway dashboard
# Check database is accessible
# Verify environment variables are set
```

### Database Connection Failed

**Symptoms**: Health check shows database unhealthy, 500 errors

**Steps**:
1. Check `/health/ready` response
2. Verify DATABASE_URL: `railway variables get DATABASE_URL`
3. Check PostgreSQL service in Railway

**Common Fixes**:
- Restart PostgreSQL service in Railway
- Check connection pool exhaustion (may need restart)
- Verify network connectivity

### CORS Errors

**Symptoms**: Browser console shows CORS errors, API calls fail

**Steps**:
1. Check `CORS_ORIGINS` env var
2. Verify frontend URL matches exactly (https, no trailing slash)
3. Check for typos

**Fix**:
```powershell
# Update CORS_ORIGINS
railway variables set CORS_ORIGINS="https://werco-frontend-production.up.railway.app"

# Redeploy backend
cd backend; railway up --service werco-api . --path-as-root
```

### Authentication Issues

**Symptoms**: Can't log in, token errors, 401 responses

**Steps**:
1. Verify SECRET_KEY is set and consistent
2. Check token expiration settings
3. Clear browser cookies/storage

**Common Fixes**:
- Regenerate tokens (log out and back in)
- Verify SECRET_KEY hasn't changed
- Check user account is active

### Frontend Not Loading

**Symptoms**: Blank page, 404 errors, missing assets

**Steps**:
1. Check browser console for errors
2. Verify build completed successfully
3. Check `REACT_APP_API_URL` is correct

**Common Fixes**:
```powershell
# Verify API URL
railway variables get REACT_APP_API_URL --service werco-frontend

# Should be: https://werco-api-production.up.railway.app/api/v1
```

### High Memory/CPU Usage

**Symptoms**: Slow responses, service restarts

**Steps**:
1. Check Railway metrics dashboard
2. Review recent changes for memory leaks
3. Check for runaway queries

**Common Fixes**:
- Optimize database queries
- Add pagination to large list endpoints
- Increase Railway plan resources

---

## Emergency Contacts

| Role | Name | Contact | Availability |
|------|------|---------|--------------|
| Primary On-Call | [TBD] | [TBD] | 24/7 |
| Database Admin | [TBD] | [TBD] | Business hours |
| Infrastructure | [TBD] | [TBD] | Business hours |
| Security | [TBD] | [TBD] | 24/7 for incidents |

### Escalation Path

1. **Level 1**: On-call engineer (15 min response)
2. **Level 2**: Team lead (30 min response)
3. **Level 3**: Engineering manager (1 hour response)
4. **Level 4**: CTO (critical incidents only)

### Incident Response

For security incidents or major outages:

1. **Assess** severity (P1-P4)
2. **Communicate** via Slack #incidents channel
3. **Mitigate** - implement temporary fix if available
4. **Investigate** root cause
5. **Resolve** and document
6. **Post-mortem** within 48 hours for P1/P2

---

## Appendix

### Environment Variable Reference

```env
# Required
SECRET_KEY=<64-char-random-string>
DATABASE_URL=postgresql://...  # Auto-set by Railway
ENVIRONMENT=production
CORS_ORIGINS=https://frontend-url.com

# Security
REFRESH_TOKEN_SECRET_KEY=<64-char-random-string>
ACCESS_TOKEN_EXPIRE_MINUTES=15
REFRESH_TOKEN_EXPIRE_DAYS=7
# Session ceiling stamped into each refresh token. Because /auth/refresh recomputes
# the claim on every rotation, this bounds an IDLE window, not total session life.
# Matches the code default (168h = the 7-day refresh window); lower it to re-arm a
# tighter cap. See docs/ENVIRONMENT_VARIABLES.md#security
SESSION_ABSOLUTE_TIMEOUT_HOURS=168
# Host-header allowlist; default "*" disables validation. Must include the
# health-check probe hosts (healthcheck.railway.app, localhost) or the deploy
# fails its health check. See docs/ENVIRONMENT_VARIABLES.md#trusted-hosts-http-host-header
ALLOWED_HOSTS=werco-api-production.up.railway.app,*.up.railway.app,healthcheck.railway.app,localhost

# Rate Limiting
RATE_LIMIT_ENABLED=true
RATE_LIMIT_TIMES=100
RATE_LIMIT_SECONDS=60

# Monitoring
SENTRY_DSN=https://...@sentry.io/...
LOG_LEVEL=INFO

# Optional
REDIS_URL=redis://...
ANTHROPIC_API_KEY=...
# MCP door for agents (docs/MCP.md) — off unless set; no new service, stateless behind
# WEB_CONCURRENCY=2. See docs/ENVIRONMENT_VARIABLES.md#mcp-model-context-protocol-door-and-bridge
WERCO_MCP_HTTP_ENABLED=false
```

### Railway CLI Commands

```powershell
# Login
railway login

# Link to project
railway link

# List services
railway service list

# Set variables
railway variables set KEY=value --service service-name

# Get variables
railway variables get KEY --service service-name

# View logs
railway logs --service service-name

# Run command in service
railway run --service service-name command

# Open dashboard
railway open
```

### Git Commit Conventions

```
feat: Add new feature
fix: Bug fix
security: Security improvement
docs: Documentation
refactor: Code refactoring
test: Add/update tests
chore: Maintenance task
```

---

**Document maintained by**: DevOps Team  
**Review schedule**: Monthly or after major incidents
