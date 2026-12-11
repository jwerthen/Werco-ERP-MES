# Work Order Templates — a named catalog of jobs the shop re-runs

**Date:** 2026-08-25 · **Amended:** 2026-08-27 — a template whose source work order was deleted **still works** (owner decision; see [A deleted source changes nothing](#a-deleted-source-changes-nothing)). Anything you read elsewhere claiming it is flagged unavailable and refused 409 predates that amendment. · **Amended:** 2026-09-01 — one use can create **up to 20 separate DRAFT work orders**, each with its own Unit #, in one all-or-nothing call (see [Running several at once](#running-several-at-once--one-unit-per-work-order)). Anything claiming `…/use` creates exactly one work order, or returns the `WorkOrderDuplicateResponse` envelope unchanged, predates that amendment. · **Amended:** 2026-11-30 — **a template stores its own captured copy of the plan** (owner decision, migration `136`, reversing the original pointer design; see [A stored plan, captured at save](#a-stored-plan-captured-at-save)). Editing the source job no longer changes what a template produces; `POST …/{id}/refresh` is how a newer version is taken in on purpose. Anything you read elsewhere claiming a template is "a name plus a pointer", follows its source live, or "reads through the tombstone" to produce a job predates that amendment. · **Amended:** 2026-12-08 — **one laser nest in a stored plan can be replaced in place** (owner decision, migration `138`; see [Replacing a nest inside a template](#replacing-a-nest-inside-a-template)), and `plan_captured_at` now means *when the stored plan last changed*. Anything claiming refresh is the only verb that changes what a template produces, or that `plan_captured_at` is always the capture time, predates that amendment.
**Status:** shipped on `feat/work-order-templates` (`0bfda8b`) — backend (migration `087`, one new table, one new router) plus the Templates tab on `/work-orders`; the stored plan and refresh on `feat/template-plan-snapshot` (`2d360411`, migration `136`)
**Feature:** A named, searchable list of the jobs this shop runs over and over. Picking one produces a new **DRAFT** work order with the same plan — or several, one per unit, each with its own number and its own Unit # — through the build half of the *existing* duplicate engine, with the *existing* role gate, and reaching no dispatch board until a planner releases it.

Code: `backend/app/models/work_order_template.py` · `backend/app/services/work_order_template_service.py` · `backend/app/services/work_order_duplicate_service.py` (capture / build) · `backend/app/api/endpoints/work_order_templates.py` · `backend/app/schemas/work_order_template.py` · `backend/app/schemas/work_order_plan_snapshot.py` · `backend/alembic/versions/087_work_order_templates.py` · `backend/alembic/versions/136_wo_template_plan_snapshot.py`. Each carries a long docstring arguing its own decisions; this document is the operator- and planner-facing view of the same argument.

## Why this exists

Two doors already led to "run that job again", and neither is a catalog.

**Import Nest Package re-extracts and auto-releases.** The three nest-writing doors — `POST /work-orders/laser-nest-packages/standalone/import`, `POST /work-orders/{id}/laser-nest-packages/import`, and the manual nest add `POST /work-orders/{id}/laser-nests/manual` — all **force-set `RELEASED`** on the laser work order (`backend/app/api/endpoints/work_orders.py`: pinned at the constructor where the door creates the work order, assigned on the way through where it already exists). So re-running last month's 40-nest package meant re-uploading the PDFs, re-confirming every extracted row in the wizard, and then finding the job already on the dispatch board before anyone had looked at it. The re-extraction is also not free and not deterministic: sheet descriptors come from an LLM pass, and the same PDF run twice can spell one sheet two ways (see `docs/API.md` → Laser Nests → "Sheet descriptors are canonicalized on every write").

**Duplicate copies the plan correctly, but you have to go find the job first.** `POST /work-orders/{id}/duplicate` already does the right thing — plan onto a fresh DRAFT, production record left behind — and it has been the recommended path. It just has no index. "The Miratech housing set" is a fact in somebody's head; recovering it means scrolling a work-order list for a job number nobody wrote down, and picking the *wrong* month's job silently produces a plan that is one operation out of date.

A template closes exactly that gap: it puts a **name** on the exemplar's plan, and keeps a copy of that plan so the name keeps meaning what it meant when it was saved.

## What a template IS

**A name, an optional note, an optional default quantity, the plan captured from a work order when the template was saved, and a provenance link to that work order.** That is the whole row (`work_order_templates`): `plan_snapshot` (JSON — `WorkOrderPlanSnapshot.model_dump(mode="json")`), `plan_captured_at` (naive UTC), `plan_snapshot_version` (the snapshot's `schema_version`, currently `1`), and `source_work_order_id`. It holds no status and no quantity produced. Nothing on the shop floor reads the table — `dispatch_service`, the kiosk and the wallboard have never heard of it.

`POST /work-order-templates/{id}/use` hands the **stored** plan to `work_order_duplicate_service.build_work_order_from_plan` — **the build half of the same copy engine `POST /work-orders/{id}/duplicate` uses**. Everything that verb decides holds here byte-for-byte, and everything it refuses is refused here too. A template adds a name and a lookup; it adds **no authority**.

### A stored plan, captured at save

**Owner decision, 2026-11-30, reversing the original design:** a catalog entry must not drift when somebody edits the job it came from. Under the original design a template was a pointer, so adding an operation to last month's job, soft-deleting one of its nests or cancelling a tie silently changed what every future click of the template produced — with the name, the only thing anyone reads, unchanged.

So saving a template runs `capture_work_order_plan` on the source and stores the result. What is captured is exactly what the duplicate copy reads off a source work order: the header plan fields (type, priority, `sequential_operations`, the ordered quantity, …), every operation with its instructions and component fields, the **live** laser nests (CNC number, planned runs, material / thickness / sheet size, the drawing `document_id` **reference**), and the **open** material ties. Nothing from the production record. Two source-side facts are captured as flags rather than re-derived: an operation whose only laser nest was already soft-deleted (`laser_nest_deleted` — build skips it, as the live copy does) and whether an operation is nest-backed (a tie on it plans against nest runs). Since migration `143` the capture also records the source's **BOM pin** (`bom_id`, the BOM the source job was built from), and build keeps the new work order on that BOM when it is still a live BOM of the same part — otherwise, and for a plan captured before `143` (`bom_id` absent, `schema_version` still `1`), build pins the part's **active** BOM like any create (see [API.md → BOM per revision](API.md#bom-per-revision)).

**Editing, re-nesting or soft-deleting the source job afterwards changes nothing a template produces.** To take a newer version of the job, [refresh](#refresh--the-one-verb-that-re-captures-the-plan) the template; to change one laser nest, [replace it](#replacing-a-nest-inside-a-template).

### Only the source job is frozen — master data stays live

Master data is captured **by id only** (`part_id`, `component_part_id`, `work_center_id`, a tie's `part_id`, a process sheet's `source_sheet_id`, a nest's `document_id`, `sales_order_id`), and build checks or re-reads those rows at use time — a stored id is never trusted just because it was valid at capture. So:

- a produced part **retired** since the save still refuses the use **409**;
- before anything is written, build checks every captured **work center** (must exist in the company **and be active**), **component part** (must exist in the company, not deleted) and **nest drawing** `document_id` (must exist in the company) in one batched, tenant-scoped pass (`_assert_plan_references_available`), and refuses **409** naming what is gone — e.g. *"Cannot create a work order from template 'Bracket set': work center 'Laser 2' is inactive. Refresh the template from a current work order to re-capture its plan, or fix the record and try again."* or *"…: the drawing for nest CNC-1042 no longer exists. …"*. A plain duplicate runs the same check on its fresh capture and refuses the same way (*"Cannot duplicate work order WO-…: …. Fix the work order's routing or nests, then duplicate it again."*), so a live source carrying one of these defects is refused rather than copied;
- `sales_order_id` is the one exception: carried **unvalidated**, as the duplicate path always has;
- a tie whose part has since been deleted (`part_not_available`) or is one the shop produces (`part_not_tieable`) is still **skipped and reported**;
- every tie's unit of measure is re-snapshotted;
- process-sheet steps still come from each family's **currently released** revision (`_resnapshot_process_sheet_steps`), so a released Rev B replaces Rev A on the new traveler without anyone touching the template, and a family with no released revision refuses `PROCESS_SHEET_UNAVAILABLE`.

That is the same split a duplicate of the source would apply today, because it is the same build function.

**What keeps this honest is the plan summary.** Every template read — list *and* detail — returns a `plan` object computed from the **stored** plan **net of the skips the build will apply against today's master data**, using the build's own rules: an operation captured as `laser_nest_deleted` is not counted (nor its work center, nor a tie scoped to it — `operation_not_copied`), and a tie whose part is now deleted or not tieable is not counted (`material_tie_part_gate.part_is_tieable_material`, the predicate build itself calls, imported rather than restated). It carries operation count, nest count, total planned runs, open material tie count, the distinct work centers in sequence order (names read live), the work-order type, `sequential_operations`, priority, the source's ordered quantity at capture, `plan_captured_at` and `plan_snapshot_version`. The rule this encodes: **the planner is shown what they will actually get, at the moment they pick it.**

### One engine, split rather than copied

The original design rejected a frozen plan because it would have meant a **second copy service** re-deciding everything the existing one decides — what scales with the ordered quantity and what does not (`run_time_hours` scales, `setup_time_hours` does not), how a nest tie's `qty_planned` is derived, which omissions are *skips* and which *refuse the whole call*, whether a lot pin carries — and every future fix would then have had to be made twice. This system has paid that bill once already: the office and shop-floor predecessor gates were two copies of one rule and drifted apart (`CLAUDE.md` → READY promotion).

That objection still stands, and it is answered by **splitting** the engine instead of copying it. `capture_work_order_plan` reads a work order into a `WorkOrderPlanSnapshot` (`app/schemas/work_order_plan_snapshot.py`); `build_work_order_from_plan` turns a snapshot plus the caller's quantity and due date into a DRAFT, and **every** rule lives there; `duplicate_work_order` is capture-then-build in one call and behaves exactly as before. A template stores the capture and calls build on every use. **One copy engine, one set of rules.**

The snapshot is versioned: `schema_version` is a `Literal`, and the model forbids extra keys, so a stored plan this code does not recognise (a newer version after a code rollback, or a hand-edited row) **fails validation loudly** rather than being half-read. Such a template reports `plan.unavailable_reason = "plan_snapshot_unreadable"`, `…/use` refuses it **409**, and a refresh repairs it.

### Refresh — the one verb that re-captures the plan

`POST /work-order-templates/{id}/refresh` re-captures the plan from a **live** work order and replaces the stored one. Body, all optional:

- `work_order_id` — the job to capture from. Omitted, it is the template's current source (take that job's latest edits). Naming another job **moves** `source_work_order_id` to it, so provenance always names the job the stored plan came from.
- `reason` — up to 500 characters, recorded verbatim on the audit row.
- `expected_plan_captured_at` — a compare-and-swap guard: send the `plan.plan_captured_at` you were looking at. The template row is locked for the read-compare-write; if someone refreshed it, or replaced a nest in it, since, the call answers **409** and changes nothing. It applies only to a **stored** plan: a pre-`136` template whose plan is not stored yet reports `plan.plan_captured_at: null` (`plan_stored: false`), and the guard is ignored for it.

The FK does **not** protect what the stored plan references. A nest drawing can be detached and deleted, a work center deactivated, a component part retired, all without touching the source job — which is why build re-checks those ids (above) and the remedy is a refresh.

The work order to capture from must be live in the active company — a soft-deleted or cross-tenant id is **404**, the same selection rule as saving. The previous plan is **replaced, not versioned**: the required audit row carries both captures' facts (when, from which job, how many operations / nests / ties) and the reason; if that row cannot be written the refresh rolls back and answers **503**. Refresh never refuses an unreadable stored plan — it is the documented remedy for one, and its audit row records `previous_plan_unreadable: true`. The work order it reads is not modified. Same role gate as every other verb (ADMIN / MANAGER / SUPERVISOR); MCP tool `refresh_work_order_template`.

### Replacing a nest inside a template

**Owner decision, 2026-12-08 (migration `138`):** a laser nest is sometimes adjusted — the program optimized, the material or part changed, the customer revised the drawing, the first one wrong — and a template that carries it must be able to take the new nest without re-capturing a whole job. So a template gets **two** ways to replace one nest in its stored plan, both through `POST /work-order-templates/{id}/nests/{nest_key}/replace`:

- **Direct:** upload the new PDF (`file`) with a reason. It is published as on a work order, except that a template is no job: the next revision of the **head** of the nest PDF's history only when that history is a pure nest drawing (every revision a `drawing` with no part and no vendor link) **and** the head is filed under no work order; otherwise a standalone Rev `A` drawing with no work-order link. So the verb never revises a controlled document, and never files a new revision under a job's drawing (a template's nest PDF is usually the source job's — chaining onto it would revise that job's document from the catalog). Export control is judged on the template's source work order and part.
- **Pushed from a work order:** `POST /laser-nests/{id}/replace` answers `matching_templates` — live templates whose stored plan holds a nest on the replaced PDF's revision history (or, with no PDF, the same CNC number — never the nest name) — and the app offers "also update template X?". Accepting sends `apply_revision_id` (that work-order replacement's change record): the template nest takes its new PDF and the **new** values of the fields it changed, and its reason and notes are the defaults. No new document is created. The record must be **of this nest**, by the same rule that offered it (the template nest's PDF is in the record's old PDF's history, or — for a nest that had no PDF — the template nest's CNC number equals the record's `cnc_number_at_replacement`, trimmed and case-insensitive), else **409**. Matching **never** uses the nest name, and a record with no CNC number and no old PDF matches nothing: `cnc_number_at_replacement` is a column on the change record (migration `138`, on every revision response) written at the replacement, so the rule reads it there and never reconstructs it from `changed_fields` or `audit_log`. Nothing is pushed without that click.

Exactly one of `file` / `apply_revision_id` (**422** otherwise); `values` (the same JSON object as the work-order verb) overrides either. The reason is a category (`reason_code`) plus a required note (`change_notes`, ≤ 2000).

What changes: the one `PlanLaserNest` (its fields, `document_id` and `revision` label, `A` → `B` → …) and what follows it on its captured operation — the run count (`component_quantity`), a description that was still the generated one, and the default `Laser Cut - {nest_name}` name. What does not: every other nest and operation, the captured material ties (a changed sheet with a tie on that nest sets `tie_review_needed` and a warning, and the tie is left as captured), **the old PDF's `Document`** (other jobs and templates may still use it), and **work orders already made from the template**. The edit is stored through the one plan writer (`_store_plan`, via `store_revised_plan`) and re-validated, so a plan this code cannot read back is never stored.

**`plan_captured_at` now means "when the stored plan last changed".** A capture (save, refresh, lazy backfill) still sets it to the capture time. A nest replace is an edit, not a capture, so it moves **only the column** to the time of the edit; the snapshot's own `captured_at` keeps saying when the plan was read from its source job. Note that the `USE_TEMPLATE` audit row records the **snapshot's** `captured_at`, not the column, so a draft built after a nest replace carries the same `plan_captured_at` as one built before it; the nest's `revision` label on the draft, and the template's `template_nest` change records, are what tell them apart. Both the refresh and the nest replace take the template row lock and compare the caller's `expected_plan_captured_at` with that column, which is what makes them detect each other: a refresh over a nest replacement the planner has not seen, or the reverse, is **409** and changes nothing. The plan summary and the nests list report the column. The guard is optional on both verbs and ignored while the plan is not stored yet; a nest replace on a pre-`136` template captures the plan first, in its own committed transaction (the reads' one-time capture, with its own required audit row) — so a replace refused afterwards still leaves the plan captured.

**The record.** Each replacement appends a `template_nest` row to `laser_nest_revisions` (append-only — Postgres triggers refuse `UPDATE` / `DELETE` / `TRUNCATE`; `template_id` is a plain FK, safe because templates are only soft-deleted) with the reason, every changed field (old and new), both PDFs and, for a push, `applied_from_revision_id`; and a **required** `UPDATE` audit row on the template (plus the new document's `CREATE` for an upload). If either cannot be written nothing is saved (**503**). `GET /work-order-templates/{id}/nests` lists the stored nests with their `nest_key`, `revision` and history (newest first).

**Credentials.** Same trio as every template verb, but **every API token is refused 403** (`API_TOKEN_NEST_REPLACE`) and the verb is not an MCP tool: a replacement is a person's judgment and needs their reason. The nests read stays a tool (`list_work_order_template_nests`). Refusals: **404** template not live, `nest_key` not in the plan, or `apply_revision_id` not this company's work-order nest record; **409** stale `expected_plan_captured_at`, no readable stored plan (refresh first), a PDF above the caller's document access level, an `apply_revision_id` that replaced a different nest, or a replacement that would change nothing — the same PDF and every nest field already equal, e.g. the same record applied twice (`TEMPLATE_NOTHING_TO_CHANGE_DETAIL`; nothing is recorded). Two 409 texts carry **stable markers** clients may match while the rest of the wording may change: the stale-plan text contains `was changed by someone else since you loaded it` (`STALE_TEMPLATE_MARKER`, shared with refresh's CAS 409), and the work-order verb's partly-cut text contains `acknowledge_runs_started` (`RUNS_STARTED_MARKER`). A failure of the commit itself keeps an uploaded PDF's bytes (the commit may have landed; a released document with no file would be unrecoverable); only a failure before the commit removes them.

### Templates saved before migration `136` — the lazy backfill

Migration `136` added the three columns **NULL** on every existing template, with no SQL backfill: capturing a plan in SQL would be a second copy implementation, and a migration must not import app services. Instead `work_order_template_service.ensure_plan_snapshot` captures each legacy row **the first time a person reads it (either GET) or uses it**, from its source as it stands at that moment, inside that request's transaction and under a **required** audit row (`extra_data.source = "work_order_template_plan_backfill"`, plus the source work order, whether it was deleted, and the capture's facts). After that the row never follows its source again. It is idempotent — a stored plan is returned untouched, with no write.

- Until it runs, `plan.plan_stored` is `false` and the summary is of an in-memory capture — exactly what the backfill will store.
- The legacy capture reads **through** a soft-deleted source: the template already named that job (it was usable over a tombstone since 2026-08-27), and its plan is what the pre-`136` template would have produced. (So a legacy template whose source was soft-deleted *before* its backfill captures that job without the open ties the delete cancelled — exactly what it was already producing.) This is the one remaining read of a tombstoned work order by this feature.
- A **read-only or AI-external API token** never writes on a GET (`credentials.is_narrowed_api_token`): it is served the in-memory capture and stores nothing.
- On a **read**, the page's captures and their audit rows commit together or not at all; a failure is rolled back and logged, the read is still served, and the next read retries — a GET does not 500 because a one-time migration step could not run.
- On a **use**, the capture runs inside the use's transaction; if its audit row cannot be written the whole use rolls back and answers **503** — never a draft built from an unrecorded capture.
- A legacy template whose source row cannot be resolved at all has nothing to capture: `plan.available = false`, `unavailable_reason = "source_work_order_missing"`, and `…/use` refuses **409**.

**Downgrading `136` is lossy** — it drops the columns and every captured plan with them, and pre-`136` code goes back to following the source live (the save / refresh / backfill audit rows still record each capture's summary). For a code rollback prefer stamping to `135_operation_skipped`, which keeps the snapshots; see the migration docstring.

## The DRAFT guarantee — and what it actually rests on

Using a template produces a work order in `DRAFT` whose operations are all `PENDING`. Two things enforce it: inside the build half, `work_order_duplicate_service._copy_header` hard-codes `status=WorkOrderStatus.DRAFT` and `_copy_operations` hard-codes `status=OperationStatus.PENDING`, and `work_order_template_service._assert_landed_as_draft` re-checks the result **inside the caller's `atomic_transaction`**, so anything that ever landed non-DRAFT rolls the whole use back instead of committing. That re-check is redundant today and is kept deliberately — see [Why the redundant check earns its keep](#why-the-redundant-check-earns-its-keep).

**Now note what the guarantee rests on, because it is very easy to state backwards.** The dispatch query does **not** exclude DRAFT work orders. `dispatch_service.queued_operations_query` filters on **operation** status — `QUEUE_OPERATION_STATUSES`, i.e. `READY` / `IN_PROGRESS` — and on the parent work order being non-terminal (`TERMINAL_WO_STATUSES` is `COMPLETE` / `CLOSED` / `CANCELLED`) and not soft-deleted. `DRAFT` is **not** terminal, so a DRAFT work order carrying a `READY` operation *would* appear on the dispatch board and in the kiosk queue. A template's output is off the board because **its operations are born `PENDING` and nothing promotes a DRAFT** — every promotion seam runs off release or off a completion, and the read-path heal (`work_order_state_service._promote_stranded_ready_operations`) carries an explicit DRAFT carve-out, because Release is the authorization step and a GET must never put unreleased work on the floor's board. Do not restate this as *"the board filters out drafts"* — not in a doc, not in a comment, not in a test name. The two sentences describe different mechanisms and only one of them is true: the moment somebody hand-sets one of those operations to `READY` (which `PUT /work-orders/operations/{id}` permits — it refuses only `COMPLETE`), the "filters drafts" version becomes false and the operation is on the kiosk with the work order still unreleased.

### Import Nest Package is unchanged, and still releases

None of the three import doors changed for templates. They still force-set `RELEASED` (since the 2026-11-05 floor gates they keep an on-hold laser job on hold and record the release as the importer's — see `docs/API.md` → Laser Nests), and that is deliberate rather than an oversight this feature forgot to clean up: nest import is how the laser floor gets loaded, and it is used at the point where the planner has *just* reviewed every extracted row in the wizard, so releasing is what they meant. Templates are the **draft door** — the path for re-running a plan the planner has not re-reviewed, where landing on the board unreviewed is exactly the wrong outcome. Two doors, two postures, on purpose.

If the release-on-import posture is ever revisited, that is its own change with its own argument; do not fold it into this feature.

### Why the redundant check earns its keep

`_assert_landed_as_draft` is dead code today and is a deliberate exception to "don't write dead code". The failure mode is what justifies it: if a future change to `_copy_header` — or a new keyword argument threaded through it — ever made the copy land `RELEASED`, templates would silently become another release-forcing door in this system, and it would look identical to the planner right up to the moment unreviewed work appeared on the floor. That is not a defect a test on some other file catches at the right time, and the audit chain would only explain it afterwards. So the promise is asserted where it is relied on, and it fails loudly.

## A deleted source changes nothing

**Owner decision, 2026-08-27:** *"templates need to stay even if there is no work order present for it."* A template is a catalog entry, and it must not stop working because somebody deleted a job. Since the plan is stored (2026-11-30), this needs no special mechanism: `…/use` builds from the template's own plan and **never reads the source work order**.

So when the source work order is soft-deleted:

- the template still appears in `GET /work-order-templates` with the counts of its stored plan;
- `plan.available` stays **true** and `plan.unavailable_reason` stays **null**;
- `plan.source_work_order_deleted` is **true** — the disclosure, not a gate;
- `POST /work-order-templates/{id}/use` returns **201** and produces the same DRAFT it would have before the delete.

One behaviour changed with the stored plan, for the better: `DELETE /work-orders/{id}` auto-cancels every **open** material tie on its way out. Under the pointer design a template over that tombstone saw the ties as cancelled and dropped them — the worst kind of skip, a job that runs without its material demand. A template that has captured its plan **keeps those ties**: the cancel lands on the source job, not on the stored plan.

The UI matches: the row renders at full opacity with its real counts, Use stays enabled, and the deleted source is a **muted** provenance note rather than a warning. Admins and managers get a link to the Deleted tab from it, because *"where did that job go?"* is a real question — context, not a remedy.

### Why the FK and the hard-delete refusal are kept

> `work_order_templates.source_work_order_id` is **`NOT NULL`**, a **plain `ForeignKey("work_orders.id")`**, with **no `ON DELETE`** — in the model and in migration `087` alike.

Postgres therefore refuses to remove a `work_orders` row while a template still points at it, and `DELETE /work-orders/{id}?hard_delete=true` turns that into a legible **409** naming the templates saved from the job, raised before the first mutation (it used to surface as a `ForeignKeyViolation` 500). The template no longer *needs* the source row to produce a job, but the link and the refusal are kept on purpose:

1. **Provenance.** It is what the catalog discloses ("captured from WO-…") and what a refresh with no `work_order_id` re-captures from.
2. **Un-backfilled templates.** A pre-`136` template that nobody has read or used since rollout still captures its plan from the source.

The probe counts **soft-deleted templates too** (`templates_pointing_at_work_order`, not `live_templates_query`): Postgres does not consult `is_deleted` before refusing to drop a referenced row, so a tombstoned template holds the FK exactly as hard as a live one. **Soft delete is deliberately unaffected** — it changes nothing a template produces. (Hard delete is draft/cancelled-only anyway, so this refusal is rare by construction.)

### Where invariant 3's tombstone filter applies

Invariant 3 asks for an `is_deleted` predicate on every read of a soft-deletable model, and names the legitimate non-filterers, among them a **historical record**. A template's source link is that shape — provenance — and the stored plan removed the harder case, since using a template no longer reads the source at all.

| Action | Source soft-deleted |
|---|---|
| Read / summarise an existing template | Allowed — the provenance read (`resolve_source_work_order`, no filter) sets `source_work_order_deleted` |
| **Use** an existing template | Allowed — 201, a normal DRAFT; the source is not read |
| One-time backfill of a pre-`136` template | Allowed — captures through the tombstone (the job the template already named) |
| **Save a NEW template** from that work order | **404** — filter kept (`resolve_catalogable_work_order`) |
| **Refresh** a template from that work order | **404** — same selection rule |

Saving and refreshing are **selection**: a deleted job is not one the shop should be able to catalogue. `resolve_catalogable_work_order` wraps `resolve_source_work_order` and adds the tombstone filter back, so the predicate is visible in one place.

### `available: false` still exists, and still means something

`plan.available = false` means **there is no plan to build from**, and `plan.unavailable_reason` names why:

- `"source_work_order_missing"` — a pre-`136` template with no stored plan whose source row cannot be resolved at all (a cross-tenant id, or a row that somehow escaped the FK). A template **with** a stored plan never needs its source again, so it can never be in this state.
- `"plan_snapshot_unreadable"` — the stored plan does not validate against this code's `WorkOrderPlanSnapshot`. Refused rather than half-read — a partially understood plan is a job nobody approved. Refresh it.

Either way `POST …/use` answers **409** and every count is zero. The template is still listed, never hidden: hiding it is the mask trap invariant 3 documents after the 2026-08-16 vendor sweep, and auto-deleting it destroys a curated name as a side effect of something else.

The value `"source_work_order_deleted"` was **retired** as an `unavailable_reason` on 2026-08-27. **Treat the set as open** — render an unrecognized value verbatim rather than dropping the row, the same rule the duplicate skip reasons carry.

## Deleting a template

`DELETE /work-order-templates/{id}` is a **soft delete** (invariant 3): `is_deleted` / `deleted_at` / `deleted_by`, one `log_delete` audit row, nothing physically removed. It removes a name from a picker and nothing else — the work orders the template produced are ordinary work orders and are untouched, and so is the source work order its plan was captured from. A second delete answers **404**, which is what makes the tombstone filter observable.

**The unique name index is partial, so deleting a template frees its name immediately.** `uq_work_order_templates_company_name_live` is `UNIQUE (company_id, name) WHERE NOT is_deleted`. An unconditional constraint would burn "Miratech nest group" forever the first time somebody tidied the list, and force the planner to invent "Miratech nest group 2". Two implementation details are load-bearing and are documented at length in the model and in migration `087`: the predicate is written `NOT is_deleted` (one string that compiles on both Postgres and SQLite), and it is declared as **both** `postgresql_where` and `sqlite_where` — a `postgresql_where` alone degrades to a *full* unique index on the SQLite test backend, which would make the test suite enforce a rule production does not.

Because the index is partial, the service's own duplicate-name probe reads **live rows only**. That is *not* the usual invariant-3 exception where a duplicate probe must keep matching tombstones (a deleted vendor still owns its code) — here a deleted template genuinely does not own its name, so probing tombstones would refuse a name the database would happily accept. The probe is additionally **case-insensitive**, deliberately stricter than the byte-wise index: two templates differing only in case are indistinguishable in a picker, and the picker is the entire feature. The index backs a **narrower** race than the probe covers, and the difference is worth stating: it is over the stored bytes, so two concurrent saves of the *same* name race safely (the loser gets a **409**, not a 500), but two concurrent saves of `Bracket set` and `bracket set` both pass the probe and both commit. The window is small and the outcome is cosmetic — two near-identical picker rows, either renameable — which is why it is not closed with a `lower(name)` expression index: reflection of expression indexes is unreliable enough that the migration's own `_has_index` guard could not see one, trading a cosmetic race for a broken idempotency guard.

**There is no restore verb.** This used to be argued as "re-saving from the same work order reproduces the template exactly, because the plan was never stored in it". That is no longer true: re-saving captures the job **as it is now**, so once the source has changed (or been deleted — "Save as template" is 404 against a deleted work order) a deleted template's captured plan cannot be reproduced in one click. Nobody has asked for a restore verb; this is recorded as a known limitation, revisit it if that changes. The tombstone keeps the row and its snapshot physically present (invariant 3's letter), and every audit row carries the name verbatim in `resource_identifier` and `extra_data.template_name`, so the chain stays legible with or without the row. Contrast `restore_vendor`, which exists because a vendor row carries irreplaceable history and an approval flag.

Deleting is also the **only** verb here that requires no reason, unlike receipt void, NCR void, vendor delete or part renumber. Those unwind or re-identify a *production* record; this removes a shortcut. Demanding a written justification for tidying a list trains people to type "x", which is worse for the chain than not asking — it makes every other required reason in the system look like a formality.

## Quantity, and the nest-derived override

`quantity_ordered` on the use request is **optional**, which is what makes the click-once case click-once. The server resolves the **first POSITIVE** value of:

1. `request.quantity_ordered` — what the planner typed for this run;
2. `template.default_quantity` — the prefill saved with the template;
3. the source's `quantity_ordered` **as captured in the plan** — whatever the exemplar job ran when the template was saved or last refreshed.

All three non-positive is a **422** naming the template and the source, *not* a fabricated `1`. A quantity of one on a job that should have run fifty is a plan nobody approved, and the only way to reach that state is a legacy source work order with a zero quantity. Each candidate must be positive to *win*, not merely present — `quantity_ordered` carries a `> 0` CHECK on new rows, so a zero candidate would otherwise fail deeper in with a message about a constraint instead of about the template.

**For a nest-bearing template the server overrules all of it.** A laser work order's `quantity_ordered` is *defined* as the sum of its nests' `planned_runs` (`laser_nest_service._recompute_child_quantity_ordered`, re-asserted by every nest mutation path), so the duplicate service derives it and ignores what was sent. The resolved value is still computed and still passed, because the build call requires a positive number. `plan.nest_count > 0` is the flag that tells a client this is the case *before* the call — that is what it is for.

> **Always quote the stored quantity off the RESPONSE, never off the form.** The response envelope carries the work order the server actually wrote. Reading back the value the user typed is how a planner ends up told they ordered 3 when the server stored 21. The audit row records `requested_quantity` alongside the stored `quantity` only when the two differ, which is the same key and the same condition the duplicate service uses.

## Running several at once — one unit per work order

A weld assembly is built **one unit per work order**: its own number, its own traveler, its own labor and its own quality record, and its own **Unit #**. So "make five of them" is five work orders, not one work order with a quantity of five — those are different plans, and only the first can be reported against per unit. `count` on the use request creates that many **separate** DRAFT work orders, each a full copy of the plan, each with its own number.

- **`quantity_ordered` is the quantity of EACH work order, never a total to divide.** It is resolved once for the whole batch by the rules above and is not scaled by `count`. (The dialog guards the trap this creates: raising the count re-prefills the quantity to 1, but only while the planner has not typed in that field themselves, and the batch line states the outcome in pieces — *"5 draft work orders, quantity 1 each — 5 pieces in total, one work order number per unit."* — before the click. An auto-set nobody asked for is only honest if it is visible.)
- **The cap is 20** (`MAX_TEMPLATE_USE_COUNT`, a module constant, not a setting; **422** above it). Every copy writes `2 + nests + ties` audit rows, and the audit chain's advisory lock is **global across tenants** and held for the transaction's life, so a batch of hundreds would stall every other company's writes while it ran. Twenty rows is also the shape of the work — a long form. Two hundred is a spreadsheet import, which is a different feature with a different failure mode.
- **One due date for the whole batch.** Per-unit dates were considered and deliberately not built: every unit in a batch is promised together, and a batch that needed staggered dates is several batches.
- **A nest-bearing template refuses `count > 1` with a 409**, raised before anything is written and judged from the **stored** plan's laser nests — the same captured nests `plan.nest_count` counts — so the button's disclosure and the endpoint's refusal cannot disagree, and an edit to the source after the save cannot change the answer. A laser work order's quantity **is** the sum of its nests' `planned_runs`, so five copies would be five work orders each claiming the same sheets — the message says so and names the remedy that actually produces more parts: raise the nests' planned runs on one draft.

### Why all-or-nothing, and not the importers' partial-success convention

The Import Center reports "37 rows loaded, 3 refused" because its N rows are **N different inputs**, each independently valid or not: the three that failed are three specific spreadsheet lines with three specific problems, and the 37 that landed are 37 facts nobody wants to re-enter.

A batch here is the opposite shape: **N repetitions of ONE input.** Every copy builds the same stored plan through the same build step with the same quantity and the same due date, so every refusal the engine raises — a retired produced part, a process-sheet family with no released revision, the plan's own data — **fails identically on every copy**. There is no such thing as "the third one failed": either the plan can be copied or it cannot. A partial batch would therefore never be a useful partial result, only a half-run form the planner has to reconcile by hand against the work-order list, with the unit numbers they pasted now offset against the drafts that exist.

So the whole loop runs inside the router's **single** `atomic_transaction` — the module holds exactly one, and it wraps the loop rather than each copy, because `atomic_transaction` is not re-entrant. `created_count` always equals the requested `count`; a partial batch is never returned. When `count > 1`, the `IntegrityError` 409 says so explicitly — *"Nothing was created — the whole batch was rolled back."* — because the safe-sounding guess (the drafts before the failure survived) is the wrong one, and a planner acting on it hunts for work orders that do not exist.

> **The numbers come out sequential for a reason that lives in another module.** `generate_work_order_number` picks the next number by reading the highest existing one, and the session runs `autoflush=False`, so an unflushed predecessor would be invisible and every copy in the batch would mint the **same** number. It works only because `_copy_header` does `db.add()` + `db.flush()` before returning. The advisory lock does not save this — it is re-entrant, so it gives no protection between two calls inside one transaction. That property belongs to the duplicate service's build half but is relied on here, so it is pinned by a test in the batch suite.

### Unit numbers are pasted, never generated

`unit_numbers` is a list the planner supplies — **one entry per work order, in creation order**, so `unit_numbers[0]` lands on `work_orders[0]`. Entries are trimmed; a blank entry (or an explicit `null`) stores **NULL**, so a gap is expressible — the third of five units may not be known yet. Omit the list and every draft lands without one, exactly as before.

**There is deliberately no generator, no auto-increment and no fill-down.** The owner was asked directly: real unit numbers are not a trailing digit that steps by one, they come off the customer's own scheme. A control that invented them would put a plausible **wrong** number onto a physical build, and on the kiosk, the dispatch board and the TV wall a fabricated unit number is indistinguishable from one somebody typed — which is the single failure the Unit # exists to prevent. Do not infer a pattern from any one example. The planner pastes the column they already have.

Two **422**s guard the list, and both are also checked in the dialog so a mis-pasted column costs no round trip:

- **Length must equal `count`.** The list is positional, so a list one entry short would either drop a unit or shift every unit after the gap onto the wrong job — and both are invisible afterwards, because the drafts look correct and the wrong build identity travels to the floor.
- **No non-blank value may repeat** within the request, compared trimmed and case-insensitively. Two work orders in one batch claiming unit `2410048` is a typo in a form the planner just filled in, correctable before anything is written. Blanks never collide: two work orders with no unit yet is an ordinary state.

**Duplicates against EXISTING work orders are not checked** — not here, not in the service, not anywhere. `work_orders.unit_number` carries a plain index and **no unique constraint** precisely because a rework or replacement work order legitimately re-uses the unit it is rebuilding, so a uniqueness gate would refuse the case the column was designed for.

The unit is applied by the **template service, after the copy returns** — never by the copy engine. `_copy_header` still deliberately does not carry `unit_number` across (a duplicate is the *next* unit, not the same one), that omission is pinned by a single test class, and the batch does not become a back door around it: the copy lands with no unit, and the planner's value is written afterwards as an *input* rather than an inheritance. A draft that gets no unit is not written a second time at all — assigning `None` over `None` would still emit an `UPDATE` and bump the row's `version`, so the click-once path stays byte-identical to its pre-batch behavior.

### `batch_id` — what makes five drafts one action

Every `USE_TEMPLATE` audit row gains `batch_id` (a `uuid4().hex` minted **once per request**), `batch_size`, `batch_index` (1-based) and `unit_number`. All four are stamped for a **single** use as well, so there is one code path and one shape to read rather than keys that appear only sometimes.

`batch_id` is the correlator: without it, five rows a few milliseconds apart are not distinguishable from five separate clicks, and "was this batch of five one decision or five?" is exactly the question an auditor asks about five work orders that look alike. `unit_number` is on the row because it is the one field of the new work order the template path supplies that the copy engine does not — nothing else in the chain records who set it.

## Due date always starts blank

`due_date` is optional and is **never inherited from the source**. The source's due date belongs to the run that already happened; carrying it forward would make the new job overdue the instant it exists — red on the dispatch board, and counted against OTD — for a promise nobody made. `null` means unscheduled, which reads as "not promised yet" everywhere, where a stale date reads as "late".

Like `WorkOrderDuplicateRequest` and unlike `WorkOrderCreate`, the field carries **no "not in the past" validator**: a template is most often used to re-run something that is already late.

`must_ship_by` is not carried either — that refusal lives in the duplicate service, where it belongs: it is the *original* order's promise and it outranks `due_date` in OTD/OTIF scoring. One date covers the whole batch; see [Running several at once](#running-several-at-once--one-unit-per-work-order).

## The skip envelope — and why a skipped tie is safety information

`POST /work-order-templates/{id}/use` returns **201** with `WorkOrderTemplateUseResponse`, a **strict superset of the `WorkOrderDuplicateResponse` envelope** `POST /work-orders/{id}/duplicate` returns — it *subclasses* it:

```json
{
  "work_order": { "…": "the FIRST created draft — the same shape GET /work-orders/{id} returns" },
  "work_orders": [ { "…": "every created draft, in creation order" } ],
  "created_count": 1,
  "skipped_operations": [
    {"source_operation_id": 812, "operation_number": "10", "sequence": 10, "reason": "laser_nest_deleted"}
  ],
  "skipped_material_allocations": [
    {"source_allocation_id": 44, "part_id": 91, "source_work_order_operation_id": 812, "reason": "part_not_available"}
  ],
  "nest_part_changes": []
}
```

Keeping the singular half is not tidiness, and subclassing rather than replacing is a **compatibility decision**: the skip lists reach the **same result view** the Duplicate dialog already renders — a view that dereferences the singular `work_order` — so a list-only envelope would not merely change a shape, it would fail to type-check against the client that renders it. **`work_orders[0]` IS `work_order`**: the same serialized object, not a second copy of the row. Both new fields are present for a single use too (`created_count: 1`, a one-entry list), so there is one shape rather than keys that appear only sometimes; a client may still guard on the list being non-empty and fall back to the singular field, which costs nothing and keeps a truncated envelope from blanking the result view.

**On a batch, both skip lists are the deduplicated UNION across the copies** — deduped by `source_operation_id` / `source_allocation_id`, first occurrence winning so the order stays the source's own sequence order. Every copy builds the **same** stored plan, so an omission the plan causes is reported by all of them; listing it once per copy would read as five separate missing material ties when one row was left behind, which is the same class of error as reporting none. A client rendering the report for a batch must say the omissions apply to **every** draft — read without that line, the list describes only the one work order it names. The per-work-order `USE_TEMPLATE` audit rows carry **that copy's own** skips, not the union: a row that names one work order must describe that work order.

**Both lists empty is the "clean copy" signal. A non-empty list is not an error** — the work order was created and is a valid draft — **but the draft is missing something the captured plan had, and the planner has to be told.** For a material tie, spell the consequence out: a skipped tie means the new job carries **no demand** for that material, so **no shortage is ever raised**, the work runs, the sheet is physically consumed, and **stock is never deducted** — until an inventory count disagrees, months later, with nothing in the record explaining why. That is strictly worse than a loud failure, and it is why the skip is surfaced in two channels (the response *and* the template's `USE_TEMPLATE` audit row, from one `model_dump()` of the same objects) rather than logged.

The reason vocabulary is the duplicate service's, unchanged: operations `laser_nest_deleted`; ties `part_not_available`, `part_not_tieable`, `operation_not_copied`, `nest_runs_unavailable`. See `docs/API.md` → Work Orders → "Duplicating a work order" for what each one means. **Treat the list as open** — render an unrecognized value verbatim rather than dropping the row.

**Nest part links (migration `143`).** A captured nest carries its parts-table rows — which unit BOM line each row of the nest PDF cuts — as plan (`PlanLaserNest.parts`; a plan stored before `143` reads as no rows). At build every row is re-resolved on the unit's **live** BOM: a captured **confirmed** link lands confirmed only when the new nest carries the same PDF the row was read from **and** its find number still resolves exactly and uniquely to the same component (owner decision Q3, 2026-12-10); otherwise it lands `proposed`, and a captured part that is no longer live lands `unmatched`. A standing API token's build never confirms, nor does a builder who may not open the nest's PDF. Each such row is reported in `nest_part_changes` (deduped across a batch by source nest and row) with an open `reason` — `pdf_changed`, `bom_changed`, `unit_not_available`, `part_not_available`, `api_token`, `pdf_not_visible`. A carried confirmation is re-stamped as the builder's; the captured confirmer stays on its audit row (`extra_data.carried_confirmations`). A template nest replacement re-reads the new PDF's rows as proposals only. See `docs/API.md` → Laser Nests → "Nest parts table".

## What a template deliberately does NOT carry

A template inherits the duplicate service's omission list wholesale — the capture never reads those fields, so the stored plan does not hold them. **Instructions carry; the production record does not.**

Not copied, because copying it would fabricate history on a job that has not run — which an AS9100D reader would take for a real record: `quantity_complete` / `quantity_scrapped` and their scrap reasons, actual dates / hours / cost, lot and serial numbers, release info, `current_operation_id`, and time entries.

Not copied, as decisions rather than oversights:

| Omitted | Why |
|---|---|
| `unit_number` | Identity, not history. A template run is the **next** unit, not the same one — two work orders both claiming to build unit 2410048 would put that claim on the kiosk, the dispatch board and the TV wall. The copy engine still never carries it; the planner **supplies** it instead, per draft, through the use request's `unit_numbers` list (or types it on the draft afterwards). See [Unit numbers are pasted, never generated](#unit-numbers-are-pasted-never-generated). |
| `parent_work_order_id` | The result is an **independent** work order. Re-attaching it to the source's assembly parent would add a second laser child against demand the first already satisfied, and the parent's rollup would count both. |
| `must_ship_by` | The original order's promise; it outranks `due_date` in OTD/OTIF. Carrying it would silently override the due date just supplied. |
| `run_order` | A manager's dispatch ranking for one machine's board, not part of the plan. A 40-nest template arriving pre-ranked would displace the sequence already set at that laser. |
| `dispatch_rank` | The source job's place in the shop-wide work-order dispatch plan (migration `114`) — a planner's decision about that job, not part of its plan. Every draft a template produces lands **outside** the plan until a planner places it. |
| `scheduled_start` / `scheduled_end` | `SchedulingService` output for the *source's* dates; release reschedules anyway. |
| `customer_po`, `po_line_item`, `po_date`, `sales_order_id` | **Template only** (owner decision 2026-11-30). They identify the **last run's order**; a new job from a template is a new order, and carrying the old PO would put a wrong PO on the traveler, the paperwork and the shipment. Cleared whenever a template stores a plan (save, refresh, lazy backfill) and again when it builds (`work_order_template_service.plan_for_template`). `customer_name` **does** carry — a template is often per customer. A plain duplicate still copies all four. |
| Lot **pins** on copied ties | Every tie lands inert (`qty_consumed = 0`, `status = open`) with its pinned lot and pinned inventory item **cleared**. A pin says "consume from *this* lot", and the lot the source job pinned was very likely consumed by the source job. |

What *does* carry: `customer_name`; every operation with its setup/run instructions, work center, inspection flags and component fields; live laser nests (CNC number, planned runs, material/thickness/sheet size, and the **shared** drawing `document_id` reference); open material ties with `qty_planned` recomputed; `sequential_operations`; and a re-snapshot of the process-sheet steps.

One field group is deliberately **not** verbatim: a copied nest's `material` / `thickness` / `sheet_size` are re-canonicalized by `laser_nest_text.normalize_*` on the way across, so re-running a pre-normalization job cannot re-inject a legacy spelling (`144x60` beside `144 x 60`).

## Templates and routings — complements, not competitors

A `Routing` already templates a **part's** operations: revision-controlled, released, per-part, copied onto a new work order at creation by `create_routing_operations_for_work_order`. It is a controlled engineering record and it stays the right place for "how this part is made".

A template is a different object and covers what a routing structurally cannot:

- **Routings are keyed to a part** (`routings.part_id` is `nullable=False`). A standalone laser nest work order has **no part at all**, so a routing cannot describe one. A template can, because it captures a work order's plan.
- **Routings hold no laser nests.** The nest package, the per-nest CNC numbers, planned runs and sheet descriptors live on the work order.
- **Routings hold no material ties.** `work_order_material_allocations` is a work-order-level object, so the tie set that makes stock deplete cannot be expressed on a routing.
- **Routings have no `sequential_operations`.** Sequenced-routing vs. fully parallel (every operation startable in any order, on any work center, since 2026-11-30) is a **per-work-order** setting (migration `081`), and it is exactly the setting a repeat batch job needs to carry.

So: routings are the released engineering answer to *how a part is made*; templates are the planner's answer to *which job we run again, with its nests, its ties and its pooling*. Neither replaces the other, and a template captured from a work order that was itself built from a routing is the normal case. (A routing revised after the save does not reach the template; refresh it from a work order built on the new revision.)

## Audit trail

Every write goes through `AuditService` (invariant 2) and nothing here commits — the router wraps each write in `atomic_transaction`, so the new work order, its operations, nest package, nests, ties and every audit row commit together or not at all.

| Verb | Chain rows |
|---|---|
| `POST /work-order-templates` | `log_create` on `work_order_template`, `extra_data` with `source: "work_order_template_save"`, `source_work_order_id` / `source_work_order_number` / `default_quantity`, and the capture's facts: `plan_captured_at`, `plan_snapshot_version`, `plan_source_work_order_id`, `plan_operation_count` / `plan_laser_nest_count` / `plan_material_tie_count` |
| `PUT /work-order-templates/{id}` | `log_update` with before/after `name` / `notes` / `default_quantity` |
| `DELETE /work-order-templates/{id}` | `log_delete` (soft), `extra_data.name_released_for_reuse = true` so a chain reader can tell a later template of the same name from this one |
| `POST /work-order-templates/{id}/refresh` | **Required** `log_update` (503 and rolled back if it cannot be written): old / new values carry `source_work_order_id` and both captures' facts; `extra_data` has `source: "work_order_template_refresh"`, `reason`, `previous_source_work_order_id`, `source_work_order_id` / `_number`, `previous_plan_unreadable` |
| `POST /work-order-templates/{id}/nests/{nest_key}/replace` | **Required** `log_update` on `work_order_template` (503 and rolled back if it cannot be written): old / new values carry `nest_key`, the nest's fields, `document_id`, `revision` and `plan_captured_at`; `extra_data` has `source: "template_nest_replace"`, `laser_nest_revision_id`, `applied_from_revision_id`, `reason_code`, `change_notes`, `changed_fields`, both revision labels and document ids, `tie_review_needed`. An uploaded PDF adds the document's required `CREATE` row |
| First read or use of a pre-`136` template | **Required** `log_update` — the one-time capture: old / new `plan_snapshot_version` / `plan_captured_at`; `extra_data` has `source: "work_order_template_plan_backfill"`, the source work order, `source_work_order_deleted`, and the capture's facts |
| `POST /work-order-templates/{id}/use` | **Two rows per created work order**: the build's own work-order `log_create`, **plus** a `USE_TEMPLATE` row against the *template* naming the work order it produced, the plan it was built from (`source_work_order_id` / `source_work_order_number` **as captured**, `plan_captured_at`, `plan_snapshot_version`), the quantity stored, the operation / nest / tie counts, that copy's own skip lists, the `unit_number` it was given, and the batch keys `batch_id` / `batch_size` / `batch_index`. A draft given a Unit # also gets a work-order-scoped `log_update` for it |

The second `USE_TEMPLATE` row is the only place the fact that a **catalog entry** — rather than a planner browsing the list — produced this job exists. It is also what makes *"how often do we actually run this template"* answerable from the chain instead of from nothing. A batch of five writes five of them, keyed together by one `batch_id`; see [`batch_id` — what makes five drafts one action](#batch_id--what-makes-five-drafts-one-action).

## API surface

Prefix `/api/v1/work-order-templates`. **Every verb, reads included, requires ADMIN / MANAGER / SUPERVISOR** — the same trio `POST /work-orders/{id}/duplicate` and `POST /work-orders/` require. See `docs/API.md` → Work Orders → "Work order templates" for the full contract and `docs/RBAC_PERMISSIONS.md` → Work Orders for the matrix rows.

| Method | Path | Notes |
|---|---|---|
| GET | `""` | The catalog, each entry with the summary of its stored `plan`. Query `search` (case-insensitive substring on name **and** notes). Unpaged — a curated set in the tens, not a feed. May write a pre-`136` template's one-time capture |
| GET | `/{id}` | One template + its `plan` summary. **404** when not live in the active company. May write the same one-time capture |
| POST | `""` | `{source_work_order_id, name, notes?, default_quantity?}` → **201**; the plan is captured now. **404** source not live in company; **409** duplicate live name |
| PUT | `/{id}` | `{name?, notes?, default_quantity?}`, `extra="forbid"`. Explicit `null` **clears** `notes` / `default_quantity`; an omitted key leaves it alone |
| DELETE | `/{id}` | Soft delete → **200** `{message, id}`. Name freed immediately; a second delete is **404** |
| POST | `/{id}/use` | `{quantity_ordered?, due_date?, count?, unit_numbers?}`, `extra="forbid"` → **201** `WorkOrderTemplateUseResponse` (the duplicate envelope plus `created_count` / `work_orders`). Builds from the stored plan. `count` 1–20 creates that many separate drafts, all-or-nothing; **409** when there is no plan to build from (`plan.available = false`), on `count > 1` for a nest-bearing template, and for every build refusal; **422** on no resolvable quantity, `count` over the cap, or a `unit_numbers` list whose length ≠ `count` or that repeats a non-blank value; **503** when a pre-`136` template's capture audit row cannot be written |
| POST | `/{id}/refresh` | `{work_order_id?, reason?, expected_plan_captured_at?}`, `extra="forbid"` → **200** the template. Re-captures the plan from a live work order (default: the current source) and moves `source_work_order_id` to it. **404** template not live, or the work order soft-deleted / not in company; **409** stale `expected_plan_captured_at`; **422** `reason` over 500; **503** audit row not written |
| GET | `/{id}/nests` | The stored plan's laser nests with `nest_key`, `revision`, PDF (null above the caller's access level) and replacement history; the list's `plan_captured_at` is the CAS value. May write a pre-`136` template's one-time capture. **404** template not live; **409** unreadable plan |
| POST | `/{id}/nests/{nest_key}/replace` | Multipart: `file` **or** `apply_revision_id`, `reason_code`, `change_notes`, `values?`, `expected_plan_captured_at?` → **200** `TemplateNestReplaceResponse`. Any API token **403**; not an MCP tool. See [Replacing a nest inside a template](#replacing-a-nest-inside-a-template) |

`source_work_order_id` is deliberately **absent from the update schema**. Changing what a template produces is `POST …/refresh` or a nest replace — separately named verbs with required audit rows — never a side effect of editing the label.

## UI

Templates are a **tab on `/work-orders`** (`?tab=templates`), not a separate route: they are a way of creating work orders, and burying them behind their own nav entry is how a catalog stops being used. A tab is also the only shape that *works*: `/work-orders/templates` would be swallowed by the `/work-orders/:id` route in `App.tsx` and resolve as a work order whose id is the word "templates". The tab title is registered in `utils/routeMeta.ts` under the query key `'/work-orders?tab=templates'`. "Save as template" appears in the work-order list row's **⋯** menu and on the WorkOrder detail action bar; a "New from template" button sits in the page header. **Every control is gated on the existing `work_orders:edit` permission**, which maps to exactly ADMIN / MANAGER / SUPERVISOR (plus PLATFORM_ADMIN, which `require_role` admits everywhere) — so a hidden button and a refused call agree, which is the standing rule for nav/route gating.

The result of a use renders through the **same** skip view the Duplicate dialog uses — one shared renderer, so the two paths cannot describe an omission differently.

**The Use dialog carries the batch controls**: a count field (disabled, with the reason on it, for a nest-bearing template — the same lock the quantity field already carries, because they are one rule) and a unit-number box, one per line, in order. A pasted spreadsheet column's single trailing newline is dropped, so a correctly pasted list of five is five entries and not six; leaving the box empty means *no list at all*, which is how "add the units later" is expressed rather than N blank units. A blank line is sent as `null`, never `""`.

**A batch has nowhere single to navigate, so it does not.** One copy hands off and the caller lands on the new draft, as before. Several copies stay in the dialog and render the **work order number → Unit # table**, with a copy-to-clipboard for whatever the shop tracks units in — that mapping exists nowhere else in the app, and the planner's next physical act is writing those numbers onto travelers. Closing a batch result still fires the hand-off, because for a batch it is a **list refresh** rather than a navigation: the drafts exist either way, and a caller that never hears about them shows a stale list. The single-copy rule is untouched — dismissing a *partial* single copy does not hand off, because nothing should navigate out from under a list of omissions the planner just declined to follow.

**Refresh** is a row action that opens a dialog naming when and from which job the plan was captured, lets the planner pick the work order to capture from (the current source by default, unless it was deleted) and give an optional reason, and sends the row's `plan.plan_captured_at` as `expected_plan_captured_at` (only when `plan.plan_stored` is true) — server-gated, so it stays **non-optimistic** and a 409 tells the planner to reload.

Two client rules worth repeating because they are correctness, not styling: quote the stored quantity off the **response**, and render an unknown `unavailable_reason` or skip `reason` **verbatim** rather than dropping the row. A third, since 2026-08-27: **`source_work_order_deleted` is disclosure, never a gate** — do not disable Use, dim the row, or hide the plan counts on it.

## Traps

- **Do not write "the dispatch board filters out drafts."** It does not. See [The DRAFT guarantee](#the-draft-guarantee--and-what-it-actually-rests-on).
- **Do not put a copy rule in the template service, or a second capture/build anywhere.** Rules live in `build_work_order_from_plan` (or, if they are about what the source job says, `capture_work_order_plan`); see [One engine, split rather than copied](#one-engine-split-rather-than-copied).
- **Do not freeze master data into the snapshot, and do not trust a captured id.** Parts, materials, work centers, drawings and process sheets are captured by id and checked or re-read at use time, so a retired part or an inactive work center still refuses and a new released sheet revision still lands.
- **Do not change a snapshot field's meaning without bumping `schema_version`** and teaching the loader. An unknown version must stay a loud `plan_snapshot_unreadable`, never a half-read plan.
- **Do not write the stored plan outside `_store_plan`, or make a plan edit leave `plan_captured_at` alone.** The column is the refresh / nest-replace compare-and-swap value; an edit that does not move it lets a concurrent refresh overwrite it unseen.
- **Do not let a template nest replace change the old PDF's `Document`, or the work orders already made from the template.** The drawing is shared by reference; the drafts are their own records.
- **Do not make `source_work_order_id` editable through `PUT`.** Refresh is the verb that moves it, with a required audit row.
- **Do not hide, auto-delete, or re-refuse a template whose source was deleted.** It builds from its stored plan; see [A deleted source changes nothing](#a-deleted-source-changes-nothing).
- **Do not drop the FK, add an `ON DELETE`, or remove the hard-delete 409** because "templates no longer read the source". Provenance and un-backfilled templates still depend on it; see [Why the FK and the hard-delete refusal are kept](#why-the-fk-and-the-hard-delete-refusal-are-kept).
- **Do not let a narrowed API token write the lazy backfill on a GET.** Read-only means read-only; it is served the in-memory capture.
- **Do not "align" the template gate with anything looser than the duplicate endpoint's trio.** A template that could route around a gate a planner would have hit by hand is a one-click hole in the create path.
- **Do not remove `_assert_landed_as_draft`** because coverage says it never fires. It runs **per copy** — a batch that landed one RELEASED work order among four drafts is exactly what it exists to make impossible.
- **Do not add a unit-number generator, auto-increment or fill-down.** Owner decision; see [Unit numbers are pasted, never generated](#unit-numbers-are-pasted-never-generated).
- **Do not make the batch partially succeed** "like the importers do". The N items are N repetitions of one input, so every refusal fails identically on every copy; see [Why all-or-nothing](#why-all-or-nothing-and-not-the-importers-partial-success-convention).
- **Do not wrap each copy in its own `atomic_transaction`.** It is not re-entrant, and the module holds exactly one, around the loop.
- **Do not check `unit_numbers` against existing work orders.** There is no unique constraint, on purpose — a rework work order re-uses the unit it is reworking.
- **Do not "simplify" the use envelope down to `work_orders`.** The shared result view dereferences the singular `work_order`; the superset is what keeps it compiling and correct.
- **Do not read `plan.*` counts as the raw snapshot.** They are the stored plan **net of today's skips**, computed per read. `source_*` fields are the source job **now** (provenance); a soft-deleted source still yields a full summary with `available: true` and `source_work_order_deleted: true`; only *no plan to build from* gives `available: false` with the counts zero.

## Not built (and why)

- **Pagination on the catalog.** A curated list a planner maintains by hand, in the tens. Paginate it when it stops being that, not before.
- **A `template_id` FK on `work_orders`.** The `USE_TEMPLATE` audit row already carries the lineage, and a column would be a second, mutable copy of a fact the tamper-evident chain already holds.
- **A validity gate at save time.** A job whose part is currently retired, or whose process-sheet family has no released revision, can still be catalogued. Refusing to *save* would block cataloguing a job that will be perfectly fine next month, and the refusal would name a condition the planner cannot see from the save dialog. Both refusals land at **use** time, where they are actionable.
- **Templates in the kiosk / on the dispatch board.** Nothing on the floor reads this table, and nothing should: a template is not work.
- **Per-unit due dates on a batch.** One date for the whole batch in v1: every unit in a batch is promised together, and a batch that needs staggered dates is several batches.
- **A unit-number generator.** Owner decision, not a deferral — real unit numbers are not a trailing digit that steps by one, and inventing one puts a plausible wrong build identity on the floor.
- **A batch above 20, or a `count` setting.** A hard module constant. Past that the shape is a spreadsheet import with a different failure mode, and the audit chain's global lock makes a long batch every other tenant's problem.
