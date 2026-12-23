# Notifications

Operational runbook for the Werco notification pipeline. This documents **PR 1 (Foundation +
in-app inbox)** — the transactional outbox, the event catalog, the in-app and email channels, and
the compliance invariants — and **PR 4 (SMS / Twilio)**, the deliberately terse SMS channel (see
[SMS channel](#sms-channel-twilio)). The email and SMS **content rules were revised 2026-07-29**
after CMMC L2 was descoped — read
[Content rules](#content-rules-compliance) before changing what a notification says, and
[Deep links must resolve](#deep-links-must-resolve) — **added 2026-08-07**, after six emitted link
shapes were found pointing at routes that don't exist — before changing where one points. Later
PRs extend this file (see
[Deferred / roadmap](#deferred--roadmap) at the end). The authoritative design spec is
[NOTIFICATIONS_PLAN.md](NOTIFICATIONS_PLAN.md); this runbook describes what is actually
implemented.

Convention: store UTC, serve UTC (`Z`), display Central — inbox timestamps follow the same rule as
the rest of the app.

---

## What PR 1 delivers

- One dispatcher, driven by a **transactional outbox** tee off `OperationalEventService.emit`.
- A single **event catalog** (`services/notification_catalog.py`) — the source of truth for every
  notifiable event, its category/severity, default + mandatory channels, and recipients.
- The **in-app inbox** (`notifications` table) behind the bell / popover / `/notifications` page,
  plus the API (see [API.md → Notifications](API.md#notifications-in-app-inbox)).
- The **email channel** fixed and live (retry layering, `Settings`-driven SMTP, 8 previously-missing
  templates, absolute deep links).
- The **SMS** kill switch column (`Company.allow_sms_egress`, default OFF) — **no SMS is sent** in
  PR 1 (Twilio arrives in PR 4).

## What PR 4 adds

- The **SMS channel**, live over Twilio (`services/sms_service.py` + `jobs/sms_jobs.py`), gated by
  **two** default-off switches — see [SMS channel](#sms-channel-twilio).
- The single **SMS body builder** (`services/sms_content.py`) and its standing content rule
  (below, alongside the email rule).
- **`User.phone`** made real (E.164, validated with `phonenumbers`), self-service at
  `PUT /users/me/phone` and on the admin user create/update paths — where `phone` had been a phantom
  schema field that was silently dropped.
- **Self-service preferences** for the SMS channel (`GET`/`PUT /users/me/notification-preferences`)
  plus `POST /users/me/test-sms`, and the ADMIN-only `PUT /companies/me/sms-egress` kill-switch
  toggle. UI: **My Settings** (`/settings`, all roles) and **Admin Settings → SMS Privacy**
  (`/admin/settings?tab=smsprivacy`).
- **`NotificationLog.provider_message_id` / `provider_status`** — the Twilio message SID + provider
  status on each delivery row.

---

## Architecture — the transactional outbox

Notifications are dispatched **after** the triggering transaction commits, keyed by the committed
`OperationalEvent` id. This is a deliberate outbox shape, not an incidental one:

```
domain code ──► OperationalEventService.emit(...)         (flush; id assigned)
                    │  if event_type is catalog-mapped, append event.id to
                    │  Session.info["pending_notification_event_ids"]
                    ▼
              [OUTERMOST transaction commits] ── after_commit ──► enqueue dispatch_notification_job(event_id)
              [it rolls back / is closed]  ── after_transaction_end ──► drop the pending list  (NO ghost)
              [a SAVEPOINT releases]   ── nothing enqueued; its ids pass to the enclosing transaction
              [a SAVEPOINT rolls back] ── drop only the ids emitted inside it
                    │
              ARQ worker: dispatch_notification_job(event_id)
                 1. load the committed OperationalEvent; return if notified_at is already set
                 2. resolve catalog entry from event.event_type; apply the transition gate
                 3. fan out (recipients ∩ prefs → in-app rows / email jobs / digest), tenant-scoped
                 4. set notified_at = utcnow() and commit rows + marker in ONE transaction
                    │
              relay sweeper cron (every 5 min): re-enqueue catalog-mapped events with
                 notified_at IS NULL older than 2 min (covers a Redis outage at enqueue time)
```

### Why post-commit, by committed event id

`emit` runs **before** the caller's commit (it only flushes), and rollbacks are a *designed* path
here — a stale write on the contended `WorkOrder` / `WorkOrderOperation` / `TimeEntry` paths raises
`StaleDataError`, translated to HTTP 409. Enqueuing at emit time would fire **ghost** notifications
for transitions that never committed, and the worker could race the commit and load a not-yet-visible
row. Post-commit enqueue by durable event id solves both; the `notified_at` marker + the sweeper make
delivery **at-least-once with idempotent re-dispatch**.

### Savepoints are not commits

SQLAlchemy fires the session's `after_commit` when a `begin_nested()` savepoint is **released**, and
its rollback events when one is rolled back — not only at the real COMMIT / ROLLBACK. `AuditService`
writes every audit row inside a savepoint (and leaves it for `Session.commit()` to release a moment
before the COMMIT), and many services open their own, so the listeners act on the **outermost**
transaction only:

- a savepoint **release** enqueues nothing — its ids pass to the enclosing transaction, whose real
  commit enqueues them;
- a savepoint **rollback** drops exactly the ids emitted inside it (and inside any savepoint nested in
  it), restoring the pending list to a snapshot taken when the savepoint opened — the ids the
  still-live outer transaction owns survive;
- the outermost transaction ending any way but a commit (rollback, or a session close with it still
  open) drops whatever is pending.

Until 2026-11 the listeners took every commit/rollback event at face value. A release enqueued the
event before the request committed: a worker that looked the event up before the COMMIT landed found
no row and dropped the job (`event_not_found`), and an event whose transaction later rolled back was
never real. A savepoint rollback discarded the outer transaction's ids. Both depended on the sweeper
for recovery. No call site needs to guard a savepoint for the outbox's sake any more.

The one boundary the listeners cannot see across is the session itself. A **`Session` bound to a
connection whose transaction someone else owns** — `import_batch_service` joins one into the request
session's transaction with `join_transaction_mode="create_savepoint"` — commits its root while the
durable commit still lies ahead. Such a session sets `session.info[notification_outbox.FORWARD_TO_KEY]`
to a list it owns; its root commit then appends the committed ids there instead of enqueuing, and the
owner re-attaches them to the enclosing session once its own unit of work lands. Savepoint snapshots
and drop-on-rollback/close apply inside that session as everywhere else. (It replaced a
`before_commit` hook that also fired on the inner session's savepoint releases, so it could forward
ids a later savepoint rollback discarded.)

### The pieces

| Component | File | Role |
|---|---|---|
| Outbox marker | `services/operational_event_service.py` | `emit` appends the flushed event id to `Session.info["pending_notification_event_ids"]` iff `event_type` is in the catalog reverse index. Wrapped so the marker can never fail an emit. |
| Session listeners | `services/notification_outbox.py` | Module-level `after_transaction_create` / `after_commit` / `after_transaction_end` listeners on the SQLAlchemy `Session`, acting on the **outermost** transaction only (see *Savepoints are not commits*). The root's `after_commit` routes the enqueue; the root's `after_transaction_end` drops anything left (ghost prevention); a savepoint's release hands its ids to its parent and its rollback drops only its own. Imported at both API startup (`app.main`) and worker startup (`app.worker`) so the tee is active in every process that commits events. |
| Dispatch job | `jobs/notification_jobs.py::dispatch_notification_task` + `worker.py::dispatch_notification_job` | Loads the event, no-ops if missing or already dispatched (`notified_at` set), else fans out and commits rows + `notified_at` in one transaction. A crash before commit leaves `notified_at IS NULL` for the sweeper to re-pick. |
| Relay sweeper | `jobs/notification_jobs.py::relay_pending_notifications_task` + `relay_pending_notifications_job` cron | Every 5 min: bounded scan (LIMIT 500) of cataloged event types with `notified_at IS NULL` and `created_at < now − 2 min`; re-enqueues the dispatch job. |
| Fan-out core | `services/notification_dispatch.py` | `_fan_out` (shared), `dispatch_for_event` (outbox path), `dispatch_direct` (cron/MRP path). |

### Enqueue routing (the reason the tee exists)

`enqueue_job_best_effort` calls `asyncio.run()` and **RuntimeErrors inside a running loop**, so the
`after_commit` listener routes by context:

- **Async request handler** (a running loop exists) → `loop.create_task(enqueue_job(...))`, with a
  module-level task set holding a reference so the loop doesn't GC it mid-flight.
- **Sync `def` handler on a threadpool** (no running loop) → `enqueue_job_best_effort(...)`.

An enqueue failure is caught and logged — it must **never** fail the just-committed request; the
5-min sweeper is the backstop.

### Two fan-out entry points

- **`dispatch_for_event(db, event)`** — the outbox path. Derives title/body/link/recipients from the
  committed event + catalog. Does **not** commit (the job owns the atomic commit).
- **`dispatch_direct(db, *, event_key, company_id, recipients, ...)`** — for crons / MRP / scheduling
  that already resolved their entities + recipients in worker context. Commits its own writes.
- A worker-side bridge, **`dispatch_notification_direct_job`**, lets a **sync** request-path caller
  (which can't `await` the async dispatcher) hand recipient ids to the worker, which loads them
  tenant-scoped + active and runs `dispatch_direct`. Used by visitor check-in.

---

## Event catalog

`services/notification_catalog.py` is a frozen registry of `CatalogEntry` rows keyed by **`event_key`**
(dot notation, e.g. `wo.blocker_created`). The `event_key` is what lands in `notifications.event_key`,
the preference JSON keys, and the settings matrix — it is stable/frozen.

Each entry carries: `label`, `description`, `category`, `severity` (`info` | `warning` | `critical`),
`default_channels` (subset of `in_app` / `email` / `sms` / `digest`), `mandatory_channel` (the one
channel forced on, or `None`), `sms_eligible`, `recurring` (re-notify suppression), the recipient
spec (`roles` / `departments` / an optional entity-derived `resolver`), and `source_event_types` —
the emitted `OperationalEvent.event_type` strings that map to this key.

- **`SOURCE_EVENT_TYPE_TO_KEY`** is the reverse index the outbox tee consults. A source event type
  must map to exactly one key (a duplicate raises at import). **Emitted event types with no catalog
  entry are deliberately ignored** — future omissions are visible decisions, not silent drops.
- **Transition gates** (`TRANSITION_GATES`): some emits fire on a broad action, so a gate narrows
  them to the meaningful transition. In PR 1: `wo.blocker_resolved` (payload `status=resolved`),
  `ncr.closed` (`status=closed`), `fai.completed` (`status ∈ passed/failed/conditional`),
  `inspection.failed` (`quantity_rejected > 0`). When unsure, the gate does **not** fire.
- **`recurring` re-notify suppression**: for standing-condition detectors, a new in-app row (and the
  push channels) are **suppressed while an unread row for the same `(event_key, related_type,
  related_id, user_id)` exists** — the digest still accrues. Recurring in PR 1: `wo.late`, `stock.low`,
  `calibration.due`, `quote.expiring`, `cert.expiring`, `maintenance.overdue`. Added since:
  `dispatch.changed` (Dispatch v2), keyed per machine, `floor_pin.lockout` (migration `130`), keyed
  per locked user, `calibration.overdue` (2026-11-23), keyed per gauge, and the three Labor AI
  events (2026-12-05), keyed per shift or production day (see [Labor AI alerts](#labor-ai-alerts)). **`wo.late` is no longer
  per work order** (2026-11-23): it is one daily summary per recipient, keyed on the company DAY
  (`related_type` `LateWorkOrderSummary`, `related_id` `YYYYMMDD`), so each day is a new row and the
  suppression only stops a second run the same day from stacking one.

### Hank personal follow-ups

**Hank follow-ups (`hank.follow_up`).** An explicitly saved personal work-order follow-up
can emit one informational, in-app notification to its owner when its selected condition
is observed and the owner's current Hank `follow_up_alerts` choice is enabled (default).
Muted watches still finish with a saved receipt and required audit, without a new notice;
turning alerts back on does not replay completed watches or change existing notifications.
`HankWatchService` inserts an enabled notice in the same transaction as the terminal
task receipt and required audit, under the task row lock. It does not use outbox role
fan-out, email, SMS, or digest delivery. The link `/?hank_task={id}` reopens the saved receipt
under current company/owner permissions. This catalog entry has no mapped
`OperationalEvent` source; unchanged checks and access/source failures do not notify.
Manage follow-ups through Hank's snooze, resume and stop controls; the **Preferences** tab
controls in-app completion alerts for that employee/company. Scheduled checks require
the [Hank-only worker allowlist](DEPLOYMENT.md#hank-follow-up-worker); manual checks work
without it. A PDF match reports attachment metadata, not content verification or approval.
The existing notification-preferences read map reports `hank.follow_up` from the saved
Hank choice and keeps its email/SMS/digest channels false; the SMS editor cannot alter it.

### Labor AI alerts

Three supervisor-facing events (2026-12-05, owner ruling 2: reminders go to the operators' screens
and to supervisors in-app — **no SMS**). As of 2026-12-22 they are **in-app only**: Labor AI does
not email. All three are sent by the Labor AI worker crons
through `dispatch_direct` (`services/labor_ai_alerts.py`, called from `jobs/labor_ai_jobs.py`), never
from an operational event, so `source_event_types` is empty. Each goes to its catalog audience
(`catalog_audience_for`), and each is sent at most once per dedupe key: the job checks for an existing
in-app or log row with the same `(event_key, related_type, related_id)` before sending.

| | `labor.clocks_open_after_shift` | `labor_ai.daily_summary` | `labor_ai.paused` |
|---|---|---|---|
| Category / severity | Production / warning | Production / info | System / warning |
| Sent by | `labor_ai_sweep_job` (:02 / :17 / :32 / :47 shop time), when the company's `supervisor_alerts` setting is on | `labor_ai_daily_summary_job` (06:20), when `enabled` and `supervisor_alerts` are on; skipped when every count is zero | `labor_ai_sweep_job`, when the sweep's circuit breaker paused automatic closes (only while `auto_close` is on) |
| Fires for | One digest per shift that ended with clocks still open, or per production day when no shifts are configured | The previous production day: automatic closes and approvals, what people reverted or corrected, shadow would-dos, and how many entries need a person now | Too many forgotten clocks due at once |
| Dedupe key (`related_type` / `related_id`) | `LaborOpenClockDigest` / the shift end's UTC minute, or `LaborOpenClockDigestDay` / `YYYYMMDD`; a follow-up for clocks due after that digest is `LaborOpenClockDigestMore` / `LaborOpenClockDigestDayMore` / the newest entry id (each clock announced once, tracked in `labor_ai_state.alerted_entries`) | `LaborAiDailySummary` / `YYYYMMDD` | `LaborAiPaused` / `YYYYMMDD` |
| `recurring` | `true` | `true` | `true` |
| Recipients (catalog `roles`) | Supervisor, Manager | Supervisor, Manager | Admin, Manager |
| Default channels | in-app | in-app | in-app |
| `sms_eligible` | `false` | `false` | `false` |
| Link | `/labor-review?view=needs_you&status=open` (`links.LABOR_REVIEW_OPEN`) | `/labor-review?view=needs_you` (`links.LABOR_REVIEW_NEEDS_YOU`) | Same as the summary |

**Content.** Titles and bodies are composed by the job and carry counts, company-local times, shift
names and work-center names only — never a person's name, a part number, an operation name or an
explanation. The digest reads, e.g., *"3 clocks still open after First shift ended"* / *"Started
between 2:41 PM and 3:05 PM at Brake 2, Laser 1. Labor AI will not close these itself."*
(work-center names sorted, the rest summarized as "and N more") The
summary is titled *"Labor AI: closed {n}, approved {n}, {n} need you"*. Operators get no
notification for their own clocks; the prompts on their screens are the reminder (see
[KIOSK.md → Clock prompts](KIOSK.md#clock-prompts-labor-ai)). These three keys are in
`LABOR_AI_IN_APP_ONLY_EVENTS`: they are absent from Admin Settings → Email Recipients, a saved
preference cannot enable email or digest, and `send_email_task` suppresses any Labor AI email
already queued. A queued daily digest drops Labor AI keys from both `events` and the `sections`
the template renders, so a mixed digest cannot mail those alerts. Those Labor AI queue rows stay
unprocessed until the digest delivery settles, so recovery can still find a `sending` / `accepted`
/ `unknown` claim whose `related_id` was the Labor AI item. The crons fire only when the
worker's `WORKER_CRON_JOBS` selects them (see `docs/DEPLOYMENT_RUNBOOK.md` → Labor AI). Behavior:
[LABOR_AI.md](LABOR_AI.md).

### What actually fires in PR 1

The full v1 catalog is populated so the settings matrix (PR 3) and later PRs already have entries,
but **only entries whose source is wired today actually fire**; the rest are **dormant** catalog rows.

**Outbox-driven** (a committed `OperationalEvent` drives them):
`wo.blocker_created`, `wo.blocker_escalated`, `wo.blocker_resolved` (gated), `wo.released`,
`wo.started`, `wo.completed`, `wo.closed`, `wo.priority_changed` (off by default), `op.completed`
(off by default), `op.ready` (off by default), `production.reduced`, `ncr.created`, `ncr.closed`
(gated), `inspection.failed` (gated), `car.created`, `fai.created`, `fai.completed` (gated),
`po.sent`, `receipt.created`, `receipt.voided`, `receipt.corrected`, `receipt.inspection_cleared`,
`shipment.shipped`,
`coc.generation_failed`, `downtime.started`, `downtime.resolved`, `material.allocation_shortage`,
`material.backflush_shortage`, `material.allocation_consumption_failed`, `material.backflush_failed`,
`material.backflush_demand_refused`, `dispatch.changed`, `comment.mention`, `comment.added`,
`floor_pin.lockout`, `change_log.suggestion_created`, `change_log.response_posted`,
`change_log.needs_verification`, `change_log.verified`.

> **`downtime.started` / `downtime.resolved` have a second source since migration `124`.** Besides
> an operator report on `/downtime`, starting a work-center maintenance work order with
> `requires_shutdown` emits `downtime_started` (unless it adopts an event already open on that
> machine, which emits nothing new), and ending it — `/complete`, or a `PUT` to `cancelled` (a `PUT`
> to `completed` is refused 409; `completed` is only reachable through `/complete`) — emits
> `downtime_resolved`. See
> [API.md → Maintenance](API.md#maintenance-pm-schedules-maintenance-work-orders-event-log). The
> catalog entry is unchanged, so a **planned** preventive-maintenance shutdown raises the same
> `critical` `downtime.started` notification (and SMS, for users who opted in) as a breakdown.

> **`dispatch.changed` — added with Dispatch Board v2 (2026-11-04).** The planner changed the run
> order at a machine; the people clocked in there are told.
>
> | Field | Value |
> |-------|-------|
> | `event_key` | `dispatch.changed` |
> | `label` | Dispatch order changed |
> | `category` | **Production** |
> | `severity` | **info** |
> | `default_channels` | `in_app` only |
> | `mandatory_channel` | none |
> | `sms_eligible` | `false` — owner decision: the floor banner plus the inbox, no SMS |
> | `recurring` | `true` — one unread row per (machine, operator); a planner dragging cards does not stack a row per drag |
> | Recipients | resolver `resolve_clocked_in_operators`: **active** users of the event's company holding an **open labor** `TimeEntry` (setup / run / rework / inspection — never break or downtime) on an operation whose **current** `work_center_id` is the event's `entity_id`; the planner is excluded by `_fan_out` |
> | `source_event_types` | `("dispatch_order_changed",)` — outbox-driven |
>
> **What emits it.** Every dispatch-order writer (`dispatch_service.record_dispatch_change`): the
> work-order plan `PUT`, the operation-order `PUT`, the machine run-order `PUT`, and the four
> operation move paths — one event per machine whose queue order actually changed, `entity_type =
> "work_center"`, deliberately with **no** `work_order_id`. The emit is best-effort inside a savepoint;
> the outbox enqueues only at the request's outermost commit (see *Savepoints are not commits*), so
> the fan-out waits for the real commit and a rolled-back reorder notifies nobody.
>
> **The body is the catalog description, on purpose** ("The planner changed the run order at a
> machine you are clocked in at. Check the shop floor for what runs next."), and the title is the
> label plus the machine code ("Dispatch order changed: BRAKE-1" — see the `_IDENTIFIER_KEYS` note in
> §11.1). Recurring suppression keeps the first unread row's text, so a "next up" line in the body
> would go stale; the live detail is the floor banner (`docs/KIOSK.md` → "Dispatch notice (RUN NEXT
> strip)"). Link: the record-less `/shop-floor/operations`.
>
> **Known gap, by design of "clocked in".** Recipients are resolved when the worker dispatches
> (seconds after the commit). An operator between jobs — the kiosk clocks out before completing —
> holds no open entry and is not found; the banner on the queue read is what reaches them.

> **`comment.mention` / `comment.added` — wired 2026-11-16 (work-order comments, v1).** Dormant
> catalog rows until the comment thread shipped on the work-order detail page
> (`services/comment_service.py`, migration `125`; see
> [API.md → Comments and watchers](API.md#comments-and-watchers)). v1 is work orders only.
>
> | Field | `comment.mention` | `comment.added` |
> |-------|-------------------|-----------------|
> | `label` | You were mentioned | New comment |
> | `category` / `severity` | System / info | System / info |
> | `default_channels` | `in_app` + `email` | `in_app` only |
> | `mandatory_channel` | `in_app` | none |
> | `sms_eligible` / `recurring` | `false` / `false` | `false` / `false` |
> | Recipients | resolver `resolve_comment_mentioned_users` (`comment_service.mention_recipients`): the payload's `mentioned_user_ids`, **re-checked at dispatch** — same company, active, may view the work order — and nobody once the work order **or the comment** is soft-deleted (the comment the event names must still be a live comment of the company on that work order, so a comment deleted seconds after posting notifies nobody) | resolver `resolve_comment_watchers` (`comment_service.watcher_recipients`): the work order's active watchers in the event's company, **minus** everyone the comment mentions (they get `comment.mention` instead) **minus** the author; nobody once the work order or the comment is soft-deleted |
> | `source_event_types` | `("comment_mentioned",)` | `("comment_added",)` |
> | Emitted on | create (everyone mentioned) and edit (only the people the edit **newly** adds) | create only — an edit never re-notifies watchers |
>
> **The event's entity is the comment, not the work order** (`entity_type = "comment"`,
> `entity_id` = the comment id, `work_order_id` = the work order). The ~5-minute delivery dedup is
> keyed on `(event_key, related_type, related_id, user_id, channel)` with `related_*` taken from
> the event's entity, so a work-order entity would silently drop a second comment (or a second
> mention) on the same work order inside that window. `work_order_id` makes the link
> `/work-orders/{id}` — the first row of [What each event links to](#what-each-event-links-to).
>
> **Best-effort, in one savepoint.** `_emit_comment_events` emits through `emit_best_effort` inside
> `begin_nested()`: any failure, the event INSERT's flush included, rolls back only the savepoint,
> so a failed notification never fails the comment. The outbox enqueues at the request's outermost
> commit only (see *Savepoints are not commits*), so a rolled-back comment notifies nobody.
>
> **No comment text.** The payload carries ids (`comment_id`, `record_type`, `record_id`,
> `mentioned_user_ids`) and two strings — `work_order_number`, which titles the row ("You were
> mentioned: WO-1042"), and `comment_author`, the author's name snapshotted at write time, which
> becomes the body's `By:` detail line — and never the body. See the 2026-11-16 entry under
> [§11.1](#email-content-rule-plan-111--relaxed-2026-07-29). Both event types are catalog source
> types, so `POST /operational-events/` refuses them **400** like every other server-recorded event:
> no client can forge a mention.
>
> **Neither is under Admin Settings → Email Recipients** — see
> [Admin email recipients](#admin-email-recipients).
>
> **Comments on a part change-log entry (Unit Change Log PR 5c).** `part_change_entry` is the second
> commentable type (office only: `/comments` is outside the kiosk fence). Its events carry **no
> `work_order_id`** and the identifier `change_entry_label` ("You were mentioned: CL-0012") plus
> `part_id` / `entry_id`; the link is the entry on its part (see
> [What each event links to](#what-each-event-links-to)).

> **`change_log.*` — the part change log (Unit Change Log PR 5c, 2026-12-11).** Emitted by
> `part_change_service` through `services/part_change_notifications.py`, inside the verb's own
> transaction: after the entry and its immutable `part_change_events` row are flushed, **before** the
> required audit row, best-effort in one savepoint (a failed notification never fails the write; the
> outbox enqueues at the outermost commit). A `request_key` replay, an edit, mark-implemented,
> withdraw, supersede and the workbook import emit nothing.
>
> | Field | `change_log.suggestion_created` | `change_log.response_posted` | `change_log.needs_verification` | `change_log.verified` |
> |-------|------|------|------|------|
> | `label` | Change suggestion raised | Response to your change suggestion | Change verification needed | Change verified |
> | `category` / `severity` | Engineering / warning | Engineering / info | Engineering / warning | Engineering / info |
> | `default_channels` | `in_app` + `email` | `in_app` only (owner ruling Q9: the bell) | `in_app` only | `in_app` only |
> | `sms_eligible` / `recurring` | `false` / `false` | `false` / `false` | `false` / `false` | `false` / `false` |
> | Emitted on | a floor suggestion created — the kiosk door or `POST /part-change-log` | a response (`/respond`), with or without a decision | an engineering change recorded (`POST /part-change-log`, the BOM-row verb) | a verification (`/verify`) |
> | `source_event_types` | `("part_change_suggestion_created",)` | `("part_change_responded",)` | `("part_change_recorded",)` | `("part_change_verified",)` |
> | Recipients | `roles=(ADMIN, MANAGER)` **plus** resolver `resolve_engineering_grant_holders`: active users of the company holding the Engineering grant (`users.engineering_authorized`, read at dispatch). **No Supervisors** (owner ruling Q5, 2026-12-10) | `roles=()`; resolver `resolve_change_suggestion_author`: the suggestion's author only, in the bell by default (owner ruling Q9 — no email unless the author opts in on their own notification preferences) | `roles=()`; resolver `resolve_change_verifiers`: active **Supervisors and Quality** **minus** the change's author **minus** everyone who wrote a `recorded` or `edited` event on it (the verify verb's independence rule, in SQL); nobody once the entry is no longer `recorded` | `roles=()`; resolver `resolve_change_verified_recipients`: the change's author plus the authors of the floor suggestions it implemented |
>
> **Why three of them carry `roles=()`.** The dispatcher unions `roles` with the resolver and drops
> only the actor, so a resolver can add recipients but never remove them: an audience that must leave
> out the author or an editor has to come from the resolver alone. The same three are in
> `EMAIL_RECIPIENT_EXCLUDED_EVENTS`, so an admin-saved recipient list can neither hijack nor widen
> them (see [Admin email recipients](#admin-email-recipients)). `change_log.suggestion_created` is a
> role audience and stays configurable there.
>
> **The entity is the immutable event row** (`entity_type = "part_change_event"`, `entity_id` = the
> `part_change_events` id), never the entry, so the five-minute delivery dedup cannot swallow a second
> response on the same entry. `work_order_id` is the work order the entry was raised on (or, for
> `verified`, verified on), for that job's timeline; the link still goes to the entry, because the
> part-change branch of `_link_for_event` sits **above** the work-order fallback.
>
> **No text.** The payload is `entry_id`, `part_id`, `event_id`, `change_entry_label` ("CL-0007") and
> statuses (`status`, or `old_status` / `new_status` on a response that decided) — never the
> description, title, response, verification note or a part number, and nothing under `reason` (which
> the email detail line would send). Since Unit Change Log PR 13, `change_log.verified` also fires
> when a `needs_reconfirmation` change is verified on an old-revision job; that event carries
> `status: "needs_reconfirmation"` (the entry stays open), with no new catalog key and the same
> audience. The bell and email therefore read "Change verified: CL-n" with "Status:
> needs_reconfirmation" in the body; saying "re-confirmation pending" would need a new key (owner
> default Q9). `change_log.needs_verification` is unchanged: a carry emits nothing, and its audience
> stays empty once an entry is no longer `recorded`. See the 2026-12-11 entry under
> [§11.1](#email-content-rule-plan-111--relaxed-2026-07-29). All four are catalog source types, so
> `POST /operational-events/` refuses them **400**.

> **`floor_pin.lockout` — added with the floor PIN (migration `130`, 2026-11-19).** Wrong PINs
> against a badge locked its floor PIN for **24 hours or more**, so someone may be guessing it. Every
> PIN lock expires on its own (the tiers run 15 minutes, 2 hours, 24 hours, 48 hours, 96 hours,
> then 7 days per further 5 wrong PINs); this alert tells the people who can lift one early. See
> [API.md → Badge sign-on and the floor PIN](API.md#badge-sign-on-and-the-floor-pin-as9100d-852).
>
> | Field | Value |
> |-------|-------|
> | `event_key` | `floor_pin.lockout` |
> | `label` | Floor PIN locked out |
> | `category` / `severity` | **System** / **warning** |
> | `default_channels` | `in_app` only |
> | `mandatory_channel` | `in_app` — a security signal, so an Admin cannot mute it |
> | `sms_eligible` | `false` |
> | `recurring` | `true` — one unread row per locked user per Admin; a badge walked up the tiers (24 h → 48 h → …) does not stack a row per tier |
> | Recipients | `roles=(ADMIN,)`: the company's active Admins |
> | `source_event_types` | `("floor_pin_lockout",)` — outbox-driven |
>
> **What emits it.** The badge sign-on step (`app/api/endpoints/auth.py::_notify_long_floor_pin_lock`)
> on `POST /auth/employee-login` and the crew-station badge mint, when a wrong PIN starts a lock of 24
> hours or more. The event is `entity_type = "user"`, `entity_id` = the locked user, with payload
> `user_id`, `tier` and `lock_hours` only (never a PIN, never a badge number). None of those keys is
> in `_IDENTIFIER_KEYS` or `_DETAIL_KEYS`, so the row reads "Floor PIN locked out" with the catalog
> description as its body and names nobody; the Users page shows who. It is emitted best-effort inside
> a savepoint and commits with the failure audit row, so it never changes the sign-on answer. Like
> every catalog source type it is refused **400** by `POST /operational-events/`, so no client can
> forge one.
>
> **Link:** the record-less `/users`, which for Admins and Managers lists every currently locked
> floor PIN above the table, each with its end time and the **Unlock** that lifts it early.

**Direct-dispatch** (crons / MRP / scheduling call `dispatch_direct`):
`calibration.due`, `calibration.overdue`, `wo.late`, `stock.low`, `quote.expiring` (the recurring crons
in `notification_jobs.py`); `maintenance.due`, `maintenance.overdue` (`check_maintenance_due_job`, also
in `notification_jobs.py`, since 2026-11-20); `mrp.completed`, `mrp.review_needed` (`mrp_jobs.py`),
`mrp.expedite_required` (`mrp_auto_service.py`), `capacity.overload` (`scheduling_jobs.py`);
`labor.clocks_open_after_shift`, `labor_ai.daily_summary`, `labor_ai.paused` (`labor_ai_jobs.py`, since
2026-12-05 — see [Labor AI alerts](#labor-ai-alerts)).

> **`maintenance.due` / `maintenance.overdue` — wired 2026-11-20 (owner decisions).** Both are sent by
> the daily worker cron `check_maintenance_due_job` (`check_maintenance_due_task` in
> `jobs/notification_jobs.py`), never from an operational event, so `source_event_types` stays empty.
> It runs at 06:15 shop time (America/Chicago, pinned in code by `WorkerSettings.timezone` since
> 2026-11-23, so `TZ` does not move it; it ran at 12:15 UTC before). Each active company is judged on its own
> calendar day whatever the hour, and what is due or overdue comes from
> `services/maintenance_due_service.py`, the one rule for these alerts and the Maintenance dashboard's
> tiles (`GET /maintenance/work-orders/overdue` and `auto_evidence_service` keep their own).
>
> | | `maintenance.due` | `maintenance.overdue` |
> |---|---|---|
> | Fires for | Each uncovered active PM schedule and each unstarted (`scheduled` / `overdue`) maintenance work order due today through 7 days ahead (T-7) | Each uncovered active PM schedule and each unstarted maintenance work order past its due date. "Uncovered": no `scheduled` / `overdue` / `in_progress` work order on the schedule; a PM whose work order is on hold counts |
> | Cadence | **Once per cycle.** Not `recurring`. A cycle starts when the item comes within 7 days of its due date and restarts whenever the record changes (`updated_at`): a completion rolling a schedule forward, or any edit, so a moved due date is re-announced with the new date (an unrelated edit re-announces too; accepted). The job looks for an existing `maintenance.due` in-app row or email / SMS log row for the item since the later of the company-local start of the window and the record's last change, so a missed day is caught up on the next run. A work order opened from a schedule already announced this cycle is not announced again | **`recurring`**: one unread in-app row per user per item; after it is read, the next daily run alerts again while the item is still overdue |
> | Recipients | The company's active users with `department = 'Maintenance'` (exact string) plus its active Admins, each once. The catalog's `roles` changed from `SUPERVISOR` to `ADMIN` to match | Same |
> | Channels | **In-app only.** Neither entry has an email channel or is SMS-eligible, and `PUT /users/me/notification-preferences` accepts only `sms` and refuses non-SMS-eligible events, so no preference turns email or SMS on | Same |
> | Content | Title and body composed by the job: schedule name or work-order number and title, due date, day count, and the machine or asset code only when it belongs to the same company. No customer or part data | Same |
> | Link | `/maintenance?tab=schedules` (a schedule) or `/maintenance?tab=work_orders` (a work order) | Same |
>
> **Known limitation:** `recurring` suppression keys on the record (`related_type`, `related_id`), not
> the cycle, so a recipient who never read a schedule's overdue alert from one cycle gets no overdue
> alert for that schedule's next cycle until they read the old one.
>
> The cron fires only when the worker's `WORKER_CRON_JOBS` selects it. A production worker running an
> allowlist must add `check_maintenance_due_job` (see `docs/DEPLOYMENT.md` → PM due and overdue
> alerts).

> **Scheduled alerts reworked 2026-11-23 (plan alerts_health/2).** None of these crons is armed in
> production; `docs/WORKER_SERVICE.md` says, per job, whether it is safe to arm.
>
> - **`calibration.due` / `calibration.overdue`** (`check_calibrations_task`): judged on the company's
>   own day (`company_today`). A gauge in service past its date raises `calibration.overdue`
>   (critical, recurring per gauge); one due today through 7 days ahead raises `calibration.due`.
>   Recipients are the catalog audience — the Quality **role** OR the `Quality` department
>   (`notification_dispatch.catalog_audience`) — so a Quality-role user is reached whatever their
>   Department says. Channels: in-app + digest. Link `/calibration`.
> - **`stock.low`** (`check_low_stock_task`): one daily COUNT of low parts — parts, not stock rows —
>   from the one rule in `services/low_stock_service.py` (a live part with a reorder point above zero
>   whose company-owned on-hand, summed over its active rows, is at or below it; a part with no stock
>   row is 0 on hand). The same rule serves `GET /inventory/low-stock`, the inbox `low_stock` source
>   and the AI stock sensor, so all four agree. Customer- and supplier-owned rows never count
>   (`owned_property_service.COMPANY_OWNED_ITEM_CLAUSES`, migration `129`, AS9100D 8.5.3). The body
>   names no part: the count, how many are out of stock and how many are at or below safety stock.
>   **Default channels are now in-app + digest** (it was digest-only, so it reached no bell).
>   Recipients: the `Purchasing` and `Inventory` departments. Link `/warehouse?tab=inventory&filter=low_stock`.
> - **`wo.late`** (`check_late_work_orders_task`): one summary per Supervisor and Manager (plus anyone
>   an Admin selected under Email Recipients) per company day: the total, the ten most overdue work
>   order numbers with days late, and "And N more." No part numbers or customer names. Late means a
>   RELEASED / IN_PROGRESS / ON_HOLD work order past its promise date (`must_ship_by`, else
>   `due_date`) against `company_today` — one predicate,
>   `work_order_browse_service.late_work_order_clause`, which also backs the Work Orders list's
>   `scope=late`, the page the summary links to (`/work-orders?scope=late&cots=1`), so the count and
>   the list agree. The per-job dispatch is gone. A second run the same day sends nothing.
> - **The daily digest** (`send_daily_digest_task`) mails every active user with queued items and a
>   deliverable address, unless their saved preference turned the digest off; it used to reach only
>   people who had once saved a preference row.
> - **MRP**: the 06:00 cron is review-only (`run_mrp_review_job`); `mrp.review_needed` is dispatched
>   even when the company has no active Manager, so an Admin-selected recipient list is still mailed.
>
> See [API.md → Customer- and supplier-owned property](API.md#customer--and-supplier-owned-property).

> **`material.allocation_shortage` — added with the material-consumption engine.** Not part of the
> original notification build; it is registered by the same change that introduced the tied-material
> consumption path, so no release exists in which the shortage fires with no catalog entry.
>
> | Field | Value |
> |-------|-------|
> | `event_key` | `material.allocation_shortage` |
> | `label` | Tied material shortage |
> | `category` | **Purchasing** |
> | `severity` | **warning** |
> | `default_channels` | `in_app` + `email` |
> | `mandatory_channel` | none |
> | `sms_eligible` | `false` |
> | `recurring` | `false` |
> | Recipients | departments **Purchasing** + **Inventory** (no role spec) |
> | `source_event_types` | `("material_allocation_shortage",)` — outbox-driven |
>
> **What emits it.** `services/material_consumption_service.py::_record_allocation_shortage`, at the
> moment a work order's completion consumes material tied to it (a
> `work_order_material_allocations` row) and the source lot cannot cover the demand. The lot is driven
> negative, a tamper-evident `ALLOCATION_SHORTAGE` `audit_log` row is written (that row, not the
> notification, is the compliance record), and the event is emitted **best-effort** — a signal failure
> can never fail an in-flight completion. The shortage itself never blocks production.
>
> Deliberately **distinct from `stock.low`**, which is cron-driven off reorder points and `recurring`;
> this one fires at the moment of consumption and is not re-notify-suppressed, because each shortage
> is a discrete event on a specific work order. It is also distinct from the older
> **`backflush_shortage`** event — ~~which has **no catalog entry** and therefore still notifies
> nobody~~ **wired up in PR 4.4; see the next entry.**

> **`material.backflush_shortage` — added in PR 4.4 (material consumption, backflush lot policy).**
> **What this closed is a silent drop, not a missing feature.** `BACKFLUSH_SHORTAGE_EVENT_TYPE =
> "backflush_shortage"` has been **emitted since Batch 6** with **no catalog row**, and
> `SOURCE_EVENT_TYPE_TO_KEY` ignores uncataloged event types by design — so a BOM/routing backflush
> shortage was written to the tamper-evident audit chain and then notified to **nobody**, for four
> PRs. This entry is the whole wiring; **the emit site is unchanged**.
>
> | Field | Value |
> |-------|-------|
> | `event_key` | `material.backflush_shortage` |
> | `label` | Backflush material shortage |
> | `category` | **Purchasing** |
> | `severity` | **warning** |
> | `default_channels` | `in_app` + `email` |
> | `mandatory_channel` | none |
> | `sms_eligible` | `false` |
> | `recurring` | `false` |
> | Recipients | departments **Purchasing** + **Inventory** (no role spec) |
> | `source_event_types` | `("backflush_shortage",)` — outbox-driven |
>
> Placed immediately after `material.allocation_shortage` and mirroring it exactly. **Two keys rather
> than one, deliberately:** same moment (consumption), different engine — that one fires from the
> operation-scoped tie engine (`material_consumption_service`), this one from the work-order
> completion backflush (`completion_inventory_service`). Distinct keys let an operator tell a
> tied-material shortage from a BOM shortage at a glance, and let the settings matrix gate them
> independently. The audit action strings (`ALLOCATION_SHORTAGE` / `BACKFLUSH_SHORTAGE`) were already
> split for the same reason.
>
> **What emits it.** `services/completion_inventory_service.py::_record_backflush_shortage`, when a
> completing work order's component demand cannot be covered by stock. The lot is driven negative, a
> tamper-evident `BACKFLUSH_SHORTAGE` `audit_log` row is written — **that row, not the notification,
> is the compliance record** — and the event is emitted **best-effort**, so a signal failure can never
> fail an in-flight completion. The shortage never blocks production.
>
> **Two PR 4.4 changes affect what the payload means.** (1) The shortfall is now computed against the
> lots the draw **actually walked**, closing a defect where a multi-lot component could be driven
> deeply negative with **no** shortage row and **no** event at all — so this key firing *more* often
> than the old code would have is the fix working, not a regression. (2) The audit row now discloses
> **why the rest of the stock was not drawn**: on an unpinned draw, the segregated stock the predicate
> passed over (`held_quantity_skipped` / `held_lot_numbers`), so a shortage is never reported bare
> against material physically on the rack; on a **pinned** draw, the pin itself (`pinned_lot`), because
> there the pin — not any lot's status — is the constraint. The two clauses are mutually exclusive.
> Neither reaches the notification body (see the CUI rule below): the body is machine-composed from the
> catalog label plus one allowlisted identifier, so lot numbers never leave the audit row and the event
> payload.
>
> **Dormant in practice, and say so.** The BOM/routing half of that leg is gated on
> `Part.backflush_components`, which through PR 4.4 had **no writer anywhere in `app/`** — so this key
> could only fire from the **work-order-scoped material tie** half of the same leg. **PR 4.5 exposed the
> flag** (settable on `PUT /parts/{id}` / `PUT /materials/{id}` behind a 409 readiness gate, still
> default-off), so the BOM/routing half is now **reachable but unexercised**: no production part has
> opted in, and this key still has not fired from that half. See
> `docs/MATERIAL_CONSUMPTION_PLAN.md` → "Exposing the flag (PR 4.5)".

> **`material.allocation_consumption_failed` and `material.backflush_failed` — added in PR 4.4, and
> they exist because the SHORTAGE keys above would otherwise have been unreachable on some
> deployments.** These are the **degraded siblings** of the two shortage keys: same engines, same
> moment, but the draw **raised and was rolled back to its savepoint**, so *nothing moved at all*.
>
> | Field | `material.allocation_consumption_failed` | `material.backflush_failed` |
> |-------|------------------------------------------|------------------------------|
> | `label` | Tied material consumption failed | Backflush consumption failed |
> | `category` | **Purchasing** | **Purchasing** |
> | `severity` | **warning** | **warning** |
> | `default_channels` | `in_app` + `email` | `in_app` + `email` |
> | `sms_eligible` / `recurring` | `false` / `false` | `false` / `false` |
> | Recipients | departments **Purchasing** + **Inventory** | same |
> | `source_event_types` | `("material_allocation_consumption_failed",)` | `("backflush_component_failed",)` |
> | Emitted by | `material_consumption_service::_record_consumption_failed` | `completion_inventory_service::_record_backflush_component_failed` |
> | Audit twin | `ALLOCATION_CONSUMPTION_FAILED` (`success=false`) | `BACKFLUSH_COMPONENT_FAILED` (`success=false`) |
>
> **Why they are not optional tidying.** The audit rows alone made the degraded path strictly
> **quieter** than the lesser condition it degrades from — a shortage still moves stock and still
> notifies, while "the draw rolled back, so stock was never depleted" reached nobody. That is the worse
> material-trail gap, and it is not a corner case: on a database where
> `chk_inventory_items_quantity_non_negative` is live, **every** shortage arrives here instead, so
> `material.backflush_shortage` — PR 4.4's headline signal — would be exactly the key that never fires.
> (That CHECK is **not** live on any `create_all → stamp → upgrade` database, prod included: the
> 2026-07-31 prod `pg_constraint` audit found it absent, and migration `080_restore_stamped_over_con`
> deliberately does not restore it — see `docs/DEVELOPMENT.md` → Database Migrations. These two keys
> still earn their place: they also carry FK / NOT NULL / lock-conflict rollbacks, which no
> constraint decision removes.)
> Kept **separately keyed** from the shortage pair so an operator can tell "stock went negative" from
> "stock never moved" without opening the audit log, and so the settings matrix can gate them
> independently. Both emit **best-effort** on the post-rollback outer transaction, so a signal failure
> can never fail an in-flight completion, and the `audit_log` row — not the notification — remains the
> compliance record.

> **`material.backflush_demand_refused` — added in PR 4.5, the third member of that family.** Same
> category / severity / channels / recipients as the two above (Purchasing, warning, `in_app` + `email`,
> departments Purchasing + Inventory; `sms_eligible` and `recurring` both `false`).
> `source_event_types = ("backflush_demand_refused",)`, emitted by
> `completion_inventory_service::_emit_demand_refused_event`, audit twin `BACKFLUSH_DEMAND_REFUSED`.
>
> Where the other two mean "the draw was attempted and went wrong", this one means **the system judged
> the DEMAND itself untrustworthy and declined to issue it** — a BOM line with quantity 0, a
> unit-of-measure mismatch, a deleted component, a cycle, a routing/BOM disagreement. It is the **least
> self-correcting** of the three: the refusal fires at completion on a part that is *already* armed and
> nothing disarms it, so absent a notification the same component silently under-issues on every
> subsequent job while the BOM line the diagnostic names stays broken. Emitted **once per refused
> scope** (the first diagnostic naming a component, or the first structural blocker), not once per
> diagnostic — one component violating two rules is one notification — under its own `begin_nested()`
> savepoint, because this path is reachable from a reconcile-on-read GET that must never 500.

**Direct bridge**: `visitor.check_in` — the visitor sign-in host notification. Sign-in is a sync
request path, so `visitor_log_service._notify_host_best_effort` hands off to
`dispatch_notification_direct_job`. The host gets an **in-app row + an email** (the old raw
host-email is dropped — no double-email).

**The notification now names the visitor (changed 2026-07-29).** Title and body read
`Jane Smith checked in (Acme Corp) and named you as their host.`, and the email renders the
`visitor_check_in` template — which had existed with **no caller** until this change — with
`visitor_name`, `visitor_company`, `purpose` (plus the purpose note when present), `signed_in_at`
and `station_label`. The rule it replaces omitted the name as CUI, which left the host with an alert
they had to log in to act on; the basis for the change is the
[boundary decision of record](#content-rules-compliance). Every field is read off the `VisitorLog`
row already in scope (no extra query), the context carries **JSON-safe primitives only** (it rides
ARQ/Redis, so no ORM row and no raw `datetime` — `signed_in_at` is pre-formatted to Central because
an email has no client-side localizer), and `redact_event_payload` does **not** apply on this path:
direct dispatch has no stored event payload. (Its catalog entry has `source_event_types=()` because
it is driven by the direct bridge, not the outbox tee.)

**Dormant in PR 1** — catalog rows with `source_event_types=()` that are not yet wired:

- **`quality.hold` — intentionally dormant.** The only quality-hold path
  (`process_sheet_service.create_quality_hold`) already, in one transaction, emits **both**
  `ncr_created` (→ `ncr.created`, mandatory in-app to Quality) **and** `work_order_blocker_created`
  (→ `wo.blocker_created`, mandatory in-app to supervisors/managers). Every recipient a
  `quality.hold` notification would target is therefore already covered mandatorily by an event
  fired from the same action, so wiring it would double-notify. Revisit only if a quality-hold path
  appears that does **not** also raise an NCR + blocker.
- **PR 6 instrumentation** (the emitting domain isn't wired yet): `wo.deleted`, `scrap.recorded`,
  `ncr.voided`, `cert.expiring`, `cert.expired`, `complaint.received`, `complaint.status_changed`,
  `rma.approved`, `rma.received`, `po.deleted`, `vendor.deactivated`, `quote.sent`, `quote.accepted`,
  `shipment.delivery_exception`, `eco.submitted/approved/rejected/implemented`, `account.locked`,
  `import.completed`, `import.failed`. (`maintenance.due` and `maintenance.overdue` left this list on
  2026-11-20; they are direct-dispatched, above.)
- **PR 5 comments** (`comment.mention`, `comment.added`) were dormant here until **2026-11-16**;
  they are now wired for work orders — see the outbox-driven list above.

---

## Channels

`_fan_out` resolves each recipient's enabled channels (catalog defaults unless the user has an
explicit saved preference row; the `mandatory_channel` is always forced on) and dispatches per
channel. A per-recipient/per-channel **Redis dedup window** (~5 min, keyed
`(event_key, related_type, related_id, user_id, channel)`) guards retry re-enqueue, the
enqueue-vs-sweeper race, and multiple emits in one flow; it is best-effort (if Redis is down, dedup
is skipped — the `notified_at` marker still bounds duplicates).

- **In-app** — one `Notification` row (`company_id` stamped from the event). This is the canonical
  bell/popover/`/notifications` inbox state, distinct from `NotificationLog` (the per-channel
  delivery-attempt log). Indexed on `(user_id, is_read)`.
- **Email** — enqueues `send_email_job` and writes a `NotificationLog` row (`channel="email"`,
  linked to the in-app row via `notification_id` when one exists) — **unless the recipient's address
  is an undeliverable placeholder**, see the two rules directly below. Fixes shipped in PR 1:
  - **Retry layering** (`EmailService.send_email`): an unconfigured SMTP logs a skip and returns
    without raising (so dev doesn't spam ARQ retries), but a **real transport failure now propagates**
    so the job retries and records the terminal outcome (previously swallowed).
  - **`Settings`-driven SMTP**: reads `settings.SMTP_*` instead of dead `os.getenv`.
  - **8 new templates** (`calibration_due`, `low_stock`, `quote_expiring`, `wo_completed`,
    `scheduling_conflicts`, `mrp_complete`, `mrp_review_needed`, `expedite_required`) that used to
    drop silently, plus a generic `notification.html` used by the outbox email path.
    **Caveat — three of the template files still have no caller**: `wo_completed` (listed above),
    `wo_released` and `ncr_created` are never named by a `template=` argument anywhere, so adding
    the file did not by itself make anything send. `visitor_check_in` was in that same state until
    2026-07-29, when the host check-in path started rendering it (see [Direct
    bridge](#what-actually-fires-in-pr-1)). Wire a caller or drop the file; don't assume a template
    that exists is reachable.
  - **Deep links**: `base.html` renders an "Open in Werco" button + a "Manage notifications" footer
    built from `FRONTEND_BASE_URL` (see [ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md#email-smtp)).
    Empty `FRONTEND_BASE_URL` → the absolute link **and** footer are both omitted. (True of the
    *button* only since 2026-08-07: `_enqueue_email` used to set `notification_link`
    unconditionally, so an empty base URL emitted `<a href="/quality?tab=ncr">` — a relative href
    inside an email, unresolvable in every mail client. `base.html` had always guarded the footer
    this way; the button now matches.) Every path that goes in that button comes from the link
    registry — see [Deep links must resolve](#deep-links-must-resolve).
  - **Undeliverable placeholder addresses are never sent to — and never recorded as sent.** A
    badge-only account's address is a placeholder this system minted itself
    (`emp-<badge>@users.werco.com`), and legacy imports carry `@werco.local`; both are syntactically
    valid and non-empty, so every truthiness check passes and the mail used to be handed to
    `send_email_job` for a mailbox that does not exist. `user_identity.is_synthetic_email` now gates
    the leg (exact match on the domain after the **final** `@`, case-insensitive — never a substring
    test, so `bob@users.werco.com.example.org` stays deliverable; plus, since 2026-12-02, the one
    whole-address shape `employee-<4 digits>@werco.com` the old Admin Settings Employees tab
    invented — every other `@werco.com` address stays deliverable). Nothing is enqueued, and the
    `NotificationLog` row is **still written**, with `sent=False` and the cause in `error`. **Two
    undeliverable shapes exist and they record two different sentences** — a row claiming a
    placeholder was minted would send an operator hunting a badge-only account that does not exist,
    and `NotificationLog.error` is no more correctable after the fact than an audit row:

    | Recipient address | `error` |
    |------|------|
    | a minted placeholder (`@users.werco.com`, or a legacy `@werco.local` import) | *"No deliverable address: placeholder minted for a badge-only or legacy imported account. Nothing was sent. Add a real email address to this user to receive these."* |
    | empty or whitespace-only | *"No deliverable address: this account has no email address on file. Nothing was sent. Add a real email address to this user to receive these."* |

    Writing the row rather than skipping it is the point: `notification_logs` is what an auditor reconstructs "who
    was notified of NCR-1234, and when" from, and a false `sent=True` is evidence that a control
    operated when it did not — it *ends* that reconstruction ("they were told") instead of leaving a
    gap somebody can chase. The empty-address case is judged in the same place rather than by a
    truthiness gate further down the leg — the old `user.email` gate meant the **loudest**
    undeliverable case, no address at all, fell out of the leg and wrote no row. The dedup reservation
    is taken either way, so a retried fan-out cannot write a second row. Both `error` texts are fixed,
    system-composed sentences carrying **no** event payload, so the
    [email content rule](#email-content-rule-plan-111--relaxed-2026-07-29) is untouched.
    **This is a deliberate behavior change for pre-existing rows**: `auth._ensure_valid_auth_email`
    only rewrites `@werco.local` on that user's *first successful login*, so legacy rows that have
    never logged in stop being logged as delivered too. Nothing was ever delivered to them — the
    previous silence was the defect.
  - **A mandatory EMAIL channel falls back to in-app when the address is undeliverable.** §8.9's
    "can never be fully muted" guarantee is enforced by forcing `entry.mandatory_channel` on
    regardless of preferences — which guarantees nothing for a recipient with no deliverable address.
    `in_app` is therefore forced on as well whenever the mandatory channel is `email` **and** the
    recipient has no deliverable address (a minted placeholder, or an empty/whitespace-only value).
    **`account.locked` is the only catalog entry this affects** — it is the one EMAIL-mandatory
    entry; the IN_APP-mandatory entries (`wo.blocker_created`,
    `ncr.created`, `quality.hold`, `inspection.failed`, `comment.mention`) already land in the inbox
    and are untouched. `email` is **not** removed from the channel set: the leg must still write its
    `sent=False` row, which is the record that this recipient's address is the problem.

    **Where the rule lives.** It is inside `channels_from_pref` — the *shared* channel resolver, not
    the fan-out — behind an explicit `email_deliverable` argument
    (`notification_dispatch.email_deliverable_for_user(user)` computes it). That placement is the
    point: `channels_from_pref` is also what the self-service settings API renders from, so any
    caller that has the recipient in hand resolves the *same* implementation the dispatcher acts on
    rather than a copy that agreed on the day it was written. The argument **defaults to `True`**
    (today's behavior) so a caller with no user in hand resolves exactly as before instead of
    silently widening a channel set.

    **The settings API passes it, so the screen and the sender agree.**
    `GET /users/me/notification-preferences` (`api/endpoints/users.py::_effective_preferences`)
    takes the user as a **required** parameter and threads
    `email_deliverable_for_user(current_user)` into `channels_from_pref`, so the rendered matrix
    resolves for **this** recipient rather than for a hypothetical one with a working mailbox. Left
    at the `True` default it did diverge: a badge-only user who muted `account.locked` was shown
    `['email']` while the dispatcher resolved `['email', 'in_app']` and filed an in-app row — the
    screen contradicting the sender for the recipient least able to notice. One resolver plus a
    required parameter is what closes it; a defaulted parameter here is how the two halves drifted
    in the first place. [docs/API.md](API.md#user-self-service-my-settings) states the same
    guarantee on the endpoint.
- **Digest** — a `DigestQueue` row, mailed by the daily digest cron (8:00). Since 2026-11-23
  `send_daily_digest_task` applies the same deliverability gate (`email_deliverable_for_user`)
  before mailing, so a badge-only placeholder address is skipped, and it records each digest as an
  `email.daily_digest` `NotificationLog` claim before sending.
- **SMS** — live over Twilio as of PR 4. The leg fires only when **all** of the following hold:
  the catalog entry is `sms_eligible`, the user has explicitly enabled `sms` for that event
  (no catalog entry ships `sms` in its defaults, so this is always an opt-in), recurring
  suppression is clear, and the user has a `phone` on file. It writes a `NotificationLog` row and
  enqueues `send_sms_job`; the `allow_sms_egress` kill switch is then re-checked fail-closed inside
  `sms_service` before anything leaves the boundary. Full detail in
  [SMS channel](#sms-channel-twilio).

### Deep links must resolve

A notification's `link` is a **relative SPA path**, rendered two ways: in-app as a
`<Link to={item.link}>` in the bell popover / `/notifications` inbox, and in email as
`FRONTEND_BASE_URL + link` in the "Open in Werco" button. If the path doesn't match a route
declared in `frontend/src/App.tsx`, React Router falls through to its catch-all `NotFound` —
which is mounted with **no `Layout` and no `PrivateRoute`**, so the sidebar, the top bar and the
bell itself all disappear. To the user that doesn't read as "bad link", it reads as *"the app
broke"*. That is why this got escalated: four of the five shapes `_link_for_event` emitted pointed
at routes that had never existed, and two more lived in `dispatch_direct` callers (fixed
2026-08-07).

**The registry.** Every value written to `notifications.link` comes from
`app/services/notification_links.py` — a pure module of path templates plus five `.format()`
builders, importing nothing from the app — and never from an inline f-string at a call site. `backend/tests/test_notification_link_routes.py`
enforces both halves: it **parses `frontend/src/App.tsx`** and asserts every emittable template
resolves to a declared, non-catch-all route, and it greps `backend/app/**` for `link=f"/…"` /
`"link_path": f"/…"` and fails on a hit. The grep is what makes the resolution test *total* rather
than a sample of whatever someone remembered to register. App.tsx is parsed rather than mirrored
into a shared constant on purpose — App.tsx **is** the routing source of truth, and a duplicated
TS/Python constant would be a second source that drifts, which is exactly the failure being fixed.

**Two producers — the second is the one everyone forgets.**

| Producer | Where | How the link is chosen |
|---|---|---|
| `_link_for_event(event)` | `notification_dispatch.py` — the **outbox** path | Derived from the committed event: `work_order_id` first, then `entity_type` / `entity_id` / payload. Pure function, no DB re-query. |
| the `link=` kwarg on `dispatch_direct(...)` | crons (`jobs/notification_jobs.py`), MRP (`jobs/mrp_jobs.py`, `services/mrp_auto_service.py`), scheduling (`jobs/scheduling_jobs.py`), visitor check-in (`services/visitor_log_service.py`) | Passed by the caller. **Two of the six original 404s lived here** — `calibration.due` and `quote.expiring`, both wired daily crons. |

**Three rules** (stated verbatim in the module docstring):

1. A link value comes from a template in `notification_links.py`, never an inline f-string.
2. The destination must be able to **honour** it. A record-bearing link (one carrying an id)
   requires the landing page to resolve that id — ideally by a by-id fetch. A page that filters an
   already-loaded, windowed array can silently miss, which is **worse than a 404 because it looks
   like success**. If the page can't resolve by id, either fix the page or emit a link with no
   record id in it.
3. When there is no honest destination, emit **`None`**. A non-navigating inbox row is correct; a
   link into a page that cannot honour it is not.

**Purchase orders have a by-id detail route.** `receipt.created` and the other PO / receiving
events land on `/purchasing/{po_id}` (`pages/PurchaseOrderDetailPage.tsx`), which fetches the
PO and puts received lines on the page. Older inbox rows that still carry `/purchasing?po={id}`
are redirected there by `Purchasing.tsx`. Other records still land on a list page plus a param
that page already reads.

#### What each event links to

| Trigger | Emitted link | Honoured by |
|---|---|---|
| any outbox event with `event.work_order_id` set — checked first (after only the part change-log row below), wins over every other `entity_type` | `/work-orders/{id}` | `WorkOrderDetail` — a genuine by-id route. The model the others imitate. |
| `entity_type="po_receipt"` with `po_id` in the payload — `receipt.created` (**the reported bug**), `receipt.voided`, `receipt.corrected`, `receipt.inspection_cleared`, and now `inspection.failed` | `/purchasing/{po_id}` | `PurchaseOrderDetailPage` fetches `GET /purchasing/purchase-orders/{id}` and shows received lines. Older `/purchasing?po=` rows redirect here. |
| `entity_type="purchase_order"` — `po.sent` | `/purchasing/{entity_id}` | Same. Previously emitted nothing at all. |
| `entity_type="fai"`, no work order | `/quality?tab=fai&fai={id}` | `Quality.tsx` opens the report via `GET /quality/fai/{id}` — a real by-id fetch — then clears the `fai` param so closing the modal doesn't re-open it. |
| `entity_type="part_change_event"` — every `change_log.*` event — and `entity_type="comment"` whose payload `record_type` is `part_change_entry`; checked **before** the work-order row (Unit Change Log PR 5c) | `/parts/{part_id}?tab=changes&entry={entry_id}` (`links.part_change_entry`); `None` when either id is missing — never the work order | `PartDetail.tsx` opens the entry **by id** from `?entry=` on any tab (it fetches `GET /part-change-log/{id}`). `/parts` needs `parts:view`, which every role holds (rule 4). |
| `entity_type="ncr"`, no work order | `/quality?tab=ncr` — **record-less on purpose** | There is **no NCR detail view** in the app, so an id in the URL would be a promise the page can't keep. The tab is newest-first. |
| `entity_type="car"`, no work order | `/quality?tab=car` — record-less | Same: no CAR detail view. Previously `None`. |
| `entity_type="downtime_event"`, no work order (the normal case — downtime is reported against a work center) | `/downtime` — record-less | No per-event detail view. Previously `None`. |
| `entity_type="work_center"` — `dispatch.changed` (Dispatch v2), which deliberately carries no `work_order_id` | `/shop-floor/operations` — record-less | The shop-floor operations list, in dispatch order. Its recipients are operators clocked in at the machine; `/shop-floor` needs `work_orders:view`, which every role holds (rule 4). |
| `entity_type="user"` — `floor_pin.lockout` (migration `130`) | `/users` — record-less (`USERS_ADMIN`) | The Users page, which lists every currently locked floor PIN above the table with its end time and **Unlock**. Its only recipients are Admins, who all reach `/users`. |
| `calibration.due` — both the 7-day and 1-day cron windows | `/calibration` — record-less and **deliberately unfiltered** | `?filter=due` reads as more helpful and is provably empty: the cron selects `Equipment.status == ACTIVE`, while `GET /calibration/equipment?status=due` filters the **persisted** status column *before* `update_equipment_status` recomputes it — so the rows that trigger the notification are exactly the rows that filter excludes. The unfiltered list sorts by `next_calibration_date` ascending (due item first) and repairs the stale status for every row it returns. |
| `maintenance.due` / `maintenance.overdue` (`check_maintenance_due_job`, 2026-11-20) | `/maintenance?tab=schedules` for a PM schedule, `/maintenance?tab=work_orders` for a maintenance work order — record-less (`MAINTENANCE_SCHEDULES` / `MAINTENANCE_WORK_ORDERS`) | `Maintenance.tsx` follows `?tab=`, also when the page is already open (a notification clicked from the bell while on it). The Schedules list is ordered by next due date, so a due schedule sits near the top; the Work Orders list is ordered by scheduled date, so a due work order is among the open ones, not necessarily first. `/maintenance` needs `work_orders:view`, which every role holds, so every recipient (Maintenance department, Admins) can open it (rule 4). |
| `quote.expiring` (cron) | `/quotes?id={id}` | `Quotes.tsx` selects the quote with a `GET /quotes/{id}` fallback — needed because the list excludes `CONVERTED`/`EXPIRED`, i.e. exactly the quote you were warned about. |
| `mrp.completed` / `mrp.review_needed`, `capacity.overload`, `mrp.expedite_required`, `visitor.check_in` (all `dispatch_direct`) | `/mrp`, `/scheduling`, `/parts/{id}`, `/visitor-log` — **values unchanged** | Already resolved; moved into the registry so the guard test covers them and the no-inline-literal grep can be total. |
| `labor.clocks_open_after_shift` / `labor_ai.daily_summary` / `labor_ai.paused` (Labor AI crons, 2026-12-05) | `/labor-review?view=needs_you&status=open` for the open-clock digest (`LABOR_REVIEW_OPEN`), `/labor-review?view=needs_you` for the summary and the paused alert (`LABOR_REVIEW_NEEDS_YOU`) — record-less | The Labor Review page reads `view` and `status` from the URL. Its route needs `quality:inspect`, which the default role map grants to Admin / Manager / Supervisor / Quality, so every recipient (Supervisor, Manager, Admin) can open it (rule 4). |
| `wo.late` (the daily summary, 2026-11-23) | `/work-orders?scope=late&cots=1` (`links.WORK_ORDERS_LATE`) — record-less | The summary covers many work orders, so it lands on the list filtered by the summary's own predicate; `cots=1` keeps the list from hiding purchased / hardware jobs the summary counted. |
| `stock.low` (2026-11-23) | `/warehouse?tab=inventory&filter=low_stock` (`links.INVENTORY_LOW_STOCK`) — record-less | The Inventory tab's low-stock view, served by the same rule the alert counts. |
| `calibration.overdue` (2026-11-23) | `/calibration` — record-less, unfiltered, for the same reason as `calibration.due` | |
| everything else — any `entity_type` with no branch, plus every still-dormant catalog entry | **`None`** | The row renders as a non-navigating button. This is the correct default, not an omission. |

`entity_type="shipment"` was **removed**, not repointed: `shipments.work_order_id` is
`nullable=False`, so the `work_order_id` branch always won first and the old `/shipping/{id}`
branch was unreachable dead code that never served a 404. Don't restore it.

`inspection.failed` gained a link by adding `"po_id": receipt.po_line.purchase_order_id` to its
payload in `api/endpoints/receiving.py` — the one `po_receipt` payload that lacked it. Note the
attribute: `purchase_order_id` lives on `PurchaseOrderLine`, **not** on `POReceipt`, and because
the payload dict is a call *argument* a wrong attribute raises before `emit_best_effort`'s guard
and 500s the inspection endpoint (caught in review; pinned by
`tests/api/test_receiving_inspect_deep_link_payload.py`). That key is in **none**
of `_IDENTIFIER_KEYS` / `_DETAIL_KEYS` / `_SMS_DETAIL_KEYS`, so **no email or SMS body text
changed**; it is visible only to the link builder. That is the point — see
[Content rules](#content-rules-compliance).

`_fan_out` also drops any `link` that isn't a single-leading-slash relative path (logged at
`error`), guarding the `Notification` row and the `DigestQueue` copy alike. Not reachable today —
every value is a template over an integer PK — but `dispatch_direct(link=...)` is an open kwarg,
and react-router renders a value carrying a scheme or a leading `//` as a plain external
`<a href>` with the SPA click handler dropped.

#### Legacy shapes: a permanent compatibility guarantee

The broken shapes were **already written** to `notifications.link`, copied into
`DigestQueue.event_data["link"]`, and — worst — mailed as **absolute URLs** in delivered "Open in
Werco" buttons. Those emails are in mailboxes forever, and `frontend/vercel.json` rewrites every
path to `index.html`, so a cold click from a mail client is resolved client-side by React Router.
**A data migration cannot repair a delivered email; a redirect route can.** So the fix is routing,
not a backfill: no Alembic migration, no `UPDATE` over live `notifications` rows, and the third
store (`DigestQueue.event_data`) is covered for free.

`App.tsx` carries a `<Navigate replace>` route for each historical shape, wrapped in
`<PrivateRoute>` alongside the pre-existing `{/* Legacy redirects */}` block. No
`routeAccessRequirements` entries were needed — `getRouteAccessRequirement` matches by longest
prefix, so each inherits its parent's permission and every redirect target is equal-or-looser.

| Legacy shape (in prod rows and delivered mail) | Redirects to |
|---|---|
| `/purchasing/{id}` | the purchase-order detail page (this shape is now the live destination) |
| `/quality/ncr/{id}` | `/quality?tab=ncr` |
| `/quality/car/{id}` | `/quality?tab=car` |
| `/quality/fai/{id}` | `/quality?tab=fai&fai={id}` |
| `/calibration/{id}` | `/calibration` (unfiltered, for the same reason as the forward link — these legacy rows were written by that same cron) |
| `/quotes/{id}` | `/quotes?id={id}` |
| `/shipping/{id}` — belt-and-braces; **no row should carry it** (the branch was unreachable, see above) | `/warehouse?tab=shipping` |

The same seven are listed in `notification_links.LEGACY_LINK_SHAPES`, and the guard test asserts
each still resolves — **deleting one of these routes turns a backend test red**. They are not a
temporary shim; treat them as permanent.

Two details worth keeping. A non-numeric id degrades to the bare list page rather than being
interpolated into a query string (a path segment is attacker-influenceable text, and a raw `&`
would inject params into the redirect target). And an **unrecognised** shape still falls through to
`NotFound` on purpose — this is an allowlist of shapes we know were written, and guessing at a
destination is what produced the original bug. The protection against a *future* unknown shape is
the guard test, not a runtime fallback.

Optional read-only pre-flight against prod, to confirm no historical shape was missed:

```sql
SELECT link, count(*) FROM notifications
WHERE link ~ '^/(quality/(ncr|car|fai)|shipping|purchasing|calibration|quotes)/[0-9]+$'
GROUP BY 1 ORDER BY 2 DESC;
```

Anything outside the seven above needs a redirect route **and** a `LEGACY_LINK_SHAPES` entry.

#### Related, not covered here

`services/auto_evidence_service.py` emits 12 `module_link` values on the same pattern for the QMS
evidence view, rendered by `QMSStandards.tsx` as a raw `<a href>` — a full page reload into the
404, a **harder** failure than the bell. The new redirects incidentally repair four of them
(`ncr` / `car` / `fai` / `calibration`) and `/work-orders/{id}` was always fine; the remaining
seven — `/documents/{id}`, `/customer-complaints/{id}`, `/operator-certifications/{id}` (the route
is `/certifications`), `/spc/{id}`, `/maintenance/{id}`, `/engineering-changes/{id}`,
`/purchasing/vendors/{id}` — are still dead. Fixing them means routing that service through the
same registry, and it is deliberately out of scope of the notification fix.

---

## SMS channel (Twilio)

### Two default-off gates — SMS does nothing until both are on

Read this first when SMS "isn't working". Nothing is broken by default; **it is off by design, twice
over**:

1. **Per-company** — `Company.allow_sms_egress` (Boolean, non-null, **default OFF** for every
   tenant). Flipped only by an **ADMIN** via `PUT /companies/me/sms-egress` (UI: Admin Settings →
   SMS Privacy). Twilio sits outside the CUI boundary, so this is a kill switch in the same family
   as `allow_ai_egress` / `allow_carrier_egress` / `allow_print_egress`, and it is re-checked
   **fail-closed on every send** — turning it off also stops messages already queued in ARQ.
2. **Per-user** — an explicit opt-in **plus** a saved phone number. **No catalog entry ships `sms`
   in its `default_channels`**, so the SMS leg is unreachable until the user turns it on at
   `PUT /users/me/notification-preferences` (UI: My Settings), and a toggle without a phone on file
   is inert (`_fan_out` skips the leg when `user.phone` is empty).

On top of both: only events flagged **`sms_eligible`** in the catalog can ever send. Today that is
`wo.blocker_created`, `wo.blocker_escalated`, `ncr.created`, `inspection.failed`,
`downtime.started` — plus `quality.hold`, which is eligible but [deliberately
dormant](#what-actually-fires-in-pr-1). Enabling `sms` for a non-eligible event is refused with
**400**.

### How a message flows

```
dispatcher SMS leg (_dispatch_sms, notification_dispatch.py)
  1. build the body    → sms_content.build_sms_body(label, identifier)   (CUI-safe, see below)
  2. storm check       → reserve_sms_quota(user_id)      (Redis, 5/hour per user)
  3. write NotificationLog(channel="sms", sent=False, company_id from the EVENT)
       └─ over cap? record WHY on that row, arm the deferred collapse, STOP (no enqueue)
  4. flush (assign the log id), then enqueue send_sms_job(..., notification_log_id=<id>)
       with _defer_by = 2s  ── so the row is COMMITTED before a worker looks it up
                    │
  ARQ worker: send_sms_job → jobs/sms_jobs.send_sms_task
  5. re-resolve the recipient: User.id == user_id AND company_id AND is_active
  6. send_sms(db, company_id, to=user.phone, body)   → egress gate → Twilio
  7. UPDATE that same NotificationLog row: sent / error / provider_message_id / provider_status
```

Load-bearing details:

- **One attempt = one `NotificationLog` row, retries included.** The dispatcher creates the row
  (`sent=False`) and hands the job its id; `_record_delivery` **updates** that row rather than
  appending one per ARQ attempt. The lookup is tenant-scoped (`id` **and** `company_id`), so a job
  can never touch another tenant's log row. If the id is absent (the storm-collapse message), a
  fresh row is inserted.
- **The 2-second send deferral** (`_SMS_ENQUEUE_DEFER_SECONDS`) exists so the pre-created row is
  committed before a (possibly different) worker process reads it. Without it a fast pickup would
  miss the uncommitted row and insert a second one. Delivery is correct either way; the defer is
  what keeps the delivery log one-row-per-attempt.
- **The job takes `user_id`, never a phone number.** PII stays out of the Redis job payload, and the
  recipient is re-resolved **tenant-scoped + `is_active`** at send time — so a user deactivated
  between dispatch and delivery is not messaged (recorded as `recipient is inactive or has no phone
  number on file`).
- The `company_id` on every log row is stamped **from the triggering event**, never from the
  recipient.

### Storm control

`SMS_HOURLY_CAP_PER_USER = 5` messages per user per hour — a Redis counter over a fixed
`SMS_QUOTA_WINDOW_SECONDS = 3600` window that starts at the user's first SMS and expires with it.
SMS here is critical-events-only and opt-in, so this is a storm valve, not a quota.

- Messages **1–5** in the window send normally.
- **Over cap**, the individual message is suppressed — but *visibly*: the `NotificationLog` row is
  still written with `error = "suppressed: per-user SMS cap (5/hour) reached"`, so **"why didn't I
  get an SMS?" is answerable from the delivery log** rather than being a silent drop.
- The **first** overflow in a window arms **one deferred collapse message**
  (`send_sms_overflow_job`, deferred `SMS_COLLAPSE_DELAY_SECONDS = 120`s so the count reflects the
  whole burst): `Werco: 7 more alerts - check the app. Log in to view.` It carries **no identifiers
  at all**. The collapse **bypasses the per-user cap** — it *is* the cap's safety valve — but still
  passes through the egress gate like any other send.
- The collapse arms **at most once per quota window**, so the true per-user ceiling is
  **cap + 1 = 6 messages/hour**. The arm key's TTL is `SMS_QUOTA_WINDOW_SECONDS`, deliberately
  *longer* than the collapse delay and deliberately **not** cleared by `settle_sms_overflow`. (If
  the arm expired when the collapse fired — as it would if both used `SMS_COLLAPSE_DELAY_SECONDS` —
  the next suppressed alert would re-arm it, and a sustained storm would yield one collapse every
  two minutes, ~35/hour, defeating the cap in exactly the scenario it exists for.)
- The collapse job **reads** the overflow counter, sends, and only then **settles** it
  (`decrby`, not delete) — so a retried collapse never loses alerts, and messages suppressed while
  the collapse was in flight roll into the next one.

### Test-send budget

`POST /users/me/test-sms` is bounded **per identity**, not only per IP:
`SMS_TEST_HOURLY_CAP_PER_USER = 3` per hour over the same `SMS_QUOTA_WINDOW_SECONDS` window, via
`reserve_test_sms_quota`. The per-IP limiter in `main.py` keys on address alone, so one account can
multiply it by rotating egress IPs, and it is disabled outright wherever `RATE_LIMIT_ENABLED=false`
(the documented E2E config) — leaving carrier spend unbounded without this second control.

The budget is **separate** from `SMS_HOURLY_CAP_PER_USER`, so testing the button never eats into the
critical-alert allowance. The reservation is **tri-state**, and the two refusals are distinguished
on purpose:

| Outcome | HTTP | Why distinct |
|---|---|---|
| `TEST_QUOTA_ALLOWED` | 200 | — |
| `TEST_QUOTA_CAPPED` | **429** | The user really did hit 3/hour. |
| `TEST_QUOTA_UNAVAILABLE` | **503** | Redis is down. Refuse (see below), but do **not** claim a limit they never hit — they would keep retrying against a false explanation. |

### The two opposite failure postures (the subtlest thing here)

Two Redis/DB-dependent controls sit next to each other in this path and fail in **opposite**
directions. This is deliberate; do not "make them consistent".

| Control | Where | On failure | Why |
|---|---|---|---|
| **Egress gate** (`allow_sms_egress`) | `sms_service._sms_egress_allowed` | **FAILS CLOSED** — deny | It protects the **CUI boundary**. A control that cannot verify "allowed" must deny. Unknown tenant, missing company row, or a DB exception all return `False`, and `_sms_egress_allowed(db, None)` is `False` — **deliberately stricter than `llm_client._ai_egress_allowed`**, which tolerates the no-tenant edge. Every SMS caller has a tenant (the dispatcher stamps it from the event; the API path takes it from `get_current_company_id`), so a missing one is a bug, and a bug must not egress. |
| **Storm cap** (`reserve_sms_quota`) | `sms_service` | **FAILS OPEN** — send + `WARNING` | If Redis is down the counter cannot be read. SMS is critical-only, opt-in, and kill-switch-gated, so **an extra message beats dropping a critical alert** (an AS9100D awareness control). The per-recipient/channel dedup window (also fail-open) still applies, and the cap resumes the moment Redis returns. |
| **Test-send cap** (`reserve_test_sms_quota`) | `sms_service` | **FAILS CLOSED** — 503 | The mirror image of the storm cap directly above, and for the reason that distinguishes them: a test SMS is **not** a critical alert. Nobody is deprived of safety information by a button that says "try again shortly", whereas failing open restores the unbounded-spend hole this cap exists to close. Volume controls follow what they protect — the alert budget protects *awareness*, this one protects *spend*. |

### Twilio configuration

Credentials come **exclusively** from `Settings`/environment — nothing is hardcoded. See
[ENVIRONMENT_VARIABLES.md → SMS (Twilio)](ENVIRONMENT_VARIABLES.md#sms-twilio).

- **Auth mode 1 (preferred)** — `TWILIO_ACCOUNT_SID` + `TWILIO_API_KEY_SID` (an `SK…` key) +
  `TWILIO_API_KEY_SECRET`. Revocable per key without rotating the account credential; used whenever
  **both** API-key values are set.
- **Auth mode 2 (legacy fallback)** — `TWILIO_ACCOUNT_SID` + `TWILIO_AUTH_TOKEN`.
- **Sender resolution** — `TWILIO_MESSAGING_SERVICE_SID` wins over `TWILIO_FROM_NUMBER`.
- **Unconfigured is a soft skip, not a failure.** With no credentials (or no sender), `send_sms`
  logs and returns `SMSResult(status="skipped")` **without raising** — the same posture as the
  unconfigured-SMTP path, so a dev/test environment never spams ARQ retries. Credentials present but
  the `twilio` package missing is likewise a soft skip (`reason="library_missing"`), logged as an
  error because it is a deployment defect.
- The client is a lazily-built module-level singleton (`get_twilio_client`); `reset_twilio_client()`
  drops it for credential rotation or tests.
- New backend dependencies (`backend/requirements.txt`): `twilio` and `phonenumbers` (E.164
  parsing/validation). Both are pinned; rebuild the **worker** image too, or its SMS jobs soft-skip
  with `library_missing`.

### Error handling

| Outcome | Raised by `send_sms` | Job behavior |
|---|---|---|
| Egress disabled / unresolvable tenant | `SMSEgressDisabledError` | Terminal — record `SMS egress is disabled for this company`, no retry |
| Unparseable stored number | `InvalidPhoneNumberError` | Terminal — record `invalid phone number on file: …` |
| **Twilio 4xx other than 429** (bad number, opted-out recipient, unpermitted region) | `SMSPermanentError` (carries `status`/`code`) | **Terminal — recorded with `provider_status`, no retry burned** |
| **Twilio 5xx / 429 / network** | the original exception propagates | **Re-raised → ARQ retries** (the attempt is recorded first as `transport failure (will retry): …`) |
| Twilio unconfigured / SDK missing | — (returns `skipped`) | Recorded as `skipped: not_configured` / `skipped: library_missing` |

Phone numbers are never logged in full — `mask_phone()` renders them as `***1234`.

### Phone is field-minimized

`User.phone` serializes in **exactly one schema**: the local `UserResponse` in
`api/endpoints/users.py`, used only by the self-profile routes (`GET /users/me`, the
`/users/me/*` self-service routes) and the ADMIN/MANAGER user-management routes. General user
serialization goes through `app.schemas.user.UserResponse` (auth/token/platform browse) and the
per-domain `UserSummary`-style schemas — **none of which expose a phone number**, and neither does
the comment mention-search (`GET /users/mention-search` and the comment author / mention fields
return `{id, display_name}` only). Keep it that way when adding user-shaped responses.

---

## Content rules (compliance)

### Email content rule (plan §11.1) — **relaxed 2026-07-29**

> #### Boundary decision of record — 2026-07-29
>
> This section is the register the original rule named ("record that boundary decision here
> first"), so the decision is written here before the code that depends on it.
>
> **What changed.** CMMC Level 2 was deprioritized on 2026-07-28 (PR #163). The original rule
> was derived from a CUI-boundary analysis: email leaves for an external SMTP relay, therefore
> bodies carry no field detail. With no CUI programme, that rationale no longer governs.
>
> **Be precise about the basis.** We are **not** invoking the original escape hatch. That clause
> allowed rich templates when the relay sits *inside an assessed boundary* — there is no
> assessment, so that condition is not met and should not be claimed. The actual basis is
> weaker and worth stating plainly: this is now an ordinary business judgement that the
> operational value of a useful email outweighs the privacy cost of shop record detail sitting
> in employees' mailboxes and on the relay. **If CMMC is ever revived, this decision must be
> revisited — it is not an assessed control.**
>
> **What email bodies MAY now carry:** the record identifier and event label (as before), plus
> the operational detail already present in the event payload — quantities, statuses,
> transitions, day counts, and short reasons/notes — and, on the visitor check-in email, the
> visitor's name, company and purpose.
>
> **What they still may NOT carry:** anything `redact_event_payload` strips at emit time
> (credentials, tokens, `raw_text` / `document_text` / `drawing_text`, `cui`-named keys) — that
> filter is unchanged and remains the backstop. Enrichment also reads the **payload only**; the
> dispatcher does not re-query the database to resolve `part_id` into a part number, so part
> numbers and customer names remain absent. That is a scope and N+1 decision, not a security
> one — a future change may add them deliberately.

Outbox content is built from the event payload's identifier keys (WO/NCR/receipt/PO/FAI/CAR/
shipment/quote number, equipment/blocker id) + the catalog label, plus a composed detail line
from a curated payload allowlist (see `_DETAIL_KEYS` in `services/notification_dispatch.py`).
The `OperationalEvent` payload is itself redaction-filtered at emit time.

`CatalogEntry.description` is **not** the email body builder — it is also served to the
notification-preferences matrix by `GET /notifications/catalog`, so it stays a static string.
Body composition lives in `_content_for_event`.

**Receiving email detail (2026-09-11, owner requested).** New `purchase_order_received`
events snapshot the received part number, part name, unit of measure and lot alongside
the receipt quantity and PO number. `receipt_received.html` lists that received line,
with its quantity/unit, lot, PO reference and receipt status. Each receipt represents
one PO line, including when several receipts are posted as a delivery; the email does
not substitute the PO's cumulative quantity or list unreceived order lines. The worker
reads this explicit event snapshot without querying current part or inventory data.
Older events without the snapshot retain the generic email. This deliberately extends
the email content rule for receiving; SMS content, recipients and preferences are unchanged.

**Dispatch notices — `work_center_code` joins `_IDENTIFIER_KEYS` (2026-11-04, Dispatch v2).**
`dispatch.changed` (in-app only, `sms_eligible=False`, `recurring=True`) is titled with the
machine's code — "Dispatch order changed: BRAKE-1" — so `work_center_code` is appended as the
**last** `_IDENTIFIER_KEYS` entry. Appended last so no existing event's title can change (no
other emitted payload carries the key today). A work-center code is shop-internal equipment
identity, the same category as the `equipment_id` key already on the list. Deliberately **not**
added to `_DETAIL_KEYS` (or `_SMS_DETAIL_KEYS`): the notice payload's `next_up_before` /
`next_up_after`, `moved_up` and `actor_display`. Operation names embed component part numbers,
which this section keeps out of email, and an operator's name never goes on SMS. The body
stays the catalog's static description for a second reason too: recurring suppression keeps the
first unread row, so a "next up" line in it would go stale. That detail lives on the floor
banner, which reads the frozen payload through `schemas.dispatch.DispatchNotice`. The link is
the record-less `/shop-floor/operations` (`links.SHOP_FLOOR_OPERATIONS`), which every role can
open.

**2026-11-16 — comment and @mention notifications (owner decision 2026-11-16).** `comment.mention`
and `comment.added` carry **no comment text** — not in the title, the body, the email or the event
payload. They say who, where and where to click, nothing more: the comment itself stays in the app,
behind the work order's read access. The title is the catalog label plus the work-order number
("You were mentioned: WO-1042"; `work_order_number` is already an `_IDENTIFIER_KEYS` entry). The
body is the catalog's static description plus a detail line whose only new key is
**`comment_author`** (label **"By"**): the author's name, **snapshotted into the payload at write
time** (the dispatcher reads the payload and never re-queries the user). It is deliberately a new key rather than
`actor_display`, which this section keeps out of email (see the dispatch-notice entry above), so
admitting a comment's author admits nothing else that carries a person's name. It is appended
**last** to `_DETAIL_KEYS`, so no existing email changes (no other emitted payload carries it), and
it is **never** an `_SMS_DETAIL_KEYS` entry — neither event is SMS-eligible, and a person's name does
not go on a lock screen. The rest of the payload is ids only — `comment_id`, `record_type`,
`record_id`, `mentioned_user_ids` — plus those two strings, never the body.
`tests/services/test_notification_email_content.py` pins `comment_author` as mailable and the
comment body as not.

### Terse SMS body rule (plan §3.4 / §11.1) — **narrowly relaxed 2026-07-29**

Still a **standing rule**, not a per-call judgement — and deliberately relaxed **much less than
email**, for a reason that has nothing to do with CMMC:

> An SMS renders on a **locked phone screen**. Anyone who can see the phone can read it, without
> unlocking it and without authenticating to anything. That exposure is real whether or not a CUI
> programme exists, so descoping CMMC does not license putting shop detail on the wire here the
> way it does for a mailbox. Twilio also bills **per segment**, so body length is a cost input,
> not just a style choice.

A body may carry:

1. the record **identifier** (e.g. `WO-1042`, `NCR-2026-014`),
2. the catalog **event label** (e.g. "Work order blocked / on hold"),
3. **one short classifier** from a closed vocabulary (e.g. `machine down`, `material`) — new, and
4. the **"log in to view"** pointer.

```
Werco: {identifier} - {catalog label} ({detail}). Log in to view.
Werco: {identifier} - {catalog label}. Log in to view.     # no safe detail present
Werco: {catalog label}. Log in to view.                    # no safe identifier either
```

**Still never**: customer names, part numbers or descriptions, quantities, prices, operator names,
or **any operator-typed free text** — blocker notes, scrap reasons, defect descriptions, step
labels, and caller-composed titles all stay off SMS. The classifier comes from a fixed
`_SMS_DETAIL_KEYS` allowlist of enum-shaped payload fields and is sanitized by `safe_detail()`,
which refuses anything that does not look like a short closed-vocabulary token. The full detail
still lives behind the login.

`services/sms_content.py` is the **only** place an SMS body is built, and it enforces the rule
structurally:

- **It deliberately does not accept the caller-composed `title` / `body`.** Those are composed
  freely by crons and direct dispatchers and legitimately carry equipment names, quote numbers, and
  day counts. The body is assembled from the catalog `label` + a sanitized payload identifier only,
  so a future payload key carrying free text can never reach an SMS.
- **`safe_identifier()`** accepts only record-number shapes — must start alphanumeric, then only
  `A-Z a-z 0-9 . _ / # -` and spaces, ≤ 40 chars. Anything free-text-like is **dropped** and the
  body degrades to the label alone. The identifier itself comes from the fixed
  `_IDENTIFIER_KEYS` allowlist on the event payload (work-order / NCR / receipt / PO / FAI / CAR /
  shipment / quote number, equipment id, blocker id).
- **160-char cap** (`SMS_MAX_LENGTH`) = one GSM-7 segment, so a storm cannot silently multiply into
  per-segment billing. The **label truncates before the "log in" pointer is dropped** — every
  message keeps its pointer to the app.
- The storm-collapse body (`build_overflow_sms_body`) and the test-SMS body
  (`build_test_sms_body`) carry no identifiers at all, so they are CUI-safe by construction.

Everything in that module is pure and side-effect free, so the content rule is unit-testable and
auditable in isolation.

### Email deliverability checklist (SPF / DKIM / DMARC)

PR 1 makes email user-visible for the first time — 8 previously-dropped templates plus deep links
now actually send. Before enabling in production, verify DNS for the `SMTP_FROM` domain:

- [ ] **SPF** — a `TXT` record authorizing your SMTP relay's sending IPs (`v=spf1 include:... -all`).
- [ ] **DKIM** — the relay's DKIM public key published at its selector; signing enabled at the relay.
- [ ] **DMARC** — a `_dmarc` `TXT` policy (start `p=none` with `rua=` reporting, then tighten to
      `quarantine`/`reject`) aligned to the `SMTP_FROM` domain.
- [ ] Confirm `SMTP_FROM` / `SMTP_FROM_NAME` match the authenticated domain (no misaligned From).
- [ ] Send a test to a mailbox that reports auth results (e.g. Gmail "show original") and confirm
      SPF + DKIM + DMARC all pass.

---

**2026-12-11 — part change-log notifications (Unit Change Log PR 5c).** The four `change_log.*`
events carry **no operator- or engineer-typed text**: not the suggestion or change description, not
its title, not a response and not a verification note — the same rule as comment text. They are
titled by the entry label: `change_entry_label` ("Change verification needed: CL-0012") is appended
as the **last** `_IDENTIFIER_KEYS` entry, after `work_center_code`, so no existing title changes (no
other emitted payload carries it). A comment on a change-log entry is titled by the same key. The
body is the catalog description plus the existing status keys (`status`, `old_status` /
`new_status` → "From: open | To: approved"); nothing new joins `_DETAIL_KEYS`, and no payload uses
`reason`. Part numbers stay out (the dispatcher does not resolve `part_id`). None is SMS-eligible.

## Admin email recipients

Administrators can now select an exclusive audience per automated email in **Admin Settings → Email Recipients**.
Werco's work order completion and material receipt emails default to Ashley Werthen, Jon Werthen, and Jon Werthen Jr.
See [configuration, delivery behavior, and deployment notes](notification-email-recipients.md).

**Andon always notify (2026-12-22).** Every Andon raise and every Andon SLA escalation also notifies the always-notify list, in addition to `wo.blocker_created` / `wo.blocker_escalated` role recipients. The Werco default is Jon Werthen Jr., looked up as an active user with email `jmw@wercomfg.com`. The list is editable on Admin Settings → Email Recipients. A person already in the tier audience is not pinged twice. Labor AI alerts stay in-app only.

**The two comment events are excluded (2026-11-16).** `comment.mention` and `comment.added` are in
`notification_email_recipients.EMAIL_RECIPIENT_EXCLUDED_EVENTS`, so they are not in `EMAIL_EVENTS`:
they never appear on the Email Recipients screen, and `PUT /admin/settings/email-recipients/{event_key}`
refuses either key **400** ("This email type does not have configurable recipients."). Their
audience *is* the person a comment names or the people who chose to watch the work order, so a
company-wide list would break them both ways: a non-empty saved list would drop mention email for
every mentioned person not on it and email everyone on it for every mention anywhere, and an empty
list would switch mention email off company-wide. A row saved for `comment.mention` before the
exclusion (it was listed while the event was dormant) is ignored: `email_recipient_ids` returns
the automatic audience for any key not in `EMAIL_EVENTS`. `comment.added` has no email channel
today; it is listed so gaining one cannot re-admit it.

**Three change-log events are excluded too (2026-12-11, Unit Change Log PR 5c).**
`change_log.response_posted` and `change_log.verified` are addressed to an entry's author, and
`change_log.needs_verification` must **exclude** the change's author and editors — and, on a copy
carried to a same-as part (PR 10b, read through its re-confirmation chain), the source's author and
editors (independence) —
a saved list could re-admit either. `change_log.suggestion_created` (Admin, Manager and
Engineering-grant holders) is a role audience and remains configurable.

**Labor AI alerts are excluded (2026-12-22).** `labor.clocks_open_after_shift`,
`labor_ai.daily_summary` and `labor_ai.paused` are in-app only. They are not in `EMAIL_EVENTS`,
never appear on Email Recipients, the `PUT` refuses those keys **400**, and a list saved while
the summary and paused alert still emailed is ignored.

## Compliance invariants (checklist)

The dispatcher runs in the **worker** with no request-scoped tenancy protection, so these are hard
requirements (enforced in `notification_dispatch.py` / `notification_catalog.py`):

- [ ] **Tenant-scoped rows + RLS** — `notifications` is `TenantMixin` (non-null `company_id` + index)
      and has `ENABLE ROW LEVEL SECURITY` in migration 072 (deny-by-default, app-layer tenancy is the
      enforcement).
- [ ] **Every recipient source filtered by `event.company_id`** — roles, departments, and the
      entity-derived resolvers all query under the triggering event's company.
- [ ] **Every written row stamps `company_id` from the event** — `Notification`, `NotificationLog`,
      `DigestQueue` — never derived-from-nothing.
- [ ] **`get_notification_recipients` requires `company_id`** — the `=None` all-tenants default is
      gone; all callers pass it.
- [ ] **No preference auto-create** — prefs are resolved in memory; an absent row means catalog
      defaults. `_fan_out` never constructs a `NotificationPreference` (the old auto-create omitted
      `company_id` → `IntegrityError` on Postgres, defect §9.8).
- [ ] **Actor exclusion** — automatic audiences exclude the acting user (`event.user_id`). An explicit admin
      email selection includes the recipient's own actions; in-app and SMS keep actor exclusion.
- [ ] **`is_active` filter** — deactivated users are excluded from every recipient source.
- [ ] **Mark-read is NOT audited** — read state is UI state, not domain state (no `audit_log` write).
- [ ] **Mandatory channels forced on** — a `mandatory_channel` entry can't be fully muted (e.g.
      `ncr.created` / `inspection.failed` force in-app to Quality; `account.locked` forces email).
      Where that mandatory channel is `email` **and** the recipient's address is an undeliverable
      placeholder, `in_app` is forced on too, so the guarantee still lands somewhere the recipient
      can read (`account.locked` is the only entry this reaches). Both halves are resolved in the
      shared `channels_from_pref`, so this is one implementation rather than a fan-out-local branch
      — and both callers pass `email_deliverable`, the fan-out and the self-service settings API
      alike; see [Channels](#channels).
- [ ] **SMS egress default-off, fail-closed** — `Company.allow_sms_egress` is re-resolved before
      **every** Twilio call in `sms_service._sms_egress_allowed`; unknown tenant, missing company
      row, `company_id is None`, or any exception all **deny**. No phone number and no body leave
      the boundary on a denial.
- [ ] **SMS bodies built only by `sms_content.build_sms_body`** — catalog label + sanitized
      identifier + at most one vetted classifier, **never the caller-composed title/body** (that
      refusal is unchanged; see the terse-body rule above). The classifier clears **two independent
      fences**: `_SMS_DETAIL_KEYS` in `notification_dispatch` picks the eligible payload **field**
      (enum-valued keys only — no operator-typed field is listed), and `safe_detail()` in
      `sms_content` vets the **value** (single whitespace-free token, letters/`_`/`-` only, ≤ 24
      chars, ≤ 3 words). Neither alone is sufficient. Adding another SMS call site means routing it
      through that builder; adding a key to `_SMS_DETAIL_KEYS` means confirming that field can only
      ever hold an enum value.
- [ ] **SMS is doubly opt-in** — per-company kill switch **and** per-user opt-in + phone; only
      `sms_eligible` catalog events are offerable, and the API rejects enabling `sms` on a
      non-eligible event with **400**.
- [ ] **Phone changes are audited** — self-service `PUT /users/me/phone` and the admin user
      create/update paths write `audit_log` rows (a silently redirected alert channel would be an
      audit gap). The **egress toggle is double-audited** (field update **and**
      `sms_egress_enabled` / `sms_egress_disabled` status change).
- [ ] **Phone is field-minimized** — it serializes only in the self-profile / admin
      user-management `UserResponse`, never in general user lists (see above).

---

## Operational

### Cron / worker

> **There is no evidence any of this has ever executed in production.** No workflow, deploy
> config or runbook in this repo has ever created an ARQ worker service on Railway (whether
> one exists in the Railway project cannot be determined from the repo — verify it), and —
> separately — the enqueue side resolved its Redis from `REDIS_HOST` rather than `REDIS_URL`,
> so enqueues most likely failed outright rather than queuing. Everything below
> describes what runs *once a worker runs*. Before starting one, read
> [`WORKER_DEPLOYMENT_RUNBOOK.md`](WORKER_DEPLOYMENT_RUNBOOK.md): the sweeper is safely
> bounded (24 h floor, 500 per pass), but the four detector crons enumerate current state
> with no age cap and `check_late_work_orders_job` emails one message per late WO to every
> supervisor and manager on its first run.

`relay_pending_notifications_job` runs **every 5 minutes** (`worker.py` cron
`minute=set(range(0, 60, 5))`) as the outbox backstop. The new ARQ jobs are
`dispatch_notification_job`, `relay_pending_notifications_job`,
`dispatch_notification_direct_job`, and — as of PR 4 — `send_sms_job` and
`send_sms_overflow_job` (both registered in `worker.py::WorkerSettings.functions`; a worker deployed
without them will leave SMS `NotificationLog` rows stuck at `sent=False`).
The four recurring detector crons (calibration 7:00, late-WO
8:00, low-stock 7:30, quote-expiring 9:00) and the MRP/scheduling jobs were repointed onto the new
dispatcher — the legacy blocker `_create_notification_logs` write and the completion-signal
notification leg were removed so events don't double-fire (the webhook leg stays).

### Retention

`cleanup_old_logs_task` (`jobs/maintenance_jobs.py`, Sunday 2 AM) prunes:

- `NotificationLog` rows older than the log window;
- **read** `Notification` rows older than `NOTIFICATION_RETENTION_DAYS` (90);
- **unread** `Notification` rows belonging to **deactivated** (`is_active == False`) users (they are
  excluded from unread counts anyway).

The tamper-evident `audit_log` is never purged by this job (archived separately).

### Turning SMS on (end-to-end)

Four steps, in order. Skipping any one leaves SMS silently inert.

1. **Ops — set the Twilio env vars** on the **Railway backend service** (and the worker, if it runs
   as a separate service): `TWILIO_ACCOUNT_SID` + `TWILIO_API_KEY_SID` + `TWILIO_API_KEY_SECRET`
   (or the legacy `TWILIO_AUTH_TOKEN`), plus `TWILIO_MESSAGING_SERVICE_SID` **or**
   `TWILIO_FROM_NUMBER`. Names and combinations in
   [ENVIRONMENT_VARIABLES.md → SMS (Twilio)](ENVIRONMENT_VARIABLES.md#sms-twilio). Never commit
   values. Redeploy so the settings are picked up.
2. **Admin — enable company egress**: Admin Settings → **SMS Privacy**
   (`/admin/settings?tab=smsprivacy`) → turn on `allow_sms_egress` (confirm-on-enable). This is a
   **CUI-boundary decision** and lands on the tamper-evident audit trail twice.
3. **User — save a phone + opt in**: My Settings (`/settings`) → enter the phone number (stored
   E.164; a number that can't be parsed is rejected with **400**) → enable **SMS** on the
   SMS-eligible events they want.
4. **User — click "Send test SMS"** (`POST /users/me/test-sms`, rate-limited **3/minute**). It
   targets the caller's own number only, goes through the same `sms_service` path as real alerts,
   and writes a `notification_logs` row (`event_type = "sms.test"`).

### Diagnosing "no SMS arrived"

Walk these in order — the first four are configuration, not bugs:

1. **Company egress** — is `allow_sms_egress` ON for that tenant (Admin Settings → SMS Privacy)?
   A denial is recorded as `SMS egress is disabled for this company` on the delivery row.
2. **Phone on file** — `GET /users/me/notification-preferences` returns `phone`,
   `sms_egress_enabled`, and `sms_configured`, which is exactly what the UI uses to explain an
   inert toggle. No phone ⇒ the dispatcher skips the SMS leg entirely (no row is written).
3. **Event eligibility** — is the event `sms_eligible` in the catalog
   (`GET /notifications/catalog`)? Non-eligible events cannot be enabled (400).
4. **User opt-in** — SMS is never in a catalog default; confirm the per-event `sms` toggle is on.
5. **Storm cap** — look for `suppressed: per-user SMS cap (5/hour) reached` on the
   `notification_logs` row, and for the collapse message (`event_type = "sms.storm_collapse"`).
6. **Delivery rows** — query the `notification_logs` **table** for `channel = "sms"` and the user:
   `sent`, `error`, `provider_message_id` (Twilio SID), `provider_status` (`queued` / `accepted` /
   …). `GET /notifications/logs` shows `sent` / `error` / `event_type` but **does not serialize the
   two provider columns** today (PR 3's admin delivery view is their intended surface), so the SID
   needs DB access. A Twilio-side delivery failure *after* acceptance is not visible here at all —
   the delivery-receipt webhook is deferred (see
   [Known limitations](#known-limitations-carried-to-later-prs)); take the SID to the Twilio console.
7. **Worker** — `send_sms_job` / `send_sms_overflow_job` must be registered in the running worker;
   rows stuck at `sent=False` with no `error` mean the job never ran.
8. **Twilio configured** — `sms_configured` false ⇒ rows read `skipped: not_configured`; the env
   vars are missing on that service.

### Migration 072 deploy ordering

`072_notifications_foundation` (`down_revision = 071_soft_delete_purchasing_ncr`) creates
`notifications` (+ RLS), adds `notification_logs.notification_id`, `operational_events.notified_at`
(+ its sweeper index), `users.phone`, `companies.allow_sms_egress`, and does a one-time idempotent
JSON normalization of `notification_preferences` to the 4-channel shape.

- **Run the migration BEFORE the app deploy** that reads/writes these columns — old code neither
  writes nor selects them, so the ordering is safe.
- Each `ADD COLUMN` is nullable-or-constant-default (metadata-only on PG 11+); the new table is empty.
  **`ix_operational_events_notified_at`** builds on `operational_events` (the append-only event
  stream) — if that table is materially large, build the index **`CONCURRENTLY` out-of-band** and let
  the guarded `create_index` no-op, to avoid the non-concurrent build's `SHARE` lock.
- **Historical backfill (prevents a go-live notification storm):** after adding `notified_at`, the
  migration backfills `notified_at = created_at` for every existing row. Production already emits the
  cataloged event types (`work_order_completed`, `ncr_created`, `purchase_order_received`, …), so
  without this the relay sweeper would re-dispatch the entire event history — in-app rows **and emails**
  for months-old events — on first deploy. The one-time `UPDATE` takes a brief write lock on
  `operational_events`; on a very large table run/batch it during the maintenance window. The sweeper
  additionally has a **24-hour lower bound** (`_RELAY_MAX_AGE_HOURS`) so no sustained backlog can ever
  produce a retroactive burst.

### PR 4 migration (SMS delivery provenance)

PR 4 adds two **nullable, additive** columns to `notification_logs` with **no backfill**:

| Column | Type | Meaning |
|---|---|---|
| `provider_message_id` | `String(64)` | The Twilio message SID for an SMS row |
| `provider_status` | `String(40)` | The provider-reported status at send (`queued` / `accepted` / …) |

Both are channel-agnostic: the email channel leaves them `NULL` today, and a future ESP with message
ids can reuse them. Because they are nullable with no default, the migration is metadata-only and
old code neither reads nor writes them — so the usual ordering (**run the migration before the app
deploy**) is safe, and a rollback is a plain drop. The revision lands as the next Alembic version
after `072_notifications_foundation` (authored alongside this PR; confirm the exact revision id in
`backend/alembic/versions/` before deploying).

---

## Known limitations (carried to later PRs)

Surfaced by the PR-1 adversarial review; each is safe in PR 1 and has a designated home:

- **Delivery-record accuracy** — for a **deliverable** address the email `NotificationLog` is written
  `sent=True` at *enqueue* time, not after confirmed SMTP delivery (the pre-existing pattern).
  Terminal-outcome write-back (`sent=False` + `error` on final ARQ-retry exhaustion) lands with the
  **admin delivery-failure view in PR 3**, which is the only consumer of a "failed" filter. (An
  *undeliverable placeholder* address is already recorded `sent=False` with a reason at fan-out time
  — that is a separate rule, see [Channels](#channels).)
- ~~**The daily digest email is not deliverability-gated**~~ — **resolved 2026-11-23.**
  `send_daily_digest_task` now skips a recipient whose address fails `email_deliverable_for_user`,
  and every digest send is recorded as an `email.daily_digest` `NotificationLog` claim.
- **Recurring re-notify suppression is keyed on an unread in-app row** — a recipient who (via the PR-3
  preferences UI) turns *in-app off but email on* for a recurring event would escape suppression. Not
  reachable in PR 1 (no preference-write endpoint; `wo.late` defaults include in-app). **PR 3** must
  extend suppression to email/SMS-only recipients when it ships editable preferences.
- **Recurring-detector crons re-read preferences per (recipient × entity)** — a benign N×M of indexed
  point lookups in nightly jobs; batch per-company if these crons ever grow hot.
- **SMS delivery receipts and inbound STOP are not wired** (PR 4, deliberate — plan §3.4 defers
  both). `provider_status` records only the status Twilio returned *at send* (`queued`/`accepted`);
  a later carrier-side failure is visible in the Twilio console, not in `notification_logs`.
  Opt-out relies on **Twilio's own STOP handling**, which covers the US compliance requirement — a
  recipient who texts STOP stops receiving messages, but Werco's per-user `sms` toggles still read
  as ON, so the delivery log will show provider rejections rather than an opt-out state.
- **`dispatch_direct` callers pass no `sms_identifier`** — an SMS-eligible direct dispatch (crons /
  MRP / scheduling) would send the label-only body. Harmless today: no currently-wired direct caller
  targets an SMS-eligible event. Pass `sms_identifier` when one does.
  (`dispatch_direct` forwards `sms_detail` to `_fan_out` alongside `sms_identifier`; both reach
  `build_sms_body` and both are re-vetted there, so a direct caller can pass a classifier and have
  it behave exactly as on the outbox path.)
- ~~**The daily digest email renders none of its queued events**~~ — **resolved 2026-11-23**:
  `templates/email/daily_digest.html` now renders one section per queued catalog key (its label,
  then each item's title, body and absolute link via `FRONTEND_BASE_URL`), built by
  `email_jobs._digest_sections`, so a new digest event needs no template change. History: the
  template used to test the retired SCREAMING_CASE keys (`events.WO_LATE`, `events.LOW_STOCK`,
  `events.WO_COMPLETED`) and read fields `event_data` doesn't carry, while `_fan_out` queues the
  catalog `event_key` (`wo.late`), so a recipient got a greeting and a button and nothing else.

## Deferred / roadmap

PR 1 is the foundation; the remaining PRs (see [NOTIFICATIONS_PLAN.md §10](NOTIFICATIONS_PLAN.md)) extend this runbook:

- **PR 2 — Live push**: Redis pub/sub bridge (worker → API), company-aware `send_to_user`, the
  **kiosk WS fence** (reject `scope="kiosk"` tokens at WS connect), Layout `onMessage` → badge/toast.
- **PR 3 — Preferences & settings**: prefs/catalog APIs, My Settings page, admin defaults tab +
  admin-scoped delivery-failure view, digest fixes (30-min cron, WEEKLY, Central-time `digest_time`),
  one-click unsubscribe. **Partially pre-landed by PR 4**: the `/settings` page and
  `GET`/`PUT /users/me/notification-preferences` exist, but the write path owns the **`sms` channel
  only** (the request model `forbid`s extra keys, so a PR-3-shaped payload fails loudly with 422
  rather than silently dropping channels). PR 3 widens the same rows — the persisted JSON already
  keeps the full `{in_app, email, sms, digest}` shape per event, so no migration is needed.
- **PR 4 — SMS**: ✅ **shipped** — `User.phone` + My Settings UI, the Twilio service/job, the
  `allow_sms_egress` admin toggle, and storm caps. Documented above:
  [SMS channel](#sms-channel-twilio) and the terse body rule under
  [Content rules](#content-rules-compliance) (narrowly relaxed 2026-07-29 to allow one vetted
  closed-vocabulary classifier). Still deferred from §3.4: the Twilio inbound
  STOP/opt-out webhook and the delivery-receipt webhook.
- **PR 5 — Comments & mentions**: ✅ **v1 shipped 2026-11-16, work orders only** — migration `125`
  (`comments` / `comment_mentions` / `entity_watchers`), `<CommentsPanel>` on the work-order detail
  page, the `comment.mention` / `comment.added` events ([above](#what-actually-fires-in-pr-1)),
  auto-watch, and the role table in [RBAC_PERMISSIONS.md → Comments and watchers](RBAC_PERMISSIONS.md#comments-and-watchers).
  Still deferred: the other record types, the kiosk, attachments and reactions — see
  [NOTIFICATIONS_PLAN.md §3.6](NOTIFICATIONS_PLAN.md#36-comments--mentions--watchers).
- **PR 6 — Event coverage**: instrument the dormant domains (quotes, complaints/RMA, ECO,
  delivery exceptions, account lockout, cert-expiry cron) so their catalog rows fire. Maintenance is
  done: `maintenance.due` / `maintenance.overdue` were wired on 2026-11-20 (above).
