# Dashboard

The authenticated landing page (`/`): **one fixed dashboard, the same for every user**, exceptions
first. Source: [`frontend/src/pages/Dashboard.tsx`](../frontend/src/pages/Dashboard.tsx) and
[`frontend/src/components/dashboard/`](../frontend/src/components/dashboard/).

It is **not** the unattended TV board (`/wallboard`, see [`docs/WALLBOARD.md`](WALLBOARD.md)) or the
operator station (`/shop-floor/operations?kiosk=1`, see [`docs/KIOSK.md`](KIOSK.md)). An `operator`
who opens `/` is redirected to that station (`App.tsx`), so operators never see this page.

Quality lands on `/quality` and Shipping lands on `/shipping` (which redirects to the warehouse shipping tab). `Layout` shows those roles a **Your First Day** checklist card on those homes until they dismiss it; the dashboard itself is unchanged.

**Nothing on it is customizable.** There is no Customize button, edit mode, widget gallery or saved
layout. This replaced the per-user customizable dashboard on 2026-12-16 (commit `a60fc174`). The
backend `GET`/`PUT /dashboard/layout` and `POST /dashboard/layout/reset` routes, their service and the
`dashboard_layouts` table are deliberately **unchanged and no longer called by the SPA**; removing
them is a later, separate PR because the SPA and the API deploy separately. See
[API.md → Personal dashboard layout](API.md#personal-dashboard-layout).

## Layout

Top to bottom:

1. **Header** — "Dashboard", today's Central date with the weekday, a live indicator ("Live ·
   updated 12s ago", "Refreshing…", or "Connection interrupted · showing last verified data" when the
   heartbeat refresh fails but earlier data is on screen), a manual refresh button, and a **Shop
   Floor** link (`/shop-floor`, shown only when the viewer can open it).
2. **Exceptions row** — four tiles, the only colored ones on the page: **red or amber while the count
   is above 0, green at 0**, neutral while unknown.

   | Tile | Value | Detail line | Alarm |
   |---|---|---|---|
   | Overdue work orders | Heartbeat `summary.overdue` | The oldest one and how many days past due | red |
   | Blocked / on hold | Work orders that are on hold **or** carry an open / acknowledged blocker, each counted **once** (`GET /work-orders/browse?scope=held_or_blocked` `total`, COTS included) — a held job with a blocker, or a job with two blockers, is one | "N on hold · M blocked" from the same response (`stats.on_hold`, and `total` − that), so the split always adds up to the headline; "Nothing on hold or blocked" at 0 | amber |
   | Machines down | Distinct machines with an open downtime event | The machine down longest, its category and duration, "+N more" | red |
   | Open NCRs | `GET /quality/summary` `open_ncrs` | Open CARs (only for a viewer who may open `/quality`), newest NCR's age | amber |

3. **Health row** — four neutral tiles: **On-time delivery · 30 days** (shipped on time when the
   server sends it, else completed on time, with the change against the prior 30 days); **Due next
   7 days** (by promise date, today through today + 6, late carryover and complete rows excluded,
   with "N due today · N at risk"); **Active work orders** (heartbeat `active_work_orders`, in
   progress); **Operations done today** (heartbeat `completed_today`, with the wallboard's pieces and
   work orders finished today).
