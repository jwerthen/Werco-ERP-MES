# Werco ERP over MCP (Model Context Protocol)

`backend/app/mcp/` turns the FastAPI application's own OpenAPI document into an MCP tool catalog
and dispatches every tool call back through the real routers, as the calling user. An agent
(Cursor, Claude Code, a chat bot) gets **854 tools** — 16 hand-written *convenience* tools plus
**838 generated** ones — and every one of them is exactly as powerful, and exactly as restricted,
as the same request from the web app. A **read-only** API token is shown fewer tools, and an
**AI-external** one fewer still (§4.1, §4.2).

This is the runbook: how to run it, how to authenticate, what the tools are called, which rules
the convenience tools enforce, what a result looks like, and what to do when a call fails.

**Counts and names were re-checked with `python -m app.mcp --print-catalog` on 2026-11-07, after AI
Accept & apply left the catalog, the draft / on-hold floor gates added `work_orders_resume_work_order`,
and the short-count close rules added no tool** (15 convenience + 747 generated tools, 16 shadowed raw
operations), **and again on 2026-11-11 after the saved dashboard layout routes added three tools**
(`get_my_dashboard_layout`, `save_my_dashboard_layout`, `reset_my_dashboard_layout` under the new
`Dashboard` tag: 15 convenience + 750 generated, 16 shadowed), **and again on 2026-11-13 after the
production calendar routes added four tools** (`get_production_calendar`,
`save_production_calendar_document`, `resolve_production_moment`, `sync_working_calendars_from_shifts`
under the new `Production Calendar` tag; no existing name shifted) **and the read-only / AI-external
token work (P0) added one Customers tool** (`get_customer_export_control`; the two contract WRITES are
in `EXCLUDED_OPERATIONS`, §6.1) and moved the Hank intake routes to their own `Hank Intake` tag with no
name change: 15 convenience + 755 generated, 16 shadowed. The read-only catalog is 8 convenience + 292
generated tools (the two production-calendar reads among them).
**Re-checked again on 2026-11-15 after the four company egress kill-switch writes left the
catalog** (`EXCLUDED_OPERATIONS`, §6.1): 15 convenience + **751** generated, 16 shadowed; the
read-only catalog is unchanged at 8 convenience + 292 generated (the four are writes).
**Re-checked again on 2026-11-15 after the CAR form / FAI log routes (P2a) added five tools**
(`get_car_pdf`, `approve_car_quality`, `list_fai_log`, `record_fai_customer_approval`,
`export_fai_log`; no existing name shifted): 15 convenience + **756** generated, 16 shadowed. The
read-only catalog is 8 convenience + **294** generated: `list_fai_log` and `get_car_pdf` are reads,
though a read-only token calling `get_car_pdf` is still refused the PDF bytes (§4.1).
**Re-checked again on 2026-11-15 after the Approved Supplier List and equipment-asset / PM-import
routes (P2b) merged on top.** They add ten tools (the asset CRUD and history, the PM import preview /
commit, `list_vendors_reevaluation_due` and `check_supplier_approval`) while the three ASL writes and
the two legacy `approved_supplier_list` writes join `EXCLUDED_OPERATIONS` (§6.1); no existing name
shifted: 15 convenience + **764** generated, 16 shadowed. The read-only catalog is 8 convenience +
**298** generated (the four new reads: `list_maintenance_assets`, `get_maintenance_asset`,
`get_maintenance_asset_history`, `list_vendors_reevaluation_due`; `check_supplier_approval` is a
`POST`, so it is not among them).
**Re-checked again on 2026-11-16 after bulk release** (`POST /work-orders/bulk-release`) was added and
joined `EXCLUDED_OPERATIONS` in the same change (§6.1): counts unchanged at 15 convenience + **764**
generated, 16 shadowed, and the read-only catalog at 8 convenience + **298** generated.

