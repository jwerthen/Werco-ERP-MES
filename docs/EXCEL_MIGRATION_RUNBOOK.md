# Excel Migration Runbook

**Who this is for:** the owner and office staff doing the one-time move from Excel spreadsheets onto the ERP for go-live. No programming knowledge required.

**What this covers:** the order to load your data in (and why the order matters), how to use the Import Center safely, how to rehearse before cutover day, and what to do when something goes wrong.

> The companion API reference for these endpoints is in [API.md](API.md) → *Bulk Imports & Templates*. Role requirements are in [RBAC_PERMISSIONS.md](RBAC_PERMISSIONS.md) → *Bulk Imports*.

---

## The three golden rules

1. **Always review before committing.** For the eight import types uploaded directly in Import Center, **Validate file (dry run)** saves an **Import receipt** with the input rows and validation results, plus an audit entry. It creates no business records. Review the ready rows, check **I reviewed the ready rows and authorize their import**, then choose **Commit ready rows**. BOMs and routings use their separate module wizards, described below, and so do the Approved Supplier List and PM schedule loads ([Two update loads](#two-update-loads-approved-supplier-list-and-pm-schedules)), and the unit change log workbook ([Unit change log workbook](#unit-change-log-workbook-one-time-preview--commit)).
2. **Follow the load order.** Each step below creates the records the next step looks up. Loading out of order doesn't corrupt anything — the rows just fail with "not found" errors — but it wastes your time.
3. **Excel is retired on a date, not gradually.** After cutover, paper travelers may *mirror* the system during the transition period, but the Excel workbooks may not be updated again. A spreadsheet that keeps changing after go-live becomes a second source of truth, and then nobody trusts either one.

---

## File basics (read once)

- **Formats:** Excel **`.xlsx`** or **`.csv`** (UTF-8). The importer reads only the **first sheet** of a workbook. (One exception: the Approved Supplier List load reads a sheet named *Approved Supplier List* when the workbook has one.)
- **Templates:** every direct-import type has a **Download template (.xlsx)** button in the Import Center. Each template has:
  - an **Import** sheet — the styled header row plus one *guidance row* whose cells start with `# `. Guidance rows are skipped automatically on import; you can leave them in or delete them.
  - an **Examples** sheet with realistic filled-in rows. The importer never reads this sheet, so the examples can't be imported by accident.
- **Headers:** column names are matched case-insensitively and spaces/dashes become underscores (`Part Number` = `part_number`). Extra columns are ignored when creating business records, but non-password columns can remain in the saved review and correction download; include only the inputs you need. If two columns collapse to the *same* name (e.g. `Part Number` and `part-number`), the whole file is rejected so data can't silently merge.
- **Guidance rows vs. real data:** only a `#` **followed by a space** marks a skipped row. A part number like `#10-32X1/2` is real data and imports normally.
- **Limits:** 10 MB per file, 10,000 data rows per file, 256 columns (columns beyond the 256th are ignored). Split bigger files and import in batches.
- **Blank rows:** blank rows anywhere in the file are fine — but a run of **more than 1,000 consecutive blank rows** is treated as the *end of the data*. If real rows exist below such a gap, the file is refused with an error naming the row (never silently truncated): delete the blank rows — actually **delete the rows** in Excel, don't just clear the cells — or re-save as CSV, then try again. This bounding is also why a workbook with a bloated "used range" (one stray formatted cell a million rows down) now validates in moments instead of hanging.
- **Partial success and recovery:** each business record (or whole PO) commits together with its saved row receipt. Other records can succeed even when one needs correction. Use **Download failed rows CSV**, keep `_import_row_id` unchanged, upload it under **Corrected failed-row file**, and choose **Validate corrections**. Review again, then **Commit ready rows**. Created rows cannot be corrected or imported again through that batch. Keep every line of a failed PO together. After a timeout or interrupted session, **Refresh receipt** or reopen the batch from **Saved import batches** before resuming; do not start a new import to guess which rows landed.
- **Audit trail:** domain imports write through the existing audit service with source `import`, attributed to the signed-in user. Saving a review, correcting failed inputs and committing row receipts also write batch audit entries. Passwords are excluded from saved batches and correction downloads.

---

## The migration sequence

Run the steps in this order. Each step explains which later records depend on it.

For steps 1–6 and 10–11, the current Import Center uses `/api/v1/import/batches`: prepare a saved review, read its receipt, commit ready rows, and correct failed rows. The **Legacy API** endpoints listed below remain available for integrations and supply the same domain validation rules; the page no longer posts its files directly to those endpoints. Their explicit `dry_run=true` mode remains a validation-only API call that creates neither business records nor saved batch/audit entries.

| # | Step | Where | How |
|---|------|-------|-----|
| 1 | Work centers | Import Center → **Work Centers** | Template + saved review + commit ready rows |
| 2 | Users / operators | Import Center → **Employees / Users** | Template + saved review + commit ready rows |
| 3 | Customers | Import Center → **Customers** | Template + saved review + commit ready rows |
| 4 | Vendors | Import Center → **Vendors** | Template + saved review + commit ready rows |
| 5 | Parts | Import Center → **Parts** | Template + saved review + commit ready rows |
| 6 | Materials & supplies | Import Center → **Materials & Supplies** | Template + saved review + commit ready rows |
| 7 | BOMs | BOM page import wizard (Import Center links there) | Upload + review mapping + commit |
| 8 | Routings | Routing page import wizard (Import Center links there) | Upload + dry run + commit, then **Release** |
| 9 | Inventory on hand | Warehouse → Inventory tab (no spreadsheet import — see step) | Receive / Adjust with lot numbers |
| 10 | Open purchase orders | Import Center → **Open Purchase Orders** | Template + saved review + commit ready rows |
| 11 | Open work orders | Import Center → **Open Work Orders** | Template + saved review + commit ready rows |

### Step 1 — Work centers

- **Before you start:** make sure your **work center types** (machining, welding, inspection, …) are configured in **Admin Settings → Work Center Types**. The import rejects a type the system doesn't know.
- **Legacy API:** `POST /api/v1/work-centers/import-csv` (Admin or Manager).
- **Template:** `work-centers`.
- **Required columns:** `code` (unique, uppercased), `name`, `work_center_type`.
- **Optional columns:** `description`, `hourly_rate`, `capacity_hours_per_day` (default 8), `efficiency_factor` (default 1.0), `building`, `area`.
- **Why first:** routings (step 8) attach every operation to a work center, and day-1 floor queues are organized by work center. Nothing downstream can be built without them.
- **Common errors:** unknown `work_center_type` (add it in Admin Settings first); duplicate `code`.

### Step 2 — Users / operators

- **Legacy API:** `POST /api/v1/users/import-csv` (**Admin only**).
- **Template:** `users`.
- **Required columns:** `employee_id` (unique badge/employee number), `first_name`, `last_name`.
- **Optional columns:** `email` (generated from `employee_id` when blank), `password` (auto-generated for operators; **required** for non-operators — per row, or via the **Default password** box on the upload form), `role` (default `operator`; valid: `operator`, `supervisor`, `manager`, `admin`, `viewer`, `quality`, `shipping`), `department` (since 2026-11-23 one of Purchasing, Inventory, Sales, Quality, Maintenance, Shipping, Production, Other, any case, or blank; anything else is that row's error and the other rows still import).
- **Resuming credentials:** saved batches and downloads contain no passwords. When reopening an employee batch, reattach the reviewed file in **Import file** or enter a **Default password** before committing the remaining rows. Operators can omit passwords. If correcting employees, add the required row passwords to the correction file or supply a default; the correction download deliberately leaves them out.
- **`platform_admin` cannot be imported.** That is the cross-company Werco oversight role; a row with `role` = `platform_admin` is rejected. This is deliberate — a company spreadsheet must never mint a cross-company administrator.
- **Why now:** every later import is performed *by* a signed-in user and attributed in the audit log; operators need badge accounts before day-1 clock-ins; and certification records (next note) attach to users.
- **Certifications note:** operator certifications and the skill matrix are **not** part of the spreadsheet import. Enter them in the **Operator Certifications** module after users exist. Missing certs do **not** block day-1 clock-ins — the qualification gate records exceptions, it doesn't stop work — so certs can be backfilled in week 1.
- **Common errors:** "Employee ID already exists" / "Email already registered" (duplicates are checked case-insensitively); "password is required for non-operator roles".

### Step 3 — Customers

- **Legacy API:** `POST /api/v1/customers/import-csv` (Admin or Manager).
- **Template:** `customers`.
- **Required column:** `name` (unique).
- **Optional columns:** `code` (generated when blank), `contact_name`, `email`, `phone`, billing `address_line1`, `address_line2`, `city`, `state`, `zip_code`, `country`; shipping `ship_to_name`, `ship_address_line1`, `ship_address_line2`, `ship_city`, `ship_state`, `ship_zip_code`, `ship_country`; `payment_terms` (default Net 30), `requires_coc` (default true), `requires_fai` (default false), `special_requirements`, `notes`.
- **Why now:** parts can carry a `customer_name`, and the open-work-order import (step 11) looks up its `customer` column against existing customers — a name that doesn't exist yet fails the row.

### Step 4 — Vendors

- **Legacy API:** `POST /api/v1/purchasing/vendors/import-csv` (Admin or Manager).
- **Template:** `vendors`.
- **Required column:** `name`.
- **Optional columns:** `code` (generated when blank), `contact_name`, `email`, `phone`, `payment_terms`, `lead_time_days` (default 14), `is_approved`, `is_as9100_certified`, `is_iso9001_certified`.
- **Why now:** the open-PO import (step 10) requires each row's `vendor_code` to already exist.
- **Row error:** a row whose name matches (ignoring case, extra spaces and dashes, the Approved
  Supplier List's matching rule) a vendor that is **Disqualified** on the Approved Supplier List.
  A new record under that name would take the purchase orders the Disqualified one refuses;
  re-evaluate the existing vendor instead. The other rows still import.
- **Tip:** if you let the system generate vendor codes, download/print the vendor list afterward — you'll need the exact codes for the open-PO spreadsheet.

### Step 5 — Parts

- **Legacy API:** `POST /api/v1/parts/import-csv` (Admin, Manager, or Supervisor).
- **Template:** `parts`.
- **Required columns:** `part_number` (unique, uppercased), `name`, `part_type` (`manufactured` or `assembly`).
- **Optional columns:** `revision` (default A), `description`, `unit_of_measure` (default each — fill it in for any part you don't stock in each; a sub-assembly used as a BOM component inherits its unit from here in step 7, same as a material does), `standard_cost`, `lead_time_days`, `is_critical`, `requires_inspection` (default true), `customer_name`, `customer_part_number`, `drawing_number`.
- **Why now:** BOMs, routings, inventory, PO lines, and work orders all reference parts. This is the backbone load — check the saved review carefully here.

### Step 6 — Materials & supplies

- **Legacy API:** `POST /api/v1/materials/import-csv` (Admin, Manager, or Supervisor).
- **Template:** `materials`.
- **Required columns:** `part_number` (unique, uppercased), `name`, `part_type` (`purchased`, `raw_material`, `hardware`, or `consumable`).
- **Optional columns:** `description`, `unit_of_measure` (default each — **fill this in**, see below), `standard_cost`, `lead_time_days`, `reorder_point`, `reorder_quantity`, `supply_scope` (the Approved Supplier List scope of supply a purchase of this item falls under, e.g. *Raw Material - Metallics* or *Hardware*; it only drives a warning on a purchase order to a supplier not approved for that scope, and an unknown value is a row error).
- **Fill `unit_of_measure` for anything you don't actually stock in each** — sheet, plate, bar, wire, coating, adhesive. It still defaults to `each` here (unlike a BOM line, which now inherits from the part), and **this column is the value BOM lines inherit from in step 7**. Getting it right once here is how a sheet-metal BOM comes out saying `sheets` without anyone typing it. Getting it wrong is silently consistent — the part says `each`, the lines inherit `each`, nothing flags it — until you correct the part later and every line that quietly agreed starts blocking automatic backflush. It is far cheaper to be right in this spreadsheet than to remediate afterwards.
- **Why now:** BOM buy-components and most open-PO lines point at materials. Same master table as parts — part numbers must be unique across both.

### Step 7 — BOMs

BOM imports do **not** use saved import batches or failed-row receipt recovery. Follow the BOM wizard's preview/commit results and verify the resulting BOM before retrying an interrupted commit.

- **Where:** the **BOM page import wizard** — the Import Center's BOMs tab links you there. This is a different flow from the other imports: you upload a spreadsheet (or PDF/Word drawing), the system proposes a **column mapping**, and you review the mapping and line items before committing.
- **Endpoints:** `POST /api/v1/bom/import/preview` then `POST /api/v1/bom/import/commit` (Admin, Manager, or Supervisor).
- **Customer unit drawing BOMs — Unit Setup:** for a customer unit's drawing BOM (ITEM NO / PART NAME / MATERIAL columns, item numbers such as `18a` or `29-2`), turn on the wizard's **Unit Setup** section: pick the customer, optionally number the fabricated parts `{drawing}-{find#}`, and review the list of existing parts that will be reused before committing. Hardware keeps shared part numbers, the BOM stays **draft** until you release it, and a re-run only adds find numbers the draft BOM does not have yet. See [API.md](API.md) → *Unit Setup*.
- **Template:** the `bom` template from the Import Center gives you a clean column layout (`part_number`, `description`, `quantity`, `unit_of_measure`, `item_type`, `line_type`) if your Excel BOMs are messy.
- **Leave `unit_of_measure` blank unless the line genuinely differs from how you stock the component.** A blank cell now inherits the **component part's own** unit of measure (owner decision, 2026-07-27); it no longer becomes a literal `each`. A filled cell always wins, and the wizard normalises the common spellings (`ea` → `each`, `lbs` → `pounds`). So on a sheet-metal BOM, a component that **already exists** stocked in **sheets** imports as `sheets` when you leave the cell alone — and typing `each` out of habit is now the thing that creates a wrong record. Blank is the safe answer.
  - **One trap, for components the wizard CREATES during commit:** that same cell sets the **new part's own** stocking unit too, so a blank cell makes both the part and the line `each` — consistent, and therefore silent, even if you actually stock the thing in sheets. If you later correct the part on the Materials page, the line that agreed with it stops agreeing and starts blocking. This is the argument for doing **steps 5 and 6 first** so components already exist with their real units, and for filling the cell when you knowingly let the wizard create a component you don't stock in each.
- **This column decides whether the assembly can later be armed for automatic backflush.** A stored unit that contradicts the component part's is treated as a *stated* claim and **blocks** that part from opting into automatic component consumption — nothing in the system converts units, so `each` against a part stocked in `sheets` would issue the wrong quantity. Nothing rewrites lines imported before 2026-07-27, so if you are migrating onto an existing BOM set, work the mismatch list afterwards. **You do not need the API for this** — open **Engineering → BOM Unit Mismatches** (`/bom/uom-mismatches`, Admin/Manager/Supervisor; the same data as `GET /api/v1/bom/uom-mismatches`, a pure read that changes nothing). The sequence is: **run it unfiltered → click through to the BOM and correct each line → re-check the part** (`GET /parts/{id}/backflush-readiness`, or the backflush card on the part page — every row links to it) **→ then arm the part**. Two things to read carefully on that screen: if the amber *"Scan ceiling reached"* banner is up, the count is a **floor, not a total** (narrow the filters and re-run), and the **Line effect** column answers the *line*, not your part — a line inside a sub-assembly can read *Would be issued* and still block nothing, so the part's own readiness check is the answer that counts. See [MATERIAL_CONSUMPTION_PLAN.md](MATERIAL_CONSUMPTION_PLAN.md) → *Exposing the flag* and [API.md](API.md) → *BOM line unit of measure*. This affects **backflush arming only** — a BOM with mixed-up units still imports, releases, explodes, and drives MRP exactly as before.
- **Bloated/messy Excel files:** the wizard's scan is bounded like the direct imports (see **Blank rows** and **Limits** under [File basics](#file-basics-read-once)), with three differences: the wizard accepts files up to **20 MB** (not 10 MB; a larger file is refused with "File too large (max 20 MB)." before anything is read), it reads **all sheets** (not just the first), and a run of more than 1,000 consecutive blank rows ends **that sheet's** scan quietly — later sheets are still read, and rows past such a gap are dropped rather than refused, so **check the preview to confirm every expected line item parsed** before committing. A workbook whose used range scans past 100,000 raw rows is refused, as is one the wizard can't read at all ("Could not read the Excel file…") — the fix is the same: delete trailing blank rows/columns or re-save the data, then try again.
- **Why now:** assemblies need a **released** BOM before work orders behave correctly (master-data health flags this), and MRP component demand comes from BOMs. Components that don't exist yet can be created during commit, but the cleaner path is parts/materials first.

### Step 8 — Routings

Routing imports do **not** use saved import batches or failed-row receipt recovery. They retain their own per-routing preview/commit workflow and revision conflict checks.

- **Where:** the **Routing page import wizard** — open the **Routing** page and click **Import Routings** (the header button next to *New Routing*). It's a two-step **upload → dry-run preview → commit** modal: pick your file, click **Preview (dry run)** to see what would be created, then **Commit**. The Import Center's **Routings** tab links you here and hosts the template download + column hints; the actual dry-run/commit happens in the wizard.
- **Who sees the button:** the **Import Routings** button is gated on `routings:create` — visible to **Admin / Manager / Supervisor** only, hidden from operator / quality / shipping / viewer (the same roles that can create a routing by hand). A `403` from the server surfaces as "You don't have permission to import routings."
- **Endpoints:** `POST /api/v1/routing/import/preview` (the dry-run) then `POST /api/v1/routing/import/commit` (both multipart, form field `file`, CSV or XLSX; plus an optional `assignments` JSON field the wizard fills in — see *Assigning work centers in the wizard* below). **Template:** `routings`.
- **Required columns (per row):** `part_number` (must exist — steps 5/6, and must be a `manufactured` or `assembly` part), `sequence` (whole number, **unique within a part**), `operation_name`.
- **Optional columns:** `work_center_code` (**optional** — leave it blank to assign the work center in the wizard after upload; if filled, it must match an **active** work center from step 1, or that row errors as a likely typo), `routing_revision` (default `A`), `routing_description` (the first non-empty value across a part's rows is used), `setup_hours` / `run_hours_per_unit` (numeric, default 0), `description` (stored as the operation's work instructions), `is_inspection_point`, `is_outside_operation` (`Y/N`/`true/false`, default false).
- **Assigning work centers in the wizard:** because `work_center_code` is optional, the preview returns **one row per operation** with a work-center dropdown, flagging every operation that still `needs_work_center` (a `operations_needing_work_center` count is shown too). Pick a work center for each unassigned operation, then **Commit** — the wizard sends your picks back in the `assignments` field. Resolution precedence per operation is: **your wizard assignment wins** — an explicit pick **overrides** any file `work_center_code` on that row — otherwise the file `work_center_code` is used. The file code is just a **default that pre-fills the dropdown** (a preview with no picks resolves it so the dropdowns come up populated from the file); an explicit assignment always overrides it. You can leave operations unassigned in **preview** (it writes nothing), but **commit requires every operation to have a work center** (see below).
- **How it groups:** rows are grouped by `part_number` — **one part = one draft routing** plus all its operations, in first-seen file order. Every routing is created in **`draft`** status; you still **release** each one afterward (step 11 *refuses* any part without a released routing).
- **Parts are never created.** The part must already exist; a `part_number` that isn't a manufactured/assembly part (or is soft-deleted) fails the whole routing.
- **Same-revision conflict rule — read this:** the importer **never mutates an existing routing.** If the part already has a routing at the **same revision** you're importing, that routing fails with "part 'X' already has a routing at revision 'A' — choose a new revision". Any *other* revision is fine — a new **draft** revision is created alongside the existing ones, which are left untouched (compliance: prefer new revisions over editing shipped data).
- **Whole-or-not-at-all per part:** a routing imports as a unit — if any one of a part's rows fails validation (bad sequence, a duplicate sequence within the part, an unknown/inactive work center code, or — at commit — an operation still missing a work center), the sibling rows of that part are skipped too (reported as "skipped: row N in the same routing failed validation"). Commit is **per-routing**, so one bad part never poisons the rest. **No routing is ever created with an unassigned operation** — if any operation still lacks a work center at commit, that whole routing errors and is not created.
- **What it creates:** one **draft** routing per part with its operations; each created routing writes one tamper-evident audit-log CREATE (`resource_type` `routing`, source `import`).
- **Common errors:** "part 'X' not found"; "part 'X' is not a manufactured or assembly part"; "duplicate sequence N for part 'X'"; "work center 'X' not found or inactive" (a non-blank `work_center_code` that doesn't resolve); "assigned work center id N not found or inactive" (a bad wizard assignment); "part 'X' has operations without a work center (row(s) …) — assign a work center before committing"; "part 'X' already has a routing at revision 'A' — choose a new revision".

This is usually the longest step of the migration — budget real time for it, and prioritize the parts that have open work orders (step 11 *refuses* any part without a released routing). If the importer doesn't fit a part (one-off complex routing), you can still build it on the **Routing** page manually, by **copying** a similar part's routing, or with the AI **generate-from-drawing** assist.

### Step 9 — Inventory on hand (no spreadsheet import)

Also honest: **there is no bulk upload endpoint for inventory.** On-hand stock is entered on the **Warehouse → Inventory** tab using **Receive** (preferred — it captures lot numbers for traceability) or **Adjust**. The Import Center's Inventory section links to Warehouse; it does not upload a stock spreadsheet or provide the former starter CSV. An offline counting worksheet can help organize the physical count, then the values must be entered through the inventory workflows.

- **Why now:** parts must exist before stock can be received against them; MRP, shortage checks, and day-1 picks read these balances.
- **Do a real count.** Migrating an Excel inventory number nobody has verified just moves a wrong number into a better system.

### Step 10 — Open purchase orders

- **Legacy API:** `POST /api/v1/purchasing/purchase-orders/import` (**Admin or Manager only**).
- **Import Center tab:** **Open Purchase Orders**. **Template:** `purchase-orders`.
- **Required columns:** `vendor_code` (must exist **and not be deleted** — step 4), `part_number` (must exist — steps 5/6), `quantity` (> 0), `unit_price` (≥ 0).
- **Optional columns:** `po_number` (rows sharing the same `po_number` become **lines of one PO**; blank = a single-line PO with a generated number), `promised_date`.
- **What it creates — read this:**
  - Imported POs land in **`sent` (issued)** status — they are immediately receivable on day 1, which is the point: these are POs your vendors already have.
  - **`order_date` is left blank on purpose.** The real order date predates this system and is unknown; the system does not fabricate provenance. Blank means "ordered before migration".
  - A PO imports **whole or not at all**: if any line of a `po_number` group fails validation, the sibling lines are skipped too (reported as "skipped: row N in the same purchase order failed validation"). All lines of one PO must carry the same `vendor_code`.
- **Scope:** import only POs that are still **open** (not yet fully received). Historical/closed POs stay in the Excel archive.

### Step 11 — Open work orders

- **Legacy API:** `POST /api/v1/work-orders/import` (Admin, Manager, or Supervisor — the same roles that can create a work order by hand).
- **Import Center tab:** **Open Work Orders**. **Template:** `work-orders`.
- **Required columns:** `part_number` (must exist **with a released routing** — steps 5 and 8), `quantity` (> 0).
- **Optional columns:** `wo_number` (generated when blank; must be unique — checked case-insensitively), `due_date` (**past dates are allowed** — open jobs can genuinely be overdue), `customer` (existing customer code *or* name), `customer_po`, `priority` (1–10, 1 = highest, default 5), `completed_through_seq`.
- **What it creates:** a real work order with its operations generated from the part's released routing, **released** so it appears in floor queues immediately.

#### `completed_through_seq` — paper history, in plain English

This column is how you tell the system "this job is already partway done on paper." Put in the **sequence number of the last routing operation that was already finished** before migration (e.g. `20` if ops 10 and 20 are done). The import then:

- marks every operation **up to and including** that sequence as **complete**, at the full target quantity;
- makes the **next** operation **ready**, so it shows in the right work center's queue on day 1 — the floor sees real queues, not a pile of jobs all starting from op 1;
- sets the work order to **in progress** (or just **released**, if nothing was complete yet).

**What it deliberately does NOT do:** it does **not** invent start/finish timestamps, does **not** name an operator who "did" the work, and records **no labor hours** — because that evidence doesn't exist in this system, and fabricating it would poison cycle-time and labor reports and the AS9100D story. The audit trail records exactly **which operation sequences were seeded as paper-complete**, and each one is tagged with source `import`, so an auditor (or you, in six months) can always distinguish paper history from work actually performed in the system.

- **Limits:** a `completed_through_seq` that covers *every* operation is rejected — only **open** work orders can be imported. Finished jobs belong in the Excel archive, not in the system.
- **Common errors:** "part 'X' not found"; "part 'X' has no released routing — import/release the routing first"; "customer 'X' not found"; "wo_number 'X' already exists".

---

## Two update loads: Approved Supplier List and PM schedules

These two loads are not Import Center batches and not part of the numbered sequence. Each is its own **preview → commit** wizard in its module, like the routing import: the preview shows exactly what would change and writes nothing, and the commit applies **that same file** (it is refused if the file differs from the one previewed) **all or nothing** — one bad row means nothing is saved. Both can be re-run safely: a file that changes nothing writes nothing. The Import Center shows a card for each, with the template download, that links to the wizard.

### Approved Supplier List (after step 4 — vendors must exist)

- **Where:** **Supplier Scorecards → Approved Supplier List → Import ASL** (Import Center → **Approved Supplier List** links there). **Admin, Manager or Quality**, signed in as a person.
- **Endpoints:** `POST /api/v1/purchasing/vendors/asl-import/preview`, then `POST /api/v1/purchasing/vendors/asl-import/commit` (multipart `file`; the commit also sends the preview's `source_hash` as `expected_source_hash` and its `plan_hash` as `expected_plan_hash`). An API token is refused. **Template:** `approved-supplier-list`.
- **Update-only — it never creates a vendor.** Every supplier on the list must already be a vendor (step 4). Each row is matched to **exactly one** existing vendor, and only that vendor's Approved Supplier List fields change.
- **The QL 7.4 workbook can be uploaded as it is.** The title block above the header row is skipped automatically, and the *Approved Supplier List* sheet is read even when it is not the first tab. The form number, revision and rev date from the title block are shown in the preview and recorded with the import.
- **Columns:** `supplier_name` and `status` are required; optional `supplier_address`, `approved_scope_of_supply`, `approved_date`, `approval_basis`, `re_evaluation_due_date`, `performance_evaluation_date`, `notes`, and `vendor_code`. The sheet's own headers (SUPPLIER NAME, APPROVED SCOPE OF SUPPLY, RE-EVALUATION DUE DATE…) already match. Put several scopes or bases in one cell separated by `;`.
- **How a row finds its vendor:** by `vendor_code` when that column is filled; otherwise by **exact** name, ignoring case, extra spaces and dashes (*"Cinder- Forge"* finds *"Cinder-Forge"*). Nothing fuzzier — two names that differ by a word are two suppliers. If a name matches more than one vendor, add a `vendor_code` column and fill it for that row. SUPPLIER NAME is required on every row, and a coded row must still name the same vendor — a code alone never re-binds a row to a differently named vendor (rename the vendor in Purchasing first if its name has really changed).
- **What it writes:** the status, scopes, approval basis, approved date, re-evaluation due date, performance evaluation date and ASL notes. The vendor's **Approved** flag follows the status (Approved / Approved - Customer Directed → approved; Conditional / Disqualified → not approved). **A Disqualified vendor cannot be sent a new purchase order** from then on, and its open drafts cannot be approved, extended or sent. A blank STATUS leaves a vendor that is not on the list off it; on a vendor that **is** on the list it is a row error — the import never takes a supplier off the list (use **Update approval**, which records the reason). Any other blank cell leaves the vendor's existing value alone — a blank date never erases one. The supplier's name and address are compared only, never changed; a difference shows as a warning.
- **Row errors (nothing is saved until all are fixed):** a blank SUPPLIER NAME; no vendor with that name or code; a code whose vendor has a different name; a name matching more than one vendor; a blank STATUS on a vendor already on the list; a match that was deleted (restore the vendor first — Purchasing → Vendors → Deleted); two rows matching the same vendor; a status, scope or basis that is not one of the QL 7.4 dropdown values (the sheet's own spellings, such as *Metalics* and *Labroatory*, are accepted); a date that can't be read.
- **Audit:** each changed vendor gets its own audit entry (only the changed fields, source `asl_import`, with the row number and file), plus one summary entry for the import.

### PM schedules (after step 1 — work centers must exist)

- **Where:** **Maintenance → Schedules → Import PM Schedules** (Import Center → **PM Schedules** links there). **Admin, Manager or Supervisor.**
- **Endpoints:** `POST /api/v1/maintenance/schedules/import/preview`, then `POST /api/v1/maintenance/schedules/import/commit` (multipart `file`; the commit also sends `expected_source_hash`). **Template:** `maintenance-schedules`.
- **One row per PM task.** Each row names its machine by **`work_center_code`** (a production work center, any case) **or** by **`asset_tag`** (non-production equipment — a forklift, compressor, manual mill — which is never scheduled, dispatched or counted in OEE). Not both.
- **Required columns:** `task`, `frequency`, and one of `work_center_code` / `asset_tag`. **Optional:** `asset_name` and `asset_type` (an `asset_tag` the system does not know yet is **created** when `asset_name` is filled — the preview lists every asset it will create; an existing asset is never renamed), `schedule_name`, `frequency_days` (required for `custom`), `next_due_date`, `estimated_duration_hours`, `requires_shutdown`, `priority`.
- **Frequencies:** `daily`, `weekly`, `biweekly`, `monthly`, `quarterly`, `semi_annual`, `annual` (**yearly** works too) or `custom` with `frequency_days`. A row whose frequency is *as necessary* has no schedule and is **skipped** with a warning — give it a real frequency to load it. *Bi-annual* is refused because it is ambiguous. When a PM is completed, a monthly, quarterly, semi-annual or annual schedule comes due again on the same day of the month 1, 3, 6 or 12 months later (the last day of a shorter month); the other frequencies count days.
- **How rows become schedules:** rows with the same machine, frequency and schedule name become **one** schedule, and their tasks become its checklist in sheet order (a repeated task is listed once, with a warning; tasks that differ only in spacing, a leading bullet or capitals count as the same task, and the first spelling is kept). With no `schedule_name` the name is *"<machine code> <Frequency> PM"* — so a machine with monthly and yearly tasks gets two schedules. A schedule's next due date is the sheet's, or today for a new schedule.
- **Re-importing updates rather than duplicates:** an active schedule on the same machine with the same name gets the sheet's checklist and frequency, and any duration, shutdown, priority or due date the sheet fills in. A blank cell never overwrites. A changed checklist applies from the schedule's **next** work order: an open work order keeps the checklist it was opened with, and the preview warns, naming it. (A work order opened before 2026-11-20 has no such copy and is judged on the schedule's current checklist until it is completed; the warning says so.)
- **Row errors:** an unknown work-center code; both or neither of `work_center_code` / `asset_tag`; an unknown `asset_tag` with no `asset_name`; an unreadable frequency, priority, date or number; two rows of one schedule giving different durations, priorities or due dates; one schedule name used with two frequencies on the same machine.
- **What it does not do:** it creates schedules, not maintenance work orders. Work orders are still opened from the Maintenance page.
- **Audit:** each created asset and each created or updated schedule gets its own audit entry (source `pm_import`), plus one summary entry.

---

## Unit change log workbook (one-time, preview → commit)

The per-unit Excel change log workbook (one sheet per unit drawing: the item list on the left, then ENGINEERING CHANGES, PRODUCTION VERIFIED, FLOOR SUGGESTIONS and ENGINEERING RESPONSE) is retired once its sheets are loaded into the part change log. This is not an Import Center batch and not part of the numbered sequence: it is its own **preview → commit** dialog, like the two update loads above. The API reference is [API.md](API.md) → *Change-log workbook import and export*; the role rules are in [RBAC_PERMISSIONS.md](RBAC_PERMISSIONS.md) → *Parts*.

- **Where:** open any part → **Change Log** tab → **Import workbook**. **Admin or Manager only**, signed in as a person (with a PIN or password, not a badge alone). The Engineering grant does not add it, and an API token is refused.
- **Endpoints:** `POST /api/v1/part-change-log/import/preview`, then `POST /api/v1/part-change-log/import/commit`. The dialog sends the preview's `source_hash` and each chosen sheet's `plan_hash` back for you.
- **Prerequisites:** the customer record (step 3) and the people whose initials appear in the sheet (step 2), if you want entries attributed to them.
- **Upload the workbook as it is.** Do not re-type, re-sort or "tidy" it. The importer reads every **visible** sheet by column position (A–R), so a sheet whose headers are not exactly where the workbook puts them is refused rather than guessed at. Hidden sheets are skipped and listed. The file must be a real `.xlsx` under 10 MB with at most 20 sheets and 2,000 item rows per sheet.
- **What a sheet becomes:**
  - the **unit part** (the drawing number in C2, the revision in C3 — `Rev. 0` becomes revision `0`), linked to the customer you pick; and its **BOM lines** (one per item #, with QTY, PART NAME, SPLICED / OUTSOURCED, `Hardware`, `SUPPLIED`). Both are created only when missing; an existing BOM that already has every item is never touched, released or not, and new lines land on a draft BOM;
  - one **engineering change** per filled ENGINEERING CHANGES group (G/H/I), marked verified when PRODUCTION VERIFIED (J/K) is filled;
  - one **floor suggestion** per filled FLOOR SUGGESTIONS group (L/M/N), with its STATUS (O) and ENGINEERING RESPONSE (P/Q/R). A blank STATUS imports as Open, with a warning.
- **What it never does:** change a part's revision, re-point an existing part, update an entry it already imported, or store MATL THK / MATL TYPE (there is no material field yet; owner decision 2026-12-10). Cell comments and "log it" reminder notes (text with no date and no initials) are **listed for review, not imported**. An existing unit part with **no customer** is not linked to the customer you pick: the preview flags it (*Unit has no customer (not linked)*) — set the customer on the part by hand if it should have one.
- **Initials:** the preview lists every initials value the sheet uses and how often. Map each one to a person, or leave it unmapped and it is kept on the entry exactly as written (for example *xyz*). The system never guesses a person from initials.
- **Re-running is safe.** A sheet already imported shows every entry as *Already imported* and writes nothing — not even an audit entry — even after the sheet is renamed for a new revision. A change someone already typed into the app (same item, kind, text and date) shows as *Already recorded* and is skipped.
- **All or nothing.** Any error on a chosen sheet, a different file, or anything that changed since the preview (the customer, the initials map, or the ERP itself) refuses the commit with nothing saved: preview again.
- **Audit:** one entry per imported change or suggestion (with the sheet, row and original initials), the unit part and BOM entries, and one summary entry — only when something was written.
- **Export:** **Export sheet** on the same tab (Admin, Manager, Quality or an Engineering-grant holder) downloads a part's log in the workbook's own layout. Dropping that export back into the import preview shows everything already imported, which is a quick check that nothing was lost.

### Pilot: one sheet first

Load **one** sheet first and check it before anyone touches the rest. A person with Admin or Manager does every step, signed in to the production app; nobody uses an API token or a script. In the examples below the sheet is `ZZ-100-TEST-A Rev. 0` and the initials are *xyz*: substitute the real ones.

1. **Pre-flight.**
   - The change-log import release is deployed (the Change Log tab shows **Import workbook**).
   - Get the **current** workbook from its owner, not an older copy: the importer reads exactly what is in the file.
   - The owner names the customer record the unit belongs to.
2. **Preview every sheet with no initials mapped.** Choose the workbook and the customer, then **Preview (dry run)**. Nothing is saved. Keep any notes or screenshots of the result on your own machine only; don't email the workbook or the preview around.
3. **Review the pilot sheet**, item by item:
   - the unit part: new or already there, and its revision (an existing part at a different revision or customer is an error — fix it, don't work around it);
   - the BOM lines to add, and any part-number collision (shown in Unit Setup's words);
   - the entries per group, and how many are new;
   - the skipped reminder notes;
   - the flags: splice pieces with identical sizes (e.g. items `2-1` and `2-2` both `10 x 20`), sub-items like `4-a` not marked SPLICED, cell comments, blank statuses, drawing or revision disagreements;
   - the unmapped initials, with their counts;
   - errors: any error blocks that sheet.
4. **Owner rulings.** The owner decides the initials map (initials stay as written unless the owner names a person), accepts or fixes each flag in the workbook, and confirms the customer.
5. **Preview again** with the final initials map. Changing the map or the customer after a preview marks it stale; the dialog will not commit a stale preview.
6. **Commit the pilot sheet only.** Tick only `ZZ-100-TEST-A Rev. 0` and choose **Commit 1 sheet**. Expect a success message with the counts of entries, parts and BOM lines written.
7. **Verify.**
   - The unit part exists; its BOM is a **draft** with one line per item # and the right splice groups.
   - Each filled change row shows as one engineering change, and each filled suggestion as one floor suggestion with the sheet's status, the sheet's dates, and the initials as mapped (or as written).
   - The audit log has one create entry per imported entry and one import summary entry.
   - Commit the same sheet again (preview, tick, commit): it succeeds with **0 entries, 0 parts and 0 BOM lines written**, and adds no audit entries.
   - A fresh preview shows every entry of the pilot sheet as *Already imported*.
   - **Export sheet** on the unit part opens in Excel in the same layout as the workbook.
8. **The remaining sheets wait** for a separate go-ahead from the owner. Load them the same way, one review at a time; after the last one, the workbook is retired (golden rule 3).

---

## The dry-run discipline

The eight import types uploaded directly in Import Center now follow a saved-review workflow:

1. **Validate file (dry run).** Select the file and run validation. The page saves its input and validation results in **Import receipt #…** and records that review in the audit log. No customer, user, part, material, vendor, work center, PO or WO is created yet. Uploading the same normalized input for the same company and record type opens its existing receipt, including any previous successes; it does not start another import or revalidate that receipt automatically.
2. **Read the receipt.** It shows total input rows, ready rows, business records created, rows needing correction, and each row's status and error. Use **Previous rows / Next rows** for files over 200 rows. PO line counts differ from business-record counts: several input lines can create one PO. Generated identifiers are assigned only when the business record commits.
3. **Correct invalid/failed rows.** Download the failed-row CSV, edit only those inputs, preserve `_import_row_id`, and keep all lines of a failed PO together. Upload under **Corrected failed-row file** and click **Validate corrections**. Corrections update and audit the saved review; they do not create business records or alter successful rows. Corrected data still needs your review before commit.
4. **Authorize and commit.** Check **I reviewed the ready rows and authorize their import**, then choose **Commit ready rows**. The server rechecks domain rules against current data; a valid review is not a guarantee that the prerequisites will remain unchanged. The page works through bounded groups and updates the receipt as they finish. Each record (or whole PO) and its receipt commit together. The review checkbox resets when the batch version changes.
5. **Recover from the receipt.** If the response is lost, refresh the receipt before doing anything else. After reopening the page, use **Saved import batches** for the same record type; history has **Newer batches / Older batches** controls. Review the remaining ready rows and authorize their import again. A row already marked created is not retried, including a WO/PO with a generated number. A stale batch version returns a reload message instead of overwriting newer results.

**Changing a file does not change a saved review.** Use its failed-row correction controls for recovery. Use the top upload form to prepare genuinely new input; do not upload a reshuffled or edited copy to work around receipt recovery. A different input batch can still create a second business record when the domain permits it. Keep the receipt number in your migration log.

**Legacy API-only dry runs remain different.** Calling a listed direct-import endpoint with `dry_run=true` still validates without business writes, saved batches or audit entries. Those endpoints do not gain the batch ledger or its retry guarantee. Integrations using them must reconcile actual records after an uncertain commit; generated-number rows must never be resubmitted blindly. BOM and routing wizards retain the separate behavior in steps 7–8.

---

## The rehearsal protocol

**Do the full sequence twice as a rehearsal, with your real exported Excel files, before cutover day.** Not sample data — the actual exports, warts and all. The first rehearsal finds the data problems (duplicate part numbers, customers spelled three ways, missing vendor codes); the second proves your fixes worked and gives you a realistic time estimate for cutover day.

**Choose the rehearsal scope:**

- **Review-only rehearsal:** validate the direct-import files and review their saved receipts without checking authorization or committing. This creates no business records, but it **does retain the uploaded non-password inputs and review audit entries** in the selected company. Use a scratch environment or practice company if those review records should not remain in production. Re-uploading unchanged input opens its saved review; use **Validate corrections** to recheck failed rows after fixing prerequisites. Expect "not found" errors for later steps when their prerequisite records were never committed. BOM and routing wizard previews remain separate; inventory and full commit behavior cannot be rehearsed this way. For technical integrations needing a zero-write validation rehearsal, use the explicit legacy API `dry_run=true` calls described above.
- **Full commit rehearsal (optional, scratch environment only):** if you want to rehearse commits end-to-end — including BOMs, a few routings, and inventory — do it in a **development environment with a scratch database** (the dev Docker stack against a throwaway database, re-seeded from scratch; see [DEVELOPMENT.md](DEVELOPMENT.md)), or in a **separate practice company** created by your platform admin. **Be honest with yourself about resets: there is no "undo import" button.** Committed rows can only be cleaned up one-by-one (and traced records soft-delete rather than vanish), so never commit-rehearse in the production company. Resetting between rehearsals means wiping and re-creating the scratch database or practice company, not deleting rows.

**Keep a migration log** during rehearsals: each step, file name, batch receipt number where available, row/record counts (total / ready / created / needing correction), time taken, and every error you had to fix. Cutover day should be an execution of that log, not an adventure.

---

## Cutover-day checklist

The night before / morning of:

- [ ] **Freeze Excel.** Announce the freeze: from this moment, the workbooks are read-only. Any change after the freeze either waits for the new system or is written on the paper traveler.
- [ ] **Export fresh files** from the frozen workbooks — not the rehearsal copies.
- [ ] Run the sequence in order, **review-first on every step**, authorizing only the intended ready rows (or committing the reviewed BOM/routing wizard result). Use your rehearsal log as the script.
- [ ] After each commit, **verify the receipt counts** against the source file, distinguishing PO lines from POs created; spot-check a handful of created records in the app. Keep unresolved rows in the saved batch for correction.
- [ ] After step 11, walk the floor queues with a supervisor: does each work center's queue match reality? Are the "current operations" right? Fix discrepancies now (the `completed_through_seq` values are the usual culprit).
- [ ] Confirm receiving can see the open POs (Warehouse → Receiving → open POs list).
- [ ] First operator clock-ins on the real queues.

**The retirement doctrine:** declare, in writing, "Excel is retired as of <date>." After that date:

- **Paper may mirror** — travelers can shadow the system during the transition weeks while the floor builds the habit; the system remains the source of truth and paper gets reconciled into it.
- **Excel may not.** Nobody updates the old workbooks, ever. They are kept as a frozen, read-only archive (you'll want them for historical lookups), but a workbook that keeps living becomes a competing source of truth and quietly kills the migration.

---

## Troubleshooting

| Symptom / message | What it means | What to do |
|---|---|---|
| "Please upload a CSV or Excel (.xlsx) file" | Wrong file type (`.xls`, `.numbers`, etc.) | Re-save as `.xlsx` or `.csv` |
| "Could not read the .xlsx file…" | Corrupt or non-standard workbook | Open in Excel, File → Save As → Excel Workbook (.xlsx) |
| "CSV must be UTF-8 encoded" | Legacy CSV encoding | Re-save the CSV as UTF-8, or just use `.xlsx` |
| "Duplicate column: 'X' and 'Y' both map to 'z'…" | Two headers collapse to the same name after normalization (e.g. `Part Number` and `part-number`) | Rename or delete one of the columns; the file is refused whole so data can't silently merge |
| "Missing required columns: …" | A required header is absent (or misspelled beyond recognition) | Compare your header row against the template's Import sheet |
| "File must include a header row" | The first non-empty row didn't contain headers (the variant "…scanning stops after 1,000 consecutive blank rows" means the file starts with a huge blank block before any headers) | Put the column names in row 1 |
| Rows from the template's grey italic row showing up — or NOT showing up — in the import | Guidance rows: any row whose **first cell starts with `# ` (hash + space)** is skipped | Leave template guidance rows alone; never start a real first-cell value with `# `. A bare `#` (like part `#10-32X1/2`) imports fine |
| "File is too large (max 10 MB)" / "Too many rows (max 10000)…" | File caps | Split the file and import in batches |
| "Found data at row N after a gap of more than 1,000 blank rows…" | Real rows sit below a block of 1,000+ blank rows; the importer treats such a gap as end of data and refuses the whole file rather than silently dropping those rows | Delete the blank rows (select and **delete the rows** in Excel — clearing the cells isn't enough) or re-save as CSV, then try again |
| "The spreadsheet's used range is enormous (over 100,000 rows scanned)…" | The workbook *claims* far more rows than it has data — usually a stray formatted cell far below the real rows | Delete trailing empty rows/columns and re-save, or just re-save as CSV |
| Validation fails or the connection drops before a receipt appears | Parsing or saving the review may have failed; no business records are created by validation | Check **Saved import batches**. Retrying the same input opens its saved receipt if preparation completed. For file-format errors, trim empty rows/columns or re-save as CSV and validate the corrected input |
| Commit fails, disconnects, or says to refresh the receipt | Some groups may already have committed; a failed response is not proof that nothing happened | Use **Refresh receipt**, or reopen it from **Saved import batches**. Review the remaining ready rows and authorize **Commit ready rows** again. Created rows are preserved and will not repeat in this batch |
| "Batch changed. Reload its receipt before continuing." | Another request changed the saved batch version | Refresh its receipt and review the current statuses before authorizing more rows; do not overwrite the newer receipt |
| "Corrections must contain distinct failed rows from this batch; created rows cannot change" | The correction file has a missing/changed row ID, a duplicate row, or a successful row | Download a fresh failed-row CSV from this receipt, keep `_import_row_id` unchanged, and correct only its failed inputs |
| 403 / "permission" error on upload | Your role can't run this import | Users: **Admin** only. Customers, vendors, work centers, open POs: **Admin/Manager**. Parts, materials, routings, open WOs, PM schedules: **Admin/Manager/Supervisor**. Approved Supplier List: **Admin/Manager/Quality**, and never with an API token. Anyone signed in can download templates |
| "…rows have errors; nothing was imported…" (ASL or PM schedule commit) | These two loads are all-or-nothing: one bad row stops the whole commit | Fix the rows the message lists, then **preview again** and commit the corrected file |
| "This file is not the one that was previewed…" (ASL or PM schedule commit) | The file changed after the preview | Preview the file you mean to load, then commit that same file |
| "The vendors changed after this file was previewed…" (ASL commit) | Someone changed a vendor's approval (or deleted / renamed a vendor) between your preview and your commit, so the commit would no longer write what you reviewed | Preview again, check the changed rows, then commit |
| "role 'platform_admin' cannot be assigned via import" | A user row tried to grant the cross-company oversight role | Use a normal role; platform admins are provisioned outside tenant imports, by design |
| "…already exists" on a row you don't think is a duplicate | Duplicate detection is **case-insensitive**: `wo-1001` collides with `WO-1001`, `EMP-7` with `emp-7`, and in-file duplicates are caught too | Find and fix the casing variant; don't just re-submit |
| "part 'X' has no released routing" (open-WO import) | The routing exists but wasn't **released**, or doesn't exist | Step 8: build/release the routing, then download and validate the failed rows through this batch's correction controls |
| "matches a deleted part…" / "A deleted/inactive BOM exists for part 'X'…" / "A BOM already exists for assembly part 'X'" (BOM wizard commit) | The assembly or a component part number collides with an existing record — **including soft-deleted ones**, common after cleaning up an earlier commit by deleting (records soft-delete, they don't vanish) | Follow the message: restore the deleted part/BOM (or use a different part number), reactivate or delete the inactive BOM, or edit the existing BOM on the BOM page instead of re-importing. The refused import writes nothing |
| "skipped: row N in the same purchase order failed validation" | POs import whole-or-not-at-all — one bad line skips its whole `po_number` group | Download the failed-row CSV, fix the named row, and validate corrections with all of that PO's lines together |
| "vendor 'X' was deleted — restore it (`POST /api/v1/purchasing/vendors/{id}/restore`) and re-import…" | The vendor was **deleted** (records soft-delete, they don't vanish, and a deleted vendor is no longer selectable anywhere) | **There is now a screen for this**, and it is the route to prefer: **Purchasing → Vendors → Deleted → Restore** (Admin/Manager). The message still carries the vendor's real id and API URL, which stays the fastest route for an admin already holding a token. Note what a restore does *not* do: it returns the vendor to the `is_active` it had when it was deleted, so a supplier that had been switched off comes back **switched off** — and a vendor deleted before 2026-08-16 comes back switched off too, because the prior state was not being recorded then and the app will not guess *"active"* for a supplier the shop may have switched off deliberately. Expect that for anything deleted during or shortly after cutover. After restoring, validate the saved batch's failed-row corrections again. This loader gates on *deleted*, not on *active*, so an inactive vendor does not by itself block this historical PO import — but the same vendor cannot be picked on the **New PO** form, which refuses an inactive supplier. If you want it usable interactively after the cutover, reactivate it as a separate step: **Purchasing → Vendors → Inactive → Edit → tick Active → Save** (Admin/Manager). That view exists precisely because a restored vendor is not on the ordinary Vendors list; the reactivation is an ordinary vendor edit and is recorded in the audit log like any other. Do **not** re-create the vendor under the same code: a deleted vendor still owns its code, so the create is refused as a duplicate, and the spreadsheet's `vendor_code` column is the join key so a different code is not an option either |
| "vendor 'X' not found (import vendors first)" | The `vendor_code` matches no vendor at all — usually a typo, a trailing space, or step 4 not run | Fix the code (or load the vendor), then validate the batch's failed-row corrections with that PO's lines together |
| "part 'X' already has a routing at revision 'A' — choose a new revision" (routing import) | A routing at that part+revision already exists; the importer never overwrites an existing routing | Bump `routing_revision` to a new value — the import then creates a new draft revision alongside the existing one(s), which stay untouched |
| "duplicate sequence N for part 'X'" (routing import) | Two operation rows for the same part share a `sequence` | Make every `sequence` unique within a part (10, 20, 30…); re-import that part's rows together |
| "part 'X' has operations without a work center (row(s) …) — assign a work center before committing" (routing import) | At **commit**, one or more operations had a blank `work_center_code` and no work center assigned in the wizard. Blank codes are fine in **preview**, but commit refuses an unassigned operation | Assign a work center to each flagged operation in the wizard (or fill `work_center_code` in the file), then commit again. No routing is created until all its operations have a work center |
| "skipped: row N in the same routing failed validation" (routing import) | Routings import whole-or-not-at-all per part — one bad operation row skips its whole part's routing | Fix the named row; re-import that part's rows together |
| Clicked commit again or reopened the same batch | Created row receipts are durable; the same batch does not repeat those writes | Refresh the receipt and confirm its created-record count. Continue only remaining ready rows |
| Used a different input batch, a legacy direct API, or the BOM/routing wizard to retry an uncertain import | The saved-batch replay guarantee does not cover those separate submissions; generated identifiers may permit another record | Inspect actual records before retrying. If duplicates exist, use the domain's authorized correction/cancel workflow and record the incident in the migration log |

---

*Committed imports use the existing audit service (the direct imports tag source `import`; the BOM wizard's commits tag source `bom_import`), and paper-completed work-order operations are identified as paper history. Saved batches also retain per-row outcomes for recovery; those receipts supplement the audit trail. See [API.md](API.md) → Bulk Imports & Templates for the contract details.*