4. **Late and at-risk jobs** (two thirds wide) beside **Machine status** (one third).
   - *Late and at-risk jobs* — the Due Dates read filtered to the server's `late` and `at_risk`
     classes, oldest promise date (`must_ship_by`, else `due_date`) first, capped at 12 rows. Columns:
     Work order, Part, Customer, Promise, Status, Now at, Waiting on. "Waiting on" is joined from the
     wallboard by work-order number: an open blocker's category, else a hold, else a machine down at
     the current operation, else the current operation.
   - *Machine status* — one tile per active work center from the heartbeat, classified in this order:
     **Down** (an open downtime event; the wallboard's `down` when the viewer is not offered the
     downtime source), **Running** (someone clocked in there), **Blocked** (an open blocker on work at
     that machine), **Idle**. Tiles are ordered in three groups, alphabetical by name inside each
     group: a running machine first (the Running label, a heartbeat active operation, or someone
     clocked in, unless the tile is down or blocked), then a machine that is queued or otherwise
     not idle (idle with work queued, and down or blocked), then an idle machine with nothing
     queued. A wallboard active job the heartbeat no longer shows does not count as running: with
     no heartbeat active operation and nobody clocked in, the tile already says Idle and sorts
     with the idle machines. Work-center status is only available, in use, maintenance, or
     offline, and a held work order is not a machine status, so neither changes the group. A
     running machine stays above a queued one, and a queued one stays above an idle machine with
     nothing waiting. A running tile names the job,
     the operator ("+N" for more) and the operation's own progress (see
     [Progress is operation-scoped](#progress-is-operation-scoped)). When that clock-in is a laser nest, a second line (not the truncated work-order line) names it — `CNC#` and the program number, or the CNC file name, `Rev` only after a replacement, and the nest name when it differs from the CNC number — and names any other nest checked in on that machine; extra people who are not on a different nest stay `+N`. Each CNC number is a button: click, Enter, or tap opens that nest's stored PDF in the in-app viewer (`GET /laser-nests/{id}/document`, loaded only on that click). The click does not follow the machine or work-order link. Closing the viewer returns to the dashboard. A nest with no PDF, or a PDF the viewer may not open, shows "Nest PDF not available" rather than an empty frame. A legend counts each state.
5. **Today's output** beside **Machine load · next 7 days** (half each).
   - *Today's output* — the wallboard's plant-wide `today` block for the current production day:
     operations done, pieces done, WOs completed, operators on the clock, hours logged, receipts and
     scrap events (amber above 0), plus the six latest completions from the heartbeat. There is no
     per-machine output total in any payload, so the panel draws none and never derives one from the
     capped completions list.
   - *Machine load* — `GET /scheduling/capacity-heatmap` for Central today through today + 6:
     scheduled ÷ available hours per machine, overall and per day. Over 100% is red, 90% and up amber.

At `lg` and up the panel rows are a 3-column grid (2 + 1) and a 2-column grid; below `lg` everything
stacks in one column. Tile rows are two across, four at `lg`. Panels use `CockpitPanel`, whose body
caps at `clamp(280px, 38vh, 440px)` and scrolls internally at `lg` and up.

## Links

Every tile, row and panel header links to the screen where you act on it, using only routes and
query parameters the destination already reads. **A link renders as plain text when `canOpen`
refuses it** — `canOpen(href)` is `canAccessPath`, the exact predicate `PrivateRoute` enforces — so
the page never offers a dead link. The one exception to "plain text" is a panel's header action
(`PanelAction`), which is hidden instead. A tile showing an error with Retry is not a link while it
does.

| Element | Target |
|---|---|
| Overdue work orders | `/work-orders?scope=overdue&cots=1` |
| Blocked / on hold | `/work-orders?scope=held_or_blocked&cots=1` (the exact set the tile counts; banner "Dashboard: Held or blocked work orders") |
| Machines down | `/downtime` |
| Open NCRs | `/quality?tab=ncr&filter=open` |
| On-time delivery | `/analytics` |
| Due next 7 days | `/due-dates?view=board` |
| Active work orders | `/work-orders?status=in_progress&cots=1` |
| Operations done today | `/analytics/production` |
| Late jobs: a row / its work-order number | `/work-orders/:id` (the number is the keyboard-reachable link; a row click navigates only when `canOpen` allows) |
| Late jobs: header | `/due-dates?view=board&only=risk` |
| Machine status: a machine tile | `/dispatch?view=machines&machine=<id>`, else `/scheduling?work_center=<id>` for a viewer who cannot dispatch |
| Machine status: running job | `/work-orders/:id` |
| Machine status: a nest CNC number | Opens that nest's stored PDF in place; does not navigate |
| Machine status: header | `/dispatch?view=machines`, else `/scheduling` |
| Today's output: header, operations, pieces | `/analytics/production` |
| Today's output: WOs completed | `/work-orders?status=complete&cots=1` |
| Today's output: on the clock / hours logged / receipts / scrap | `/shop-floor` / `/labor-review` / `/receiving` / `/analytics/quality` |
| Today's output: a latest completion | `/work-orders?search=<number>&cots=1` |
| Machine load: header | `/scheduling` |
| Machine load: a machine row or day cell | `/scheduling?work_center=<id>` |

## Data and refresh

The page is gated by the ETag-cached heartbeat `GET /shop-floor/dashboard` (summary, work centers,
active assignments, recent completions). Until it first answers the page shows a skeleton; if it
fails with nothing on screen, the page shows **Error loading dashboard** with Retry.

Every other section reads its own source through one keyed loader
(`useDashboardSources`, specs in `components/dashboard/sources/index.ts`). Each source stores the raw
response, so two sections reading one source never disagree. All are existing read endpoints:

| Source key | Endpoint | Used by | Refresh floor |
|---|---|---|---|
| `wallboard` | `GET /shop-floor/wallboard` | Open NCRs detail, Operations done today detail, Late jobs "Waiting on", Machine status, Today's output | 1 min |
| `workOrdersOverdue` | `GET /work-orders/browse?scope=overdue` (oldest first, one row, COTS included) | Overdue tile detail (the count is the heartbeat's) | 1 min |
| `workOrdersHeldOrBlocked` | `GET /work-orders/browse?scope=held_or_blocked` (one row, COTS included; reads `total` and `stats.on_hold`) | Blocked / on hold | 1 min |
| `downtime` | `GET /downtime/active` | Machines down, Machine status | none |
| `quality` | `GET /quality/summary` | Open NCRs | none |
| `deliveryKpis` | `GET /analytics/kpis?period=30d` | On-time delivery | 10 min; 1 min hard minimum on manual refresh; session cache |
| `dueDates` | `GET /work-orders/due-dates` (promise basis, today + 6, overdue carryover included, complete excluded) | Due next 7 days, Late and at-risk jobs | 1 min |
| `capacity` | `GET /scheduling/capacity-heatmap` (today + 6) | Machine load | none |

The forward window is recomputed on every fetch, so a dashboard left open overnight rolls forward.

Each section loads, fails, empties and refuses on its own: a skeleton while loading; the shared
`ErrorState` with **Retry** (which forces a full refresh) when its source failed with nothing to
fall back to; "Last verified · refresh failed" when an earlier result is kept; an `EmptyState` when
there is nothing to show; and **"Not available for your role"** when the viewer is not offered the
source or the endpoint answered 403. A slow section never holds up the page.

The page refreshes every 30 s, on WebSocket pushes (`dashboard_update` / `work_order_update` /
`shop_floor_update` / `quality_alert` / `notification`, debounced 750 ms; pushes ship off —
`REALTIME_BROADCAST_ENABLED` in [`docs/ENVIRONMENT_VARIABLES.md`](ENVIRONMENT_VARIABLES.md)), and on
the header's refresh button. Poll and pushes skip a hidden browser tab and catch up with one load
when it is shown again. The heartbeat `GET /shop-floor/dashboard` reads stored work-order state and
does not reconcile. The worker job `reconcile_open_work_orders_job` is on the documented `WORKER_CRON_JOBS` default (`all`). An allowlist has to name that job. See the `/shop-floor/dashboard` caching notes in [`docs/API.md`](API.md).

## Role gating

Two separate gates, both UX proxies over the server's own authorization:

- **Which sources a viewer is offered** (`components/dashboard/sourceEligibility.ts`). A source the
  viewer is not offered is never fetched, and its section says "Not available for your role". Each
  rule mirrors its endpoint's gate as closely as the client can: `wallboard`, `workOrdersOverdue`,
  `downtime` and `dueDates` need `work_orders:view`; `deliveryKpis` needs the Admin, Manager or
  Supervisor **role** (it mirrors `GET /analytics/kpis`'s `require_role`, so a permission override
  cannot widen it); `quality` and `capacity` are offered to everyone who can open `/`. Superusers and
  platform admins pass every rule.
- **Which links are links** — `canOpen`, above.

With the default role permissions: Quality, Shipping and Viewer see "Not available for your role" on
the On-time delivery tile; Shipping sees the Open NCRs tile and its CAR detail as plain text
(`/quality` needs `quality:view`); machine tiles go to Dispatch only for Admin, Manager and Supervisor
(`/dispatch` needs `work_orders:edit`) and to Scheduling for everyone else; Hours logged is a link
only for Admin, Manager, Supervisor and Quality (`/labor-review` needs `quality:inspect`); Receipts is
plain text for Shipping (`/receiving` needs `receiving:view`). Every endpoint still enforces its own
authorization, and a 403 renders the same notice in its section. See
[RBAC_PERMISSIONS.md → Dashboard](RBAC_PERMISSIONS.md#dashboard).

## Progress is operation-scoped

A running machine tile shows one assignment to one operation, so **both halves** of its
`complete/target` fraction come from that **operation**, never from the work order: a running laser
nest reads "0/2", not "0/102" (the sheet total of every nest on the job). The target is the server's
one rule (`operation_target_quantity` in `backend/app/services/work_order_state_service.py`), sent as
`active_assignments[].operation.quantity_ordered` with `component_quantity` beside it so the client
mirror (`frontend/src/utils/operationQuantity.ts`) resolves the same rule. The keys are optional on
the client because the SPA and API deploy independently; the mirror then falls back to the work
order's figure. An assignment with no operation (indirect / setup labor) shows the work order's own
pair, never one half of each — mixed scope was the defect this rule fixed.

## Which "overdue" each surface uses

| Surface | Rule | Source |
|---|---|---|
| Overdue work orders tile | `due_date` before Central today on a non-deleted work order that is not COMPLETE, CLOSED or CANCELLED — DRAFT, RELEASED, IN_PROGRESS and ON_HOLD all count, COTS included | Heartbeat `summary.overdue` |
| Its oldest-row detail and its link | The same rule, so the detail and the list match the count | `GET /work-orders/browse?scope=overdue` |
| Late and at-risk jobs, Due next 7 days | **Promise date** — `must_ship_by`, else `due_date` — classified by the server as `late` / `at_risk` | `GET /work-orders/due-dates` |

## Changing the dashboard

The page is code, not configuration: change it in `pages/Dashboard.tsx` and the section components
(`DashboardTiles.tsx` / `DashboardTile.tsx` for tiles, `panels/` for panels).

- **New data** goes in as a source spec in `sources/index.ts` (wrap the api call,
  `() => api.x()`, set a refresh floor, read an endpoint that already exists), plus its key in
  `DASHBOARD_SOURCE_KEYS` and, if the endpoint is gated, a rule in `SOURCE_ELIGIBILITY` that mirrors
  that gate. Read it in a section with `useSectionSource(key)`.
- **Every link** goes through `canOpen` (`DashboardTile`'s `href`, `WidgetLink`, `PanelStat`, `PanelAction`) and
  targets only a route and query parameters the destination already reads.
- **Every section** handles its own loading, error (ErrorState + Retry), empty and not-available
  states; don't let one gate the page.
- Color stays on the exceptions row only (`exceptionTone`).
- Tests: `pages/Dashboard.test.tsx` (the page) and `components/dashboard/panels/panels.test.tsx`
  (each panel's rules and states).

## Reusable cockpit primitives

[`frontend/src/components/cockpit/`](../frontend/src/components/cockpit/) holds the compact
instrument-panel building blocks other pages share: **`MiniStat`** / **`MiniStatStrip`** (compact KPI
tiles, rendered as a static tile, a link or a filter button) and **`CockpitPanel`** (a `card-compact`
panel with a tight header and a capped, internally scrolling body at `lg` and up, uncapped on
mobile). The dashboard's panels use `CockpitPanel`; its tiles use their own `DashboardTile`.