**Re-checked again on 2026-11-16 after work-order comments (migration 125) and then the custom report
builder fixes merged on top; the counts here are for both together.** Comments added three read tools
(`list_record_comments` and `get_record_watch_state` under the new `Comments` tag,
`search_mentionable_users` under `Users`) while the five comment / watcher writes joined
`EXCLUDED_OPERATIONS` (§6.1); the report builder added three more (`get_report_template`,
`update_report_template`, `run_report_template`). No existing name shifted: 15 convenience + **770**
generated, 16 shadowed. The read-only catalog is 8 convenience + **301** generated, three of them new:
the two `Comments` reads and `get_report_template` (mention search sits under `Users`, which the
read-only deny list always carries; the template update is a `PATCH` and the run a `POST`). The
AI-external listing is unchanged at 48: none of the six new tools is on its allowlist (§4.2). The
report builder change also altered
**`run_custom_report`'s result**: it is now one object, `{columns, rows, row_count, truncated,
notes}`, where it used to be a bare list of row dicts that arrived wrapped as `{"result": [...]}`
(§11). The labor-not-tracked note moved from response headers into `notes`. `export_custom_report`'s
`format` argument is now `const: "csv"`, so `xlsx` / `pdf` are refused at argument validation. See
[API.md → Custom report builder](API.md#custom-report-builder).

**Re-checked again on 2026-11-19 after the NCR / CAR records change (migration 127) added two
Quality tools** (`record_ncr_reverification`, `record_car_effectiveness`; no existing name
shifted): 15 convenience + **772** generated, 16 shadowed. Both are writes, so the read-only catalog
is unchanged at 8 convenience + **301** generated, and neither is on the AI-external allowlist.

**Re-checked again on 2026-11-19 after the purchase-order quality flow-down (migration 128) added
five Purchasing tools** (`get_po_flowdown_profile`, `update_po_flowdown_profile`,
`list_po_quality_clauses`, `create_po_quality_clause`, `update_po_quality_clause`; no existing name
shifted): 15 convenience + **777** generated, 16 shadowed. The three writes stay tools (their routes
do not refuse API tokens). The read-only catalog is 8 convenience + **303** generated, the two new
reads among them, and none of the five is on the AI-external allowlist. See
[API.md → Quality flow-down on the purchase order](API.md#quality-flow-down-on-the-purchase-order).

**Re-checked again on 2026-11-19 after customer- and supplier-owned property (migration 129) added
one Inventory tool** (`change_inventory_item_ownership`, `POST /inventory/items/{item_id}/ownership`;
no existing name shifted): 15 convenience + **778** generated, 16 shadowed. It is a write, so the
read-only catalog is unchanged at 8 convenience + **303** generated, and it is not on the AI-external
allowlist. It stays a tool because its route does not refuse API tokens (owner decision 2026-11-20:
a full API token may record or change stock ownership; read-only and AI-external tokens are refused
by their own gates (the read-only gate, and for an AI-external token also the AI-egress gate); the
write is attributed to the token's bound user with
`extra_data.credential`; see
[RBAC → Credential policy for judgment writes](RBAC_PERMISSIONS.md#credential-policy-for-judgment-writes)).
The same change gave `list_inventory` three filters, `ownership`, `owner_customer_id` and
`owner_vendor_id` (§7). See
[API.md → Customer- and supplier-owned property](API.md#customer--and-supplier-owned-property).

**Re-checked again on 2026-11-19 after the floor PIN for badge sign-on (migration 130).** Its four
routes are all writes and all joined `EXCLUDED_OPERATIONS` (§6.1): setting, clearing or unlocking a
user's floor PIN and turning the company's Employee ID sign-in PIN policy on or off are credential
administration, a person's act. They add no tool and shift no name. The catalog now reads
15 convenience + **778** generated, 16 shadowed: the one tool more than the 777 above is
`change_inventory_item_ownership` (Inventory), from the owned-property change (migration 129). That
route and the four floor-PIN routes are all writes, so the read-only catalog is unchanged at
8 convenience + **303** generated, and none of them is on the AI-external allowlist.

**Re-checked again on 2026-11-19 after restricted document viewing (migration 131) added one
Documents tool**, `get_document_access_review` (no existing name shifted): 15 convenience + **779**
generated, 16 shadowed, one more than the 778 above. The change's two writes, changing a
document's access level and granting or revoking a user's export authorization, joined
`EXCLUDED_OPERATIONS` (§6.1) and add no tool. The new tool carries the denied `Documents` tag, so the read-only catalog is unchanged at
8 convenience + **303** generated, and it is not on the AI-external allowlist. Every document read
now answers only what the calling user may open (the user's role and export authorization; see
[API.md → Restricted and export-controlled documents](API.md#restricted-and-export-controlled-documents-as9100d-7531)),
so two agents on two users can see different document lists.

**Re-checked again on 2026-11-20 after maintenance log entries added one Preventive Maintenance
tool**, `list_work_order_logs` (`GET /maintenance/work-orders/{wo_id}/logs`; no existing name
shifted): 15 convenience + **780** generated, 16 shadowed. It is a read, so the read-only catalog is
8 convenience + **304** generated. It is not on the AI-external allowlist, fail-closed: log text
can carry the reason a PM was completed with steps unticked, and text a token or an agent wrote.
`create_log` (`POST /maintenance/log`) stays a tool, and its `event_type` is now a fixed vocabulary
that excludes `started` / `completed`. The owner decided on 2026-11-20 that a standing API token
may file log entries; the entry then records it (`filed_via_api_token`). Keeping `create_log` a
tool **also lets an agent file an entry on a person's own JWT**, attributed to that person with no
marker, unlike a work-order comment or Hank's `add_note`, which the door refuses to an agent on any
credential (§6.1, §4.3). That half was not separately put to the owner and is to be
confirmed with them. See
[API.md → Maintenance](API.md#maintenance-pm-schedules-maintenance-work-orders-event-log), *Maintenance
log entries*.

**Re-checked again on 2026-11-23 after Department became a pick list added one Users tool**,
`list_user_departments` (`GET /users/departments`, Admin only; no existing name shifted): 15
convenience + **781** generated, 16 shadowed. It is a read, but it sits under `Users`, which the
read-only deny list carries, so the read-only catalog is unchanged at 8 convenience + **304**
generated, and it is not on the AI-external allowlist. See
[API.md → Users (Admin)](API.md#users-admin).

**Re-checked again on 2026-11-23 after platform-admin company creation was deleted.**
`create_company` (`POST /platform/companies`) is gone with its route; no other name shifted:
15 convenience + **780** generated, 16 shadowed, one fewer than the 781 above. It was a write, so the
read-only catalog is unchanged at 8 convenience + **304** generated, and it was never on the
AI-external allowlist.

**Re-checked again on 2026-11-23 after the self-service password change left the catalog**:
the tool generated from `POST /users/change-password` (named after its route function, change own
password) is gone: the route joined `EXCLUDED_OPERATIONS` (§6.1) as a
people-only write, so 15 convenience + **779** generated (one fewer than the 780 above), 16 shadowed. It was a write, so the
read-only catalog is unchanged at 8 convenience + **304** generated.

**Re-checked again on 2026-11-23 after the in-process inspection sign-off left the catalog.**
`POST /shop-floor/operations/{operation_id}/inspection` joined `EXCLUDED_OPERATIONS` (§6.1), so the
tool generated from it (named after its route function, mark operation inspected) is gone:
15 convenience + **778** generated, 16 shadowed, one fewer
than the 779 above. No other name shifted. The route is a write, so the read-only catalog is
unchanged, and it was not on the AI-external allowlist. The same change removed `inspection_complete`
from `WorkOrderOperationUpdate`, so `work_orders_update_operation` no longer takes that argument
(sending it is a 422). The reads that carry `inspection_complete` (`get_work_order`, the
shop-floor operation reads) are unchanged. See
[API.md → Inspection Schema](API.md#inspection-schema).

**Re-checked again on 2026-11-23 after the Sheet Gaps list added one Work Orders tool**,
`list_process_sheet_gaps` (`GET /work-orders/process-sheet-gaps`, Admin / Manager / Quality; no
existing name shifted): 15 convenience + **779** generated, 16 shadowed, one more than the 778
above. It is a read, so the read-only catalog is 8 convenience + **305** generated. It is not on the AI-external allowlist. The
same change added an optional routing-operation link to each supplied operation on
`POST /work-orders/`; `create_work_order` sends no operations, so the convenience tool is unchanged
and always takes the routed path. See
[API.md → Work Orders](API.md#work-orders), "Process sheets on supplied operations".

**Re-checked again on 2026-11-23 after the untied laser-nest reads added four Laser Nests tools**
(`list_untied_laser_nests`, `get_laser_nest_tie_coverage`, `get_untied_sheet_report`,
`get_work_order_nest_tie_summary`; no existing name shifted): 15 convenience + **783** generated, 16
shadowed, four more than the 779 above. All four are reads, so the read-only catalog is 8 convenience +
**309** generated. None is
on the AI-external allowlist (`AI_EXTERNAL_ALLOWED_ROUTES` was not extended). They stay
tools because nothing about them is a judgment write; tying a sheet from their `proposed_tie` is the
existing `create_material_allocation`. See
[API.md → Laser Nests](API.md#laser-nests), *Untied nests*.

**Re-checked again on 2026-11-23 after Admin Settings → System Health added one tool**,
`get_system_health` (`GET /admin/system-health`, Admin only, a pure read; no existing name shifted):
15 convenience + **784** generated, 16 shadowed, one more than the 783 above. It carries the denied `Admin Settings` tag, so the
read-only catalog is unchanged at 8 convenience + **309** generated, and it is not on the
AI-external allowlist.

**Re-checked again on 2026-11-23 after Labor Review.** It adds one Shop Floor tool,
`list_time_entries` (`GET /shop-floor/time-entries`, the Labor Review list), and takes two away: the
labor approve and unapprove routes (`POST /shop-floor/time-entries/{time_entry_id}/approve` and
`…/unapprove`) joined `EXCLUDED_OPERATIONS` (§6.1) together with the new set-clock-out write, so
approving labor is no longer an agent action. No existing name shifted: 15 convenience + **783**
generated, 16 shadowed, one fewer than the 784 above. `list_time_entries` is a read, so the
read-only catalog is 8 convenience + **310** generated. It is not on the AI-external allowlist. See
[API.md → Labor Review](API.md#labor-review).

**Re-checked again on 2026-11-23 after shipping over open quality items (shipping/2)**: issuing a
Certificate of Conformance (`POST /shipping/{id}/coc`) left the catalog (`EXCLUDED_OPERATIONS`,
§6.1), and `mark_shipped` became a **convenience** tool under the same name (§7), shadowing its raw
route (§8), so an agent can ship but can never send the acknowledgment that accepts open quality
items: 16 convenience + **781** generated, 17 shadowed, two fewer generated than the 783 above. No existing name shifted. Both routes are
writes, so the read-only catalog is unchanged at 8 convenience + **310** generated.

**Re-checked again on 2026-11-25 after routing changes on a released work order**: skipping a step,
restoring it and resequencing steps added three write routes, and all three joined
`EXCLUDED_OPERATIONS` (§6.1, `catalog.ROUTING_CHANGE_OPERATIONS`): a routing change on a job already
on the floor is a person's judgment, and the reason they type is required audit evidence, so an
agent must not author one even under a person's own JWT. The count is unchanged at 16 convenience +
**781** generated, 17 shadowed. No existing name shifted (names are assigned before exclusions are
dropped). `add_operation` refuses **409** a work order that is not a DRAFT and sends no reason, and
`work_orders_update_operation` no longer takes `change_reason` (`catalog.WITHHELD_BODY_FIELDS`), so
its content edits on a released job are refused by the route (**422**) while a work-center move stays
open. The read-only catalog is unchanged at 8 convenience + **310** generated.

**Re-checked on 2026-12-02 after the bulk work-center move**: one Work Orders tool,
`move_operations_to_work_center` (`POST /work-orders/{work_order_id}/operations/move-work-center`,
Admin / Manager / Supervisor; moves several of one work order's steps to one work center, all or
nothing), was added. No existing name shifted: 16 convenience + **783** generated. It is a write, so
the read-only catalog is unchanged, and it is not on the AI-external allowlist. Like the single-step
`work_center_id` move on `work_orders_update_operation`, it needs no reason and stays open to a full
API token.

**Re-checked again on 2026-11-30 after work order templates began storing their own plan**: one
Work Order Templates tool, `refresh_work_order_template` (`POST /work-order-templates/{id}/refresh`,
Admin / Manager / Supervisor; re-captures a template's stored plan from a live work order under a
required audit row), was added. No existing name shifted: 16 convenience + **782** generated, 17
shadowed, one more than the 781 above. It is a write, so the read-only catalog is unchanged at 8
convenience + **310** generated, and it is not on the AI-external allowlist. See
[API.md → Work order templates](API.md#work-orders) and
[WORK_ORDER_TEMPLATES.md](WORK_ORDER_TEMPLATES.md).

**Re-checked again on 2026-12-05 after Labor AI** ([LABOR_AI.md](LABOR_AI.md), migration 137): four
Labor AI reads were added as tools — `get_labor_ai_settings`, `get_labor_ai_preview`,
`get_labor_ai_summary` and `list_labor_time_standards` — and four writes joined
`EXCLUDED_OPERATIONS` (§6.1): the settings write and Run now (`PUT /labor-ai/settings`,
`POST /labor-ai/run`, `catalog.LABOR_AI_OPERATIONS`), the operator's clock-prompt answer
(`POST /shop-floor/clock-prompts/{time_entry_id}/answer`, `catalog.CLOCK_PROMPT_OPERATIONS`) and bulk
approve (`POST /shop-floor/time-entries/bulk-approve`, added to `catalog.LABOR_JUDGMENT_OPERATIONS`).
No existing name shifted: 16 convenience + **787** generated, 17 shadowed, four more than the 783
above. The four new tools are reads, so the read-only catalog is 8 convenience + **314** generated.
None is on the AI-external allowlist. `list_time_entries` keeps its name and gains the Labor AI
filters. See [API.md → Labor AI](API.md#labor-ai).

**Re-checked again on 2026-12-08 after the Due Dates views**: one Work Orders read,
`get_work_order_due_dates` (`GET /work-orders/due-dates`; work orders placed on a calendar by
promise / due / ship date with a server-computed risk class, a pure read that never reconciles), was
added. No existing name shifted: 16 convenience + **788** generated, 17 shadowed, one more than the
787 above. It is a read, so the read-only catalog is 8 convenience + **315** generated. It is not on
the AI-external allowlist. See [API.md → Work Orders](API.md#work-orders) → "Due dates".

**Re-checked again on 2026-12-08 after laser nest replacement** (migration 138): three change-record
reads were added as tools — `list_laser_nest_revisions` (`GET /laser-nests/revisions`),
`get_laser_nest_revisions` (`GET /laser-nests/{laser_nest_id}/revisions`) and
`list_work_order_template_nests` (`GET /work-order-templates/{template_id}/nests`) — and the two
replace writes joined `EXCLUDED_OPERATIONS` (§6.1, `catalog.LASER_NEST_REPLACE_OPERATIONS`). No
existing name shifted: 16 convenience + **791** generated, 17 shadowed, three more than the 788
above. The three new tools are reads, so the read-only catalog is 8 convenience + **318** generated.
None is on the AI-external allowlist. See [API.md → Laser Nests](API.md#laser-nests).

**Re-checked again on 2026-12-10 after the unit change log foundations** (migration 139): two reads
were added as tools — `list_part_revision_history` (`GET /parts/{part_id}/revisions`) and
`list_customer_link_candidates` (`GET /parts/customer-link-candidates`). The existing
`create_new_revision` (`POST /parts/{part_id}/revision`) keeps its name. Its JSON body fields are
now arguments too: the new revision and reason appear with a body_ prefix (body_new_revision,
body_reason), because the deprecated query parameters keep the unprefixed names, beside
`source_document_id` and `eco_id`. Send the prefixed pair: it is the non-deprecated form and the
only one that can carry a drawing or ECO. No existing name shifted: 16 convenience + **793** generated, 17 shadowed, two more than
the 791 above. Both are reads, so the read-only catalog is 8 convenience + **320** generated. Neither
is on the AI-external allowlist. See [API.md → Parts](API.md#parts).

**Re-checked again on 2026-12-10 after the Part workspace tabs** (PR 3a, migration 141): one read was
added as a tool — `get_part_where_used` (`GET /parts/{part_id}/where-used`). Three existing list
tools gained arguments and kept their names: `work_orders_list_work_orders` (`part_id`,
`all_statuses`), `list_ecos` (`part_id`) and `list_documents` (`latest_only`); `upload_document` now
meets the 50 MB cap (**413**) and the file-extension allow-list (**415**). No existing name shifted:
16 convenience + **794** generated, 17 shadowed, one more than the 793 above. It is a read, so the
read-only catalog is 8 convenience + **321** generated. It is not on the AI-external allowlist, and an
AI-external token is refused **403** on the two new work-order list arguments. See
[API.md → Parts](API.md#parts).

**Re-checked again on 2026-12-10 after the Part History tab** (PR 3c, no migration): one read was
added as a tool — `get_part_history` (`GET /parts/{part_id}/history`). It returns changed field
NAMES only, never values. No existing name shifted: 16 convenience + **795** generated, 17 shadowed,
one more than the 794 above. It is a read under the Parts tag, so the read-only catalog is 8
convenience + **322** generated. It is not on the AI-external allowlist. See
[API.md → Parts → Part history](API.md#part-history).

**Re-checked again on 2026-12-10 after bulk "Attach files to BOM"** (PR 3d, no migration): no tool
was added or renamed. `upload_document` gained two optional arguments, `idempotency_key` and
`upload_batch_id` (UUID strings, **422** otherwise): an agent that retries an upload should send the
same `idempotency_key` so the retry returns the original document instead of publishing a second
one (see [API.md → Documents](API.md#documents)). The BOM read tools (`get_bom`, `explode_bom` and
the rest) now carry `component_part.drawing_number`. Counts unchanged by this change: 16 convenience + **795**
generated (with PR 3c's `get_part_history`), 17 shadowed.

**Re-checked again on 2026-12-10 after the part change log** (PR 4a, migration 142): three reads were
added as tools under the new `Part Change Log` tag — `list_part_change_log`
(`GET /parts/{part_id}/change-log`), `list_change_log` (`GET /part-change-log`) and
`get_change_log_entry` (`GET /part-change-log/{entry_id}`). The seven change-log writes (record,
edit, respond, implemented, verify, withdraw, supersede) are NOT tools: each is a person's judgment
and refuses every API token, so they are in `EXCLUDED_OPERATIONS`
(`catalog.PART_CHANGE_JUDGMENT_OPERATIONS`, §6.1). No existing name shifted: 16 convenience +
**798** generated, 17 shadowed, three more than the 795 above (PR 3c's `get_part_history` included).
All three are reads, so the read-only catalog is 8 convenience + **325** generated. None is on the AI-external allowlist (entry text carries
dimensions).

**Re-checked on 2026-12-10 after PR 4c** (record a change from a BOM line, no migration): the one new
route, `POST /parts/{part_id}/change-log` (record an engineering change from a line of the part's BOM,
optionally bumping the line's component revision), is a write and a person's judgment, so it joined
`EXCLUDED_OPERATIONS` with the other change-log writes (`catalog.PART_CHANGE_JUDGMENT_OPERATIONS`, now
eight, §6.1) and adds no tool. Counts unchanged: 16 convenience + **798** generated, 17 shadowed; no
existing name shifted.

**Re-checked again on 2026-12-10 after the change-log workbook import and export** (PR 4d, no
migration): one read was added as a tool, `export_part_change_log`
(`GET /parts/{part_id}/change-log/export`, the part's change log as an .xlsx in the retired
workbook's layout; a read-only or AI-external token is refused the file **403**). The two import
routes (`POST /part-change-log/import/preview` and `…/import/commit`) are NOT tools: loading the
workbook creates unit parts and BOM lines and attributes entries to people, Admin / Manager only,
and both refuse every API token, so they are in `EXCLUDED_OPERATIONS`
(`catalog.PART_CHANGE_IMPORT_OPERATIONS`, §6.1). No existing name shifted: 16 convenience +
**799** generated, 17 shadowed; the read-only catalog is 8 convenience + **326** generated. The
export is not on the AI-external allowlist. Laser nest parts (migration 143) add one generated
tool, `match_laser_nest_parts` (`POST /laser-nests/parts/match`, a pure read of the nest parts
matcher, so it is in no read-only or AI-external listing): **800** generated. The laser nest parts
backfill (PR 6c, no migration) adds three routes and no tool: `POST /laser-nests/parts/backfill/preview`,
`…/backfill/commit` and `…/backfill/commit-unit` re-read stored nest PDFs and record the parts a
planner accepted (or tag the assembly only), refuse every
API token and crew-station badge **403**, and are in `EXCLUDED_OPERATIONS`
(`catalog.LASER_NEST_PART_BACKFILL_OPERATIONS`, §6.1). Counts unchanged: 16 convenience + **800**
generated, 17 shadowed; no existing name shifted.

**Re-checked again on 2026-12-11 after the laser nest parts reads** (PR 6b, no migration): two reads
were added as tools — `get_part_nests` (`GET /parts/{part_id}/nests`, the laser nests that cut a
part: live parts-table links, then ledger history) and `list_unmatched_laser_nest_parts`
(`GET /laser-nests/parts/unmatched`, the planner worklist; Admin / Manager / Supervisor). No
existing name shifted: 16 convenience + **802** generated, 17 shadowed, two more than the 800 above.
Both are reads, so the read-only catalog is 8 convenience + **328** generated. Neither is on the
AI-external allowlist (the rows carry PDF reference text and quantities). Change-log entry reads
(`list_part_change_log`, `list_change_log`, `get_change_log_entry`) now carry `laser_nest_link`.

**Re-checked again on 2026-12-11 after the PR 6b review fixes** (no migration): the worklist's write
and the Replace dialog's read were added as tools — `update_laser_nest_part`
(`PUT /laser-nests/parts/{nest_part_id}`: assign, confirm or clear one stored row; Admin / Manager /
Supervisor, any API token refused 403, required audit) and `get_laser_nest_parts`
(`GET /laser-nests/{laser_nest_id}/parts`, one live nest's stored rows). No existing name shifted:
16 convenience + **804** generated, 17 shadowed. Only the read joins the read-only catalog: 8
convenience + **329** generated. Neither is on the AI-external allowlist.

**Re-checked again on 2026-12-11 after the AI fallback for nest PDFs with no text layer** (PR 6d, no
migration): two routes and no tool. `POST /laser-nests/parts/ai-read` (the import review) and
`POST /laser-nests/{laser_nest_id}/parts/ai-read` (the backfill screen) send a scanned nest PDF to the
model, refuse every API token and crew-station badge **403**, and are in `EXCLUDED_OPERATIONS`
(`catalog.LASER_NEST_PART_AI_READ_OPERATIONS`, §6.1). Counts unchanged: 16 convenience + **804**
generated, 17 shadowed; the read-only catalog unchanged at 8 convenience + **329** generated; no
existing name shifted.

**Re-checked on 2026-12-11 after the BOM-revision verbs** (unit change log PR 7b, no migration):
three writes were added and none is a tool. `POST /parts/{part_id}/customer-revision` (a new
customer revision: the revision bump, a copy of the active BOM to a draft at the new label, and the
part's open changes sent back for re-confirmation) and `POST /bom/{bom_id}/activate` (choosing which
BOM revision the part builds from) are a person's judgment about what the shop builds and refuse
every API token, so they are in `EXCLUDED_OPERATIONS` (`catalog.BOM_REVISION_OPERATIONS`, §6.1);
`POST /part-change-log/{entry_id}/reconfirm` joined the other change-log writes
(`catalog.PART_CHANGE_JUDGMENT_OPERATIONS`, now nine). Fifty-nine excluded routes; counts unchanged:
16 convenience + **804** generated, 17 shadowed; the read-only catalog unchanged at 8 convenience +
**329** generated; no existing name shifted.

**Re-checked again the same day after BOM revision compare and exports** (PR 7c, no migration): two
reads were added as tools, `compare_bom_revisions` (`GET /bom/compare`, two BOM revisions of one part
line by line; a pure read) and `export_bom` (`GET /exports/bom/export`, one BOM revision's lines as
CSV / XLSX, Admin / Manager, audited; a read-only or AI-external token is refused the file **403**).
No existing name shifted: 16 convenience + **806** generated, 17 shadowed. The read-only catalog is
8 convenience + **330** generated: `compare_bom_revisions` is among them, `export_bom` is not (its
`Data Export` tag is denied to read-only tokens). Neither is on the AI-external allowlist.

**Re-checked on 2026-12-11 after the kiosk floor suggestion** (PR 5a, no migration): the one new
route, `POST /shop-floor/operations/{operation_id}/change-suggestions` (a person at the kiosk suggests
a change to the part the operation's job builds), is a person's own words and refuses every API token,
so it is in `EXCLUDED_OPERATIONS` (`catalog.PART_CHANGE_FLOOR_OPERATIONS`, §6.1) and adds no tool.
Sixty excluded routes; counts unchanged: 16 convenience + **806** generated, 17 shadowed; the
read-only catalog unchanged at 8 convenience + **330** generated; no existing name shifted.

**Re-checked once more on 2026-12-11 after the floor "changed — verify" badge** (Unit Change Log PR 5b,
no migration): one read was added as a tool, `list_work_order_unverified_changes`
(`GET /part-change-log/work-orders/{work_order_id}/unverified`, the unverified engineering changes
that flag one work order, for the office chip). The floor flags themselves ride existing reads
(the kiosk queue, `my-active-job`, the operation documents read, `GET /work-orders/{id}`), so they
add no tool. No existing name shifted: 16 convenience + **807** generated, 17 shadowed; the
read-only catalog is 8 convenience + **331** generated; sixty excluded routes. The new read is not on
the AI-external allowlist.

**Re-checked on 2026-12-11 after part change notifications, Action Inbox items and comments** (Unit
Change Log PR 5c, no migration): the one new route,
`POST /shop-floor/operations/{operation_id}/change-suggestions/photo` (the optional photo a kiosk
suggestion names), exists only to feed a person's floor suggestion and refuses every API token, so it
joined `catalog.PART_CHANGE_FLOOR_OPERATIONS` (§6.1) and adds no tool. Comments on a change-log entry
ride the existing comment routes (`entity_type=part_change_entry`; the reads `list_record_comments`
and `get_record_watch_state` take it, the writes stay excluded), and the two new Action Inbox source
kinds ride the existing operations-inbox routes. Sixty-one excluded routes; counts unchanged: 16
convenience + **807** generated, 17 shadowed; the read-only catalog is 8 convenience + **331**
generated; no existing name shifted.

**Re-checked on 2026-12-11 after the kiosk's "my suggestions" read** (Unit Change Log PR 8, no
migration): the one new route, `GET /shop-floor/my-change-suggestions` (a person's own floor
suggestions and the office's answers, for the kiosk), is a read but refuses every API token, so a
tool would always 403; it joined `catalog.PART_CHANGE_FLOOR_OPERATIONS` (§6.1, now three) and adds no
tool. The exclusion matters even so: the HTTP door also takes a person's own access JWT, and without
it an agent on that JWT could read the person's suggestions and the office's answers. Sixty-two
excluded routes; counts unchanged: 16 convenience + **807** generated, 17 shadowed; the read-only
catalog is 8 convenience + **331** generated; no existing name shifted.

**Re-checked on 2026-12-11 after the BOM revision copy** (Unit Change Log PR 9, no migration): the one
new route, `POST /parts/{part_id}/bom-revision-copy` (a part's active BOM copied to a draft, inactive
BOM at the part's current revision, with no bump), is the same judgment as the customer revision's
copy and refuses every API token **403** (`API_TOKEN_BOM_REVISION`), so it joined
`catalog.BOM_REVISION_OPERATIONS` (§6.1, now three) and adds no tool. `create_new_revision` is
unchanged and still copies nothing: an agent can move a part to a new revision, only a person can copy
its BOM. Sixty-three excluded routes; counts unchanged (`--print-catalog` and `--print-catalog
--read-only`): 16 convenience + **807** generated, 17 shadowed; the read-only catalog is 8 convenience
+ **331** generated; no existing name shifted.

**Re-checked on 2026-12-12 after PR 10a, same-as part groups** (Unit Change Log PR 10a, migration
`145`): two reads were added as tools under the new `Part Same-As` tag, `get_part_same_as`
(`GET /parts/{part_id}/same-as`, the part's same-as group or `{group: null}`) and
`list_part_same_as_candidates` (`GET /parts/{part_id}/same-as/candidates`, parts a person MAY link,
with the hints that match; nothing proposed or ranked). Both are pure reads. The two writes,
`POST /parts/{part_id}/same-as` (link) and `POST /parts/{part_id}/same-as/unlink`, are a person's
assertion that two parts are the identical physical item and refuse every API token **403**
(`API_TOKEN_PART_SAME_AS`), so they are in `EXCLUDED_OPERATIONS` (`catalog.PART_SAME_AS_OPERATIONS`,
§6.1) and add no tool. The combined reads ride existing tools: `list_part_change_log` gained
`include_component` and `include_same_as`, `get_part_nests` gained `include_same_as` (input schema
only, still `additionalProperties: false`). Sixty-five excluded routes. No existing name shifted
(`--print-catalog` and `--print-catalog --read-only`): 16 convenience + **809** generated, 17
shadowed (825 tools); the read-only catalog is 8 convenience + **333** generated (both new reads are
in it: `Part Same-As` is not in `WERCO_MCP_READ_ONLY_DENY_TAGS`). Neither new read is on the
AI-external allowlist.

**Re-checked on 2026-12-12 after PR 10b, carry a change to same-as parts** (Unit Change Log PR 10b,
migration `146`): `POST /part-change-log/{entry_id}/carry` copies one recorded engineering change to
other members of its same-as group, each copy a new change attributed to the person who carried it,
on the unit that person picked, with a required reason. It refuses every API token **403**
(`API_TOKEN_PART_CHANGE`) and joined the other change-log writes in `EXCLUDED_OPERATIONS`
(`catalog.PART_CHANGE_JUDGMENT_OPERATIONS`, now ten, §6.1), so it adds no tool. The reads ride
existing tools with additive output fields only: every change-log entry gained
`carried_from_entry_id` / `carried_from_label`, `get_change_log_entry` gained `carried_from`,
`carried_to` and `carried_from_writer_ids`, and each `get_part_where_used` row gained
`bom_is_active`. Sixty-six excluded routes. Counts unchanged and no existing name shifted
(`--print-catalog` and `--print-catalog --read-only`): 16 convenience + **809** generated, 17
shadowed (825 tools); the read-only catalog is 8 convenience + **333** generated.

**Re-checked on 2026-12-12 after PR 11, carry open changes on every revision bump** (Unit Change Log
PR 11, **no migration**): every revision change now sends the part's open all-units engineering
changes (`status = recorded`, whatever revision they were recorded at) back to
`needs_reconfirmation`, from inside the one revision writer, so `create_new_revision`
(`POST /parts/{part_id}/revision`) does it too. Its input schema is unchanged; its output grows one
field, `carried_forward_entry_ids` (a strict superset of the part). Owner decision Q2 (B),
2026-12-11: a **full API token** — the credential an agent holds — may still call
`create_new_revision` on a part with **nothing** to carry, exactly as before; when the part has
anything to carry the call is refused **403** `API_TOKEN_REVISION_CARRY` before anything is written,
returned verbatim as an `is_error` result. An agent on a person's own JWT carries like the person.
One read was added as a tool, `get_revision_carry_preview`
(`GET /parts/{part_id}/revision-carry-preview`, under the `Parts` tag): the pure-read list of the
changes the next revision change would carry (`entry_ids`, `count`, `labels`) plus
`token_would_be_refused`, so an agent should call it before `create_new_revision` and hand a
non-empty set to a person. It is in the read-only catalog and is not on the AI-external allowlist.
The customer revision and the change-log component bump carry too but stay excluded; nothing new was
excluded (sixty-six excluded routes). No existing name shifted (`--print-catalog` and
`--print-catalog --read-only`): 16 convenience + **810** generated, 17 shadowed (826 tools), one
more than the 809 above; the read-only catalog is 8 convenience + **334** generated. See
[API.md → Parts → Open changes go back for re-confirmation](API.md#revision-carry-forward).

**Re-checked on 2026-12-12 after PR 13, re-confirm on the floor** (Unit Change Log PR 13, **no
migration**): no route was added and catalog membership is unchanged; verify stays excluded
(`catalog.PART_CHANGE_JUDGMENT_OPERATIONS`). Payload fields only: every floor "changed — verify"
flag gains `status` (`recorded` | `needs_reconfirmation`) and `revision` (the revision the change
was recorded at), on `get_work_order`, `get_work_order_by_number`, `get_work_center_queue`,
`get_my_active_job` and `get_operation_documents`, and the entries of
`list_work_order_unverified_changes` may now be `needs_reconfirmation` (on an old-revision job). Rows
of `list_part_change_log` and `list_change_log` gain `old_revision_verifications` (`null` on
`get_change_log_entry`). The work-order reads still return `engineering_changes: null` to an
AI-external token. Route docstring edits change the OpenAPI descriptions of the revision and carry
preview routes; the first paragraph, which is the tool description, is unchanged for
`create_new_revision`. Counts unchanged and no existing name shifted (`--print-catalog` and
`--print-catalog --read-only`): 16 convenience + **810** generated, 17 shadowed; the read-only
catalog is 8 convenience + **334** generated. See
[API.md → Parts → Old-revision jobs](API.md#part-change-floor-badge-old-revision).

**Re-checked on 2026-12-14 after the work-order change-part verbs** (**no migration**): two writes
were added and neither is a tool. `POST /work-orders/{work_order_id}/change-part` and
`POST /work-orders/bulk-change-part` move work orders onto another part with a person's typed reason
and refuse every API token, so they are in `EXCLUDED_OPERATIONS` (`catalog.PART_CHANGE_OPERATIONS`,
§6.1). Sixty-eight excluded routes; counts unchanged and no existing name shifted (`--print-catalog`
and `--print-catalog --read-only`): 16 convenience + **810** generated, 17 shadowed; the read-only
catalog is 8 convenience + **334** generated. See
[API.md → Work Orders → Changing a work order's part](API.md#changing-a-work-orders-part).

**Re-checked on 2026-12-20 after the first-day / first-shift checklist** (migration `153`): four
self-scoped routes were added as tools. `get_my_first_day_checklist` / `save_my_first_day_checklist`
(`GET`/`PUT /first-day-checklist`, tag `First Day Checklist`) and the kiosk aliases
`get_kiosk_first_shift_checklist` / `save_kiosk_first_shift_checklist`
(`GET`/`PUT /shop-floor/first-shift-checklist`, tag `Shop Floor`). The catalog is role-keyed and
grants nothing; saves write only the caller's own row. No existing name shifted (`--print-catalog`
and `--print-catalog --read-only`): 16 convenience + **818** generated, 17 shadowed (834 tools);
the read-only catalog is 8 convenience + **338** generated (the two GETs). See
[API.md → First-day checklist](API.md#first-day-checklist).
**Re-checked on 2026-12-21 after the self-scoped tour-completion routes** (`list_my_tour_completions`,
`complete_my_tour`, `reset_my_tour_completions`): 16 convenience + **821** generated, 17 shadowed
(837 tools). The read-only catalog stays 8 convenience + **338** generated.

**Re-checked on 2026-12-21 after the hire-invite reissue** (`reissue_user_invite`,
`POST /users/{user_id}/invite`): one generated write was added on top of the tour-completion
routes. The public invite preview and accept routes stay unauthenticated and are not tools. No
existing name shifted (`--print-catalog` and `--print-catalog --read-only`): 16 convenience +
**822** generated, 17 shadowed (838 tools); the read-only catalog is unchanged at 8 convenience +
**338** generated. See [API.md → Users (Admin)](API.md#users-admin).

**Re-checked on 2026-12-21 after Wave 3 slice W3.1 master-data guardrails.** Eight generated
tools were added: `match_material_sku`, `material_near_duplicates`, `preview_material_sku`,
`bulk_tag_bom_items`, `list_laser_thickness_routes`, `create_laser_thickness_route`,
`update_laser_thickness_route`, and `delete_laser_thickness_route`. No existing name shifted
(`--print-catalog` and `--print-catalog --read-only`): 16 convenience + **830** generated, 17
shadowed (846 tools). The two material reads join the read-only catalog (8 convenience +
**340** generated); the Admin Settings thickness list stays off it because that tag is on the
read-only deny list. See [API.md](API.md) for the new doors.

**Re-checked on 2026-12-22 after laser nest assembly Phase 2** (migration 155): one generated
read was added — the nests-with-no-assembly worklist (`GET /laser-nests/no-assembly`) — and the
two office writes (`POST /laser-nests/{laser_nest_id}/unit`, `POST /work-orders/{work_order_id}/link-parent`)
joined `EXCLUDED_OPERATIONS` (§6.1, `catalog.LASER_NEST_UNIT_OPERATIONS`). No existing name shifted
(`--print-catalog` and `--print-catalog --read-only`): 16 convenience + **831** generated, 17
shadowed (847 tools). The new read joins the read-only catalog (8 convenience + **341** generated).
See [API.md → Laser Nests](API.md#laser-nests).

**Re-checked on 2026-12-22 after per-company feature flags** (migration 159): one generated
read was added — `GET /companies/me/feature-flags` — and the Admin write
(`PUT /companies/me/feature-flags/{flag_key}`) joined `EXCLUDED_OPERATIONS` (§6.1,
`catalog.FEATURE_FLAG_OPERATIONS`). No existing name shifted
(`--print-catalog` and `--print-catalog --read-only`): 16 convenience + **832** generated, 17
shadowed (848 tools). The new read sits under `Company Management`, which the read-only deny
list carries, so the read-only catalog is unchanged at 8 convenience + **341** generated.
See [API.md → Company (self-service)](API.md#company-self-service).

**Re-checked on 2026-12-22 after Flow Cockpit**: one Work Orders read, `get_flow_cockpit`
(`GET /work-orders/flow-cockpit`; stale drafts, late-risk, and KPI counts, a pure read that never
reconciles), was added, and the two bulk draft writes (`POST /work-orders/bulk-cancel`,
`POST /work-orders/bulk-archive`) joined `EXCLUDED_OPERATIONS` (§6.1). No existing name shifted:
16 convenience + **833** generated, 17 shadowed (849 tools). The new read joins the read-only
catalog (8 convenience + **342** generated). It is not on the AI-external allowlist. See
[API.md → Work Orders](API.md#work-orders) → "Flow Cockpit".

**Re-checked on 2026-12-22 after one-tap Andon with escalation SLAs** (Lean Phase 2a, migration
`157`): five generated tools were added — `list_andon_calls` (`GET /shop-floor/andon`),
`raise_andon_call` (`POST /shop-floor/andon/raise`), `list_andon_board`
(`GET /work-order-blockers/andon`), `respond_andon_call`
(`POST /work-order-blockers/{blocker_id}/respond`), and `update_andon_always_notify`
(`PUT /admin/settings/andon-always-notify`). No existing name shifted
(`--print-catalog` and `--print-catalog --read-only`): 16 convenience + **837** generated, 17
shadowed (853 tools). The two Andon reads join the read-only catalog (8 convenience +
**344** generated). `update_andon_always_notify` carries the denied `Admin Settings` tag, so it
stays off the read-only catalog. See [API.md](API.md) → Andon.

**Re-checked on 2026-12-22 after merging one-tap Andon onto per-company feature flags**
(migration 159): the feature-flag read `GET /companies/me/feature-flags` is the one generated
tool this branch adds on top of Andon, and the Admin write stays in `EXCLUDED_OPERATIONS`.
No existing name shifted (`--print-catalog` and `--print-catalog --read-only`): 16 convenience +
**838** generated, 17 shadowed (854 tools). The feature-flag read sits under `Company Management`,
which the read-only deny list carries, so the read-only catalog stays 8 convenience +
**344** generated. See [API.md → Company (self-service)](API.md#company-self-service).

Generated names are derived, not curated — re-run the command after changing a router before
quoting a name in a prompt.
`backend/tests/test_mcp_docs_names.py` checks every tool name this file, `CLAUDE.md` and `API.md`
quote against the live catalog, so a name that shifts fails CI instead of going stale here.

---

## 1. What it is, and what it is not

**It is:**

- **The same backend as the UI.** A tool call becomes an HTTP request to `app.main:app` — in
  process over `httpx.ASGITransport`, or over HTTPS to a deployed API — carrying the caller's own
  bearer token. The request passes the full middleware stack and the route's own dependencies
  (`get_current_user`, `get_current_company_id`, `require_role`, `get_audit_service`). **The router
  is the RBAC, tenancy and audit boundary**; nothing in `app/mcp/` imports a service or builds a
  user. Its database reads are the door's API-token row check (§4) and, for an AI-external token,
  the company's AI-egress switch. They decide whether a credential is still live and how far its
  token narrows it (§4.1, §4.2), and never widen anything.
- **OpenAPI as the catalog.** Generated tools are built from `app.openapi()` at startup — the same
  dict Swagger renders in non-production. A router that ships tomorrow is a tool tomorrow, with no
  list to update. (`app.openapi()` builds the document in process even in production, where the
  served `/api/openapi.json` route is deliberately disabled; the catalog does not re-enable it.)
- **Reads broad, writes real.** 68 of the API's 73 tags are in (re-counted 2026-11-13). Data Export, Users, Audit,
  Admin Settings, Platform Administration and Company Management are included: their own
  `require_role` gates and audit rows are the control, not the catalog. A **read-only** API token
  is the exception: those tags, and the others in `WERCO_MCP_READ_ONLY_DENY_TAGS`, are hidden
  from it and refused (§4.1).

**It is not:**

- **A god token or a new role.** There is no MCP identity. Every call carries a real ERP user's
  bearer — an access JWT, or an API token bound to one user (§4); a 401 or 403 from the route is returned verbatim (`is_error=true`, body carries
  `status` and the server's `detail`). Nothing here widens exports, bypasses `require_role` or adds
  a permission — see [RBAC_PERMISSIONS.md → MCP / agent access](RBAC_PERMISSIONS.md#mcp--agent-access).
- **A service-call shortcut.** Calling `services/` directly with a hand-built user would skip the
  tenant scoping, the audit rows and the optimistic-locking 409s the routers provide. Every one of
  those is a compliance invariant (`CLAUDE.md` → Compliance-critical invariants), so the package
  refuses the shortcut structurally: it has no way to reach a service.
- **HTTP-to-self.** The in-process executor dispatches into the ASGI app object without a socket.
  It is not a loopback HTTP call, so it needs no extra port, no self-signed TLS and no allowance in
  `ALLOWED_HOSTS`; the caller's `Host` is forwarded when there is one, and the first non-`*`
  `ALLOWED_HOSTS` entry (else `localhost`) is used when there is not.
- **A shop-floor automaton.** Clock-in / start / complete tools are the real routes (`clock_in`,
  `shop_floor_start_operation`, `shop_floor_complete_operation`, …). No quantity is invented, and
  the only automatic completion is the app's own: a `clock_out` whose good count reaches every unit
  that can reach the operation completes it, exactly as at the kiosk (its result's
  `operation_status` is then `"complete"` — the instructions tell the agent to check it before
  calling a complete tool). The same gates (labor-record requirement, predecessor gating, 409 on a
  stale version, **409 on a draft or on-hold work order**) apply, and so does the role gate:
  `shop_floor_start_operation` and `shop_floor_complete_operation` need Admin / Manager /
  Supervisor / Operator / Quality, so a Viewer's or Shipping user's token is refused **403**
  (owner decision P0.4, 2026-11-13), while `clock_in` and `clock_out` still accept any role. `clock_in`,
  `shop_floor_start_operation`, `work_orders_start_operation` and completing a READY operation are
  refused on a job that is not released (`release_work_order` first) or is on hold
  (`work_orders_resume_work_order` first). **Nothing closes short** (owner ruling 1):
  `shop_floor_complete_operation` closes at the good the floor already recorded and is refused
  **409** while any unit is unaccounted. An **API token** may not report scrap through any tool and
  may not close work short through any completion tool (owner decision 2026-11-07 — only a person
  declares scrap), and — this PR's extension — may not change a scrap reason, book more good than
  the floor counted, edit an operation's or a work-order header's counts, correct a count with
  either reduce-production tool, or lower an order (or a laser nest's planned runs) once work is
  recorded (**403**; the full list is
  §4); good-only reports, zero-scrap clock-outs and full-count closes still work. The agent
  instructions say what to do with that 409: leave the work open
  and tell the user — never invent scrap, a reason or a quantity to make a close succeed.

---

## 2. Architecture

```
backend/app/mcp/
  naming.py       pure: operationId -> function name, tag slugs, collision policy, 64-char fit
  catalog.py      pure: app.openapi() -> GeneratedTool list ($ref inlining, param/body mapping,
                  descriptions, annotations, EXCLUDED_TAGS / EXCLUDED_OPERATIONS / PUBLIC_OPERATIONS,
                  the two coverage guards uncovered_tags + unaccounted_operations, catalog_summary)
  results.py      pure: HTTP outcome -> CallToolResult (JSON/text/blob, caps, error shape)
  auth.py         AuthContext; TokenSource (static -> refresh -> password login); ErpTokenVerifier
                  (an access JWT by signature, an API token by its api_tokens row)
  executor.py     InProcessExecutor (httpx.ASGITransport into app) / RemoteExecutor (HTTPS)
  convenience.py  the 16 hand-written tools + SHADOWED_OPERATIONS (17 raw routes they replace)
  people_only.py  people_only_refusal(): Hank task kinds an agent never runs, on any credential (§4.3)
  server.py       build_server(): registry, per-call auth, jsonschema validation, dispatch
  http.py         McpDoor + mount_mcp(app): the Streamable HTTP door at WERCO_MCP_HTTP_PATH
  __main__.py     python -m app.mcp: stdio bridge, dev HTTP server, --print-catalog
```

Two executors, one contract (`Executor.request(method, path, query, json, files, form, auth)`):

- **`InProcessExecutor(app)`** — `httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(caller_ip, 0)))`.
  A fresh transport per call on purpose: the `client` tuple is what the app's per-IP rate limiter
  keys on, so it must be *this* caller's address (the MCP HTTP caller's IP on the door,
  `127.0.0.1` on stdio) rather than one process-wide bucket every agent would share.
- **`RemoteExecutor(base_url)`** — real HTTPS to `WERCO_ERP_URL` (TLS verified, no redirects),
  for the stdio bridge running on a developer's or agent host's machine.

Both send what the SPA's Axios client sends — `Authorization: Bearer …`, `Accept: application/json, */*`,
`X-Requested-With: XMLHttpRequest`, `User-Agent: werco-mcp/<app version>` — and **neither ever sets
`Origin` or `Referer`**: the CSRF middleware enforces its browser rules only when one of those is
present, and an in-process dispatch is not a browser. Timeout is 120 s (a nest import can run long).

A **401 is retried once after a token refresh, and only for a bridge-side token** (`AuthContext.token_source`
set). A door caller's 401 passes straight through — their token is theirs to renew — and the
refresh/login exchanges go out with no auth at all, which is what keeps the retry from recursing.

---

## 3. Running it

### 3.1 The Streamable HTTP door (production shape)

The door is served **on the API host** at `WERCO_MCP_HTTP_PATH` (default `/mcp`), and it is **off by
default**. With `WERCO_MCP_HTTP_ENABLED=false` `mount_mcp(app)` returns `None` and touches nothing —
the API is byte-identical to a build without the package.

```bash
WERCO_MCP_HTTP_ENABLED=true          # the only switch needed
WERCO_MCP_HTTP_PATH=/mcp             # absolute path; "/", /api/*, /health/* and /docs/* refused
WERCO_MCP_HTTP_RATE_LIMIT=300/minute # per-IP ceiling on the door path itself (see the table)
```

What you get when it is on (all in `app/mcp/http.py` and `app/main.py`):

| Property | Detail |
|---|---|
| Route | A Starlette **`Route` at the exact path**, not a `Mount` (`Mount` answers a bare `POST /mcp` with a 307 to `/mcp/`, which MCP clients do not follow). Hidden from the OpenAPI schema. **`GET` → 405 `Allow: POST`**: a stateless door has no server-push stream to open, and answering it up front keeps the app's `GZipMiddleware` from holding an SSE response's headers for the transport's first 15 s keepalive. The path is refused at boot under `/api`, `/health` and `/docs`, and `mount_mcp` fails the boot if any existing route already serves it — a door on an occupied path would never be reached while `main.py` waived the JSON body cap for that route by path string. |
| Session model | **Stateless** (`stateless=True`, one transport per POST, no session id) with plain JSON responses (`json_response=True`). Railway runs `uvicorn --workers ${WEB_CONCURRENCY:-2}`; a session pinned to one worker's memory would break on the next request. Clients send `Accept: application/json, text/event-stream` and may call `tools/list` / `tools/call` without a prior `initialize`. |
| Auth at the door | `AuthenticationMiddleware(BearerAuthBackend(ErpTokenVerifier))` → `AuthContextMiddleware` → `RequireAuthMiddleware`. No bearer, an invalid/expired token, a non-`access` token or a **kiosk-scoped** token → one clean **401 + `WWW-Authenticate`** before any JSON-RPC is parsed. (The chain is assembled by hand: in mcp 2.1.1 `Server.streamable_http_app(token_verifier=…)` only installs the backend that consults the verifier when a full OAuth `AuthSettings` is also passed.) |
| Auth per call | `server.resolve_auth` re-reads the `Authorization` header on every `tools/call`, re-verifies it, and forwards the request's `client.host` and `Host` to the executor. Auth is resolved **before** argument validation on purpose. |
| Body cap | The app's `MAX_JSON_BODY_BYTES` (256 KB) is **waived for exactly this path** (exact match, only while the door is enabled). A nest PDF arrives base64-encoded *inside* the JSON-RPC envelope, so the SDK's `RequestBodyLimitMiddleware` bounds it at **`WERCO_MCP_MAX_UPLOAD_BYTES`** (default 25 MB) instead — **413** over it, before parsing. |
| Rate limit | **Two tiers.** The door is registered with the app limiter's `exempt` mechanism, so the **default** limit (100/60 s per IP) is waived on `/mcp` and a tool call is charged **once**, on the **inner** route it dispatches — keyed on the MCP caller's IP, exactly like the SPA rather than at half rate; per-path limits on the inner routes (e.g. the standalone laser preview/import 10/min) still apply. The door **path** then carries its own ceiling, `WERCO_MCP_HTTP_RATE_LIMIT` (default 300/minute per IP, enforced by the app's per-path limiter, kept above the default so it never binds a tool call): it bounds the requests that dispatch nothing inward and would otherwise be unmetered — `tools/list` (~0.5 MB of JSON per call), `initialize`, schema-rejected calls and unauthenticated 401 probes. |
| DNS-rebinding guard | The SDK's own guard is off (`TransportSecuritySettings(enable_dns_rebinding_protection=False)`); Host/Origin pinning is the app's job (`TrustedHostMiddleware`, CSRF). |
| Lifespan | The SDK's session manager runs in a task group that must outlive every request, and Starlette never runs a sub-app's lifespan, so `main.py`'s own `lifespan` enters `app.state.mcp_door.lifespan()`. Each entry builds a fresh session manager (the SDK allows one `run()` per instance — that is what lets the test suite re-enter it per `TestClient`). A request to the door before the lifespan is entered gets **503** `MCP door is not running`. |

Deployment notes: [DEPLOYMENT_RUNBOOK.md → Enabling the MCP door](DEPLOYMENT_RUNBOOK.md#enabling-the-mcp-door-optional).

### 3.2 The stdio bridge: `python -m app.mcp`

The bridge speaks MCP on **stdin/stdout** and is what an agent spawns locally. Its mode is decided
by the environment:

| `WERCO_ERP_URL` | Mode | What it needs |
|---|---|---|
| set (`https://<api-host>`) | **REMOTE** — tools go over HTTPS to that deployment | Credentials in `WERCO_ERP_*` (§4). The catalog is still built locally from `app.openapi()`, so `app.main` must import: any *missing* `DATABASE_URL` / `SECRET_KEY` / `REFRESH_TOKEN_SECRET_KEY` / `ENVIRONMENT` / `RATE_LIMIT_ENABLED` is defaulted to a placeholder that is never used for anything (no connection is opened; the remote server signs the tokens). A value already set is never overridden. |
| unset | **IN-PROCESS** — tools dispatch into the local app object | The real environment: a `DATABASE_URL`, the real `SECRET_KEY`. Dev only. |

```bash
cd backend
# Remote bridge against a deployed API (the normal shape)
WERCO_ERP_URL=https://<api-host> WERCO_ERP_EMAIL=<assistant-user@yourshop.com> WERCO_ERP_PASSWORD=<password> \
  .venv311/bin/python -m app.mcp

# Same, with a long-lived API token (the standing credential: never expires unless issued with a
# lifetime, never 401s until an Admin revokes it -- no refresh, no login; §4)
WERCO_ERP_URL=https://<api-host> WERCO_ERP_TOKEN=<api token> .venv311/bin/python -m app.mcp

# Same, with a 15-minute access + refresh token pair (the bridge rotates it on 401)
WERCO_ERP_URL=https://<api-host> WERCO_ERP_TOKEN=<access token> WERCO_ERP_REFRESH_TOKEN=<refresh token> \
  .venv311/bin/python -m app.mcp

# The catalog as JSON — no token, no database, no WERCO_ERP_URL needed
.venv311/bin/python -m app.mcp --print-catalog > catalog.json

# The catalog a READ-ONLY API token is shown (§4.1)
.venv311/bin/python -m app.mcp --print-catalog --read-only > catalog-read-only.json
```

CLI flags: `--transport stdio|http` (default `stdio`, or `WERCO_MCP_TRANSPORT`), `--host` / `--port`
(HTTP only; defaults `WERCO_MCP_HOST` / `WERCO_MCP_PORT`, else `127.0.0.1:8765`), `--print-catalog`,
`--read-only` (only together with `--print-catalog`; alone it is a usage error, exit 2).

**stdout is the wire.** The app's own logging handler writes to `sys.stdout`
(`app/core/logging.py`), which would corrupt the protocol on import; the CLI captures the real
stdout first and re-points `sys.stdout` at stderr *before* importing `app.main`, so everything the
process prints — the app's startup log line included — lands on stderr, and the SDK is handed the
captured wire explicitly. `LOG_LEVEL` controls the stderr logger.

`--transport http` is a **dev-only** local Streamable HTTP server (a bare Starlette app with the
same `McpDoor`). In REMOTE mode its door verifier is a pass-through that only insists a bearer token
is *present* — this process cannot verify tokens a different deployment signed, so the remote
routes authenticate every call; in IN-PROCESS mode it uses the real `ErpTokenVerifier`.

`--print-catalog` prints:

```json
{
 "server": "werco-erp",
 "version": "1.0.0",
 "convenience_tools": [{"name": "...", "description": "...", "annotations": {...}}],
 "generated_tools":   [{"name": "...", "method": "GET", "path": "/api/v1/...", "tag": "...",
                        "function": "...", "annotations": {...}, "deprecated": false}],
 "shadowed_operations": [["GET", "/api/v1/inventory/"], ...],
 "counts": {"convenience": 15, "generated": 781, "shadowed": 16}
}
```

`--print-catalog --read-only` prints the same keys filtered to what a read-only token is shown
(tools that only read, under no tag in `WERCO_MCP_READ_ONLY_DENY_TAGS`), with the counts
recomputed (`"convenience": 8, "generated": 301` on 2026-11-16), plus `"scope": "read_only"` and
the `"deny_tags"` applied. Without `--read-only` the output is the full catalog with the keys
above, as before. There is no flag for the AI-external catalog; §4.2 lists it.

### 3.3 Client configuration

The committed example is `.cursor/mcp.json.example`: copy it to the git-ignored `.cursor/mcp.json`,
fill in the placeholders, and **keep ONE of its two entries** — they expose the same catalog; the
HTTP entry needs the door enabled on the server, the stdio entry does not. The file is exactly
Cursor's `mcpServers` map and nothing else: no comment keys, because Cursor's schema does not define
them and some clients reject unknown keys, so the guidance lives here instead (a test holds the
file to that shape). Placeholders only — never commit a token or a password.

**Cursor / any Streamable-HTTP client (Grok Bot included)** — one URL plus a bearer header. The
server side needs `WERCO_MCP_HTTP_ENABLED=true` (§3.1) and nothing else; where the URL and header
go is the client's business:

```json
{
  "mcpServers": {
    "werco-erp": {
      "url": "https://<your-api-host>/mcp",
      "headers": { "Authorization": "Bearer <ERP_API_TOKEN>" }
    }
  }
}
```

The token is an **API token** — a long-lived, revocable bearer bound to one real user, minted by an
Admin with `POST /api/v1/api-tokens/` ([API.md → API tokens](API.md#api-tokens-bots-and-mcp-clients));
a dedicated user such as *Werco Assistant* is recommended (§4). It never expires unless issued with
a lifetime and never answers 401 until an Admin revokes it, so an HTTP client needs no refresh and
no login. A normal **15-minute** access token works in the same header, but then the client must
renew it itself (`POST /api/v1/auth/refresh`, or log in again) — the stdio bridge below does that
for you; the door does not.

**Claude Code** — either the door, registered from the CLI:

```bash
claude mcp add --transport http werco-erp https://<your-api-host>/mcp \
  --header "Authorization: Bearer <ERP_API_TOKEN>"
```

or the stdio bridge — with the same API token, or with a password login the bridge manages itself
(§4):

```bash
claude mcp add werco-erp \
  -e PYTHONPATH=/absolute/path/to/Werco-ERP-MES/backend \
  -e WERCO_ERP_URL=https://<your-api-host> \
  -e WERCO_ERP_TOKEN=<ERP_API_TOKEN> \
  -- /absolute/path/to/Werco-ERP-MES/backend/.venv311/bin/python -m app.mcp
```

**stdio bridge (Cursor spawns the process; works for any client that launches a command):** the
client runs `python -m app.mcp`, which speaks MCP on stdio and calls the deployed API over HTTPS.

```json
{
  "mcpServers": {
    "werco-erp-stdio": {
      "command": "/absolute/path/to/Werco-ERP-MES/backend/.venv311/bin/python",
      "args": ["-m", "app.mcp"],
      "env": {
        "PYTHONPATH": "/absolute/path/to/Werco-ERP-MES/backend",
        "WERCO_ERP_URL": "https://<your-api-host>",
        "WERCO_ERP_TOKEN": "<ERP_API_TOKEN>"
      }
    }
  }
}
```

Credentials: set `WERCO_ERP_TOKEN` to an **API token** (as above — the standing credential, no
refresh needed), **or** `WERCO_ERP_EMAIL` + `WERCO_ERP_PASSWORD`, **or** a 15-minute access +
refresh token pair `WERCO_ERP_TOKEN` + `WERCO_ERP_REFRESH_TOKEN`; with the last two the bridge
refreshes or re-logs-in on 401 by itself (§4). Leave `WERCO_ERP_URL` unset **only** to dispatch into a local database (dev,
§3.2). `PYTHONPATH` is what lets `python -m app.mcp` import the `app` package from wherever the
client starts the process, so no working directory is assumed: Cursor's documented schema is
`command` / `args` / `env` only, and in remote mode the bridge reads no `.env` file (it sets its own
placeholders, §3.2), so a `cwd` key would add nothing.

The HTTP door and the bridge expose the **same catalog**; pick the HTTP entry when the door is
enabled on the server, the stdio entry when it is not (or when you want to log in with a password
and let the bridge manage the session — §4).

---

## 4. Auth model

**Every call is a real ERP user.** The bearer is one of two user credentials, and nothing else: a
normal access JWT (`type=access`, **15 minutes**, verified by `app.core.security.verify_token` — the
same function the routes use), or a long-lived **API token** (`type=api`, minted by an Admin with
`POST /api/v1/api-tokens/`, bound to one user and anchored to an `api_tokens` row that
`api_token_service.check_api_token` re-reads on every request — not revoked, not past the row's
`expires_at`, claims equal to the row, user active). Either way the route authenticates it exactly
as it would the SPA's request: tenancy comes from the token's active company (for an API token, the
company pinned on its row), `require_role` decides, and every write is audited as that user. The
API token is the credential to give a standing agent: it never expires unless issued with a
lifetime, never 401s until revoked, and is fenced (**403** `"API token cannot access this
resource"`) from every `/auth` and `/api-tokens` route — so it can never refresh, switch company,
or mint, list or revoke tokens, including through the three tools that front those routes
(`create_api_token`, `list_api_tokens`, `revoke_api_token`: Admin only, with an interactive JWT).
The fence blocks those direct verbs only: an **Admin**-held token is still an Admin on `/users`
(`create_user`, `update_user`, `reset_user_password`), so the bound user's role is the real
boundary. Credential rules sit on top of the role, whatever the user's role — a standing API
token does not make these judgments; a person does (the one full list is linked just after this
list):
- **An API token may not declare scrap (owner decision 2026-11-07).** Only a person — at the kiosk,
  with a crew Employee ID, or signed in at a desk — declares scrap, because a scrap count is quality
  evidence someone has to have seen. Every tool whose call would raise a recorded scrap quantity
  answers **403** `"Scrap must be reported by a person (at the kiosk, with a crew Employee ID, or signed in
  at a desk), not an API token: a scrap count is quality evidence someone has to have seen. Record
  good pieces only, or leave the work open for that person."` and writes nothing: `clock_out`,
  `report_operation_production` (with or without `open_ncr`), `prepare_task` / `execute_task` for a
  `report_production` task, `shop_floor_complete_operation`, `work_orders_complete_operation`,
  `work_orders_complete_work_order`, `work_orders_update_operation` and `update_work_order`. Any
  positive scrap counts, however small — there is no rounding tolerance, so a `5e-10` is refused
  like a `5`. The same call with no new scrap — a good-only report, a zero-scrap clock-out, a
  full-count close, re-sending the recorded scrap value exactly as read — works as before.
  **Nor change a scrap reason** (this PR's extension of the same decision: re-categorizing scrap a
  person declared is the same evidence) — the same **403**, even with no new scrap, from `clock_out`
  sending a `scrap_reason` / `scrap_reason_code_id` that differs from the one on its own time entry,
  `update_work_order` changing `scrap_reason`, `work_orders_complete_work_order` re-sending the
  recorded header scrap with a different reason or code (or with none over a recorded one), and
  `work_orders_update_operation` changing `scrap_reason`. Send no reason, or the stored one.
- **Nor close work short** (the same decision: a token keeps only the full-count close) —
  `shop_floor_complete_operation` / `work_orders_complete_operation` on a short close whose scrap is
  already on record, and `work_orders_complete_work_order` below the order, answer **403**
  `"Closing work short must be done by a person signed in to the app, not an API token."`.
- **Nor make the related count judgments** (this PR's extension of the same rule; the owner was
  asked about scrap, not these): good above the floor's record (`work_orders_complete_operation`,
  `work_orders_complete_work_order`), any other count edit through `work_orders_update_operation`,
  any change to the header's `quantity_complete` / `quantity_scrapped` through `update_work_order`
  (either direction), **every** correction through `reduce_operation_production` or
  `reduce_operation_production_office` (a re-stamp that would set a declared short answers the
  short-close text above), lowering `quantity_ordered` (`update_work_order`) once work is
  recorded (labor alone counts), and lowering a nest's `planned_runs` (`update_laser_nest`) once work
  is recorded on that nest answer **403**
  `"Recording more good than the floor counted, editing an operation's counts, or lowering the order
  after work was recorded must be done by a person signed in to the app, not an API token."`.
  Re-importing a package (`import_laser_nest_package` with a `work_order_id`) onto a laser job
  whose nest operations have recorded work, or whose header already carries good or scrap — the
  import replaces those operations and zeroes the header — answers **403** with its own text:
  `"Re-importing a nest package replaces nests that already have recorded work (good, scrap, a start
  or labor) and resets the job's counts, so it must be done by a person signed in to the app, not an
  API token. Leave the re-import for that person."`.
- **Nor close an AI action card** (owner ruling 3): `accept_ai_recommendation` on an action card
  (record-only, "Mark handled") answers **403** to an API token, and AI Accept & apply is not a tool
  at all.
- **Nor record a quality approval** (the lead's design decision of 2026-11-13, applying the same
  principle; not an owner ruling): `approve_car_quality` answers **403** `"A standing API token
  cannot record a CAR's quality approval. A person signed in to the app must record it."` and
  `record_fai_customer_approval` answers **403** `"A standing API token cannot record an FAI's
  customer approval. A person signed in to the app must record it."`, both before any write. The
  same applies to the judgments around them: `update_fai` setting a final status (`passed`,
  `failed`, `conditional`) answers **403** `"A standing API token cannot record an FAI's final
  disposition. …"`, and `create_car` / `update_car` filling or changing a vendor or customer
  approval box answers **403** `"A standing API token cannot record or change a CAR's vendor or
  customer approval. …"`. The NCR / CAR records change (2026-11-19, migration 127; a design
  decision, not an owner ruling) adds three more: `update_ncr` changing `disposition` or any
  `concession_*` field answers **403** `"A standing API token cannot record an NCR's disposition or
  customer concession. …"`, `record_ncr_reverification` answers **403** `"A standing API token
  cannot record an NCR's re-verification. …"`, and `record_car_effectiveness` answers **403** `"A
  standing API token cannot record a CAR's effectiveness verification. …"`, all before any write.
  Since a rework / repair NCR closes only on a recorded conforming re-verification and a corrective
  CAR only on a recorded effective result, an agent on a token cannot finish those closures alone.
  The reads beside them (`get_car_pdf`, `list_fai_log`) stay open; a read-only token is still
  refused `get_car_pdf`'s PDF bytes (§4.1).
- **Nor post a Hank note** (owner decision 2026-11-16 — a note is a work-order comment, and a
  comment is a person's own words): the API refuses an API token **403** `"A comment is a person's
  own words: an API token cannot post, edit or delete comments or change who is watching a record.
  Sign in to the app."` at `POST /hank/tasks` and its execute route (the routes behind
  `prepare_task` / `execute_task`) for an `add_note` task, and never lists the kind in a token's
  capabilities. Through MCP the door's own refusal (§4.3) answers before either route is reached, and
  on **every** credential.
- **Deliberately left open.** `work_orders_resume_work_order` lifts a work-order hold for a token
  whose user holds Admin / Manager / Supervisor, audited as that user (owner decision 2026-11-07).
  `dismiss_ai_recommendation`, snooze and feedback stay open to every credential — a design decision
  of the AI governance change, which the owner confirmed 2026-11-07 for Dismiss on an action card.
  `prepare_task` / `execute_task` for a Hank `change_due_date` task stay open to a full token whose
  user holds Admin / Manager / Supervisor, in parity with `update_work_order`, which already sets
  `due_date` (owner decision 2026-11-16; whether agents may move due dates at all is an open owner
  follow-up).

An interactive access JWT —
the person's own session, which the MCP client approves call by call — is not refused by any of
these: current behavior, not part of the 2026-11-07 decision, which covered standing API tokens
only. The one exception among them is the Hank note: the door refuses it to an agent on a person's
JWT too (§4.3). No token is ever bound to a superuser / `platform_admin` (409 at mint, refused at use),
deactivating a token's user revokes it, and every audit row a token writes carries
`extra_data.credential` naming the token. The one full list of these credential rules — what
refuses a token, what is deliberately left open and who decided each — is
[RBAC_PERMISSIONS.md → Credential policy for judgment writes](RBAC_PERMISSIONS.md#credential-policy-for-judgment-writes).
Full reference: [API.md → API tokens](API.md#api-tokens-bots-and-mcp-clients).

| Surface | Where the token comes from | On 401 |
|---|---|---|
| HTTP door | The MCP request's `Authorization: Bearer …` header, checked at the door (`ErpTokenVerifier`: an access token by signature, an API token by its row) and again per call. | Passed through as-is. With an **API token**, a 401 means an Admin revoked it (or it reached its issued lifetime, or its user was deactivated — which revokes it) — ask for a new one; nothing renews it. With an access token, **the caller must send a fresh one itself** — refresh with `POST /api/v1/auth/refresh` (`{"refresh_token": …}` → `{access_token, refresh_token, expires_in}`, rotating) or log in again with `POST /api/v1/auth/login` (form-encoded `username` + `password`). |
| stdio bridge | `TokenSource.from_env` — `WERCO_ERP_TOKEN` (a static token: an **API token**, or an access token), `WERCO_ERP_REFRESH_TOKEN`, `WERCO_ERP_EMAIL` + `WERCO_ERP_PASSWORD`. | **Precedence:** the static token is used first; when the ERP answers 401 the bridge tries the refresh token, then an email/password login, and surfaces the 401 when neither is configured or when both fail. An API token never 401s until revoked, so with it alone the rotation path is simply never taken. Rotation is serialised with a lock (`/auth/refresh` rotates the refresh token; two concurrent refreshes would invalidate each other). A refresh token the server rejects (400/401/403) is forgotten so the next attempt goes straight to login. |

Kiosk-scoped badge tokens (`scope == "kiosk"`) are refused at the door and in `resolve_auth`: they
are path-fenced to the shop-floor routes and would 403 on almost every tool. Wallboard display
tokens and station tokens are not user credentials and are refused for the same reason. An API
token is accepted. The door runs its row check (`live_api_token_grant`, with
`live_api_token_principal` as its tuple view) in a short-lived session opened for that read. That
check, plus the AI-egress read for an AI-external token, is the only place the package touches the
database. The check also hands the row's `scope` / `ai_external` to the server, which narrows that
caller's listing and refusals (§4.1, §4.2). `resolve_auth` then accepts the token by signature,
because the dispatched route re-runs the same row check.

**Recommended:** a dedicated user for agent work — e.g. *Werco Assistant*, at the role the agent
needs (the owner's assistant is an **Admin**; a Manager, Supervisor or Viewer narrows what the
agent can do) — holding an **API token** rather than a person's login, so the audit trail says which
writes an agent made, and so the credential can be revoked with a reason, or the role changed,
without touching a person's account. A token for an **outside AI service** (Claude's custom
connector, for example) is minted **read-only and AI-external** for a **Viewer** user (§4.1,
§4.2, and the hand-back steps in [EXPORT_CONTROL_AI_EGRESS.md](EXPORT_CONTROL_AI_EGRESS.md#8-hand-back-connecting-claude-after-p0-ships)).
No credentials, tokens or passwords are ever logged; the
bridge logs only *which kinds* of credential are configured (`access-token` — an API token counts
as one, `refresh-token`, `password-login`).

`POST /auth/login` is rate-limited at 5/min and `/auth/refresh` at 30/min per IP
([ENVIRONMENT_VARIABLES.md → Rate Limiting](ENVIRONMENT_VARIABLES.md#rate-limiting)); a bridge that
re-logs-in on every call would hit the login limit, which is one reason the refresh path exists.

### 4.1 Read-only API tokens

An API token minted with `"scope": "read_only"` (migration `119_api_token_scope`; `POST
/api/v1/api-tokens/` or **Admin → API Tokens**) can only read, whatever its user's role. A scope
only ever narrows the user, and it is fixed at mint: to change it, revoke the token and mint
another. The mint is audited with the scope. Existing tokens are `full` and behave exactly as
before.

**What it may do.** It may send `GET` / `HEAD` / `OPTIONS` to any route its user's role allows,
except a route carrying a tag in `WERCO_MCP_READ_ONLY_DENY_TAGS`. The default list is: Documents,
Document Deliveries, Data Export, Users, Audit, Admin Settings, Carrier Integrations, Platform
Administration, Company Management, API Tokens and Hank Intake. The Hank intake routes were moved
from `Hank` to their own `Hank Intake` tag for this, with no tool name changed, so the rest of
Hank stays readable. "CAD source storage" has no live router (retired 2026-09-16); the CAD source
bytes that remain, Fabrication Quoting's source files (`original_file`), are covered by the file
rule below. Denying Users also removes `get_current_user_info`, so a read-only token cannot
introspect its own user, and the comment mention search `search_mentionable_users` (the comment
thread and watch-state reads, under `Comments`, stay).

**Enforced twice, with the same rule:**

- **The API layer** (`get_current_user`) answers every direct `/api/v1` call and every dispatched
  tool call:
  - any other method gets **403** `"Read-only API token cannot modify data."`, before the route
    reads anything; the shop-floor start / complete verbs are included;
  - a denied tag gets **403** `"Read-only API token cannot access this resource."`;
  - a request that matches no route fails closed with that same 403.
- **The MCP door** narrows `tools/list` to the tools that only read and carry no denied tag. On
  2026-11-19 that is 8 convenience + 303 generated tools; `--print-catalog --read-only` prints
  them. Calling any other tool by name answers, **before argument validation or dispatch**:
  - **403** `"Read-only API token: this tool writes."` for a tool that writes; the write check
    comes first, so a writing tool under a denied tag gets this text;
  - **403** `"Read-only API token: this tool is not available to read-only tokens."` for a tool
    under a denied tag.

  Every tool stays registered, so a refused tool is a 403, never a 404. A convenience tool counts
  as a read only when every route it can dispatch is a `GET`
  (`convenience.CONVENIENCE_TOOL_ROUTES`). The 8 read tools are `search`, `list_work_centers`,
  `get_work_order`, `get_shop_floor_dashboard`, `list_inventory`, `list_purchase_orders`,
  `list_quality_ncrs` and `list_parts`. The 7 that write (`create_work_order`, `add_operation`,
  `update_work_order`, `duplicate_work_order`, `release_work_order`, `import_laser_nest_package`,
  `add_laser_nest`) are refused.

**No file bytes.** A response that is not JSON is replaced by **403** `"Read-only API token cannot
download files."` by the export-control middleware. That covers any status except 204 / 304 /
1xx, and includes PDFs, CSVs, XLSX, drawings and a redirect to file storage. So drawings under
Shop Floor or Laser Nests, a CoC PDF, the printable CAR (`get_car_pdf`) and Fabrication Quoting
source files are refused even though their tags are not on the deny list. The quote PDF
(`generate_quote_pdf`) is a `POST`, so the method gate refuses it first.

**Global search** (`search`) never returns `user` or `document` results to a read-only token,
whatever its user's role (Users and Documents are both on the deny floor).

**Read-only means read-only — no write request, and no write caused by a read** (lead decision,
2026-11-15). Some reads reconcile work-order and operation status as they run: `GET /work-orders/{id}`
(`get_work_order`), the work-order list, `GET /shop-floor/dashboard` and the shop-floor operation
reads. For a read-only or AI-external token (`app.core.credentials.is_narrowed_api_token`) they do
not: the read serves the **stored** state and writes nothing — no operation or work-order
completion, no finished-goods receipt, backflush or tied-material consumption, no cost or scheduling
rollup, no audit row, no completion event and so no notification. A person's identical read (and a
full token's) still reconciles exactly as before, so until one happens what the narrowed token sees
can lag what the floor's labor already recorded. See
[EXPORT_CONTROL_AI_EGRESS.md → 9](EXPORT_CONTROL_AI_EGRESS.md#9-known-limits).
Every request also touches the token's `last_used_at`, at most once per 5 minutes. Conversely,
read-shaped `POST` routes (previews, calculations, natural-language search) are refused like any
other write.

**Where the door learns the scope.** On the HTTP door, `ErpTokenVerifier`'s row read puts the
row's `scope` / `ai_external` in the authenticated principal, so no second read is needed. An API
JWT whose verified principal carries no such record is treated as read-only and AI-external. On
the stdio bridge, the listing is narrowed only from a static `WERCO_ERP_TOKEN`'s own claims
(`api_scope` / `ai_ext`, which a narrowed token carries and a full token does not), read without
verification. Those claims can only narrow. In every mode the API layer re-decides from the
`api_tokens` row on every call, and that is the control. A token whose claims disagree with its
row is refused outright (**401**).

**Boot check.** Tags are case-sensitive (`API Tokens`, not `API tokens`). A tag in
`WERCO_MCP_READ_ONLY_DENY_TAGS` that no route carries fails the API's startup
(`refuse_unknown_read_only_deny_tags`), whether or not the door is enabled, because a misspelled
tag would silently deny nothing.

### 4.2 AI-external tokens and export control

An **AI-external** token is minted with `"ai_external": true` for a token whose answers go to an
outside AI service. That is the default for a read-only token, and `true` with `"scope": "full"`
is **422** `"An AI-external API token must be read-only."`. Everything in §4.1 applies to it, and
three more rules:

1. **AI egress must be on.** While the company's `allow_ai_egress` is off (Admin Settings → AI
   Privacy), an AI-external token is refused **403** `"AI egress is disabled for this company: an
   AI-external API token cannot be used until an Admin enables it."`. At the HTTP door this is an
   HTTP 403 from `/mcp` itself, before the MCP transport runs, so `initialize` and `tools/list` are
   refused too. Every API route refuses it the same way. One switch now gates both AI document
   extraction and the connector: turn it on only once the empowered official has cleared it.
   Only an Admin signed in to the app flips it: `PUT /companies/me/ai-egress` refuses every API
   token **403** and is not a tool (§6.1), so no agent can open — or close — its own connector.
2. **Only the allowlisted reads.** The token may call only the 48 `GET` routes in
   `app/core/export_control.py` → `AI_EXTERNAL_ALLOWED_ROUTES`. Any other route answers **403**
   `"This resource is not available to an AI-external API token."` at the API, and the same text
   at the door when a tool is called by name. Its `tools/list` holds exactly these 48 tools.
   Convenience tools are included only when every route they can call is allowlisted, so
   `search`, `get_shop_floor_dashboard` and `list_inventory` are out:

   | Area | Tools |
   |---|---|
   | Work orders | `get_work_order`★, `work_orders_list_work_orders`, `browse_orders`, `get_work_order_by_number`, `get_work_order_timeline` |
   | Shop-floor operations | `get_all_operations`, `get_operation_details` |
   | Downtime | `list_downtime_events`, `get_active_downtime`, `get_downtime_by_work_center`, `list_reason_codes`, `get_downtime_event` (not `get_downtime_summary`: its Pareto can carry unlinkable free text) |
   | Work centers | `list_work_centers`★, `list_work_center_types`, `get_work_center` |
   | OEE | `list_oee_records`, `get_oee_record`, `get_oee_dashboard`, `get_oee_trends`, `get_six_big_losses`, `list_oee_targets` |
   | Parts and routings | `list_parts`★, `get_part`, `get_part_by_number`, `list_routings`, `get_routing`, `get_routing_by_part` |
   | Quality | `list_quality_ncrs`★, `get_ncr`, `list_cars`, `get_car`, `list_fais`, `get_fai`, `list_fai_log` (each log row judged like the FAI it names; not `get_car_pdf`: file bytes) |
   | Quotes | `quotes_list_quotes`, `quotes_get_quote` |
   | Purchasing and receiving | `list_purchase_orders`★, `get_purchase_order`, `list_vendors`, `list_vendors_reevaluation_due`, `get_vendor`, `get_receiving_history`, `get_receipt_detail` (a withheld order's `supplier_approval_warnings` are withheld with it; `check_supplier_approval` is a `POST`, so not here) |
   | Maintenance work orders | `preventive_maintenance_list_work_orders`, `get_overdue_work_orders`, `preventive_maintenance_get_work_order` |
   | Production calendar | `get_production_calendar`, `resolve_production_moment` (reference data: always served in full) |

   (★ = convenience tool; 5 convenience + 43 generated.) Adding a route needs a canary conformance
   test, and CI fails without one. **Filters are narrowed too:** each route accepts only the query
   parameters in `AI_EXTERNAL_QUERY_PARAMS` — free-text `search`, the `customer` filter and
   `sort` / `group` by part, customer, or customer+PO are refused **403** `"This query parameter is not
   available to an AI-external API token: free-text search, customer filters and text sort keys
   are refused."` (ledgered), because a filter over withheld text is an oracle on it. So
   `list_parts` works, `list_parts` with `search` does not.
3. **Export-controlled and unlinkable records come back redacted.** These records are returned
   with ids, statuses, dates, quantities and the business numbers (work order, NCR, PO, …) intact:
   - records of a customer an Admin marked ITAR / export controlled / CUI;
   - records the ERP cannot tie to any customer (positive clearance: a free-text customer name
     must resolve to a known, uncontrolled customer to be served in full).

   Every other text field becomes `"[export-controlled]"`, and the object gains
   `"export_controlled": true`. Each withheld record is logged to `controlled_access_events` with
   the token named. So is each API-layer refusal under rule 1 or rule 2, and the door's egress
   refusal. A tool the door refuses by name before dispatch is not logged, because nothing was
   sent. A failure of that check answers
   **503** `"Export-control check failed; nothing was sent."`. The redaction runs in the API's
   response middleware, so it is the same through the door, the stdio bridge or a direct call.
   An agent must report a redacted record as withheld and never guess its content; the server
   instructions say so. A route's own error comes back as one fixed text per status code
   (`"Request failed (404 Not Found); details are withheld from AI-external API tokens."`), never
   echoing the request, and a part-number lookup that finds a withheld part is the same 404 as a
   number nobody carries.

The rules for which customers and records are controlled, how an Admin marks a customer, the
ledger, and the steps to connect Claude are in
[EXPORT_CONTROL_AI_EGRESS.md](EXPORT_CONTROL_AI_EGRESS.md).

### 4.3 People-only Hank tasks (every credential)

§4.1 and §4.2 narrow a **token**. This narrowing is about the **agent**, so it applies to every
caller, a person's own access JWT included (owner decision 2026-11-16 for work-order comments: a
comment is a person's own words). Hank's `add_note` task posts a work-order comment, and the comment
write routes are not tools at all (§6.1), because a person's JWT — the stdio bridge's email /
password, or the HTTP door — would otherwise let an agent write in that person's name. `add_note`
travels through two generated tools that must stay tools for every other kind, so the door closes it
there:

- **`prepare_task`** with `kind: "add_note"` answers **403** `"A note is a person's own words: post it
  from the app, not through an agent."`. The kind is read from the JSON body the call would send.
- **`execute_task`** first reads the task through the same router, as the same caller
  (`GET /api/v1/hank/tasks/{task_id}`, the route behind `get_task`). An `add_note` task answers the
  same **403**, and the execute is never dispatched. A read refused **401 / 403 / 404 / 422** (absent,
  another credential's task, a role that may not see it) is returned as the tool's result with the
  read's own status and detail, and the execute is **not** dispatched either — the execute route
  resolves the task the same way, so this is the answer it would have given, it tells a caller nothing
  `get_task` would not, and a task that becomes visible between the read and the execute can never be
  executed by the check's own call. The execute is dispatched only after a 200 read whose `kind` is
  not people-only. Any other outcome
  — a 5xx, a 429, a transport failure, a body with no `kind` — answers **503** `"Could not confirm
  what kind of Hank task this is before executing it, so nothing was executed. Try again."`: it fails
  closed rather than let a transient read failure post a note. The read is a second inner request,
  so it counts against the inner per-IP rate limit like any other.

**What is still reachable, deliberately.** Hank chat (`POST /api/v1/copilot/chat`) is itself a tool,
and its own `prepare_hank_task` tool can still *prepare* an `add_note` proposal in the person's review
queue when an agent asks it to on that person's JWT. That proposal can never be posted by an agent:
chat cannot execute a task, `execute_task` refuses it as above, and only the person can submit it from
the app. Preparing is a draft for the person's review; posting is the person's act. Whether agents
should be able to leave such drafts at all is an open owner question.

The check runs after argument validation (a malformed call is still a **422**) and before dispatch,
in one code path, `app.mcp.people_only.people_only_refusal`, called from `server.on_call_tool`. It
matches by route (method and path template), never by tool name, and reads its kind set
(`app.core.credentials.PEOPLE_ONLY_HANK_TASK_KINDS`) and refusal text from the import-free
`credentials` module, so the package still imports no service. Both tools stay listed and the tool
count is unchanged. Every other kind — `change_due_date` included — is prepared and executed as
before, and the routes still serve a person in the app. The server instructions tell the agent to ask
the person to post the note from the app. A read-only or AI-external token never gets this far:
`prepare_task` and `execute_task` are writes, refused by §4.1 first. On a direct API call (not
through MCP) an API token gets the route's own **403** (§4, "Nor post a Hank note"), while a person's
own JWT is served exactly as in the app.

**Not people-only: maintenance log entries.** `create_log` (`POST /maintenance/log`) is free text too,
but it is deliberately **not** on this list. The owner decided on 2026-11-20 that a standing API token
may file log entries (the entry records it as `filed_via_api_token`), and the tool stays in the
catalog, so an agent on a person's own JWT may file one as well, attributed to that person with no
marker. That second half was not separately put to the owner and is to be confirmed with them. See
[API.md → Maintenance](API.md#maintenance-pm-schedules-maintenance-work-orders-event-log), *Maintenance
log entries*.

---

## 5. Program map — every SPA page → OpenAPI tag(s) → tools

`★` marks a **convenience** tool (fixed name, §7); everything else is **generated** (§6). Tools are
representative, not exhaustive: run `--print-catalog` and filter by `tag` for the full set. Source
pages are `frontend/src/pages/*.tsx`; routes are from `frontend/src/App.tsx`.

| SPA page (route) | OpenAPI tag(s) | Representative tools |
|---|---|---|
| `Dashboard` (`/`) | Shop Floor, Work Orders, Downtime Tracking, Quality Management, Analytics & BI, Scheduling | `get_shop_floor_dashboard`★, `shop_floor_wallboard`, `browse_orders`, `get_active_downtime`, `get_quality_summary`, `get_kpi_dashboard`, `get_work_order_due_dates`, `get_capacity_heatmap`. The `Dashboard` tag's `get_my_dashboard_layout`, `save_my_dashboard_layout` and `reset_my_dashboard_layout` still exist but no page uses them since the fixed dashboard (2026-12-16) — [API.md → Personal dashboard layout](API.md#personal-dashboard-layout) |
| `ActionInbox` (`/action-inbox`) | AI Learning, Setup & Readiness | `list_ai_recommendations`, `accept_ai_recommendation` (record-only; on an action card it needs a role that could apply the action and is refused for an API token), `dismiss_ai_recommendation`, `snooze_ai_recommendation`, `get_setup_health` — **Accept & apply is not a tool**: `POST /ai/recommendations/{recommendation_id}/apply` is in `EXCLUDED_OPERATIONS` (§6.1) |
| `Notifications` (`/notifications`) | Notifications | `list_notifications`, `get_unread_count`, `mark_notification_read`, `mark_all_read` |
| `MySettings` (`/settings`) | Users (self-service) | `get_current_user_info`, `list_my_tour_completions`, `complete_my_tour`, `reset_my_tour_completions`, `get_my_notification_preferences`, `update_my_notification_preferences`, `update_my_phone`, `send_test_sms` — **changing your own password is not a tool**: `POST /users/change-password` is in `EXCLUDED_OPERATIONS` (§6.1) and refuses every API token and badge / station token |
| `SetupWizard` (`/setup`) | Setup & Readiness | `get_setup_health`, `get_part_readiness` |
| `WorkOrders` (`/work-orders`) | Work Orders, Work Order Templates | `work_orders_list_work_orders`, `get_work_order_by_number`, `update_work_order_priority`, `work_orders_delete_work_order`, `work_orders_restore_work_order`, `list_work_order_templates`, `use_work_order_template`, `refresh_work_order_template`, `release_work_order`★ — **bulk release is not a tool**: `POST /work-orders/bulk-release` is in `EXCLUDED_OPERATIONS` (§6.1), so release one job per call |
| `WorkOrderNew` (`/work-orders/new`) | Work Orders, Parts, Bill of Materials, Routing, Customers, Setup & Readiness, Work Centers | `create_work_order`★, `preview_work_order_operations`, `list_batch_release_eligible_units`, `preview_batch_release_route`, `create_batch_release_route`, `get_routing_by_part`, `list_customer_names`, `get_part_readiness`, `list_work_centers`★ |
| `WorkOrderDetail` (`/work-orders/:id`) | Work Orders, Work Order Materials, Laser Nests, Work Order Blockers, Documents, Shop Floor, Comments, Users | `get_work_order`★, `add_operation`★, `update_work_order`★, `release_work_order`★, `duplicate_work_order`★, `add_laser_nest`★, `work_orders_start_work_order`, `work_orders_resume_work_order`, `work_orders_complete_work_order`, `work_orders_complete_operation`, `work_orders_update_operation`, `update_laser_nest`, `delete_laser_nest`, `list_material_allocations`, `create_work_order_blocker`, `attach_document_to_work_order`, `list_record_comments`, `get_record_watch_state`, `search_mentionable_users` (the Comments panel's reads; **posting, editing or deleting a comment and watching are not tools**: the five writes are in `EXCLUDED_OPERATIONS`, §6.1) |
| `UntiedLaserNests` (`/laser-nests/untied`) | Laser Nests, Work Order Materials, Inventory | `list_untied_laser_nests`, `get_laser_nest_tie_coverage`, `get_untied_sheet_report`, `create_material_allocation` (Tie this sheet), `create_cycle_count` (Start cycle count); Work Order Detail's untied-nest line and Release warning read `get_work_order_nest_tie_summary` |
| `ShopFloor` (`/shop-floor`) | Shop Floor, Work Order Blockers, Work Centers, Work Orders | `get_shop_floor_dashboard`★, `get_all_operations`, `get_active_shop_users`, `list_work_order_blockers`, `resolve_work_order_blocker` |
| `LaborReview` (`/labor-review`) | Shop Floor | `list_time_entries` — **Approve, Unapprove and Close clock are not tools**: the three labor judgments are in `EXCLUDED_OPERATIONS` (§6.1) and refuse **403** to every API token |
| `ShopFloorSimple` (`/shop-floor/operations`) | Shop Floor, Scanner, Work Centers, Work Orders | `get_all_operations`, `shop_floor_start_operation`, `shop_floor_complete_operation`, `put_operation_on_hold`, `shop_floor_resume_operation`, `lookup_barcode`, `resolve_action` |
| `OperatorKiosk` (`/kiosk`) | Shop Floor | `clock_in`, `clock_out`, `get_my_active_job`, `get_work_center_queue`, `get_operation_steps`, `record_operation_step`, `report_operation_production`, `shop_floor_complete_operation` — under the caller's own user token (kiosk badge tokens are refused) |
| `CrewStationKiosk` (`/kiosk?station=`) | Shop Floor | Same routes as above; station administration is `create_kiosk_station`, `list_kiosk_stations`, `revoke_kiosk_station`, `reset_kiosk_station_pin`. The station PIN login itself is unauthenticated plumbing and is not a tool |
| `DispatchBoard` (`/dispatch`) | Shop Floor, Work Orders | `get_dispatch_work_order_board`, `set_dispatch_work_order_order`, `set_dispatch_operation_order` (Work orders view: the shop-wide work-order plan — each PUT takes the rendered list as a compare-and-swap guard, so read the board first); `get_dispatch_board`, `set_work_center_run_order` (Machines view; refuses **409** an order that contradicts the plan); `work_orders_update_operation` (move to another machine); `get_work_center_queue`, `update_work_order_priority` |
| `Wallboard` (`/wallboard`) | Shop Floor | `shop_floor_wallboard` (the TV reads it with a display token; through MCP it runs under the caller's user token) |
| `TvPair` (`/tv`) | Authentication (display tokens) | *No tool* — the `Authentication` tag is excluded on purpose; issue/revoke display tokens from the UI (`WALLBOARD.md`) |
| `WorkCenters` (`/work-centers`) | Work Centers | `list_work_centers`★, `create_work_center`, `update_work_center`, `update_work_center_status`, `delete_work_center`, `list_work_center_types` |
| `Scheduling` (`/scheduling`) | Scheduling, Work Centers, Work Orders | `get_scheduled_jobs`, `schedule_work_order`, `schedule_work_order_earliest`, `run_scheduling`, `get_capacity_heatmap`, `get_scheduling_conflicts`, `unschedule_work_order` |
| `FlowCockpit` (`/flow-cockpit`) | Work Orders | `get_flow_cockpit`, `release_work_order`★ — **bulk release, bulk cancel and bulk archive are not tools**: `POST /work-orders/bulk-release`, `POST /work-orders/bulk-cancel` and `POST /work-orders/bulk-archive` are in `EXCLUDED_OPERATIONS` (§6.1) |
| `Maintenance` (`/maintenance`) | Preventive Maintenance | `list_schedules`, `create_schedule`, `preventive_maintenance_list_work_orders`, `preventive_maintenance_create_work_order`, `preventive_maintenance_start_work_order`, `preventive_maintenance_complete_work_order`, `get_calendar`, `list_maintenance_assets`, `create_maintenance_asset`, `update_maintenance_asset`, `retire_maintenance_asset`, `get_maintenance_asset_history`, `preview_pm_schedule_import`, `commit_pm_schedule_import`, `list_work_order_logs` (a work order's log timeline), `create_log` (**Add log entry**), `get_history` (a work center's log) |
| `DowntimeTracking` (`/downtime`) | Downtime Tracking, Work Centers | `list_downtime_events`, `create_downtime_event`, `resolve_downtime_event`, `get_downtime_summary`, `list_reason_codes` |
| `OEE` (`/oee`) | OEE Tracking, Work Centers, Production Calendar | `get_oee_dashboard`, `list_oee_records`, `get_oee_trends`, `auto_calculate_oee`, `get_six_big_losses`, `get_production_calendar` (the shift choices: OEE writes name a defined shift by its id, and a record's date is a production day) |
| `JobCosting` (`/job-costing`) | Job Costing, Work Orders | `list_job_costs`, `get_job_cost`, `get_summary`, `add_entry` (incl. subcontract entries), `calculate_costs`, `variance_report` |
| `PartsNew` (`/parts`) | Parts, Bill of Materials, Customers, Documents | `list_parts`★, `create_part`, `generate_part_number`, `create_new_revision`, `import_parts_csv` |
| `PartDetail` (`/parts/:id`) | Parts, Bill of Materials, Routing, Setup & Readiness, Part Same-As | `get_part`, `get_part_by_number`, `get_bom_by_part`, `get_routing_by_part`, `get_part_readiness`, `get_part_backflush_readiness`, `get_part_where_used`, `list_part_revision_history`, `get_revision_carry_preview`, `get_part_same_as`, `list_part_same_as_candidates` — linking and unlinking a same-as part are deliberately **not** tools (§6.1) |
| `PartEdit` (`/parts/:id/edit`) | Parts | `get_part`, `update_part`, `renumber_part`, `deactivate_part`, `activate_part` |
| `BOM` (`/bom`) | Bill of Materials, Parts, Materials & Supplies | `list_boms`, `get_bom`, `create_bom`, `add_bom_item`, `release_bom`, `explode_bom`, `where_used` |
| `BOMUomMismatches` (`/bom/uom-mismatches`) | Bill of Materials | `list_bom_uom_mismatches` |
| `Routing` (`/routing`) | Routing, Parts, Process Sheets, Work Centers | `list_routings`, `create_routing`, `routing_add_operation`, `routing_reorder_operations`, `release_routing`, `generate_routing_from_drawing` |
| `ProcessSheets` (`/process-sheets`) | Process Sheets | `list_process_sheets`, `create_process_sheet`, `add_process_sheet_step`, `release_process_sheet`, `new_process_sheet_revision`, `obsolete_process_sheet` |
| `EngineeringChanges` (`/engineering-changes`) | Engineering Change Orders | `list_ecos`, `create_eco`, `submit_eco`, `approve_eco`, `get_eco_dashboard`, `get_affected_items` |
| `Documents` (`/documents`) | Documents, Parts | `list_documents`, `upload_document`, `download_document`, `list_document_types`, `delete_document`, `get_document_access_review` (Admin / Quality) — every read returns only the documents the calling user may open; **changing a document's access level is not a tool** (`POST /documents/{document_id}/access-level` is in `EXCLUDED_OPERATIONS`, §6.1, and refuses **403** to every API token) |
| `CustomFields` (`/custom-fields`) | Custom Fields | `list_field_definitions`, `create_field_definition`, `set_custom_field_value`, `get_entity_custom_fields` |
| `Warehouse` (`/warehouse`) | — hub that mounts the Inventory, Receiving and Shipping pages | see those three rows |
| `Inventory` (`/inventory`) | Inventory, Parts | `list_inventory`★, `receive_inventory`, `adjust_inventory`, `transfer_inventory`, `change_inventory_item_ownership`, `list_transactions`, `preview_inventory_combine`, `combine_inventory`, `list_cycle_counts` |
| `Materials` (`/materials`) | Materials & Supplies | `list_materials`, `get_material`, `create_material`, `update_material`, `import_materials_csv` |
| `Receiving` (`/receiving`) | Receiving & Inspection, Purchasing | `get_open_purchase_orders`, `receive_material`, `get_inspection_queue`, `inspect_receipt`, `correct_receipt`, `void_receipt`, `print_receiving_label` |
| `Shipping` (`/shipping`) | Shipping | `get_ready_to_ship`, `create_shipment`, `mark_shipped`, `rate_shop`, `buy_label`, `get_tracking`, `get_certificate_of_conformance`, `download_certificate_of_conformance_pdf` (issuing a certificate is a person's act in the app, not a tool) |
| `MRP` (`/mrp`) | Material Requirements Planning | `create_mrp_run`, `get_latest_mrp_run`, `get_mrp_actions`, `get_current_shortages`, `process_mrp_action` |
| `Purchasing` (`/purchasing`) | Purchasing, Parts, Documents | `list_purchase_orders`★, `get_purchase_order`, `create_purchase_order`, `add_po_line`, `send_purchase_order`, `list_vendors`, `create_vendor`, `restore_vendor`, `check_supplier_approval` (the Create PO screen's Approved Supplier List check); the Quality flow-down tab: `get_po_flowdown_profile`, `update_po_flowdown_profile`, `list_po_quality_clauses`, `create_po_quality_clause`, `update_po_quality_clause` (a PO's own clause choice is a field of `create_purchase_order` / `update_purchase_order`) |
| `POUpload` (`/po-upload`) | PO Upload | `upload_and_extract_po`, `upload_and_extract_quote`, `upload_and_extract_invoice`, `create_po_from_upload`, `search_vendors` |
| `SupplierScorecards` (`/supplier-scorecards`) | Supplier Scorecards, Purchasing | `list_scorecards`, `scorecard_dashboard`, `auto_calculate_scorecard`, `create_audit`, `list_vendors`, `list_vendors_reevaluation_due` — the Approved Supplier List tab reads the vendor record; recording an approval and the ASL import (`PUT /purchasing/vendors/{vendor_id}/approval`, `POST /purchasing/vendors/asl-import/preview`, `/commit`) are deliberately **not** tools (§6.1), and neither are the legacy table's two writes. `list_approved_suppliers` still reads the legacy table the page no longer uses |
| `Traceability` (`/traceability`) | Traceability | `search_lots`, `trace_lot`, `trace_serial` |
| `Quotes` (`/quotes`) | Quotes, Parts | `quotes_list_quotes`, `quotes_get_quote`, `quotes_update_quote`, `quotes_send_quote`, `generate_quote_pdf`, `get_conversion_plan`, `convert_to_work_order` |
| `FabricationQuoting` (`/fabrication-quotes`) | Fabrication Quoting | `fabrication_quoting_list_quotes`, `fabrication_quoting_create_quote`, `fabrication_quoting_get_quote`, `fabrication_quoting_update_quote`, `calculate`, `fabrication_quoting_approve_quote`, `fabrication_quoting_revise_quote`, `fabrication_quoting_handoff_quote`, `export_package` |
| `FabricationQuoting` sources, nesting and actuals | Fabrication Quoting | `upload_file`, `original_file`, `nest`, `save_nest`, `revisions`, `revision`, `list_actuals`, `record_actuals` |
| `FabricationQuoting` process profiles | Fabrication Quoting | `list_profiles`, `list_revisions`, `save_profile`, `capabilities` |
| `Customers` (`/customers`) | Customers | `list_customers`, `create_customer`, `update_customer`, `get_customer_stats`, `import_customers_csv`, `get_customer_export_control` (read-only; **marking a customer controlled is not a tool**: `POST /customers/{customer_id}/contracts` and `PUT /customers/{customer_id}/contracts/{contract_id}` are in `EXCLUDED_OPERATIONS` (§6.1) — Admin only, in the app's Export control panel, and refused **403** to every API token — [EXPORT_CONTROL_AI_EGRESS.md](EXPORT_CONTROL_AI_EGRESS.md#6-marking-a-customer-export-controlled-admin)) |
| `Quality` (`/quality`) | Quality Management, Parts, Data Export | `list_quality_ncrs`★, `get_ncr`, `create_ncr`, `update_ncr`, `record_ncr_reverification`, `void_ncr`, `list_cars`, `get_car_pdf`, `approve_car_quality`, `record_car_effectiveness`, `create_fai`, `record_fai_customer_approval`, `list_fai_log`, `export_fai_log`, `get_quality_summary`, `list_scrap_reason_codes` |
| `SPC` (`/spc`) | Statistical Process Control, Parts | `list_characteristics`, `add_measurements`, `get_chart_data`, `calculate_control_limits`, `get_capability`, `statistical_process_control_get_dashboard` |
| `CustomerComplaints` (`/customer-complaints`) | Customer Complaints & RMA | `list_complaints`, `create_complaint`, `create_rma`, `get_8d_report`, `customer_complaints_rma_get_dashboard` |
| `Calibration` (`/calibration`) | Calibration | `list_equipment`, `get_equipment_due_soon`, `record_calibration`, `get_calibration_history` |
| `OperatorCertifications` (`/certifications`) | Operator Certifications | `list_certifications`, `certification_dashboard`, `get_expiring_certifications`, `list_skill_matrix`, `check_operator_qualification` |
| `ToolManagement` (`/tool-management`) | Tool & Fixture Management | `list_tools`, `checkout_tool`, `checkin_tool`, `list_inspection_due`, `tool_fixture_management_get_dashboard` |
| `QMSStandards` (`/qms-standards`) | QMS Standards & Audit Readiness | `list_standards`, `get_audit_readiness`, `list_clauses`, `add_evidence`, `upload_pdf_and_extract_clauses` |
| `Analytics` (`/analytics/*`) | Analytics & BI | `get_kpi_dashboard`, `get_production_trends`, `analytics_bi_get_quality_metrics`, `get_flow_metrics`, `get_fpy`, `get_wip_aging`; Custom Reports (Admin / Manager): `get_available_data_sources` (read it first: every source, field, type and enum option), `run_custom_report` (returns `{columns, rows, row_count, truncated, notes}`; a broken definition is one 422 listing every problem), `list_report_templates` (any role), `get_report_template`, `create_report_template`, `update_report_template`, `run_report_template`, `delete_report_template`, `export_custom_report` (CSV only, refused over 10,000 rows) — a saved template is read, run or exported by its author, when shared, or by an Admin, and changed or deleted only by its author or an Admin ([API.md → Custom report builder](API.md#custom-report-builder)) |
| `Reports` (`/reports`) | Reports | `get_production_summary`, `get_work_center_utilization`, `get_inventory_value`, `get_ship_otd_report`, `reports_get_quality_metrics`, `get_daily_output`, `get_employee_time_report` (the last two read production days) |
| `PrintTraveler` (`/print/traveler/:id`) | Work Orders, Print Reports, Parts | `get_work_order`★, `get_work_order_print_data`, `get_part` |
| `PrintPurchaseOrder` (`/print/purchase-order/:id`) | Print Reports | `get_purchase_order_print_data` |
| `PrintPackingSlip` (`/print/packing-slip/:id`) | Shipping | `get_shipment` |
| `PrintShippingLabel` (`/print/shipping-label/:id`) | Shipping, Documents | `get_shipment`, `download_document` |
| `PrintBadges` (`/print/badges`) | Users | `list_users` |
| `ImportCenter` (`/import-center`) | Import Kit, Purchasing, Users, Work Orders | `get_import_templates`, `download_import_template`, `import_users_csv` — the two Excel-cutover loaders (`POST /work-orders/import`, `POST /purchasing/purchase-orders/import`) are deliberately **not** tools (§6.1) |
| `Users` (`/users`) | Users | `list_users`, `create_user`, `update_user`, `deactivate_user`, `reset_user_password`, `reissue_user_invite`, `approve_user`, `unlock_user`, `list_user_departments` (the Department pick list and the users whose value is off it), `list_my_tour_completions`, `complete_my_tour`, `reset_my_tour_completions` (the signed-in user's own tour completions) — `list_users` shows each user's floor-PIN state, export authorization and engineering authorization; **setting, clearing or unlocking a floor PIN is not a tool**: `PUT` / `DELETE /users/{user_id}/floor-pin` and `POST /users/{user_id}/floor-pin/unlock` are in `EXCLUDED_OPERATIONS` (§6.1) and refuse **403** to every API token; **nor is granting or revoking export authorization** (`PUT /users/{user_id}/export-authorization` is in `EXCLUDED_OPERATIONS`, §6.1, and refuses **403** to every API token), **nor granting or revoking engineering authorization** (`PUT /users/{user_id}/engineering-authorization`, the same) |
| `AuditLog` (`/audit-log`) | Audit | `list_audit_logs`, `get_audit_summary`, `verify_audit_integrity`, `get_integrity_status` |
| `VisitorLog` (`/visitor-log`) | Visitor Logs | `list_visitors`, `manual_entry`, `sign_out`, `export_visitors_csv`, `create_station`, `revoke_station` |
| `VisitorSignIn` (`/visitor-signin`) | Visitor Logs | `sign_in`, `sign_out` (under the caller's own role; the tablet's shared-PIN station login is unauthenticated plumbing and is not a tool) |
| `AdminSettings` (`/admin/settings`) | Admin Settings, Users, Production Calendar, Company Management | `list_work_center_rates`, `update_work_center_rate`, `list_work_center_types_admin`, `update_work_center_types_admin`, `get_email_recipients`, `update_email_recipients`, `get_role_permissions`, `update_role_permissions`, `get_audit_log`, `list_users`; System Health tab: `get_system_health` (Admin only, read-only); Production Calendar tab: `get_production_calendar`, `save_production_calendar_document` (Admin only), `sync_working_calendars_from_shifts` (dry run by default; Admin / Manager / Supervisor), `resolve_production_moment` (which production day and shift an instant belongs to); Employee ID Sign-in tab: `get_my_company` reads the policy, but **turning it on or off is not a tool** (`PUT /companies/me/floor-pin-policy` is in `EXCLUDED_OPERATIONS`, §6.1, and refuses **403** to every API token) |
| `PlatformOverview` (`/platform`) | Platform Administration | `platform_overview`, `list_companies`, `company_dashboard`, `browse_company_users` (platform admins only — the route decides) |
| Company settings (Admin Settings → AI / SMS privacy tabs; there is no company self-registration page) | Company Management | `get_my_company`, `update_my_company`, `get_my_company_feature_flags` — **the AI and SMS egress kill switches are not tools**: `PUT /companies/me/ai-egress` and `PUT /companies/me/sms-egress` are in `EXCLUDED_OPERATIONS` (§6.1) and refuse **403** to every API token, as do the carrier and label-print switches' profile writes (`PUT /admin/settings/shipping-profile`, `PUT /receiving/print-profile`; their `get_shipping_profile` / `get_print_profile` reads stay tools). **Turning a per-company feature flag on or off is not a tool** (`PUT /companies/me/feature-flags/{flag_key}` is in `EXCLUDED_OPERATIONS`, §6.1, and refuses **403** to every API token); the flag list stays a tool |
| `ApiTokens` (`/admin/api-tokens`) | API Tokens | `create_api_token`, `list_api_tokens`, `revoke_api_token` (Admin only; a call authenticated **by** an API token gets the route's 403 fence — §4) |
| `Login` (`/login`), `Register` (`/register`) | Authentication | *No tool* — excluded on purpose; identity comes from the JWT (§4) |
| `NotFound`, `Unauthorized` | — | No API calls |

Coverage: 74 page files; 69 map to at least one catalog tool. The five that do not are the three
`Authentication`-only pages (excluded by design) and the two chrome pages with no API.

---

## 6. The generated layer

### 6.1 Which operations become tools

Every operation in `app.openapi()` that **declares `security`** and carries none of the
`EXCLUDED_TAGS` — `Authentication`, `Carrier Webhooks`, `Error Logging`, its router-level twin
`errors`, `Import Batches`, and `WebSocket` (listed for completeness; WebSocket routes never appear in OpenAPI) —
minus two further, named sets:

- **`PUBLIC_OPERATIONS`** — the 18 routes with no `security` block (station logins,
  `register-public`, `reset-database`, the credential exchanges, the carrier webhook, the browser
  error beacon, the four untagged `/health*` probes, and the public hire-invite preview and
  accept). None is a tool.
  They are listed **by name** rather than skipped silently, so a new route that forgets its
  `security` dependency — even under a tag that already has tools — fails the coverage guard
  (`catalog.unaccounted_operations`, §14) until it is either secured or named there.
- **`EXCLUDED_OPERATIONS`** — sixty-one operations, none with a convenience twin:
  - The two Excel-cutover loaders, `POST /work-orders/import` and
    `POST /purchasing/purchase-orders/import` (`migration_import_service`). They record a *past*
    system's state rather than perform a user action: the work-order loader mints work orders
    RELEASED / IN_PROGRESS with operations READY / COMPLETE on no labor evidence, the PO loader
    mints purchase orders SENT — exactly the side door around "create lands DRAFT, release is
    explicit" (§9) and "never fake shop-floor time" that the convenience tools exist to close.
    They stay an Import Center action for an admin at cutover (`EXCEL_MIGRATION_RUNBOOK.md`).
  - AI **Accept & apply**, `POST /ai/recommendations/{recommendation_id}/apply`. Owner ruling 3
    (2026-11-05): nothing AI-driven executes without a named person clicking Accept, so running a
    recommendation's action is a person's click in the app, never an agent's tool call. The route
    also refuses API tokens (403) on its own, so the exclusion is not the only fence. Agents keep
    the record-only accept, dismiss, snooze and feedback tools, and may create recommendations;
    on an action card the record-only accept is refused for an API token and for a role that could
    not apply the action. See [API.md → AI Recommendations](API.md#ai-recommendations-action-inbox).
  - The two customer **export-control writes**, `POST /customers/{customer_id}/contracts` and
    `PUT /customers/{customer_id}/contracts/{contract_id}`. Marking or un-marking a customer
    controlled decides what an outside AI connector is shown, and the owner's rule is "an Admin
    does it, signed in to the app". The routes refuse every API token (403), but a person's own
    access JWT (the stdio bridge's email / password, or the HTTP door) would still reach them
    through a tool, so an agent — possibly following text injected through ERP data — could
    switch a customer's control off and the connector would get that customer's records
    unredacted from the next request on. Reading a customer's standing
    (`get_customer_export_control`) stays a tool.
  - The four company **egress kill-switch writes** (`catalog.EGRESS_SWITCH_OPERATIONS`; lead
    decision 2026-11-15: an egress switch is a person's judgment): `PUT /companies/me/ai-egress`
    (`allow_ai_egress`, which also opens or closes every AI-external connector),
    `PUT /companies/me/sms-egress`, `PUT /admin/settings/shipping-profile` (`allow_carrier_egress`)
    and `PUT /receiving/print-profile` (`allow_print_egress`). The routes refuse every API token
    **403** (`app.core.credentials.API_TOKEN_EGRESS_SWITCH`), and — as with the export-control
    writes — the exclusion closes the door a person's own JWT would leave open through a tool. The
    two profile routes are their switches' only writers, so they are out whole; their reads
    (`get_shipping_profile`, `get_print_profile`) stay tools.
  - The three **Approved Supplier List** writes: `PUT /purchasing/vendors/{vendor_id}/approval`,
    `POST /purchasing/vendors/asl-import/preview` and `POST /purchasing/vendors/asl-import/commit`.
    Recording a supplier-approval decision and loading the controlled QL 7.4 list (AS9100D 8.4) are
    a named person's judgment, so they are app actions only; the preview goes with its commit, which
    it exists to feed. The routes also refuse API tokens (403) on their own. Agents keep the reads:
    `list_vendors_reevaluation_due` and `check_supplier_approval`. The two **legacy**
    `approved_supplier_list` writes (`POST /supplier-scorecards/approved-suppliers/`, `PUT
    .../approved-suppliers/{asl_id}`) are excluded with them — that table is read-only history since
    migration 123, and an approval an agent recorded there would contradict the vendor's own status;
    both routes refuse API tokens too, and `list_approved_suppliers` / `get_approved_supplier` stay. See
    [API.md → Purchasing](API.md#purchasing) → *Approved Supplier List on the vendor record*.
  - **Bulk release**, `POST /work-orders/bulk-release` (up to 50 DRAFT work orders in one call). It
    is an app action — the Work Orders list's draft-row selection. `release_work_order` stays the
    agent's **only** release door (§9), one job per call, because release is the authorization step
    and the record of who put work on the floor. It is excluded rather than shadowed: no convenience
    tool calls this route. Like the two Excel-cutover loaders (and unlike the AI apply, export-control, egress-switch and ASL rows above), the route has no API-token refusal of its own — a full
    API token whose user holds Admin / Manager / Supervisor can still call it directly on `/api/v1` —
    so the exclusion is what keeps it off an agent's tool list. See
    [API.md → Work Orders](API.md#work-orders) → *Releasing several work orders at once*.
  - **Bulk cancel and bulk archive of stale drafts**, `POST /work-orders/bulk-cancel` and
    `POST /work-orders/bulk-archive` (up to 50 DRAFT work orders in one call). App actions on
    Flow Cockpit. One job at a time stays available through the existing update and delete
    tools. See [API.md → Work Orders](API.md#work-orders) → *Flow Cockpit*.
  - The five **comment / watcher writes** (`catalog.COMMENT_WRITE_OPERATIONS`; owner decision
    2026-11-16): `POST /comments`, `PATCH /comments/{comment_id}`, `DELETE /comments/{comment_id}`,
    `POST /watchers` and `DELETE /watchers`. A comment is a person's own words and a watch a
    person's own preference. The routes refuse every API token **403**
    (`app.core.credentials.API_TOKEN_COMMENT_WRITE`), and the exclusion closes the door a person's
    own JWT would leave open: an agent posting words in a person's name. The reads stay tools:
    `list_record_comments`, `get_record_watch_state` and `search_mentionable_users`. See
    [API.md → Comments and watchers](API.md#comments-and-watchers).
  - The four **floor-PIN writes** (`catalog.FLOOR_PIN_OPERATIONS`; AS9100D 8.5.2, migration 130):
    `PUT /users/{user_id}/floor-pin`, `DELETE /users/{user_id}/floor-pin`,
    `POST /users/{user_id}/floor-pin/unlock` and `PUT /companies/me/floor-pin-policy`. A floor PIN
    is the second factor on badge sign-on, so setting, clearing or unlocking one, and turning the
    company's "require a PIN for Employee ID sign-in" policy on or off, is credential administration: a
    person's act. The routes refuse every API token **403**
    (`app.core.credentials.API_TOKEN_FLOOR_PIN_ADMIN`), and the exclusion closes the door a person's
    own JWT would leave open: an agent handling someone's PIN, or switching the sign-on policy. The
    reads stay tools: `list_users` carries each user's PIN state (never the PIN) and
    `get_my_company` the policy. See
    [API.md → Badge sign-on and the floor PIN](API.md#badge-sign-on-and-the-floor-pin-as9100d-852).
  - The **per-company feature-flag write** (`catalog.FEATURE_FLAG_OPERATIONS`; migration 159):
    `PUT /companies/me/feature-flags/{flag_key}`. Turning labor-cost rollup or the approved-labor
    cost filter on or off changes what the shop treats as cost truth, so it is a person's judgment.
    The route refuses every API token **403** (`app.core.credentials.API_TOKEN_FEATURE_FLAG`), and
    the exclusion closes the door a person's own JWT would leave open. The read stays a tool:
    `get_my_company_feature_flags`. See
    [API.md → Company (self-service)](API.md#company-self-service).
  - The two **document-access writes** (`catalog.DOCUMENT_ACCESS_OPERATIONS`; AS9100D 7.5.3.1,
    migration 131): `POST /documents/{document_id}/access-level` and
    `PUT /users/{user_id}/export-authorization`. Deciding who may open a controlled document is a
    person's judgment. The routes refuse every API token **403**
    (`app.core.credentials.API_TOKEN_DOCUMENT_ACCESS_LEVEL` / `API_TOKEN_EXPORT_AUTHORIZATION`), and
    the exclusion closes the door a person's own JWT would leave open: an agent lowering an
    export-controlled drawing to `standard`, or granting export access, its own user's included.
    The reads stay tools: `get_document_access_review`, the `access_level` on every document read,
    and each user's export authorization on `list_users`. See
    [API.md → Restricted and export-controlled documents](API.md#restricted-and-export-controlled-documents-as9100d-7531).
  - The **engineering-authorization grant** (`catalog.ENGINEERING_AUTHORIZATION_OPERATIONS`,
    migration 140): `PUT /users/{user_id}/engineering-authorization`. Deciding who may change the
    engineering record is a person's judgment. The route refuses every API token **403**
    (`app.core.credentials.API_TOKEN_ENGINEERING_AUTHORIZATION`), and the exclusion closes the door a
    person's own JWT would leave open: an agent granting engineering, its own user's included. The
    grant is read from the user row and never carried by an API token, so an agent on a token is judged
    on its bound user's role alone at the widened gates (part revision, ECO writes, document upload).
    An agent on a granted person's own access JWT is that person's session and does carry it.
    The read stays a tool: each user's grant on `list_users`. See
    [API.md → Users (Admin)](API.md#users-admin).
  - The **self-service password change** (`catalog.PASSWORD_OPERATIONS`, 2026-11-23):
    `POST /users/change-password`. Changing your own password is a person's act in their own
    session. The route refuses every API token and every badge / station token **403**
    (`app.core.credentials.PASSWORD_CHANGE_PEOPLE_ONLY`), and the exclusion closes the door a
    person's own JWT would leave open: an agent, possibly following text injected through ERP data,
    changing the person's password and locking them out. See
    [RBAC_PERMISSIONS.md → Credential policy for judgment writes](RBAC_PERMISSIONS.md#credential-policy-for-judgment-writes).
  - The **in-process inspection sign-off** (`catalog.INSPECTION_SIGN_OFF_OPERATIONS`; AS9100D
    8.6): `POST /shop-floor/operations/{operation_id}/inspection`. Recording that an inspection was
    performed is a person's judgment, as an FAI final disposition is. The route refuses every API
    token **403** (`app.core.credentials.API_TOKEN_INSPECTION_SIGN_OFF`), and the exclusion closes
    the door a person's own JWT would leave open: an agent signing an inspection nobody did. The
    operation reads that carry `requires_inspection` / `inspection_complete` stay tools. See
    [API.md → Inspection Schema](API.md#inspection-schema).
  - The four **labor judgments** (`catalog.LABOR_JUDGMENT_OPERATIONS`; Labor Review, 2026-11-23,
    and Labor AI, 2026-12-05): `POST /shop-floor/time-entries/{time_entry_id}/approve`, `…/unapprove`,
    `…/set-clock-out` and `POST /shop-floor/time-entries/bulk-approve` (the same approval, up to 200
    entries per call).
    Approving a time entry, clearing its approval and setting another person's clock-out are a
    person's judgment at the desk. The routes refuse every API token **403**
    (`app.services.labor_review_service.LABOR_JUDGMENT_API_TOKEN_DETAIL`) and every kiosk badge, and
    the exclusion closes the door a person's own JWT would leave open. Approve and unapprove were
    tools before this change and are not any more. The read stays a tool: `list_time_entries`. See
    [API.md → Labor Review](API.md#labor-review).
  - The two **Labor AI settings writes** (`catalog.LABOR_AI_OPERATIONS`; owner rulings 2026-12-05):
    `PUT /labor-ai/settings` and `POST /labor-ai/run`. The settings decide what the Labor AI system
    actor may do to everyone's labor on its own (automatic approve and close), and Run now makes it
    act immediately: an Admin's decision, signed in. The routes refuse every API token and
    non-interactive credential **403** (`app.core.credentials.API_TOKEN_LABOR_AI_SETTINGS`), and the
    exclusion closes the door a person's own JWT would leave open. The reads stay tools:
    `get_labor_ai_settings`, `get_labor_ai_preview`, `get_labor_ai_summary` and
    `list_labor_time_standards`. See [API.md → Labor AI](API.md#labor-ai).
  - The **clock-prompt answer** (`catalog.CLOCK_PROMPT_OPERATIONS`; Labor AI, 2026-12-05):
    `POST /shop-floor/clock-prompts/{time_entry_id}/answer`. "Still working" / "I already stopped" is
    the operator's own word about their own clock, and "I already stopped" is evidence Labor AI may
    close the clock on. The route refuses every API token **403**
    (`app.core.credentials.API_TOKEN_CLOCK_PROMPT`) — a crew-station badge, which is the operator at
    the station, may answer — and the exclusion closes the door a person's own JWT would leave open:
    an agent telling Labor AI a person already left. The prompts themselves are read through
    `my-active-job`, which stays a tool.
  - **Issuing a Certificate of Conformance**, `POST /shipping/{shipment_id}/coc` (shipping/2,
    2026-11-23). The certificate states that the shipped parts conform, and over open quality
    items it accepts them with a reason: a named person's quality judgment. The route refuses every
    API token **403** (`shipment_release_service.API_TOKEN_COC_ISSUE`), and the exclusion closes the
    door a person's own JWT would leave open. The reads stay tools:
    `get_certificate_of_conformance` and `download_certificate_of_conformance_pdf`. Its sibling,
    shipping over open items, is handled the other way: the ship route is **shadowed** by the
    `mark_shipped` convenience tool, which never sends the acknowledgment (§7, §8). See
    [API.md → Shipping](API.md#shipping).
  - The three **routing changes on a released work order** (`catalog.ROUTING_CHANGE_OPERATIONS`;
    owner decision 2026-11-25): `POST /work-orders/operations/{operation_id}/skip`, `…/unskip` and
    `POST /work-orders/{work_order_id}/operations/resequence`. Skipping, restoring or reordering a
    step on a job already on the floor is a person's judgment, and the reason they type is stored
    as required audit evidence. The routes refuse every API token **403**
    (`app.core.credentials.API_TOKEN_ROUTING_CHANGE`), and the exclusion closes the door a person's
    own JWT would leave open: an agent skipping a released job's inspection step with a "reason" it
    wrote itself. Adding a step stays a tool through `add_operation`, which refuses **409** any work
    order that is not a DRAFT. `work_orders_update_operation` stays a tool for its reason-free uses
    (a work-center move, a DRAFT edit), but does not take `change_reason`
    (`catalog.WITHHELD_BODY_FIELDS`), so the route refuses a content edit on a released job **422**.
    See [API.md → Work Orders](API.md#work-orders).
  - The two **work-order part changes** (`catalog.PART_CHANGE_OPERATIONS`):
    `POST /work-orders/{work_order_id}/change-part` and `POST /work-orders/bulk-change-part`.
    Moving a job (or up to 500 of them) onto another part re-pins its BOM, can replace its steps,
    and stores the person's typed reason as required audit evidence: a person's judgment, like a
    routing change. The routes refuse every API token **403**
    (`app.core.credentials.API_TOKEN_WORK_ORDER_PART_CHANGE`), the bulk route's `dry_run` preview included, and
    the exclusion closes the door a person's own JWT would leave open: an agent re-pointing jobs with
    a "reason" it wrote itself. `update_work_order` cannot do it either (`part_id` is not in the
    generic `PUT` body's update schema). See
    [API.md → Work Orders → Changing a work order's part](API.md#changing-a-work-orders-part).
  - The two **laser nest replacements** (`catalog.LASER_NEST_REPLACE_OPERATIONS`, migration 138):
    `POST /laser-nests/{laser_nest_id}/replace` and
    `POST /work-order-templates/{template_id}/nests/{nest_key}/replace`. Replacing a nest publishes
    a new PDF as the next revision of a shared drawing and changes the program for the runs still to
    cut, with a typed reason stored as required audit evidence: a person's judgment. The routes
    refuse every API token **403** (`app.core.credentials.API_TOKEN_NEST_REPLACE`), and the exclusion
    closes the door a person's own JWT would leave open. The change-record reads stay tools:
    `list_laser_nest_revisions`, `get_laser_nest_revisions` and `list_work_order_template_nests`.
  - The two **laser nest assembly writes** (`catalog.LASER_NEST_UNIT_OPERATIONS`, migration 155):
    `POST /laser-nests/{laser_nest_id}/unit` and `POST /work-orders/{work_order_id}/link-parent`.
    Tagging which assembly a nest is cutting for, and linking a standalone nest job to a parent
    assembly, are office judgments with required audit evidence. The routes refuse every API token
    **403** (`API_TOKEN_NEST_UNIT` / `API_TOKEN_NEST_PARENT_LINK`). Standalone import with
    `parent_work_order_id` is the same parent-link judgment and refuses every API token **403**
    (`API_TOKEN_NEST_PARENT_LINK`); `import_laser_nest_package` does not forward that field.
    The worklist read `GET /laser-nests/no-assembly` stays a tool (`list_laser_nests_with_no_assembly`). It returns one row per laser nest work order, with the job's live programs.
  - The ten **part change-log writes** (`catalog.PART_CHANGE_JUDGMENT_OPERATIONS`, migration 142):
    `POST /part-change-log`, `POST /parts/{part_id}/change-log` (from a BOM line, with an optional
    component revision bump), `PATCH /part-change-log/{entry_id}` and `POST /part-change-log/{entry_id}/`
    `respond`, `…/implemented`, `…/verify`, `…/withdraw`, `…/supersede`, `…/reconfirm` (PR 7b) and `…/carry` (PR 10b, migration 146). Recording a change against a
    part, deciding a floor suggestion, verifying a change on a unit and carrying a change to the
    same-as parts are each a person's judgment,
    attributed to that person. The routes refuse every API token **403**
    (`app.core.credentials.API_TOKEN_PART_CHANGE`), and the exclusion closes the door a person's own
    JWT would leave open. The reads stay tools: `list_part_change_log`, `list_change_log` and
    `get_change_log_entry`.
  - The two **change-log workbook import** routes (`catalog.PART_CHANGE_IMPORT_OPERATIONS`, PR 4d):
    `POST /part-change-log/import/preview` and `POST /part-change-log/import/commit`. The import
    creates unit parts and BOM lines and records entries attributed to the people the initials map
    names: Admin / Manager only, and every API token is refused **403**
    (`app.core.credentials.API_TOKEN_PART_CHANGE`). The preview goes with its commit. The sheet
    export stays a tool: `export_part_change_log`.
  - The three **laser nest parts backfill** routes (`catalog.LASER_NEST_PART_BACKFILL_OPERATIONS`,
    PR 6c): `POST /laser-nests/parts/backfill/preview`, `POST /laser-nests/parts/backfill/commit`
    and `POST /laser-nests/parts/backfill/commit-unit`.
    The commit records which parts a planner accepted on nests imported before PR 6 (a confirmed
    link is a person's judgment, REQUIRED audit `source: backfill`); both refuse every API token and
    crew-station badge **403** (`operation_action_gates.API_TOKEN_NEST_PART_BACKFILL`), and the
    preview goes with its commit. The matcher read stays a tool: `match_laser_nest_parts`.
  - The two **laser nest parts AI read** routes (`catalog.LASER_NEST_PART_AI_READ_OPERATIONS`,
    PR 6d): `POST /laser-nests/parts/ai-read` and `POST /laser-nests/{laser_nest_id}/parts/ai-read`.
    Each sends one company nest PDF with no text layer to the model (gated by the company's
    `allow_ai_egress`), is an explicit action by a person signed in as themselves, and refuses every
    API token and crew-station badge **403** (`operation_action_gates.API_TOKEN_NEST_PART_AI_READ`).
    Its rows reach a nest only through the import or backfill commit, always as proposals.
  - The three **BOM-revision verbs** (`catalog.BOM_REVISION_OPERATIONS`, PR 7b and PR 9):
    `POST /parts/{part_id}/customer-revision` (the revision bump, a copy of the active BOM to a draft
    at the new label, and the part's open changes sent back for re-confirmation),
    `POST /parts/{part_id}/bom-revision-copy` (PR 9: the same copy to a draft at the part's current
    revision, with no bump) and `POST /bom/{bom_id}/activate` (which BOM revision the part builds from). Each is a person's
    judgment about what the shop builds; the routes refuse every API token **403**
    (`app.core.credentials.API_TOKEN_BOM_REVISION`), and the exclusion closes the door a person's own
    JWT would leave open. The revision reads stay tools, among them `compare_bom_revisions` (PR 7c).
  - The **kiosk floor-suggestion door** (`catalog.PART_CHANGE_FLOOR_OPERATIONS`, PR 5a):
    `POST /shop-floor/operations/{operation_id}/change-suggestions`, and its photo upload
    `POST /shop-floor/operations/{operation_id}/change-suggestions/photo` (PR 5c). A floor suggestion is
    a person's own words, raised at the kiosk by the person signed in or the badge just scanned, and the
    photo exists only to feed one. Both routes refuse every API token **403**
    (`app.core.credentials.API_TOKEN_PART_CHANGE`), and the exclusion closes the door a person's own JWT
    would leave open.
  - The two **same-as verbs** (`catalog.PART_SAME_AS_OPERATIONS`, PR 10a, migration 145):
    `POST /parts/{part_id}/same-as` (link this part and another as the identical physical item, with
    a required reason) and `POST /parts/{part_id}/same-as/unlink`. Linking is a person's assertion
    the ERP cannot test; both routes refuse every API token **403**
    (`app.core.credentials.API_TOKEN_PART_SAME_AS`), and the exclusion closes the door a person's own
    JWT would leave open (an agent asserting two parts are one item nobody looked at). The reads stay
    tools: `get_part_same_as` and `list_part_same_as_candidates`.

The `Import Batches` tag also excludes the recoverable Import Center review, receipt,
correction and commit routes. These wrap the same cutover loaders, including their
historical status transitions, so exposing a generic batch commit would reopen the
excluded-loader path. File correction and credential input stay in Import Center.

On the commit that shipped API tokens: 706 operations, 689 secured, 680 candidates, 16 shadowed
(§8), 2 excluded → **662 generated tools**. On 2026-11-15, with fourteen excluded and the CAR form /
FAI log, Approved Supplier List and equipment-asset / PM-import routes added: **764 generated tools**
(`--print-catalog` `counts`). On 2026-11-16 bulk release added one secured route and its exclusion
together, so fifteen were excluded and the count stayed **764**; the five comment / watcher writes then
joined the exclusions (twenty) and the three comment reads were added: **767 generated tools**; the
three report-template routes then made it **770 generated tools**, and on 2026-11-19 the NCR
re-verification and CAR effectiveness verbs **772**, the five PO quality flow-down routes
**777**, the inventory ownership route (migration 129) **778**, and the document access review
(migration 131) **779**; the four floor-PIN writes and the two document-access writes joined the
exclusions (twenty-six) without changing the count. On 2026-11-20 maintenance log entries made it
**780**; on 2026-11-23 the self-service password change and the inspection sign-off joined the
exclusions (twenty-eight) and company creation was deleted with its route, while Department pick
list, the Sheet Gaps list, the four untied laser-nest reads and System Health were added (**784**);
then Labor Review added one read and moved the two labor-approval tools into the exclusions with the
new set-clock-out write (thirty-one): **783**; the CoC issue then joined the exclusions
(thirty-two) and the ship route was shadowed by `mark_shipped` (17 shadowed): **781**; on 2026-11-25
skip / unskip / resequence were added and excluded together (thirty-five), so it stays **781**;
on 2026-11-30 the work order template refresh route made it **782 generated tools**; on 2026-12-02
the bulk work-center move made it **783**; on 2026-12-05 Labor AI added four reads and four excluded
writes (thirty-nine): **787**; on 2026-12-08 the Due Dates read made it **788**; the same day laser nest replacement (migration 138) added three reads and two excluded writes (forty-one): **791**; on 2026-12-10 the part revision history and customer-link candidate reads (migration 139) made it **793**; the same day the part where-used read (migration 141) made it **794**; the same day the part history read (PR 3c) made it **795**. The same day the part change log (migration 142) added three reads and seven excluded writes (forty-nine; the engineering-authorization grant had already made it forty-two): **798**. Then PR 4c's record-a-change-from-a-BOM-line write joined the exclusions (fifty), so it stayed **798**; the same day the change-log workbook import and export (PR 4d) added one read and two excluded routes (fifty-two): **799**. On 2026-12-11 the laser nest parts matcher (migration 143) made it **800**; the same day the laser nest parts backfill (PR 6c) added two routes and excluded both (fifty-four), so it stayed **800**. The same day the laser nest parts reads (PR 6b: `get_part_nests`, `list_unmatched_laser_nest_parts`) made it **802**. The PR 6b review fixes (`get_laser_nest_parts`, `update_laser_nest_part`) made it **804**. The same day the laser nest parts AI read (PR 6d) added two routes and excluded both (fifty-six), so it stayed **804**. The same day the BOM-revision verbs (PR 7b) added three excluded writes (fifty-nine), so it stays **804**. The same day BOM revision compare and the BOM export (PR 7c) added two reads: **806**. The same day the kiosk floor-suggestion door (PR 5a) joined the exclusions (sixty), so it stays **806**; the same day the work-order "changed — verify" read (PR 5b) made it **807**. The same day the kiosk suggestion's photo upload (PR 5c) joined the exclusions (sixty-one), so it stays **807**; the same day the kiosk's "my suggestions" read (PR 8) joined them (sixty-two), and so did the BOM revision copy (PR 9; sixty-three), so it stays **807**. On 2026-12-12 same-as part groups (PR 10a, migration 145) added two reads and two excluded writes (sixty-five): **809**; the same day the carry to same-as parts (PR 10b, migration 146) joined the exclusions (sixty-six), so it stays **809**; the same day the revision carry preview read (PR 11, no migration) made it **810**; on 2026-12-18 the batch-release preview (`preview_batch_release_route`, `POST /work-orders/batch-release/preview`) made it **811**; the same day the batch-release create (`create_batch_release_route`, `POST /work-orders/batch-release`) made it **812**; on 2026-12-19 the eligible-units read (`list_batch_release_eligible_units`, `GET /work-orders/batch-release/eligible-units`) made it **813**; on 2026-12-20 the customer-identity near-match read (`suggest_customer_identity_near_matches`, `GET /work-orders/customer-identity-near-matches`) made it **814**; the same day the first-day checklist routes (`get_my_first_day_checklist`, `save_my_first_day_checklist`, `get_kiosk_first_shift_checklist`, `save_kiosk_first_shift_checklist`) made it **818**; on 2026-12-21 the self-scoped tour-completion routes (`list_my_tour_completions`, `complete_my_tour`, `reset_my_tour_completions`) made it **821**; the hire-invite reissue (`reissue_user_invite`, `POST /users/{user_id}/invite`) made it **822**. The public invite preview and accept routes stay unauthenticated and are not tools.

### 6.2 Naming and the collision policy (`app/mcp/naming.py`)

1. **Function name** = the operationId prefix before `_api_v1_`
   (`create_work_order_api_v1_work_orders__post` → `create_work_order`); a trailing `_endpoint`
   is dropped (`create_manual_laser_nest_endpoint` → `create_manual_laser_nest`).
2. **Unique across the catalog → used bare.**
3. **Collision → every member gets `<tag_slug>_<function_name>`**; none keeps the bare name, so a
   bare name never silently points at whichever router sorted first. Tag slug = lowercase,
   non-alphanumerics → `_`, collapsed (`Shop Floor` → `shop_floor`, `Customer Complaints & RMA` →
   `customer_complaints_rma`). Real examples: `work_orders_start_operation` / `shop_floor_start_operation`;
   `preventive_maintenance_get_dashboard` / `customer_complaints_rma_get_dashboard` /
   `statistical_process_control_get_dashboard` / `tool_fixture_management_get_dashboard`;
   `quotes_get_quote` / `fabrication_quoting_get_quote`;
   `reports_get_quality_metrics` / `analytics_bi_get_quality_metrics`.
4. **The prefix propagates to the family.** Every function name has a *noun phrase*: the tokens
   after the first (verb) token, with the last token singularized — `ies` → `y`; `es` dropped when
   the stem ends in `sh` / `ch` / `x` / `s` / `z`, so `list_finishes` → `finish`; otherwise a
   trailing `s` dropped, so `list_machines` → `machine` and `delete_work_order` → `work_order`; a
   token ending in `ss` is left alone. Within one tag, the noun phrases of the collision-prefixed
   functions form a set, and **every other function in that tag whose noun phrase is in the set is
   prefixed with the tag slug too**, so a resource family reads as one family rather than two
   prefixed and two bare members. The customer-document and fabrication routers both define
   `get_quote` / `list_quotes`, so `quotes_send_quote` and `fabrication_quoting_approve_quote`
   carry the same family prefixes as their siblings. Other examples:
   `routing_delete_operation` / `routing_reorder_operations` beside `routing_add_operation`;
   `shop_floor_resume_operation` beside `shop_floor_start_operation`;
   `work_orders_delete_work_order` / `work_orders_restore_work_order` beside
   `work_orders_start_work_order`. A **reserved** name (rule 5) does not seed propagation: every
   generated function that carries a convenience name is shadowed by that tool, so there is no
   visible split to repair, and seeding from it would prefix every `*_part`, `*_inventory` and
   `*_work_center` tool. Propagation is a single pass — a reached member's noun phrase is already
   in the set, so it can never widen it. Singularization is deliberately dumb and only has to be
   consistent within a family; its one known miss is `clauses` → `claus` against `clause`, which
   can only ever cost a propagation, never invent one.
5. **Convenience names are reserved.** A lone generated function named `search` would surface as
   `<tag>_search` rather than fight the convenience tool for the name.
6. **Names are assigned over the full secured set *before* shadowing.** Shadowing the Work Orders
   `add_operation` / `get_work_order` / `create_work_order` does not hand the bare name to their
   twins: they stay `routing_add_operation`, `preventive_maintenance_get_work_order`,
   `preventive_maintenance_create_work_order`. A generated name is therefore the same on every
   transport and regardless of what is shadowed.
7. **≤ 64 characters**, matching `^[a-zA-Z0-9_-]{1,64}$` (SDK-enforced on the wire): the tag slug
   is trimmed first, then the name. Longest name today: `preventive_maintenance_complete_work_order`
   (42). The policy is **total**: two members colliding under one tag, or a truncation that folds two
   names together, get a deterministic numeric suffix (`_2`, `_3`, … in sorted-key order) rather
   than raising — the catalog is built at import of `app.main`, and a naming nicety must never keep
   the API from booting. No live name needs the suffix today; `tests/test_mcp_catalog.py` pins that,
   so a suffixed name is noticed in CI rather than in a prompt.

**The consequence to remember:** a generated name can **shift** the day a collision appears — and
not only its own. `list_work_orders` is `work_orders_list_work_orders` today only because the
maintenance router also defines a `list_work_orders`; and `delete_work_order` is
`work_orders_delete_work_order` although nobody else defines a `delete_work_order` — its *siblings*
collide, and the family rule carries the prefix across. Delete the maintenance twins and both would
surface bare again. Convenience tools (§7) have fixed names for exactly that reason; anchor prompts
on them, and re-run `--print-catalog` after adding a router. `backend/tests/test_mcp_docs_names.py`
holds this file, `CLAUDE.md` and `API.md` to the live catalog, so a shifted name turns CI red rather
than leaving a stale runbook.

### 6.3 Input schema

One JSON object per tool, `$ref`s fully inlined (MCP clients receive a self-contained
`inputSchema`; cycles and depth > 12 degrade to a described stub rather than failing the catalog).
Pydantic's auto-`title` **keyword** is stripped; a body **field** named `title` (NCRs, CARs, ECOs,
complaints, process sheets, QMS clauses and evidence, maintenance work orders, AI recommendations,
document uploads — 17 routes, 10 of which require it) is kept, and `default` / `example` / `enum` /
`const` values are copied as opaque data. `description`, `enum`, `default`, `format`, `minimum`
etc. are kept. Every schema is **`additionalProperties: false`**: a misspelled argument
(`serach`) is a 422 that names it, never a silently dropped filter that returns the *unfiltered*
result with `isError: false`.

| OpenAPI | Tool argument |
|---|---|
| Path parameter | Required top-level property |
| Query parameter | Top-level property (required per spec) |
| JSON body that is an object | Its properties **merged at the top level**; the executor splits them back out. If a body field shares a name with a path/query parameter it is renamed `body_<x>` (no route needs this today) |
| JSON body that is not an object (a bare array, a free-form dict, an optional model) | A single `body` property sent as-is, **described with the body schema's own title** so a free-form dict says what it is: `The request body (Operation Order), sent as-is.` on `routing_reorder_operations`, `Permissions` on `update_role_permissions` |
| Multipart / form | Form fields as properties; each file field is an object `{"filename": str, "content_base64": str, "content_type"?: str}` (a list of them for multi-file fields). File tools include `upload_document`, `import_parts_csv` and fabrication source `upload_file`. FastAPI 0.136 emits `{"type": "string", "contentMediaType": "application/octet-stream"}` for an `UploadFile`; the older `format: binary` is recognised too |
| Header / cookie parameter | Dropped — transport concerns the executor never forwards (the API has exactly one: `if-none-match` on `GET /shop-floor/dashboard`) |

Arguments are validated against that schema with `jsonschema` before dispatch; a failure is a
422-shaped `is_error` result listing up to 10 problems as `"<tool>: <location>: <message>"` plus a hint.

### 6.4 Description and annotations

Description: `"<METHOD> <path> — <summary>. <first docstring paragraph> [<Tag>]"`, capped at ~600
characters, `(DEPRECATED)` appended when the route is deprecated (one today: `issue_inventory`).
Because the docstring feeds the tool description, **route docstrings are now agent-facing text** —
keep their first paragraph accurate.

Annotations (`ToolAnnotations`): `read_only_hint` for `GET`; `destructive_hint` for `DELETE` or a
function name containing `delete`/`void`/`cancel`/`purge`/`reset`/`hard`; `idempotent_hint` for
`GET`/`PUT`/`DELETE`; `open_world_hint` always `false`.

---

## 7. The convenience tools (fixed names)

Sixteen hand-written tools, listed **first** in `tools/list` (then the generated catalog sorted by
name). Each one reaches data exactly like a generated tool — an HTTP request through the executor
as the caller — and each **shadows** the raw route(s) it fronts (§8), so there is exactly one door
to those routes and the rules below cannot be bypassed by calling the raw twin. Every convenience
schema is `additionalProperties: false` (§6.3): an argument the table does not list is refused
with a 422 that names it, never accepted-and-ignored.

| Tool | Route(s) | Arguments | Behaviour |
|---|---|---|---|
| `search` | `GET /search/` | `q` (required, 1–100 chars), `limit` (1–50, default 20), `types` (comma-separated, singular names: `part`, `work_order`, `customer`, `bom`, `bom_line`, `routing`, `user`, `vendor`, `purchase_order`, `quote`, `document`; an unknown name is a 422) | Global search, run with the caller's own token. Omitting `types` searches every type, so BOM find numbers (`29-2`, `ACME-100 29-2`), drawing numbers and documents the caller may open are included. Matching rules: [API.md → Global search](API.md#global-search-and-customer-edits) |
| `list_work_centers` | `GET /work-centers/` | `name` (case-insensitive substring over name **and** code), `active_only` (default `true`) | Fetches with `limit=5000` and filters client-side; returns `id`, `code`, `name`, `type`, `is_active` |
| `create_work_order` | `POST /work-orders/` | `part_id`, `quantity_ordered` (required); `work_order_type`, `parent_work_order_id`, `priority`, `due_date`, `customer_name`, `customer_po`, `unit_number`, `notes`, `special_instructions`, `sequential_operations`, `serial_numbers`, `auto_routing` (query, default `true`). **No `status` argument** — passing one is a 422 | See [DRAFT guarantees](#9-draft-guarantees). Refuses `work_order_type: "laser_cutting"` **before** calling, with the API's own wording |
| `add_operation` | `POST /work-orders/{id}/operations` | `work_order_id`, `name`, `work_center` (required; **int id or name/code string**); `sequence` (10–990, multiple of 10); passthrough `operation_number`, `description`, `setup_instructions`, `run_instructions`, `setup_time_hours`, `run_time_hours`, `run_time_per_piece`, `requires_inspection`, `inspection_type`, `component_part_id`, `component_quantity`, `operation_group`. No `change_reason`: the tool adds steps to a **DRAFT work order only**. `quantity` is accepted by the schema only to be **refused 422 with an explanation** | **Name guard** (below). **DRAFT only**: it reads the work order first and refuses **409** one that is not a DRAFT, before any write (a released job's routing is a person's change, with their reason, in the app; the route's own 422 for a missing reason also stands if the job is released in between). Work center by name: exact match on name or code → substring → refuses **404** on none, **409** naming the candidates on more than one ("Pass the id"). `sequence` omitted → the next multiple of 10 after the current maximum (10 on an empty plan). **An operation has no quantity of its own** — it runs the work order's `quantity_ordered`; `component_quantity` is the BOM component demand for the step (the per-operation piece target on a batch job), not an operation quantity, so the spec's `quantity` is not aliased to it. Not for laser WOs (the route refuses 400) |
| `get_work_order` | `GET /work-orders/{id}` or `/work-orders/by-number/{n}` | `work_order_id` **or** `work_order_number` (percent-encoded into the path, so `../` or `?` cannot steer the call onto another route) | Full `WorkOrderResponse`: operations, nests (`operations[].laser_nest`), status, `version`; cost by element (`job_cost_actuals`, null without a JobCost) and `issued_material_cost`; per operation `hours_source` / `recorded_setup_hours` / `recorded_run_hours` / `hours_include_backfill`. Both branches return the same body (by number does not reconcile on read) |
| `update_work_order` | `PUT /work-orders/{id}` | `work_order_id`, `version` (required); `quantity_ordered`, `priority`, `status`, `sequential_operations`, `due_date`, `customer_name`, `customer_po`, `unit_number`, `notes`, `special_instructions`, `quantity_complete`, `quantity_scrapped`, `scrap_reason` — every `WorkOrderUpdate` field, pinned to the route's own schema by a catalog test | The header edit verb, version-gated (409 when stale). **`status` accepts `draft` / `on_hold` / `cancelled` only** (and `on_hold` only on a released or in-progress job — the route refuses a draft **409**, it has nothing on the floor to hold): `released` and `in_progress` are refused **422** naming the real verbs (`release_work_order`, `work_orders_start_work_order`; both refusals also name `work_orders_resume_work_order`, because the release verb takes draft jobs only, the start verb takes released jobs only, and a hold is lifted by the resume tool) — the route's blind `setattr` would accept them with no `released_at` / `released_by` and no operation promotion; `complete` / `closed` are refused by the route itself. `status: "draft"` is how a released-but-unstarted job is put back (the nest tools use the same PUT); the route then returns every un-worked READY operation to PENDING itself, one required audit row each (**503**, nothing changed, when those rows cannot be written). With an API token, a `quantity_scrapped` above the header's recorded scrap is refused **403** by the route (owner decision 2026-11-07 — a person reports scrap); so are, as this PR's extension, a changed `scrap_reason`, any other change to the header's `quantity_complete` / `quantity_scrapped` (either direction) and lowering `quantity_ordered` once work is recorded. Omitting those fields or re-sending the recorded values works |
| `duplicate_work_order` | `POST /work-orders/{id}/duplicate` | `work_order_id`, `quantity_ordered` (both required — the route requires the quantity; a laser job ignores it and derives its own from the copied nests), `due_date` | Copies the *plan* onto a new DRAFT (`WORK_ORDER_TEMPLATES.md` / duplicate service); post-checks DRAFT |
| `release_work_order` | `POST /work-orders/{id}/release` | `work_order_id` | Explicit only; the route refuses anything not DRAFT. The **only** tool that releases work |
| `import_laser_nest_package` | `POST /work-orders/laser-nest-packages/standalone/import` or `POST /work-orders/{id}/laser-nest-packages/import` | `work_order_id` (omit for standalone), `file` `{filename, content_base64, content_type?}` **or** `source_path`, `rows` (list → sent as the JSON string the route expects, or a string), `work_center_id`, `due_date` (standalone only), `sheet_match_provenance`, `release` (default `false`) | See [Nest import demotion](#10-nest-import-demotion). Returns `{import, work_order, demoted_to_draft, operations_returned_to_pending, note}`. An API token re-importing onto a laser job whose nest operations have recorded good, scrap, a start or any labor, or whose header already carries good or scrap, gets the route's **403** re-import text (`Re-importing a nest package replaces nests that already have recorded work …`) as an `is_error` result, nothing written (this PR's extension; a person's re-import is unchanged) |
| `add_laser_nest` | `POST /work-orders/{id}/laser-nests/manual` | `work_order_id`, `cnc_number`, `planned_runs` (required; 1–9,999, the route's own bound, so a larger count is refused by the tool's schema before any call); `nest_name`, `material`, `thickness`, `sheet_size`, `work_center_id`, `material_part_id`, `qty_per_run` (the route's `LaserNestManualCreate`, pinned by a catalog test); `release` (default `false`) | Keys one nest by hand onto an assembly parent (its laser child is found-or-created by the route) or a laser WO. The route lands a **new** or previously **DRAFT** laser WO as DRAFT with the new nest PENDING unless `release=true` (recording the release as the caller's when it was a draft or unstamped; an **on-hold** job stays on hold and the `note` says so, naming `work_orders_resume_work_order`); the tool applies §10 to it — a **new** laser WO, or one that was **DRAFT before the call**, comes back DRAFT with PENDING operations; a job already on the floor (released / in progress / on hold before the call) is **never taken off it** (`demoted_to_draft: false` + a `note`). A complete, closed, or cancelled laser WO is refused **409**. Refuses **409** a job whose nests came from a package import (§10 rule 1, the other direction). Returns `{nest, work_order, demoted_to_draft, ...}` |
| `get_shop_floor_dashboard` | `GET /shop-floor/dashboard` (+ `GET /shop-floor/dispatch-board`) | `include_dispatch_board` (default `false`) | With the flag: `{"dashboard": …, "dispatch_board": …}` |
| `list_inventory` | `GET /inventory/` or `GET /inventory/summary` | `summary` (default `false`), `part_id`, `warehouse`, `location_code`, `has_quantity` (default `true`), `ownership` (`company` / `customer` / `supplier`), `owner_customer_id`, `owner_vendor_id`, `limit` (default 200, max 10000), `offset` | `summary=true` → per-part totals, with `owned_by_others_on_hand`; with it, only `limit` / `offset` are sent, so the part, location and ownership filters apply to the row list only. Each row names its owner (`ownership`, the owner id, `owner_name`) |
| `list_purchase_orders` | `GET /purchasing/purchase-orders` | `status`, `vendor_id`, `deleted_only`, `limit` (default 200), `offset` | |
| `list_quality_ncrs` | `GET /quality/ncr` | `status`, `part_id`, `skip`, `limit` (default 100) | |
| `list_parts` | `GET /parts/` | `search`, `part_type`, `item_group` (default `engineering`), `active_only`, `include_bom_components`, `top_level_only`, `include_deleted` (admin), `skip`, `limit` (default 100, max 500) | |
| `mark_shipped` | `POST /shipping/{id}/ship` | `shipment_id` (required), `tracking_number` | Ships with **no request body, ever**: the acknowledgment that accepts open quality items (an open NCR, a first article not passed, a quality hold) is a person's decision in the app. A job with open items comes back as the route's **409** listing them, as an `is_error` result |

**Operation-name guard (`add_operation`).** An operation is a short shop-floor step (`Laser`,
`Brake`, `Weld`, `Deburr`), never a file. A name is refused — **422, not rewritten** — when it
contains `/` or `\`, ends with `.dxf` / `.dwg` / `.nc` / `.pdf` (case-insensitive), or equals
`Part Detail` case-insensitively (a DXF export label). `operation_number` is the bare identifier
(`"10"`, never `Op 10` — `CLAUDE.md` → Conventions).

---

## 8. Shadowed raw operations

These 17 `(METHOD, path)` pairs are **dropped from the generated catalog**; the convenience tool is
the only door to them (`convenience.SHADOWED_OPERATIONS`):

| Raw operation | Replaced by |
|---|---|
| `POST /api/v1/work-orders/` | `create_work_order` |
| `PUT /api/v1/work-orders/{work_order_id}` | `update_work_order` |
| `POST /api/v1/work-orders/{work_order_id}/duplicate` | `duplicate_work_order` |
| `POST /api/v1/work-orders/{work_order_id}/release` | `release_work_order` |
| `POST /api/v1/work-orders/{work_order_id}/operations` | `add_operation` |
| `POST /api/v1/work-orders/laser-nest-packages/standalone/import` | `import_laser_nest_package` |
| `POST /api/v1/work-orders/{work_order_id}/laser-nest-packages/import` | `import_laser_nest_package` |
| `POST /api/v1/work-orders/{work_order_id}/laser-nests/manual` | `add_laser_nest` |
| `GET /api/v1/search/` | `search` |
| `GET /api/v1/work-centers/` | `list_work_centers` |
| `GET /api/v1/work-orders/{work_order_id}` | `get_work_order` |
| `GET /api/v1/shop-floor/dashboard` | `get_shop_floor_dashboard` |
| `GET /api/v1/inventory/` | `list_inventory` |
| `GET /api/v1/purchasing/purchase-orders` | `list_purchase_orders` |
| `GET /api/v1/quality/ncr` | `list_quality_ncrs` |
| `GET /api/v1/parts/` | `list_parts` |
| `POST /api/v1/shipping/{shipment_id}/ship` | `mark_shipped` |

Every other operation stays generated — including the neighbours of the shadowed ones
(`work_orders_start_work_order`, `work_orders_update_operation`, `preview_laser_nest_package_import`,
`get_work_order_by_number`, `update_laser_nest`, `get_inventory_summary`, `get_purchase_order`, …) —
except the operations in `EXCLUDED_OPERATIONS` (§6.1) — the two cutover loaders, AI Accept &
apply, the two customer export-control writes, the four egress kill-switch writes, the three Approved Supplier
List writes, the two legacy ASL-table writes, bulk release, the five comment / watcher writes, the four floor-PIN writes and the two document-access writes — which have no tool and no replacement. Adding a convenience tool whose route is *not* in the shadow set is a build error
(`build_registry` refuses a duplicate name) rather than a silent win.

---

## 9. DRAFT guarantees

- **`create_work_order` always lands DRAFT.** The route has no `status` input — neither
  `WorkOrderBase` nor `WorkOrderCreate` declares one; the model column defaults `DRAFT` and pydantic
  drops an extra `status` key — so the tool cannot "force" anything. It **forwards only the
  listed fields** (a `status` or `operations` argument is refused 422 by the strict schema before
  the handler runs; the allowlist is a second fence — operations are added one at a time through
  `add_operation` so each name passes the guard), and **post-checks** the response: a work order that came back in
  any status but `draft` is reported as a loud `is_error` (status 500) carrying the created work
  order in `work_order`. Unreachable against today's route; kept so a future route change cannot
  silently break the rule.
- **`duplicate_work_order` lands DRAFT** (the duplicate service builds a DRAFT; the tool post-checks
  `work_order.status` the same way and reports the payload under `duplicate` if not).
- **`release_work_order` is the only release.** Nothing else in the package moves a work order to
  RELEASED — not creation, not duplication, not template use (`use_work_order_template` is a
  generated tool over a route that itself lands DRAFT), and not the header update: the generic
  `PUT /work-orders/{id}` is shadowed by `update_work_order`, which refuses `status: released` and
  `status: in_progress` (422 naming `release_work_order` / `work_orders_start_work_order`, and for
  both also `work_orders_resume_work_order`) because
  the route's blind `setattr` would accept them with no `released_at` / `released_by` and no
  operation promotion — a release the audit trail could not attribute. The two Excel-cutover
  loaders that mint work orders RELEASED / IN_PROGRESS outright are not tools (§6.1), and neither
  is the app's bulk release (`POST /work-orders/bulk-release`, §6.1), so an agent releases one job
  per call. The nest
  routes are the ones *born* RELEASED, and §10 is how the tools handle them.

---

## 10. Nest import demotion

The application's nest-package import and the manual-nest route land a **new or previously
DRAFT** laser work order as **DRAFT, with nest operations PENDING**, unless `release=true`.
With `release=true` both routes set the laser work order RELEASED and record that release
(`released_by` = the caller, `released_at` = now) when the laser work order was new, a draft or
unstamped — an existing stamp is kept. Both **keep an on-hold laser work order on hold**, and
both leave a job already RELEASED / IN_PROGRESS on the floor. A complete, closed, or cancelled
laser job is refused **409**. `import_laser_nest_package` and `add_laser_nest` keep those
routes and add four rules:

1. **Manual nests and a package import are never mixed on one job — in either direction, and the
   check reads the LASER work order.** A production parent carries no nests of its own: they live
   on its laser child, and `WorkOrderResponse` has no pointer to that child, so with a
   `work_order_id` the tool `GET`s the target and, for a production parent, finds the live
   `laser_cutting` child through the work-order list (`parent_work_order_id` = the parent, narrowed
   by the parent's part number) before looking at `operations[].laser_nest`. A nest with
   `cnc_file_name` **null** was keyed by hand. `import_laser_nest_package` refuses **409** naming
   the manual nests when any exist ("A package import REPLACES every nest on the job … Import into
   a fresh standalone laser work order instead"); `add_laser_nest` refuses **409** when the job's
   nests came from a package import (`cnc_file_name` set), because the next import would replace
   the hand-keyed nest silently. Both refusals run before anything is uploaded or written.
2. **Default DRAFT, unless `release=true`, the job is on hold, or it was already on the floor —
   header AND operations.** The route now lands a new or previously DRAFT laser job as DRAFT
   with nest operations PENDING. The tool still passes `release` through and, if the route
   left a new or previously DRAFT job RELEASED while `release` is false, demotes it. A job
   that was released / in progress / on hold before the call is left as the route set it
   (`demoted_to_draft: false` plus a `note` saying why), the same rule `add_laser_nest`
   already applies: re-importing nests must not take a running job off the floor, and
   return-to-draft is refused once work has started. The route's response carries
   `child_work_order` (a full `WorkOrderResponse`, `work_order_type='laser_cutting'`).
   An on-hold laser work order stays on hold. A held
   job is **left held** whatever `release` says (`demoted_to_draft: false`, and the `note` says the
   job is still ON HOLD and names `work_orders_resume_work_order`) — exactly as `add_laser_nest`
   leaves it (rule 3): demoting it would lift the hold with no Resume Work Order and no required
   hold-cleared audit row. Otherwise, for a new or previously DRAFT job the route left RELEASED, the tool issues `PUT /work-orders/{child.id}`
   `{"version": child.version, "status": "draft"}` — the ordinary, audited, version-gated update verb,
   which itself returns every **un-worked** READY operation to PENDING with one required audit row
   each (the route's own rule: a draft leaves no cards on the dispatch board or the kiosk) — and
   **then** `PUT /work-orders/operations/{id}` `{"version", "status": "pending"}` for any operation
   still READY (one the route leaves READY because labor is already recorded against it), in that
   order: the app's reconcile-on-read promotes the PENDING operations of a RELEASED work order but
   never those of a DRAFT one, so a read between the two steps cannot race the demote back. For a
   freshly imported package the second step usually has nothing to send. Either way the tool's
   contract holds: a job it hands back DRAFT carries no READY operation, so no nest stays on the board
   startable by badge. The result is
   `{"import": <raw import response>, "work_order": <re-read WO>, "demoted_to_draft": true,
   "operations_returned_to_pending": N, "note": …}`, where `N` counts the operations the header `PUT`
   demoted plus any the tool demoted itself; the `note` discloses what the demote cannot
   undo — `released_at` / `released_by` still carry the release the route recorded, and
   `release_work_order` re-stamps them when the planner releases. (A stamp on a DRAFT job is
   harmless: `update_work_order` cannot put a draft on hold, and the next release re-stamps.) With `release=true` the tool
   returns `{"import": …, "work_order": child, "demoted_to_draft": false}` and leaves the job on
   the floor's board.
3. **`add_laser_nest` applies the same DRAFT default only to a job that was not on the floor.** The
   route leaves a new or previously DRAFT laser work order DRAFT unless `release=true`. The tool
   records the laser work order's status *before* the call: a **new** child, or one that was
   **DRAFT**, comes back DRAFT with PENDING operations exactly as in rule 2; a job that was
   released / in progress / on hold before the nest was added is left as the route set it
   (`demoted_to_draft: false` plus a `note` saying why) — adding a nest to a running job must never
   take the job off the floor. The route itself **keeps an on-hold job on hold** (and so does a
   package import, with or without `release=true` — rule 2): the `note` then says the job is still
   ON HOLD and that its nests are refused by clock-in and every start verb until
   `work_orders_resume_work_order` runs. `release=true` records the release (`released_by` /
   `released_at`) on a new or previously-DRAFT laser work order, keeping an existing stamp.
4. **A failed demote is loud.** If the header `PUT` fails (409 on a concurrent edit, 403, …) the
   result is `is_error` with the PUT's status and a message beginning **`IMPORT SUCCEEDED, BUT work
   order … is still RELEASED`** (`NEST ADDED, BUT …` from `add_laser_nest`), with the `import` /
   `nest` and `work_order` payloads (and `demoted_to_draft: false`) as top-level keys of the result
   beside `status` and `detail` — the work order exists and is released; put it
   back to DRAFT from the UI or with `update_work_order` (`work_order_id`, `version`,
   `status: "draft"`). If the header landed but an operation `PUT` failed, the message says exactly
   that (**`… is DRAFT, BUT N of its operations are still READY`**, naming them with the route's
   own detail) and `operations_returned_to_pending` counts the ones that did land (the header's
   included).

Either `file` or `source_path` is required (422 otherwise). `rows` given as a list is serialised to
the JSON string the multipart route expects; `due_date` is sent only on the standalone path.
The upload decodes on the bridge side under `WERCO_MCP_MAX_UPLOAD_BYTES` (413-shaped tool error
over it) and is then subject to the route's own `LASER_UPLOAD_MAX_BYTES` (50 MB).

**What this is not.** The demote is the owner's rule for the *MCP* layer, not what makes a draft
unstartable. That is the application's own gate (owner ruling 2026-11-05): clock-in and every start
verb refuse **409** on a DRAFT work order, `PUT /shop-floor/operations/{id}/start` no longer lifts a
DRAFT job to IN_PROGRESS, and the header `PUT` to `draft` takes un-worked READY operations off the
board itself. What the tool adds is the default — a freshly imported job comes back un-released —
and a final sweep of any operation the route leaves READY, so a job it hands back DRAFT is listed
nowhere on the floor rather than showing a card every start refuses.

---

## 11. Result shapes and caps

`app/mcp/results.py` — pure, so the rules are testable without a database.

| HTTP outcome | `CallToolResult` |
|---|---|
| **≥ 400** | `is_error: true`; `structured_content` = `{"status": <code>, "detail": <server detail, verbatim>, "method": …, "path": …}` and the same JSON as text. A 422 `detail` is FastAPI's list of pydantic errors; a 409 is the domain's own sentence. **Never rewritten.** Error bodies are bounded at 8000 chars: non-JSON text is cut with an ellipsis, and a pathological JSON `detail` (hundreds of pydantic errors) becomes `{"truncated": true, "chars": M, "preview": …}` — under the cap, which is every error an agent will actually meet, nothing is touched |
| **3xx** | `is_error: true`, `{"status": 307, "detail": "Redirect to <Location> (redirects are never followed; call the exact route path).", …}`. Neither executor follows redirects, so a trailing-slash 307 with an empty body must never read as a completed action |
| **204 / empty 2xx** | `{"ok": true, "status": <code>}` |
| **2xx JSON** | `structured_content` = the parsed JSON (a non-object — list, number — is wrapped as `{"result": …}`); `content` = the same, pretty-printed, **capped at `WERCO_MCP_MAX_RESULT_CHARS`** (default 200 000) with a trailing `[truncated: N of M chars — narrow with limit/skip or filters]`. When truncated, `structured_content` is replaced by `{"truncated": true, "chars": M, "status": …}` so the client is never handed the payload twice |
| **2xx `text/*`** | The text, same cap; `structured_content` = `{"status", "text"}` (or the truncation marker) |
| **2xx anything else** (PDF, XLSX, CSV attachment, image) | An `EmbeddedResource` blob: base64 body, the response's media type, `uri` = `werco://<tool>/<sha256[:12]>`; `structured_content` = `{"status", "content_type", "bytes", "uri", "filename"}` (filename from `Content-Disposition`). **Over `WERCO_MCP_MAX_BLOB_BYTES`** (default 5 MB) → `is_error` "Download it from the Werco ERP UI instead" with `bytes` / `content_type` / `filename` |
| **No HTTP status at all** (in-process exception, connection refused, timeout) | `is_error`, `{"status": 0, "detail": "<ExceptionClass>: <message>", …}` |
| **Bad arguments** (schema validation) | `is_error`, `{"status": 422, "detail": ["<tool>: <location>: <message>", …], "hint": …}` |
| **Unknown tool name** | `is_error`, `{"status": 404, "detail": "Unknown tool '…'. Call tools/list for the catalog."}` |
| **No credentials** | `is_error`, `{"status": 401, "detail": …}` — before any request is made (§4) |

Convenience tools that compose a payload (`list_work_centers`, the `include_dispatch_board`
dashboard, the nest import) run it through the same shaping and the same cap.

---

## 12. Example sessions

Argument names below are the real ones from the catalog. Every step is one `tools/call`; the ERP
answers exactly as it would the web app, so a Supervisor sees the same 403s a Supervisor sees in
the UI.

### 12.1 Plan a press-brake + plate-roll job and put it on the floor (Manager)

```text
list_work_centers        {"name": "brake"}
  → [{"id": 7, "code": "PB-01", "name": "Press Brake 1", "type": "press_brake", "is_active": true}]
list_work_centers        {"name": "roll"}
  → [{"id": 9, "code": "PR-01", "name": "Plate Roll", "type": "rolling", "is_active": true}]
list_work_centers        {"name": "weld"}
  → [{"id": 11, "code": "WLD-01", "name": "Weld Bay 1", "type": "welding", "is_active": true}]

create_work_order        {"part_id": 412, "quantity_ordered": 1, "due_date": "2026-09-19",
                          "customer_po": "PO-88121"}
  → {... "id": 913, "work_order_number": "WO-20260901-004", "status": "draft", "version": 0, ...}
     (there is no status argument — passing one is a 422; the job is DRAFT until released, §9)

add_operation            {"work_order_id": 913, "name": "Brake", "work_center": "Press Brake 1"}
  → operation 10 (sequence defaulted to the first multiple of 10)
add_operation            {"work_order_id": 913, "name": "Roll", "work_center": 9}
  → operation 20
add_operation            {"work_order_id": 913, "name": "Weld", "work_center": "weld"}
  → operation 30 (name resolved by unique substring)
add_operation            {"work_order_id": 913, "name": "Deburr", "work_center": 7}
  → operation 40
add_operation            {"work_order_id": 913, "name": "Bracket_Rev_C.dxf", "work_center": 7}
  → is_error 422: "Refusing operation name 'Bracket_Rev_C.dxf': it looks like a CNC/drawing
     file export. Use a short shop-floor step such as 'Laser', 'Brake', 'Weld' or 'Deburr'."
add_operation            {"work_order_id": 913, "name": "Weld", "work_center": 11, "quantity": 25}
  → is_error 422: "add_operation takes no `quantity`: an operation has no quantity of its own …"

get_work_order           {"work_order_number": "WO-20260901-004"}
  → status "draft", operations [10 Brake, 20 Roll, 30 Weld, 40 Deburr], version 0

duplicate_work_order     {"work_order_id": 913, "quantity_ordered": 1}
  → {"work_order": {"id": 914, "status": "draft", ...}}     # a second unit is its own DRAFT job

release_work_order       {"work_order_id": 913}
  → status "released"; operation 10 is READY on the dispatch board
```

### 12.2 Re-run a proven job (Manager)

```text
search                   {"q": "housing", "types": "work_orders", "limit": 5}
duplicate_work_order     {"work_order_id": 640, "quantity_ordered": 10, "due_date": "2026-09-30"}
  → {"work_order": {... "status": "draft" ...}, skipped material ties listed in the response}
update_work_order        {"work_order_id": 921, "version": 0, "priority": 2, "customer_po": "PO-88140"}
  → version 1 (send the current version or the route answers 409)
update_work_order        {"work_order_id": 921, "version": 1, "status": "released"}
  → is_error 422: "status 'released' is not written through update_work_order: use release_work_order …"
release_work_order       {"work_order_id": 921}
```

### 12.3 Import a nest package without putting it on the floor (Manager / Supervisor)

```text
import_laser_nest_package
  {"file": {"filename": "nest-2026-09-01.pdf", "content_base64": "<base64>", "content_type": "application/pdf"},
   "work_center_id": 3, "due_date": "2026-09-12"}
  → {"import": {... "child_work_order": {"id": 930, "status": "released",
                                          "operations": [{"sequence": 10, "status": "ready", ...}, ...]}},
     "work_order": {"id": 930, "status": "draft", "version": 1, "work_order_type": "laser_cutting",
                    "operations": [{"sequence": 10, "status": "pending", ...}, ...]},
     "demoted_to_draft": true, "operations_returned_to_pending": 12,
     "note": "released_at / released_by still carry the release the route recorded …"}

get_work_order           {"work_order_id": 930}
  → nests under operations[].laser_nest (cnc_file_name set = imported); nothing on the dispatch board

release_work_order       {"work_order_id": 930}        # when the planner is happy with it

add_laser_nest           {"work_order_id": 640, "cnc_number": "P-4471", "planned_runs": 3}
  → on a DRAFT assembly parent: its laser child is created, and handed back DRAFT with the nest PENDING
     {"nest": {"id": 77, "cnc_number": "P-4471", ...}, "work_order": {"id": 931, "status": "draft", ...},
      "demoted_to_draft": true, "operations_returned_to_pending": 1, "note": "released_at …"}
```

Pointing the import at a job that already carries a hand-keyed nest — or at the assembly parent
whose laser child does (`{"work_order_id": 905, ...}`) — is refused with a 409 **before** the
upload, and `add_laser_nest` on a job whose nests came from a package import is refused the same
way: a nest package and manual nests are never mixed on one job.

### 12.4 Morning read-only sweep (any role — reads are tenant-scoped, not role-gated)

```text
get_shop_floor_dashboard {"include_dispatch_board": true}
list_quality_ncrs        {"status": "open", "limit": 20}
list_purchase_orders     {"status": "sent", "limit": 50}
list_inventory           {"summary": true, "limit": 200}
get_low_stock_alerts     {"limit": 25}
get_current_shortages    {}
work_orders_list_work_orders {"status": "on_hold", "limit": 50}
export_work_orders       {"format": "xlsx", "start_date": "2026-08-01"}
  → ADMIN/MANAGER only (403 otherwise, audited as an EXPORT when allowed); the workbook comes back
    as an EmbeddedResource blob — or an is_error telling you to download it from the UI if it is
    over WERCO_MCP_MAX_BLOB_BYTES
```

### 12.5 Raise a purchase order without receiving it (Manager)

```text
list_vendors             {"active_only": true}
  → [{"id": 18, "code": "VND-018", "name": "Metals Supply Co", "is_approved": true, ...}, ...]
search                   {"q": "A36 plate", "types": "parts", "limit": 5}
  → part 2207 "PLATE-A36-0.250"

create_purchase_order    {"vendor_id": 18, "required_date": "2026-09-15", "ship_to": "Dock 2",
                          "lines": [{"part_id": 2207, "quantity_ordered": 40, "unit_price": 86.50}]}
  → {"id": 512, "po_number": "PO-2026-0512", "status": "draft", "total": 3460.0, "version": 0, ...}
     (one audit CREATE row for the PO, as the route documents)
add_po_line              {"po_id": 512, "part_id": 2211, "quantity_ordered": 10, "unit_price": 12.00}
  → line 2 added and the PO totals rolled (a CREATE row for the line, an UPDATE row for the PO)
get_purchase_order       {"po_id": 512}
  → status "draft", 2 lines, every line's quantity_received 0
send_purchase_order      {"po_id": 512}
  → status "sent": issued to the vendor, still nothing received
```

No receiving verb is called. Booking material against the PO is `receive_material` (Receiving &
Inspection), a separate deliberate step that creates the receipt, the lot and the stock movement —
the PO stays open, and `list_purchase_orders {"status": "sent"}` shows it waiting on the dock.
A Viewer or Operator running the same session gets `403 Insufficient permissions` on
`create_purchase_order`, exactly as in the Purchasing page.

Shop-floor time is never faked: `clock_in {"work_order_id", "operation_id", "work_center_id"}`,
`report_operation_production {"operation_id", "quantity_complete_delta"}`,
`clock_out {"time_entry_id", "quantity_produced"}` and
`shop_floor_complete_operation {"operation_id"}` are the real routes with the real gates (a complete
with zero labor recorded is refused 400, exactly as at the kiosk; `clock_in` on a draft or on-hold
work order is refused 409 — release it with `release_work_order` or lift the hold with
`work_orders_resume_work_order` first). `shop_floor_complete_operation` is a **close**: it books the
good already recorded through `clock_out` / `report_operation_production`, its `quantity_complete`
argument is deprecated (an expectation check, refused 409 above the recorded good), and a count that
leaves units unaccounted is refused 409 with nothing written. `clock_out`'s result carries
`operation_status` — `"complete"` when the clock-out itself completed the operation at a full good
count, in which case there is nothing left to close.

---

## 13. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| HTTP **401** with `WWW-Authenticate` from `/mcp` itself, before any tool | No bearer; an expired access token; a revoked / expired API token (deactivating its user revokes every token it held); a display / station / kiosk-scoped token | Give the agent an **API token** (`POST /api/v1/api-tokens/`, Admin) — it never 401s until revoked, so a 401 on one means an Admin revoked it: mint a new one. With a 15-minute access token, send a fresh one (`POST /auth/refresh` or `POST /auth/login`); HTTP callers renew their own, only the stdio bridge refreshes for you |
| `{"status": 403, "detail": "API token cannot access this resource"}` | The call is authenticated by an API token and the tool fronts a `/auth` or `/api-tokens` route (`create_api_token`, `list_api_tokens`, `revoke_api_token`) | Token administration is an Admin's interactive act: use an Admin's interactive JWT (through the door or with `curl`). Nothing an API token holds changes this (§4) |
| `{"status": 403, "detail": "Read-only API token: this tool writes."}` or `"…this tool is not available to read-only tokens."` | The token was minted read-only and the tool writes, or sits under a tag in `WERCO_MCP_READ_ONLY_DENY_TAGS`. Nothing was validated or sent (§4.1) | Use only the tools `tools/list` shows. A write needs a person, or a token minted `full` |
| `{"status": 403, "detail": "Read-only API token cannot modify data."}` or `"Read-only API token cannot access this resource."` | The same rule answered by the API itself, for example on a stdio bridge whose listing was not narrowed | As above |
| `{"status": 403, "detail": "Read-only API token cannot download files."}` | A read-only token reached a route that answers with a file (PDF, CSV, XLSX, drawing) | Download it in the app as a person |
| HTTP **403** `{"detail": "AI egress is disabled for this company: …"}` from `/mcp` itself (on `initialize` / `tools/list` too), or the same text as a tool result | An AI-external token, and the company's `allow_ai_egress` is off (§4.2) | Intended until the empowered official clears AI egress; then an Admin turns it on in Admin Settings → AI Privacy |
| `{"status": 403, "detail": "This resource is not available to an AI-external API token."}` | An AI-external token called a tool or route outside the allowlist (§4.2) | Use the tools its `tools/list` shows; widening the allowlist is a code change with a canary test |
| `"[export-controlled]"` values and `"export_controlled": true` in a result | The record belongs to an export-controlled customer, or cannot be tied to any customer ([EXPORT_CONTROL_AI_EGRESS.md](EXPORT_CONTROL_AI_EGRESS.md)) | Expected. Report it as withheld; never guess its content |
| `{"status": 503, "detail": "Export-control check failed; nothing was sent."}` | The export-control index, redaction or ledger write failed for an AI-external token. It fails closed | Retry; if it persists, check the API logs (`Export-control check failed`) |
| Tool result `{"status": 401, "detail": "No ERP credentials configured for this bridge…"}` | stdio bridge started with none of `WERCO_ERP_TOKEN` / `WERCO_ERP_REFRESH_TOKEN` / `WERCO_ERP_EMAIL`+`WERCO_ERP_PASSWORD` | Set one; the bridge logs `Credentials configured: …` on stderr at startup |
| Tool result `{"status": 401, "detail": "Could not obtain an ERP access token…"}` | Refresh and login both failed (wrong password, locked account, login rate limit 5/min) | Check the account in the UI; wait out the limit |
| `{"status": 403, "detail": "Insufficient permissions"}` | The user's role does not allow that route (`require_role`) — the SPA would refuse too. A Viewer or Shipping user gets this from `shop_floor_start_operation` and `shop_floor_complete_operation` | Use a user with the right role; nothing in MCP can widen it |
| `{"status": 409, ...}` on `update_work_order` | Stale `version` (optimistic locking) | `get_work_order` → resend with the current `version` |
| `{"status": 422, ...}` from `update_work_order` naming `release_work_order` / `work_orders_start_work_order` | `status: released` or `in_progress` was written through the header update | Call the named verb; the header update never releases or starts work (§9). To lift a work-order hold, call `work_orders_resume_work_order` |
| `{"status": 409, "detail": "This work order has not been released — release first…"}` or `"This work order is on hold…"` from `clock_in`, `shop_floor_start_operation`, `work_orders_start_operation`, `work_orders_start_work_order`, a complete of a READY operation, or `work_orders_update_operation` setting `status: in_progress` (or `status: ready` on a draft, or raising `quantity_complete` on a not-started operation) | The work order is DRAFT or ON_HOLD — the floor cannot start work on it | A user with the role decides — an agent's API token included: `release_work_order` for a draft, `work_orders_resume_work_order` for a held job (Admin / Manager / Supervisor) |
| `{"status": 409, "detail": "A draft work order has not been released, so there is nothing on the floor to hold…"}` from `update_work_order` | `status: on_hold` on a DRAFT | Leave it in draft; hold only released / in-progress work |
| `{"status": 409, "detail": "Op 20: 2 of 10 not yet accounted for (8 good, 0 scrapped)…"}` from `shop_floor_complete_operation`, or `"…unaccounted for…"` from `work_orders_complete_work_order` | The count is short and nobody has said where the missing pieces went (owner ruling 1) — nothing was written | Leave the work open and tell the user. Recording the pieces, or reporting them as scrap with a reason, is a decision for the person who knows; never invent scrap, a reason or a quantity to make the close succeed |
| `{"status": 403, "detail": "Scrap must be reported by a person (at the kiosk, with a crew Employee ID, or signed in at a desk), not an API token…"}` from `clock_out`, `report_operation_production`, `prepare_task` / `execute_task` (`report_production`), a complete tool, `work_orders_update_operation` or `update_work_order` | An API token tried to report scrap (owner decision 2026-11-07), or to write or change a scrap reason — nothing was written | Record good pieces only (send no scrap and no reason), or leave the work open and tell the user — a person reports the scrap. Nothing an API token holds changes this |
| `{"status": 403, "detail": "Closing work short must be done by a person signed in to the app, not an API token."}` | An API token tried to close an operation or a work order short | A person closes it in the app; nothing an API token holds changes this |
| `{"status": 403, "detail": "Recording more good than the floor counted, editing an operation's counts, or lowering the order after work was recorded…"}` | An API token tried to book good above the floor's record, edit an operation's or a work order header's counts, correct a count through a reduce-production tool, or lower an order (or a laser nest's `planned_runs` through `update_laser_nest`) once work was recorded | A person makes that correction in the app; nothing an API token holds changes this |
| `{"status": 403, "detail": "Re-importing a nest package replaces nests that already have recorded work…"}` | An API token called `import_laser_nest_package` with a `work_order_id` on a laser job whose nest operations have recorded work, or whose header already carries good or scrap | A person re-imports in the app; nothing an API token holds changes this |
| `{"status": 403, "detail": "A note is a person's own words: post it from the app, not through an agent."}` from `prepare_task` or `execute_task` | The call would prepare or execute a Hank `add_note` task. The door refuses it on every credential, a person's own JWT included; nothing was dispatched (§4.3) | Ask the person to post the note from the app (Hank → Tasks, or the work order's Comments panel). Nothing any credential holds changes this |
| `{"status": 503, "detail": "Could not confirm what kind of Hank task this is before executing it, so nothing was executed. Try again."}` from `execute_task` | The door's read of the task (`GET /hank/tasks/{task_id}`) failed with a 5xx, a 429 or a transport error, or returned no `kind`; the execute was not dispatched (§4.3) | Retry; on a 429 slow down first |
| `{"status": 409, "detail": "… is complete; its counts are the completion record…"}` from `work_orders_update_operation` | A count or status edit on a COMPLETE operation | Corrections go through `reduce_operation_production_office` (Admin / Manager / Supervisor), which can reopen the operation — a person's decision |
| `{"status": 409, "detail": "Op N is complete with … so only n more can be recorded as scrap…"}` from `work_orders_update_operation` | Scrap added to a COMPLETE operation past what is still unaccounted — good + scrap would exceed what reached it | On a live work order, pieces counted good and later found bad are a person's correction: `reduce_operation_production_office` with `reopen_operation`, then a re-close with the scrap (an API token is refused both). When the message says the work order is complete / closed / cancelled, no operation-level correction exists: tell the user the bad pieces are recorded as a nonconformance (NCR), and do not retry |
| `{"status": 409, "detail": "Nest N is already complete at … runs; raising its planned runs…"}` or `"This laser work order is …; Nest N's planned runs can no longer be raised…"` from `update_laser_nest` | `planned_runs` raised on a COMPLETE nest, or on a COMPLETE / CLOSED / CANCELLED laser work order — a completed operation is never short | Do what the message says: add a nest for the extra runs, or open a new work order when the job is finished. Every other field still works, and so does lowering `planned_runs` — except that an API token lowering it once work is recorded on the nest gets the 403 above |
| `{"status": 422, ...}` `"Additional properties are not allowed ('serach' was unexpected)"` | A misspelled argument — every schema is strict (§6.3) | Fix the argument name; nothing was dispatched |
| `{"status": 409, ...}` from `add_operation` naming several work centers | Ambiguous `work_center` string | Pass the `id` (from `list_work_centers`) or a more specific name |
| `{"status": 409, ...}` from `import_laser_nest_package` naming nests | Target already carries manually entered nests | Import into a fresh standalone WO (omit `work_order_id`) |
| `{"status": 400, "detail": "Only draft work orders can be released"}` from `release_work_order` | The WO is not DRAFT | Nothing to do — it is already released or is terminal |
| `{"status": 400, "detail": "Work order must have at least one operation"}` from `release_work_order` | The DRAFT has no operation — the only other release check (there is no material or blocker gate) | Add one with `add_operation`, then release |
| HTTP **413** from `/mcp` | The JSON-RPC envelope (a base64 file inside it) is over `WERCO_MCP_MAX_UPLOAD_BYTES` (25 MB) | Smaller file, or raise the setting on the server |
| Tool result `{"status": 413, "detail": "File … exceeds the …-byte MCP upload cap."}` | Same cap, decoded on the bridge side | As above |
| `{"status": 413, ...}` with the route's own message | The inner route's cap (10 MB PO documents and routing drawings; 20 MB QMS PDFs and BOM documents; 50 MB single nest PDFs and `LASER_UPLOAD_MAX_BYTES`, and a nest-package ZIP previewed with more than 200 files and folders or over 200 MB unpacked — see [API.md → AI document uploads](API.md#ai-document-uploads)) or, for a plain JSON tool, `MAX_JSON_BODY_BYTES` (256 KB) on the inner request | Split the payload — [API.md → Request Size Limits](API.md#request-size-limits) |
| `{"status": 429, "detail": "Rate limit exceeded: …"}` (a tool result) | The inner route's per-IP limit (100/60 s default, stricter per-path limits on auth, scanner and standalone nest preview/import) — one charge per tool call, exactly like the SPA | Slow down; on the door the caller's IP is the key, on a remote bridge the bridge host's IP is, on an in-process bridge it is `127.0.0.1` |
| HTTP **429** from `/mcp` itself | The door path's own ceiling, `WERCO_MCP_HTTP_RATE_LIMIT` (300/minute per IP by default): `tools/list`, `initialize`, schema-rejected calls and unauthenticated probes never reach an inner route, so this is the only limit that counts them (§3.1) | Stop re-listing the catalog on every turn (cache it); raise the setting if a shop legitimately runs many agents behind one NAT address |
| HTTP **405** from `GET /mcp` | The door is stateless and has no server-push stream to open | Nothing to do — clients POST; the TypeScript SDK treats 405 as "no push stream" |
| HTTP **503** `MCP door is not running` | The app served the route before/without entering its lifespan | Run the app through its lifespan (uvicorn does); in tests open a `TestClient` context |
| `{"status": 0, "detail": "ConnectError: …"}` / `ReadTimeout` | Remote bridge cannot reach `WERCO_ERP_URL`, or a long import exceeded 120 s | Check the URL / TLS; retry |
| `{"status": 404, "detail": "Unknown tool …"}` | A generated name shifted after a router was added (§6.2), or a typo | `tools/list` / `--print-catalog`; anchor prompts on the convenience names |
| Result ends with `[truncated: N of M chars …]` and `structured_content` is a marker | Over `WERCO_MCP_MAX_RESULT_CHARS` | Narrow with `limit` / `skip` / filters, or raise the cap |
| `is_error` "… over the …-byte MCP blob cap. Download it from the Werco ERP UI instead." | A binary response over `WERCO_MCP_MAX_BLOB_BYTES` | Fetch it from the UI, or raise the cap |
| Bridge prints JSON garbage / client reports a protocol error | Something wrote to the real stdout | The CLI already redirects; make sure nothing you added prints before `main()` captures the wire |

---

## 14. Settings and files

- Server settings (`app/core/config.py`): `WERCO_MCP_HTTP_ENABLED`, `WERCO_MCP_HTTP_PATH`,
  `WERCO_MCP_HTTP_RATE_LIMIT`, `WERCO_MCP_MAX_RESULT_CHARS`, `WERCO_MCP_MAX_BLOB_BYTES`,
  `WERCO_MCP_MAX_UPLOAD_BYTES`, `WERCO_MCP_READ_ONLY_DENY_TAGS` (§4.1; despite the prefix it also
  governs direct `/api/v1` calls, and it applies whether or not the door is enabled). Client-side bridge variables (read by `app/mcp/__main__.py` /
  `auth.py`, **not** `Settings`): `WERCO_ERP_URL`, `WERCO_ERP_TOKEN`, `WERCO_ERP_REFRESH_TOKEN`,
  `WERCO_ERP_EMAIL`, `WERCO_ERP_PASSWORD`, `WERCO_MCP_TRANSPORT`, `WERCO_MCP_HOST`, `WERCO_MCP_PORT`.
  Tables in [ENVIRONMENT_VARIABLES.md → MCP](ENVIRONMENT_VARIABLES.md#mcp-model-context-protocol-door-and-bridge).
- Dependency: `mcp==2.2.0` (`backend/requirements.txt`; transitives `mcp-types`, `httpx2`,
  `sse-starlette`, `jsonschema`, `anyio`).
- Tests (all in the default `pytest tests/` run, so in CI's required "Backend Tests" job):
  - `backend/tests/test_mcp_catalog.py` (no DB) — membership against the live `app.openapi()` (every
    secured, unshadowed, unexcluded operation is exactly one tool; `PUBLIC_OPERATIONS` names exactly
    the unsecured routes; `EXCLUDED_OPERATIONS` are exactly the two loaders, the AI apply route,
    the two customer export-control writes, the four egress kill-switch writes, the three Approved
    Supplier List writes, the two legacy ASL-table writes, bulk release, the five comment / watcher
    writes, the four floor-PIN writes and the two document-access writes, the three comment reads
    stay tools, and the record-only accept stays a tool),
    names (unique, wire-valid,
    ≤ 64, collisions prefixed, the numeric-suffix fallback proven on synthetic input and unused on
    the live catalog), schemas (`$ref`-free, `additionalProperties: false`, every JSON body's
    property set equal to the document's — the `title` field included), and the two convenience
    schemas that front a route (`update_work_order`, `add_laser_nest`) pinned to that route's own
    property set.
  - `backend/tests/test_mcp_coverage.py` — the CI trip-wire for "a new router shipped and MCP is
    blind": `catalog.uncovered_tags` per tag (with the shadow credit granted only for a tag a
    convenience tool claims) **and** `catalog.unaccounted_operations` per route, plus the live
    route table (every `app/api/endpoints/` module owns a wired route, no `/api/v1` route hides from
    the document), each guard also proven on synthetic documents so an empty result is a finding.
  - `backend/tests/test_mcp_server.py` — the owner's rules on database rows over the SDK's
    in-memory transport: DRAFT create with `status` refused, the name guard and the `quantity`
    refusal, `update_work_order` refusing `released` / `in_progress`, the nest import demoting header
    and operations (and the parent-addressed manual-nest check reading the laser child), the real
    `add_laser_nest` route on a DRAFT parent and on a running job, tenant scoping, the result shapes
    (truncation, blob, 3xx, bounded error detail).
  - `backend/tests/test_mcp_http_door.py` — the door at the wire: 401 + `WWW-Authenticate` for no /
    garbage / kiosk / refresh / display / signin / station tokens, `GET` → 405, the operator 403 and
    manager DRAFT through the door, both body caps, the default-limit exemption with the inner hit
    kept and the door's own path ceiling, the reserved-path and occupied-path refusals.
  - `backend/tests/test_mcp_remote_executor.py` — the stdio bridge's HTTPS side over a
    `MockTransport`: refresh-on-401, password login, wire hygiene.
  - `backend/tests/test_mcp_docs_names.py` — the docs-name guard: §7's table names exactly the
    convenience tools; every representative tool in §5, every call in the §12 sessions, every
    tool-name claim elsewhere in this file (§6.2 excepted — it discusses function names on
    purpose), in `CLAUDE.md`'s `mcp/` bullet and in `API.md`'s MCP section exists in the live
    catalog; the names the package's own instructions and descriptions quote exist too, and so do
    those a generated tool's description quotes (its route's summary and first docstring paragraph,
    with a minimal allowlist of field names that look like tool names); and
    `.cursor/mcp.json.example` is a bare `mcpServers` map with no comment keys.
  - `backend/tests/test_mcp_cli.py` — the stdio bridge's process boundary: argument parsing,
    the remote-mode placeholder environment (fills only what is missing, boots `Settings` without a
    database), credential kinds logged without values, `--print-catalog` as a clean-environment
    subprocess whose stdout is exactly one JSON document, and a real `stdio_client` round trip
    against a dead ERP (full catalog listed, a status-0 transport error rather than a hang, and the
    "no credentials" 401 result).
  - `backend/tests/test_api_tokens.py` — the Admin verbs and the row: issue (201, shown once, audit
    rows without the plaintext, the platform-principal 409 at mint and the 401 at use for a holder
    promoted later), list without secrets, revoke → 401 on the next call, 409 on a second revoke and
    409 for a second revoker holding a stale row (the conditional-`UPDATE` guard), `expires_days`
    bounds with one source, row-over-claims forgeries, and user deactivation revoking every live token.
  - `backend/tests/test_api_token_auth.py` — the `get_current_user` seam: resolution and the user's
    role, the `_active_company_id` pin, the `extra_data.credential` audit marker (present for a token,
    absent for the same person interactively), the fence incl. the refresh / badge-mint 401s and its
    derivation from `API_V1_PREFIX`, refusals (forged claims, wrong signature, unknown jti, wrong
    type), the 5-minute `last_used_at` throttle, the three sibling principals, `TimeEntrySource` desktop.
  - `backend/tests/test_mcp_api_tokens.py` — the HTTP door: accept, revoked / expired / disabled /
    promoted holder → 401 at the door, `create_api_token` through the door answering the route's 403
    fence vs an Admin JWT minting, `ErpTokenVerifier` sharing the row check, and the stdio bridge's
    static-token path never refreshing.
  - `backend/tests/test_migration_088_api_tokens.py` — the `api_tokens` table: single head,
    model/migration lock-step (columns, indexes, defaults), RLS Postgres-only, and the SQLite
    upgrade / downgrade round trip; `test_migration_119_api_token_scope.py` — the `scope` /
    `ai_external` columns and the scope CHECK, model == migration.
  - `backend/tests/test_api_token_read_only.py` — the read-only mint (default, 422s, audit), the
    method and tag gates on direct `/api/v1` calls, the fail-closed no-route case, full tokens
    unchanged, the deny-tag boot check, and the `user` search type dropped.
  - `backend/tests/test_mcp_read_only.py` — the read-only listing and the by-name 403s at the door,
    the convenience read/write classification against a recording executor, and
    `--print-catalog --read-only`.
  - `backend/tests/test_mcp_ai_external.py` — the door's AI-egress 403 (`initialize` and
    `tools/list` included) and the AI-external listing; the API side, the canary conformance test
    per allowlisted route and the ledger are in `tests/api/test_ai_external_token.py`, with
    `tests/test_export_control_index.py` and `tests/test_export_control_redaction.py` for the pure
    rules ([EXPORT_CONTROL_AI_EGRESS.md](EXPORT_CONTROL_AI_EGRESS.md#10-code-and-tests)).
  - `backend/tests/test_mcp_people_only.py` — §4.3 end to end on a person's own JWT: `prepare_task`
    with kind `add_note` refused with no task row, `execute_task` on an `add_note` task refused after
    one read with no comment, an unreadable task answering the route's own 404, a failed read failing
    closed (503), `change_due_date` prepared and executed as before, matching by route, and the
    catalog unchanged. The API side (an API token refused at prepare and execute) is in
    `tests/api/test_hank_due_date_and_note.py`.
- API tokens (server side): `app/api/endpoints/api_tokens.py`,
  `app/services/api_token_service.py` (`check_api_token` is the one row check the door and
  `get_current_user` share), `app/models/api_token.py`, migrations `088_api_tokens` and
  `119_api_token_scope` (`scope`, `ai_external`); the narrowing gates are in `app/api/deps.py`, the
  predicates in `app/core/credentials.py`, the AI-external allowlist in `app/core/export_control.py`
  and the response side in `app/middleware/export_control.py`. The door half is `app/mcp/auth.py`
  (`live_api_token_principal`, `live_api_token_grant`, `ErpTokenVerifier`), `app/mcp/http.py`
  (`AiEgressDoorGuard`) and `app/mcp/server.py` (the per-caller listings). The people-only Hank
  refusal (§4.3), which narrows every caller rather than a token, is `app/mcp/people_only.py`.
- Related: [API.md → MCP door](API.md#mcp-door-mcp), [API.md → API tokens](API.md#api-tokens-bots-and-mcp-clients),
  [EXPORT_CONTROL_AI_EGRESS.md](EXPORT_CONTROL_AI_EGRESS.md),
  [RBAC_PERMISSIONS.md → MCP / agent access](RBAC_PERMISSIONS.md#mcp--agent-access),
  [DEPLOYMENT_RUNBOOK.md → Enabling the MCP door](DEPLOYMENT_RUNBOOK.md#enabling-the-mcp-door-optional),
  `.cursor/mcp.json.example`, `backend/.env.example`.
