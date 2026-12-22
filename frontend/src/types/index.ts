import type { ClockPrompt } from './laborAi';
import type { FloorChangeFlag, OperationDocumentChanges } from './partChange';

export interface User {
  id: number;
  version: number; // For optimistic locking
  employee_id: string;
  email: string;
  first_name: string;
  last_name: string;
  role: UserRole;
  department?: string;
  /**
   * E.164 mobile number used for SMS notifications. FIELD-MINIMIZED server-side:
   * it is serialized only on the self-profile response and admin user-management
   * responses — never on general user lists or mention search — so it is optional
   * here and absent on most payloads.
   */
  phone?: string | null;
  is_active: boolean;
  is_superuser: boolean;
  company_id?: number;
  company_name?: string;
  created_at: string;
  updated_at: string;
  /**
   * Floor PIN (AS9100D 8.5.2) — the second factor on badge / employee-ID sign-in.
   * The hash is never serialized; these say only whether one is set, when, whether
   * wrong attempts have locked it and whether a role change cleared it. Optional
   * because they ride UserResponse (admin user lists), not every user-shaped payload.
   */
  has_floor_pin?: boolean;
  /** UTC ISO instant the current PIN was set; null when none is set. */
  floor_pin_set_at?: string | null;
  /**
   * UTC ISO instant the PIN lock lifts; past or null = not locked. Every tier expires: 5
   * wrong PINs → 15 min, 10 → 2 h, then 24 h doubling to a 7-day cap.
   */
  floor_pin_locked_until?: string | null;
  /** A promotion into Admin / Manager / Quality cleared the PIN; badge sign-on is refused until an Admin sets one. */
  floor_pin_reset_required?: boolean;
  /**
   * Export authorization (AS9100D 7.5.3.1): the ONLY way to open an export-controlled document.
   * No role bypasses it, Admin included. Set by an Admin with a reason
   * (PUT /users/{id}/export-authorization); optional because it rides UserResponse.
   */
  export_authorized?: boolean;
  /** UTC ISO instant it was granted; null when not authorized (a revoke clears it). */
  export_authorized_at?: string | null;
  /** Id of the user who granted it; null when not authorized. */
  export_authorized_by?: number | null;
  /**
   * Engineering authorization: a per-user grant, on top of the role, to do engineering work —
   * part revisions, ECO writes, document upload / new revision. It only ever adds; Admin and
   * Manager already hold all of it. Set by an Admin with a reason
   * (PUT /users/{id}/engineering-authorization); deactivation clears it. Optional because it
   * rides UserResponse (and the login `Token.user`).
   */
  engineering_authorized?: boolean;
  /** UTC ISO instant it was granted; null when not granted (a revoke clears it). */
  engineering_authorized_at?: string | null;
  /** Id of the user who granted it; null when not granted. */
  engineering_authorized_by?: number | null;
  /** True when this password session must set a new password before using the app. */
  must_change_password?: boolean;
}

/** Body of PUT /users/{id}/engineering-authorization (Admin only, never an API token). */
export interface UserEngineeringAuthorizationRequest {
  engineering_authorized: boolean;
  /** Required. Recorded on the audit row. */
  reason: string;
}

export type UserRole =
  | 'platform_admin'
  | 'admin'
  | 'manager'
  | 'supervisor'
  | 'operator'
  | 'quality'
  | 'shipping'
  | 'viewer';

export interface Company {
  id: number;
  name: string;
  slug: string;
  logo_url?: string;
  is_active: boolean;
  parent_company_id?: number;
  timezone?: string;
  address?: string;
  phone?: string;
  website?: string;
  user_count?: number;
  active_work_orders?: number;
  /**
   * Per-company AI egress kill switch. When false, no document content leaves
   * the system boundary to the Anthropic AI provider and AI-backed extraction /
   * copilot / NL-search features degrade gracefully. CUI/compliance control;
   * defaults OFF for new companies (existing companies grandfathered ON).
   */
  allow_ai_egress: boolean;
  /**
   * Per-company SMS egress kill switch (Twilio). When false, no SMS body leaves
   * the system boundary to the commercial carrier and every SMS notification is
   * suppressed server-side (fail-closed). CUI/compliance control; defaults OFF.
   * Optional on the type because older cached CompanyResponse payloads predate
   * the column — treat a missing value as OFF.
   */
  allow_sms_egress?: boolean;
  /**
   * Company policy: every badge / employee-ID sign-in must carry a floor PIN. When
   * on, a badge with no PIN is refused (403 `floor_pin_not_set`) until a supervisor
   * sets one. Optional because older payloads predate the column — missing = off.
   */
  require_floor_pin?: boolean;
  created_at?: string;
  updated_at?: string;
}

/**
 * Response from PUT /companies/me/floor-pin-policy: the updated company (so
 * `require_floor_pin` is the server's word) plus how many active badge users still
 * have no PIN — the people a policy turned ON will refuse at the kiosk.
 */
export interface FloorPinPolicyResponse extends Partial<Company> {
  require_floor_pin: boolean;
  /** Active badge-capable users of the company with no floor PIN. Absent on an older backend. */
  users_without_pin?: number | null;
}

export interface WorkCenter {
  id: number;
  version: number; // For optimistic locking
  code: string;
  name: string;
  work_center_type: WorkCenterType;
  description?: string;
  hourly_rate: number;
  capacity_hours_per_day: number;
  efficiency_factor: number;
  availability_rate?: number;
  is_active: boolean;
  current_status: string;
  building?: string;
  area?: string;
  created_at: string;
  updated_at: string;
}

export type WorkCenterType = string;

export interface Part {
  id: number;
  version: number; // For optimistic locking
  part_number: string;
  revision: string;
  name: string;
  description?: string;
  part_type: PartType;
  unit_of_measure: string;
  standard_cost: number;
  is_critical: boolean;
  requires_inspection: boolean;
  /**
   * Opt-in to AUTOMATIC BOM/routing component backflush at work-order completion.
   *
   * Read-mostly and deliberately asymmetric: the server exposes it on every part
   * read (`PartResponse`) and on `PartUpdate`, but NOT on `PartCreate`/`PartBase`
   * — so `POST /parts`, `POST /materials` and both CSV importers cannot set it,
   * and a part is always born with it off. That asymmetry is mirrored here: this
   * field is absent from `PartCreate`/`PartUpdate` in `types/api.ts` on purpose;
   * the only client that flips it is `api.setPartBackflush`.
   *
   * Turning it ON is server-GATED (409 while the part's backflush readiness check
   * reports blockers) — so any UI for it must stay NON-optimistic.
   */
  backflush_components: boolean;
  /**
   * The customer furnishes this part (customer property, AS9100D 8.5.3), so MRP
   * creates NO demand for it: no requirement, no ORDER / MANUFACTURE / EXPEDITE
   * action, no draft purchase order or work order, and its own BOM is not
   * exploded. Not inferred from stock ownership (a stock row's `ownership` is a
   * separate fact).
   *
   * Like `backflush_components` it is on every part read and on `PartUpdate`, and
   * NOT on create — so it is settable only from the Materials and PartEdit EDIT
   * forms. Unlike `backflush_components` it is OPTIONAL here, on purpose: the SPA
   * and the API deploy separately, so a response from an API that predates the
   * column does not carry it. Absent means UNKNOWN, never false — the edit forms
   * hide their checkbox and never send the key rather than risk writing `false`
   * over a flag set elsewhere.
   */
  customer_supplied?: boolean;
  is_active: boolean;
  status: string;
  customer_name?: string;
  /** Linked customer record (null/absent = unlinked; customer_name may still carry free text). */
  customer_id?: number | null;
  customer_part_number?: string;
  drawing_number?: string;
  created_at: string;
  updated_at: string;
}

export type PartType = 'manufactured' | 'purchased' | 'assembly' | 'raw_material' | 'hardware' | 'consumable';

export interface WorkOrderBatchMemberStatus {
  work_order_id: number;
  work_order_number: string;
  member_role: 'batch_child' | 'unit';
  release_group?: string | null;
  status: string;
  unit_number?: string | null;
  operation_count: number;
  operations_complete: number;
  operation_progress_percent: number;
}

export interface WorkOrderBatchStatus {
  batch_id: number;
  member_role: 'batch_child' | 'unit';
  release_group?: string | null;
  members: WorkOrderBatchMemberStatus[];
}

export interface WorkOrder {
  id: number;
  version: number; // For optimistic locking
  work_order_number: string;
  /** NULL only for standalone laser-cutting (nest package) work orders. */
  part_id: number | null;
  part_number?: string | null;
  part_name?: string | null;
  /** Distinct assemblies / units this job's live nests are cutting for. */
  nest_units?: NestUnit[];
  parent_work_order_id?: number;
  work_order_type: string;
  /**
   * Operation sequencing mode.
   *
   * `true`  = SEQUENCED ROUTING — an operation reaches READY only once every
   *           lower-sequence operation is COMPLETE or SKIPPED, whatever its work center.
   * `false` = FULLY PARALLEL — no lower-sequence operation ever blocks, on any
   *           work center, ON_HOLD included (a held operation stops only
   *           itself); every operation goes READY together.
   *
   * New work orders default to `true`; every row that predates the column is
   * `false`, so nothing in flight changed rules underneath the floor. IGNORED on
   * `work_order_type === 'laser_cutting'` (nest dispatch short-circuits above it).
   *
   * OPTIONAL on purpose: absent from a response served by an older API, and
   * absent from the ~30 test fixtures that build `WorkOrder` literals. Read it
   * as `?? false` — parallel is what a work order without the column behaves as.
   */
  sequential_operations?: boolean;
  quantity_ordered: number;
  quantity_complete: number;
  quantity_scrapped: number;
  status: WorkOrderStatus;
  priority: number;
  scheduled_start?: string;
  scheduled_end?: string;
  actual_start?: string;
  actual_end?: string;
  due_date?: string;
  customer_name?: string;
  customer_po?: string;
  /** Unit # this work order builds — null on the work orders that do not track one. */
  unit_number?: string | null;
  /**
   * Unverified engineering changes flagged on any of this work order's operations (Unit Change
   * Log PR 5b), deduped by entry — the WO-page "Changed — verify" chip. Optional for deploy skew.
   */
  engineering_changes?: FloorChangeFlag[] | null;
  notes?: string;
  special_instructions?: string;
  estimated_hours: number;
  actual_hours: number;
  operation_count?: number;
  operations_complete?: number;
  operation_progress_percent?: number;
  /**
   * Owner ruling 1 (short count at completion) — computed by the server from the SAME
   * bounds `POST /work-orders/{id}/complete` enforces, so the office modal's readout is
   * the server's, not a client re-derivation:
   *
   * - `quantity_deliverable` — the most the floor's recorded good supports. A
   *   force-complete above it needs `quantity_override_reason` (409 otherwise).
   * - `quantity_accounted_loss` — units the floor already accounted as lost. A
   *   force-complete below the order must be covered by max(this, work-order scrap).
   *
   * Optional: absent from an older API and from list rows (`WorkOrderSummary` never
   * carries them). Absent means UNKNOWN, never zero — a client must not refuse on it.
   */
  quantity_deliverable?: number | null;
  quantity_accounted_loss?: number | null;
  /**
   * P1.3 — set ONLY by the single-work-order reads (`GET /work-orders/{id}` and
   * `/by-number/{n}`); absent/null everywhere else.
   *
   * - `job_cost_actuals` — the work order's JobCost actuals by element, read
   *   tenant-scoped. Null when no JobCost exists (nothing creates one automatically).
   * - `issued_material_cost` — a DIFFERENT basis: net ISSUE minus RETURN cost from the
   *   inventory ledger, present whether or not a JobCost exists.
   */
  job_cost_actuals?: WorkOrderJobCostActuals | null;
  issued_material_cost?: number | null;
  /**
   * Live sibling status for a batch-release member (`GET /work-orders/{id}`).
   * Null when this job is not in a batch group, or on routes that do not compute it.
   */
  batch?: WorkOrderBatchStatus | null;
  created_at: string;
  updated_at: string;
  operations: WorkOrderOperation[];
}

/**
 * A work order's JobCost actuals by element (`WorkOrderResponse.job_cost_actuals`).
 * Plain numbers: a manual cost entry may be negative.
 */
export interface WorkOrderJobCostActuals {
  job_cost_id: number;
  /** in_progress | completed | reviewed */
  status: string;
  actual_material_cost: number;
  actual_labor_cost: number;
  /** JobCost.actual_overhead_cost: OVERHEAD plus OTHER entries. */
  actual_burden_cost: number;
  /** SUBCONTRACT (outside processing) entries. */
  actual_subcontract_cost: number;
  actual_total_cost: number;
  updated_at?: string | null;
}

/**
 * P1.4 — where an operation's `actual_setup_hours` / `actual_run_hours` come from,
 * derived by the server at read time: `time_entries` (closed time entries measured
 * them), `manual` (stored hours with no time entries behind them — legacy or
 * out-of-band data), `none` (nothing recorded). `standard` is reserved and never sent.
 */
export type OperationHoursSource = 'time_entries' | 'manual' | 'standard' | 'none';

export type WorkOrderStatus = 'draft' | 'released' | 'in_progress' | 'on_hold' | 'complete' | 'closed' | 'cancelled';

/**
 * Body of `POST /shop-floor/operations/{id}/inspection` — the in-process inspection
 * sign-off (backend `OperationInspectionRequest`). Every field is optional; `{}` is a
 * valid sign-off. `inspection_type` is free text on the server (≤100 chars), `notes`
 * ≤2000 chars.
 */
export interface OperationInspectionRequest {
  inspection_type?: string;
  notes?: string;
}

/**
 * 200 body of the sign-off (backend `OperationInspectionResponse`). Who signed and
 * when is read by the server from the audit row the call just wrote — the operation
 * rows carry no inspected-by / inspected-at, so this response is the only place the
 * UI can show them. `signed_off_at` is UTC ISO with `Z`.
 */
export interface OperationInspectionResponse {
  message: string;
  operation_id: number;
  work_order_id: number;
  requires_inspection: boolean;
  inspection_complete: boolean;
  inspection_type: string | null;
  signed_off_by_id: number;
  signed_off_by_name: string;
  signed_off_at: string;
}

/**
 * Body of `PUT /work-orders/operations/{id}` (backend `WorkOrderOperationUpdate`).
 * `inspection_complete` is deliberately absent: the server refuses it 422 — the audited
 * sign-off above is its only writer.
 */
export interface WorkOrderOperationUpdatePayload {
  version: number;
  work_center_id?: number;
  name?: string;
  description?: string;
  setup_instructions?: string;
  run_instructions?: string;
  setup_time_hours?: number;
  run_time_hours?: number;
  run_time_per_piece?: number;
  status?: OperationStatus;
  quantity_complete?: number;
  quantity_scrapped?: number;
  scrap_reason?: string;
  requires_inspection?: boolean;
  inspection_type?: string | null;
  /**
   * Why a step's CONTENT changed (name, description, instructions, time standards,
   * inspection). Required by the server (422) once the work order is no longer a DRAFT;
   * a work-center move alone needs none.
   */
  change_reason?: string;
}

/**
 * Body of `POST /work-orders/{id}/operations` — one new routing step. `change_reason` is
 * required (422) once the work order has been released; optional and ignored on a DRAFT.
 * `sequence` is 10-990 in multiples of 10 and may not collide with a step that is not skipped.
 */
export interface WorkOrderOperationAddPayload {
  work_center_id: number;
  sequence: number;
  operation_number?: string | null;
  name: string;
  description?: string | null;
  setup_instructions?: string | null;
  run_instructions?: string | null;
  setup_time_hours?: number;
  run_time_hours?: number;
  run_time_per_piece?: number;
  requires_inspection?: boolean;
  inspection_type?: string | null;
  change_reason?: string | null;
}

/** Body of skip / unskip: the operation's current `version` and the person's reason (1-500 chars). */
export interface OperationRoutingReasonPayload {
  version: number;
  reason: string;
}

/** One entry of `POST /work-orders/{id}/operations/resequence`. `operation_number` is never rewritten. */
export interface OperationSequenceChange {
  id: number;
  version: number;
  sequence: number;
}

export interface OperationsResequencePayload {
  reason: string;
  operations: OperationSequenceChange[];
}

/** Result of skip / unskip (`WorkOrderRoutingChangeResponse`). */
export interface RoutingChangeResponse {
  operation: WorkOrderOperation;
  promoted_operation_ids: number[];
  demoted_operation_ids: number[];
  work_order_status: WorkOrderStatus;
}

/** Body of `POST /work-orders/{id}/operations/move-work-center`. */
export interface OperationsMoveWorkCenterPayload {
  work_center_id: number;
  operations: Array<{ id: number; version: number }>;
  reason?: string;
}

/** Result of the bulk work-center move (`WorkOrderOperationsMoveWorkCenterResponse`). */
export interface OperationsMoveWorkCenterResponse {
  operations: WorkOrderOperation[];
  moved_operation_ids: number[];
  unchanged_operation_ids: number[];
}

/** Result of resequence (`WorkOrderResequenceResponse`): every operation, by sequence. */
export interface OperationsResequenceResponse {
  operations: WorkOrderOperation[];
  changed_operation_ids: number[];
  promoted_operation_ids: number[];
  demoted_operation_ids: number[];
}

/**
 * Office operation rows (`GET /work-orders/{id}`) carry the floor's short-count
 * figures (see `OperationShortCountFields`) plus the declaration column itself:
 * `quantity_short_declared` — what an explicit close declared short (received − good,
 * covered by scrap), null on every operation that never closed short.
 */
export interface WorkOrderOperation extends OperationShortCountFields {
  quantity_short_declared?: number | null;
  /**
   * The floor's own labor record, from the server's batched evidence read: whether the
   * operation has ANY time entry, and its evidence-floored good. The office modal asks for
   * `quantity_override_reason` exactly when the server will — good above
   * `quantity_recorded_good` on an operation that `has_labor_evidence`.
   */
  has_labor_evidence?: boolean | null;
  quantity_recorded_good?: number | null;
  /**
   * P1.4, from the same batched evidence read (`GET /work-orders/{id}` only):
   * `hours_source` (see `OperationHoursSource`); `recorded_*_hours` — the measured sums
   * of CLOSED time entries split as clock-out credits them (SETUP → setup, every other
   * type → run), which can EXCEED the stored actuals; `hours_include_backfill` — some of
   * those entries are paper back-entries or imports, whose duration is the keying
   * session, not the labor.
   */
  hours_source?: OperationHoursSource | null;
  recorded_setup_hours?: number | null;
  recorded_run_hours?: number | null;
  hours_include_backfill?: boolean | null;
  id: number;
  version: number; // For optimistic locking
  work_order_id: number;
  work_center_id: number;
  sequence: number;
  operation_number?: string;
  name: string;
  description?: string;
  setup_instructions?: string;
  run_instructions?: string;
  setup_time_hours: number;
  run_time_hours: number;
  run_time_per_piece: number;
  /**
   * Labor AI (migration 137): `learned` = Labor AI filled the setup/run estimate from
   * learned history (`estimate_basis` names the standard and its job count); `manual`
   * = a person edited it after 137; null = routing / person / legacy.
   */
  estimate_source?: 'learned' | 'manual' | null;
  estimate_basis?: string | null;
  actual_setup_hours: number;
  actual_run_hours: number;
  estimated_hours?: number;
  actual_hours?: number;
  work_center_name?: string;
  status: OperationStatus;
  quantity_complete: number;
  quantity_scrapped: number;
  requires_inspection: boolean;
  inspection_complete: boolean;
  /** Planned inspection kind (`final` from a routing inspection point); kept by the sign-off unless changed. */
  inspection_type?: string | null;
  scheduled_start?: string;
  scheduled_end?: string;
  actual_start?: string;
  actual_end?: string;
  created_at: string;
  updated_at: string;
  // Component tracking for assembly WOs
  component_part_id?: number;
  component_part_number?: string;
  component_part_name?: string;
  component_quantity?: number;
  operation_group?: string;
  started_by?: number;
  completed_by?: number;
  laser_nest?: LaserNestInfo | null;
  cancelled_nest_id?: number | null;
  /** Set together when the step was skipped (status `skipped`), null otherwise. UTC `Z`. */
  skipped_at?: string | null;
  skipped_by?: number | null;
  /** Server-resolved display name of `skipped_by` (null when unresolvable). */
  skipped_by_name?: string | null;
  skip_reason?: string | null;
  /**
   * WHY this operation is held, WHO placed the hold and WHEN.
   *
   * Present only on an `on_hold` row -- every other row is explicitly `null`, so
   * absence never encodes anything. Injected by
   * `work_orders._enrich_work_order_operations` from the SAME batched view
   * (`services/operation_hold_view`) the kiosk queue reads, so the office page
   * and the floor cannot tell two different stories about one hold.
   *
   * Reuses `OperationHold` verbatim with ONE difference: **`has_note` is
   * deliberately NOT sent on this response.** On the kiosk that flag stands in
   * for text WITHHELD from an unattended, PIN-unlocked station; nothing is
   * withheld here (the work-order endpoints are reachable only through an
   * identified office session, the audience that gate already exempts), so
   * `free_text_withheld` is always `false` and the free text rides the response.
   * Read `blocker.note` / `blocker.title` DIRECTLY: an absent `has_note` is
   * falsy, so `blocker.has_note ? note : 'no reason given'` would print "no
   * reason given" over a hold that has one.
   */
  hold_context?: OperationHold | null;
}

/**
 * `skipped` (migration 135, owner decision 2026-11-25): a routing step taken off a released
 * job. It stays on the traveler with who / when / why (`skipped_at` / `skipped_by` /
 * `skip_reason`), counts as FINISHED for every predecessor gate, and produced nothing — so
 * it is left out of progress figures. Read finished-ness through `isOperationFinished`
 * (`utils/routingChange.ts`), never `status === 'complete'` alone.
 */
export type OperationStatus = 'pending' | 'ready' | 'in_progress' | 'complete' | 'on_hold' | 'skipped';

export interface NestUnit {
  part_id: number;
  part_number: string;
  part_name: string;
  drawing_number?: string | null;
}

export interface LaserNestInfo {
  id: number;
  nest_name: string;
  // Nullable: manually-keyed nests have no uploaded CNC file.
  cnc_file_name?: string | null;
  cnc_file_path?: string | null;
  // Operator-/machine-facing program number (manual + imported nests).
  cnc_number?: string | null;
  planned_runs: number;
  completed_runs: number;
  remaining_runs: number;
  material?: string | null;
  thickness?: string | null;
  sheet_size?: string | null;
  // Optional attached reference PDF (served inline via GET /laser-nests/{id}/document).
  document_id?: number | null;
  has_document?: boolean;
  document_file_name?: string | null;
  /**
   * The nest's revision label: "A" until the nest is first replaced, then B, C, ...
   * (migration 138). Optional because a server predating it omits the field — read an
   * absent value as "A" (see `isRevisedNest`).
   */
  revision?: string;
  /**
   * The parts this nest cuts (PR 6): MATCHED lines only, controlled part number / name plus
   * quantities. Absent on an older server, and withheld (absent or empty) when the viewer may
   * not open the nest PDF.
   */
  parts?: import('./nestParts').LaserNestFloorPart[];
  /** Derived assembly / unit(s) this nest is cutting for. [] when none linked. */
  nest_units?: NestUnit[];
}

/**
 * Compact response for the manual-create / patch / attach-document /
 * detach-document endpoints. Carries the backing operation id + status so the
 * UI can immediately render the nest as a clock-in-able operation.
 */
export interface LaserNestManualResponse {
  id: number;
  nest_name: string;
  cnc_number?: string | null;
  planned_runs: number;
  completed_runs: number;
  remaining_runs: number;
  material?: string | null;
  thickness?: string | null;
  sheet_size?: string | null;
  work_order_operation_id?: number | null;
  operation_status?: OperationStatus | null;
  document_id?: number | null;
  has_document?: boolean;
  document_file_name?: string | null;
  /** Revision label ("A" until replaced). See `LaserNestInfo.revision`. */
  revision?: string;
}

export interface LaserNestManualInput {
  cnc_number: string;
  planned_runs: number;
  nest_name?: string;
  material?: string;
  thickness?: string;
  sheet_size?: string;
  work_center_id?: number;
  material_part_id?: number;
  qty_per_run?: number;
  /** When true, release the laser job immediately. Default false = leave DRAFT. */
  release?: boolean;
}

export type LaserNestUpdateInput = Partial<LaserNestManualInput>;

// ---------------------------------------------------------------------------
// Laser nest replacement + change record (migration 138)
//
// A planner replaces a nest (on a work order, or inside a template's stored plan)
// with a new nest PDF; the nest's revision label advances and an append-only
// `laser_nest_revisions` row records why, what changed and both PDFs.
// ---------------------------------------------------------------------------

/** Why a nest was replaced — the category half of the reason (`NestRevisionReason`). */
export type LaserNestRevisionReason =
  | 'program_optimized'
  | 'material_change'
  | 'part_change'
  | 'customer_revision'
  | 'error_correction'
  | 'other';

/**
 * The nest fields a replacement changes, sent as the `values` JSON form field. An
 * ABSENT key is unchanged; `null` clears a nullable field. `nest_name` and
 * `planned_runs` cannot be cleared (422).
 */
export interface LaserNestReplaceValues {
  cnc_number?: string | null;
  nest_name?: string;
  planned_runs?: number;
  material?: string | null;
  thickness?: string | null;
  sheet_size?: string | null;
}

/** `POST /laser-nests/{id}/replace` form fields (multipart). */
export interface LaserNestReplacePayload {
  file: File;
  reason_code: LaserNestRevisionReason;
  change_notes: string;
  acknowledge_runs_started?: boolean;
  /** Only the fields the planner changed; omitted entirely when nothing changed. */
  values?: LaserNestReplaceValues;
}

/**
 * `POST /work-order-templates/{id}/nests/{nest_key}/replace` form fields. Exactly one of
 * `file` / `apply_revision_id`; reason and notes are required unless the applied
 * revision supplies them.
 */
export interface TemplateNestReplacePayload {
  file?: File | null;
  apply_revision_id?: number | null;
  reason_code?: LaserNestRevisionReason | null;
  change_notes?: string | null;
  values?: LaserNestReplaceValues;
  /** The `plan_captured_at` last read; the server answers 409 when the template changed since. */
  expected_plan_captured_at?: string | null;
}

/** One side of `changed_fields.document`: the PDF before / after (id + file name null when not viewable). */
export interface LaserNestRevisionDocumentFacts {
  id: number | null;
  file_name: string | null;
  revision?: string | null;
  /** True when the recorded document row no longer exists (id kept, name/revision null). */
  missing?: boolean;
}

/** One recorded replacement of a nest. Append-only; never edited. */
export interface LaserNestRevision {
  id: number;
  /** 'work_order_nest' | 'template_nest' (open set). */
  subject_type: string;
  laser_nest_id: number | null;
  work_order_id: number | null;
  work_order_number: string | null;
  template_id: number | null;
  template_nest_key: number | null;
  nest_label: string;
  previous_revision_label: string;
  revision_label: string;
  /** A `LaserNestRevisionReason` — typed as string because the server vocabulary may grow. */
  reason_code: string;
  change_notes: string;
  /**
   * `{field: {old, new}}` per changed field, plus `document: {old, new}` (each side a
   * `LaserNestRevisionDocumentFacts` or null).
   */
  changed_fields: Record<string, { old?: unknown; new?: unknown } | undefined>;
  old_document_id: number | null;
  old_document_file_name: string | null;
  new_document_id: number | null;
  new_document_file_name: string | null;
  applied_from_revision_id: number | null;
  runs_completed_at_replacement: number | null;
  planned_runs_at_replacement: number | null;
  operation_status_at_replacement: string | null;
  runs_started_acknowledged: boolean;
  created_by: number | null;
  created_by_name: string | null;
  /** UTC `Z`. */
  created_at: string;
}

/** `GET /laser-nests/{id}/revisions` and `GET /laser-nests/revisions` (newest first). */
export interface LaserNestRevisionList {
  revisions: LaserNestRevision[];
  total: number;
  limit: number;
  offset: number;
}

/** Filters for the company-wide nest change log (`GET /laser-nests/revisions`). */
export interface LaserNestRevisionLogParams {
  work_order_id?: number;
  template_id?: number;
  cnc_number?: string;
  limit?: number;
  offset?: number;
}

/** A live template whose stored plan carries a nest that looks like the one just replaced. */
export interface MatchingTemplateNest {
  template_id: number;
  template_name: string;
  nest_key: number;
  nest_label: string;
}

/** `POST /laser-nests/{id}/replace` response. */
export interface LaserNestReplaceResult {
  nest: LaserNestManualResponse;
  revision: LaserNestRevision;
  matching_templates: MatchingTemplateNest[];
  /** The sheet changed while the nest's operation has a live material tie — the tie was NOT changed. */
  tie_review_needed: boolean;
  warnings: string[];
}

/** One nest inside a template's stored plan, with its replacement history (newest first). */
export interface TemplateNest {
  nest_key: number;
  source_operation_id: number;
  nest_name: string | null;
  cnc_number: string | null;
  cnc_file_name: string | null;
  planned_runs: number | null;
  material: string | null;
  thickness: string | null;
  sheet_size: string | null;
  revision: string;
  document_id: number | null;
  document_file_name: string | null;
  has_document: boolean;
  revisions: LaserNestRevision[];
}

/** `GET /work-order-templates/{id}/nests`. */
export interface TemplateNestList {
  template_id: number;
  template_name: string;
  /** The stored plan's last change (UTC `Z`): echo as `expected_plan_captured_at` on a replace. */
  plan_captured_at: string | null;
  plan_stored: boolean;
  nests: TemplateNest[];
}

/** `POST /work-order-templates/{id}/nests/{nest_key}/replace` response. */
export interface TemplateNestReplaceResult {
  template_id: number;
  template_name: string;
  plan_captured_at: string | null;
  nest: TemplateNest;
  revision: LaserNestRevision;
  tie_review_needed: boolean;
  warnings: string[];
}

/** Per-field confidence the extraction pipeline reports for a nest PDF. */
export type LaserNestExtractionConfidence = 'high' | 'medium' | 'low';

/** The extracted fields that carry a per-field confidence from the two-pass read. */
export type LaserNestConfidenceField = 'cnc_number' | 'material' | 'thickness' | 'sheet_size' | 'planned_runs';

/** Per-field merged confidence map for one preview row (PDF uploads only). */
export type LaserNestFieldConfidence = Partial<Record<LaserNestConfidenceField, LaserNestExtractionConfidence>>;

/**
 * Result of `POST /laser-nests/extract` — AI (or filename-fallback) read of a
 * single nest report PDF. Every value is nullable: the model returns what it
 * could read and leaves the rest null. `source` distinguishes a full AI read
 * from the filename-only fallback (which only recovers the CNC number).
 */
export interface LaserNestPdfExtraction {
  cnc_number: string | null;
  material: string | null;
  thickness: string | null;
  sheet_size: string | null;
  planned_runs: number | null;
  confidence: LaserNestExtractionConfidence | null;
  source: 'ai' | 'filename';
  warning: string | null;
  /** The new PDF's parts table, read deterministically (PR 6). Absent on an older server. */
  parts_table?: import('./nestParts').NestPartsTablePreview | null;
}

/**
 * One reason the sheet-stock matcher gives for what it did with a candidate.
 *
 * `severity` is the difference between "this candidate was ruled out" (`gate`)
 * and "this candidate stands, but read this first" (`advisory`) — a truncated
 * catalog, a sheet size the nest never stated, stock that will not cover the
 * demand. `code` is the server's vocabulary and deliberately a bare `string`,
 * not a union: the matcher may add codes, and a client that narrows the type
 * would either stop compiling against a truthful response or silently drop a
 * diagnostic it has never seen. Render `detail`, never a hard-coded sentence
 * keyed off `code`.
 */
export interface SheetMatchDiagnostic {
  code: string;
  severity: 'gate' | 'advisory';
  detail: string;
}

/**
 * One stock part the matcher offers for a nest.
 *
 * Every candidate has already cleared the HARD exact-thickness gate server-side
 * (±0.002"); `score` ranks what survived on alloy and sheet size. It is a
 * PROPOSAL — see `SheetPartSuggestion`.
 *
 * The stock fields annotate, they never rank: `on_hand_known` false means the
 * stock read did not land, and `on_hand` must not be rendered as a real zero in
 * that case (a fabricated 0 reads as "we are out", which is a different and
 * actionable claim). `demand` is what this package would draw, and
 * `projected_on_hand` is `on_hand - demand`, so `stock_state` can be shown
 * without the client re-deriving it.
 */
export interface SheetPartCandidate {
  part_id: number;
  part_number: string;
  part_name: string;
  unit_of_measure?: string | null;
  score: number;
  on_hand: number;
  on_hand_known: boolean;
  demand: number;
  projected_on_hand: number;
  stock_state: 'covered' | 'short' | 'none' | 'unknown';
  /** Thickness read off the candidate's own part number, for a side-by-side read. */
  spec_thickness?: string | null;
  spec_sheet_size?: string | null;
  is_sheet_like: boolean;
  /** How many nests have been tied to this part before — corroboration, not proof. */
  prior_tie_count: number;
  reason: string;
  basis: 'deterministic' | 'history' | 'ai_disambiguated';
  diagnostics: SheetMatchDiagnostic[];
}

/**
 * The server's answer for one nest row: which sheet part it thinks this nest is
 * cut from.
 *
 * A SUGGESTION IS ADVISORY. `auto_fill_part_id` is assigned only by the
 * deterministic gate (exact thickness, agreeing alloy, a clear margin over the
 * runner-up) and the wizard pre-fills its picker from it — but a pre-filled
 * picker is a proposal the planner confirms, never a tie. The tie is what makes
 * stock leave inventory when the nest's operation completes, into an AS9100D
 * as-built record that never auto-reverses, so nothing commits one without a
 * deliberate human act.
 *
 *  - `matched`   — one part, confidently: pre-fill it, and ask.
 *  - `ambiguous` — the data does not identify ONE sheet. `auto_fill_part_id` is
 *    null and `candidates` is the shortlist the planner picks from (2 rows, not
 *    500).
 *  - `unmatched` — nothing cleared the thickness gate. `diagnostic` says why.
 */
export interface SheetPartSuggestion {
  status: 'matched' | 'ambiguous' | 'unmatched';
  auto_fill_part_id?: number | null;
  candidates: SheetPartCandidate[];
  diagnostic?: string | null;
}

/**
 * How each imported nest's sheet tie came to be, keyed by `source_file`.
 *
 * Sent alongside the confirmed rows so the server can record WHERE a tie came
 * from, which the row payload itself cannot express — a `material_part_id` looks
 * identical whether a planner searched for it, stamped it package-wide, or
 * accepted a machine suggestion.
 *
 * COMMITTED TIES ONLY, over the closed three-value vocabulary the server accepts
 * (`_SHEET_MATCH_PROVENANCE_VALUES` in `work_orders.py`):
 *
 *  - `auto`    — the server suggested it and the planner CONFIRMED it in the
 *    accept dialog.
 *  - `planner` — the planner chose it themselves, per row or package-wide.
 *  - `prefill` — carried over from the tie the nest already had on a re-import.
 *
 * A row the planner left untied, and a suggestion they never confirmed, are both
 * OMITTED rather than sent as a fourth value: neither serializes a tie, so there
 * is no decision to describe, and an invented entry in an append-only audit row
 * is worse than an absent one. An entirely untied package sends `{}`.
 *
 * The wizard's internal `TieSource` is richer — it also models the uncommitted
 * states — and maps down to these three at the boundary; see
 * `PROVENANCE_BY_TIE_SOURCE` in `components/laser/LaserNestImportWizard.tsx`.
 *
 * A bare `Record<string, string>` rather than a narrowed union, because the
 * server filters the vocabulary itself and drops what it does not recognize; a
 * union here would only duplicate that check in the weaker of the two places.
 */
export type SheetMatchProvenance = Record<string, string>;

/**
 * One row of a batch `laser-nest-packages/preview`. Carries the existing
 * CNC-program fields plus the new AI-extraction fields: `source_file` (the
 * PDF/CNC file's relative path within the ZIP — the key the import step matches
 * rows back to PDFs by), `cnc_number`, and `confidence`. PDF rows populate
 * `cnc_number`; CNC-program rows populate `cnc_file_name`.
 */
export interface LaserNestPreviewRow {
  source_file: string;
  nest_name: string;
  cnc_file_name?: string | null;
  cnc_number?: string | null;
  planned_runs: number;
  material?: string | null;
  thickness?: string | null;
  sheet_size?: string | null;
  confidence?: LaserNestExtractionConfidence | null;
  /** 1-based page numbers of this nest within an uploaded PDF (null for ZIP/CNC packages). */
  source_pages?: number[] | null;
  /** Per-field merged confidence from the two-pass extraction (PDF uploads). */
  field_confidence?: LaserNestFieldConfidence | null;
  /** Per-row extraction warning (e.g. verification pass skipped). */
  warning?: string | null;
  /** How many AI passes ran for this row (1 or 2). */
  passes?: number | null;
  /**
   * Server-computed sheet-part suggestion for this nest. Absent/null on an
   * older server, and absent is not "unmatched" — the wizard renders nothing at
   * all rather than a machine opinion it never received.
   */
  sheet_suggestion?: SheetPartSuggestion | null;
  /**
   * The PDF's parts table, read from its text layer (never by AI), with the matcher's ADVISORY
   * proposals (PR 6). Null for CNC-file rows and whenever the read was skipped.
   */
  parts_table?: import('./nestParts').NestPartsTablePreview | null;
}

/**
 * One source operation the duplicate did NOT copy.
 *
 * Today the only reason is `laser_nest_deleted`: the operation's nest was
 * soft-deleted, which parks the operation ON_HOLD without cancelling its tie.
 * Copying it would put a nest task with no nest, no CNC number and no drawing
 * on the kiosk queue, because releasing a laser work order promotes every
 * pending operation to READY.
 *
 * `reason` is deliberately a bare `string`, not a union: the server owns the
 * vocabulary and may add to it, and a client that narrows it would either stop
 * compiling against a truthful response or silently mis-label a reason it has
 * never seen. Render it through a lookup with a default, never a hard-coded
 * sentence.
 */
export interface WorkOrderDuplicateSkippedOperation {
  source_operation_id: number;
  operation_number?: string | null;
  sequence?: number | null;
  reason: string;
}

/**
 * One source material tie the duplicate did NOT copy.
 *
 * `source_work_order_operation_id` joins a skipped tie back to the skipped
 * operation that explains it (null for a work-order-scoped tie).
 *
 * Reasons, and treat this list as open — render an unrecognized one verbatim
 * rather than dropping the row:
 *  - `part_not_available` — the tie's part has since been soft-deleted.
 *  - `part_not_tieable` — the tie's part is one the shop PRODUCES (manufactured
 *    or assembly). Reachable only from a LEGACY tie: both live tie-write doors
 *    run the server's part-type gate and refuse 422, but ties predating that
 *    gate were never backfilled. Copying one would land an OPEN tie on a DRAFT
 *    work order that depletes finished goods at completion, and consumption
 *    never auto-reverses — so the copy is refused and the planner is told.
 *  - `operation_not_copied` — the operation the tie hung off was itself skipped.
 *  - `nest_runs_unavailable` — SERVER-SIDE DEFENCE, not currently producible: an
 *    operation that is nest-backed with no run count is already skipped upstream,
 *    so its tie reports `operation_not_copied` first.
 *
 * `part_id` is non-null: `work_order_material_allocations.part_id` is
 * `nullable=False`, so a skipped tie always names the part it would have drawn.
 */
export interface WorkOrderDuplicateSkippedAllocation {
  source_allocation_id: number;
  part_id: number;
  source_work_order_operation_id?: number | null;
  reason: string;
}

/**
 * `POST /work-orders/{id}/duplicate`.
 *
 * An ENVELOPE, not a bare work order — the skip lists are the point. A skipped
 * tie means the new job carries no demand for that material: no shortage shows,
 * the nests run, and stock is never deducted. Both lists empty is the
 * "nothing was lost" signal, so a caller must read them rather than assume.
 *
 * `work_order.quantity_ordered` is authoritative and can differ from what was
 * requested: on a nest-bearing work order the server derives it from the copied
 * nests' planned runs.
 */
export interface WorkOrderDuplicateResult {
  work_order: WorkOrder;
  skipped_operations: WorkOrderDuplicateSkippedOperation[];
  skipped_material_allocations: WorkOrderDuplicateSkippedAllocation[];
  /**
   * Unit Change Log PR 7b (owner decision 2): the copy keeps the source's pinned BOM, and when a
   * newer BOM revision of the part is active the server says so here. The new job is still a valid
   * draft — render it as a `warning` toast, never an error. Null / absent when the pin is current.
   */
  bom_revision_warning?: string | null;
}

/**
 * One material tie `POST /work-orders/{id}/restore` deliberately left CANCELLED.
 *
 * The soft delete auto-cancels every OPEN tie and the restore is its inverse, so a
 * tie that does NOT come back is an omission the planner has to act on: the restored
 * job carries no demand for that material, no shortage is raised, and stock is never
 * deducted until a count disagrees.
 *
 * NOT the duplicate shape. The field names are the restore's own — `allocation_id`,
 * not `source_allocation_id`; `work_order_operation_id`, not
 * `source_work_order_operation_id` — because nothing here is a "source" row. Aliasing
 * this onto `WorkOrderDuplicateSkippedAllocation` would compile against a shape the
 * server does not send.
 *
 * `reason` is an OPEN vocabulary the server owns (today only `part_not_tieable`);
 * render an unrecognized token verbatim rather than dropping the row.
 */
export interface WorkOrderRestoreSkippedAllocation {
  allocation_id: number;
  part_id: number;
  work_order_operation_id: number | null;
  reason: string;
}

/**
 * `POST /work-orders/{id}/restore`.
 *
 * An envelope, not a bare message: the work order WAS restored either way, but a
 * non-empty `skipped_material_allocations` means the restore was PARTIAL. A caller
 * must say something when it is non-empty (the house `warning` toast) and stay quiet
 * when it is not — a success toast over a partial restore hides the shortfall.
 */
export interface WorkOrderRestoreResponse {
  message: string;
  skipped_material_allocations: WorkOrderRestoreSkippedAllocation[];
}

/**
 * `POST /work-orders/{id}/resume` — "Resume Work Order" (Admin/Manager/Supervisor).
 *
 * Where a held job goes back to is decided by the server from the RELEASE RECORD,
 * never guessed: `in_progress` when the job was released and work had started,
 * `released` when it was released but nothing ran, and `draft` when no release is
 * on record — in which case its un-worked READY operations are returned to
 * PENDING and the job needs a Release click before the floor can start it. Show
 * `message` verbatim; it already says which of the three happened.
 */
export interface WorkOrderResumeResponse {
  work_order_id: number;
  message: string;
  status: 'in_progress' | 'released' | 'draft';
  restore_basis: 'release_record_with_work' | 'release_record' | 'no_release_record';
  /** Non-zero only when the job returned to DRAFT. */
  operations_returned_to_pending: number;
}

/**
 * One work order's outcome inside `POST /work-orders/bulk-release`.
 *
 * Each id is released on its own: one refusal does not roll the others back, so a
 * batch can come back PARTIAL. `detail` is the single-release route's own text for
 * a refusal ("Only draft work orders can be released", "Work order must have at
 * least one operation", "Work order not found", or a generic retry message) and is
 * null on success. `work_order_number` is null when the id resolved to nothing in
 * the active company.
 */
export interface WorkOrderBulkReleaseResult {
  work_order_id: number;
  work_order_number: string | null;
  status: 'released' | 'error';
  detail: string | null;
}

/** `POST /work-orders/bulk-release` request: 1–50 ids, deduped server-side. */
export interface WorkOrderBulkReleaseRequest {
  work_order_ids: number[];
}

/**
 * `POST /work-orders/bulk-release` (Admin/Manager/Supervisor — the single-release
 * roles). HTTP 200 even when some or all items were refused; read the counts and
 * the per-item `results` rather than the status code.
 */
export interface WorkOrderBulkReleaseResponse {
  results: WorkOrderBulkReleaseResult[];
  released_count: number;
  error_count: number;
}

// ----------------------------------------------------------------------------
// Changing a work order's part (`POST /work-orders/{id}/change-part` and
// `POST /work-orders/bulk-change-part`, Admin/Manager only, every API token 403).
// ----------------------------------------------------------------------------

/**
 * A warning the change does NOT block on. `customer_differs` is listed because
 * the contract names it, but the server may never send it (it is emitted only
 * if a part carries a customer association) — render `message`, never branch on
 * an exhaustive set of codes.
 */
export type WorkOrderChangePartWarningCode =
  | 'uom_differs'
  | 'customer_differs'
  | 'no_active_bom'
  | 'operations_from_previous_part'
  /** A record correction kept recorded work under the old part number (never blocks). */
  | 'recorded_work_kept';

export interface WorkOrderChangePartWarning {
  code: WorkOrderChangePartWarningCode;
  message: string;
}

/** `POST /work-orders/{id}/change-part` request. `reason` is required (1–500 chars after trim). */
export interface WorkOrderChangePartRequest {
  /** The work order's optimistic-lock version; a stale one is a 409. */
  version: number;
  new_part_id: number;
  reason: string;
  /** Replace the operations with the new part's released routing. Default false: operations are kept. */
  rebuild_operations: boolean;
  /**
   * Record correction (Admin only): the job already has recorded work and the floor
   * built the NEW part; only the part number was wrong. Keeps every step, count, time
   * entry and ledger row; cannot be combined with `rebuild_operations`. Omitted = false.
   */
  correct_recorded_work?: boolean;
}

/** `POST /work-orders/{id}/change-part` 200 response. */
export interface WorkOrderChangePartResponse {
  work_order: WorkOrder;
  old_part_id: number;
  old_part_number: string;
  new_part_id: number;
  new_part_number: string;
  old_bom_id: number | null;
  new_bom_id: number | null;
  operations_rebuilt: boolean;
  warnings: WorkOrderChangePartWarning[];
}

/**
 * 409 `detail` when the work order itself is ineligible (single route). Every
 * other refusal (stale version, target part refused, no released routing to
 * rebuild from) is a plain string `detail`.
 */
export interface WorkOrderChangePartBlockedDetail {
  message: string;
  blockers: string[];
}

/** `POST /work-orders/bulk-change-part` request: 1–500 ids, deduped server-side in request order. */
export interface WorkOrderBulkChangePartRequest {
  work_order_ids: number[];
  new_part_id: number;
  reason: string;
  rebuild_operations: boolean;
  /**
   * Record correction (Admin only): the job already has recorded work and the floor
   * built the NEW part; only the part number was wrong. Keeps every step, count, time
   * entry and ledger row; cannot be combined with `rebuild_operations`. Omitted = false.
   */
  correct_recorded_work?: boolean;
  /** `true` writes nothing and always answers 200 with per-work-order eligibility. */
  dry_run: boolean;
}

/** One work order's eligibility (and, on a committed run, outcome) inside a bulk part change. */
export interface WorkOrderBulkChangePartResult {
  work_order_id: number;
  /** Null when the id resolved to nothing in the active company. */
  work_order_number: string | null;
  old_part_id: number | null;
  old_part_number: string | null;
  eligible: boolean;
  /** Empty when eligible; plain-English reasons otherwise ("Work order not found" for a foreign/deleted id). */
  blockers: string[];
  warnings: WorkOrderChangePartWarning[];
  /** True only on a committed (non-dry) run. */
  changed: boolean;
}

/**
 * `POST /work-orders/bulk-change-part` 200 response. A non-dry run is
 * ALL-OR-NOTHING: when any work order is blocked the server answers 409 with a
 * {@link WorkOrderBulkChangePartBlockedDetail} and changes nothing.
 */
export interface WorkOrderBulkChangePartResponse {
  dry_run: boolean;
  new_part_id: number;
  new_part_number: string;
  /** Target-part-only warnings (e.g. `no_active_bom`); per-old-part warnings are on each row. */
  warnings: WorkOrderChangePartWarning[];
  results: WorkOrderBulkChangePartResult[];
  eligible_count: number;
  blocked_count: number;
  changed_count: number;
}

/** 409 `detail` of a non-dry bulk run that found blocked work orders; nothing was written. */
export interface WorkOrderBulkChangePartBlockedDetail {
  message: string;
  results: WorkOrderBulkChangePartResult[];
}

/**
 * What USING a work order template would produce, computed from the plan the
 * template STORES.
 *
 * Since 2026-11-30 (owner decision) a template holds its own captured copy of a
 * work order's plan, taken when it was saved and replaced only by
 * `POST /work-order-templates/{id}/refresh`. Editing or deleting the job it was
 * saved from changes nothing here. The counts are net of the skips the build will
 * apply against TODAY's master data (a tie on a part deleted since the capture is
 * not counted, because it will not be carried).
 *
 * The `source_*` fields describe the job the plan was captured from AS IT IS NOW —
 * provenance, disclosed, never a gate.
 *
 * When `available` is false there is no plan to build from and every count is
 * zero. The template is still LISTED — hiding it tells the planner nothing — but
 * `POST .../use` refuses it 409. `plan_snapshot_unreadable` is fixed by Refresh.
 */
export interface WorkOrderTemplatePlan {
  available: boolean;
  /**
   * Machine-readable cause when `available` is false. Treat the set as OPEN:
   * render an unrecognized token rather than asserting a cause, exactly like the
   * copy skip reasons.
   */
  unavailable_reason?: string | null;
  /**
   * PROVENANCE only — the template is usable regardless. True means the work order
   * the plan was captured from has since been soft-deleted; the template builds
   * from its own stored plan, so nothing about it changes. Optional because a
   * pre-change server omits the field, and absent reads the same as false.
   */
  source_work_order_deleted?: boolean;
  source_work_order_number?: string | null;
  /**
   * The source work order's CURRENT status, lowercase. Informational only — a
   * template pointing at a COMPLETE job is the headline case, not a problem.
   */
  source_status?: string | null;
  /** `production` | `laser_cutting`. */
  work_order_type?: string | null;
  /**
   * True = a sequenced routing; false = fully parallel (any order). Carried
   * by the copy, and inert on a laser work order (whose pooling comes from its
   * type instead).
   */
  sequential_operations?: boolean | null;
  priority?: number | null;
  operation_count: number;
  /** Captured laser nests. Non-zero means the new job's quantity is DERIVED, not typed. */
  nest_count: number;
  /** Sum of those nests' planned runs — the quantity a nest-bearing copy is given. */
  planned_runs_total: number;
  /** Captured OPEN ties the build will actually carry. Skipped ties are not counted. */
  open_material_tie_count: number;
  /** Distinct work centers the operations sit on, in sequence order. */
  work_centers: string[];
  /** The source's ordered quantity AT CAPTURE — the last-resort run quantity. */
  source_quantity_ordered?: number | null;
  /**
   * When the stored plan was captured (UTC `Z`). Null only when `available` is
   * false. It is also the compare-and-swap token for `POST .../refresh`.
   */
  plan_captured_at?: string | null;
  /** Schema version of the stored plan. */
  plan_snapshot_version?: number | null;
  /**
   * False for a template saved before plans were stored whose one-time capture has
   * not run yet; the summary is then of a capture taken now. Optional because a
   * pre-change server omits it.
   */
  plan_stored?: boolean;
}

/**
 * One saved work order template: what it is called, where its stored plan was
 * captured from (`source_work_order_id`, moved only by Refresh), and what using it
 * would produce.
 *
 * `default_quantity` is a PREFILL, not a promise. At use time the server resolves
 * the first positive of (request quantity, this default, the source work order's
 * quantity) and refuses 422 if none is positive — and for a nest-bearing template
 * it overrules all three with the sum of the copied nests' planned runs. Read the
 * stored quantity back off the response.
 */
export interface WorkOrderTemplate {
  id: number;
  name: string;
  notes?: string | null;
  source_work_order_id: number;
  default_quantity?: number | null;
  created_at?: string | null;
  updated_at?: string | null;
  created_by?: number | null;
  plan: WorkOrderTemplatePlan;
}

/**
 * `GET /work-order-templates`.
 *
 * An ENVELOPE, and unpaged: this is a curated set a planner maintains by hand, in
 * the tens. Kept as the envelope the server actually sends rather than unwrapped
 * to a bare array, so a shape change fails at the client boundary instead of
 * silently rendering an empty catalog.
 */
export interface WorkOrderTemplateListResult {
  templates: WorkOrderTemplate[];
  total: number;
}

/** Body for `POST /work-order-templates`. The source work order is NOT modified. */
export interface WorkOrderTemplateCreatePayload {
  source_work_order_id: number;
  name: string;
  notes?: string | null;
  default_quantity?: number | null;
}

/**
 * Body for `PUT /work-order-templates/{id}` (extra fields are FORBIDDEN server-side).
 *
 * `null` is MEANINGFUL for the two nullable fields — it CLEARS them — while an
 * omitted key leaves the stored value alone. `source_work_order_id` is deliberately
 * not editable here: changing what a template produces is the separate, audited
 * Refresh verb (`WorkOrderTemplateRefreshPayload`), never a side effect of a rename.
 */
export interface WorkOrderTemplateUpdatePayload {
  name?: string;
  notes?: string | null;
  default_quantity?: number | null;
}

/**
 * Body for `POST /work-order-templates/{id}/refresh` — re-capture the stored plan.
 * Every field is optional and extra fields are FORBIDDEN server-side.
 *
 * - `work_order_id`: the LIVE work order to capture from; omit to re-capture from
 *   the template's current source. A deleted or foreign id answers 404.
 * - `reason`: recorded verbatim on the required audit row (max 500 characters).
 * - `expected_plan_captured_at`: the `plan.plan_captured_at` the planner was
 *   looking at; a template refreshed by someone else since answers 409.
 */
export interface WorkOrderTemplateRefreshPayload {
  work_order_id?: number;
  reason?: string;
  expected_plan_captured_at?: string;
}

/**
 * Body for `POST /work-order-templates/{id}/use`. EVERY field is optional — that
 * is what makes the click-once case click-once — and extra fields are forbidden.
 *
 * `count` is how many SEPARATE work orders to create, each with its own number
 * and its own copy of the plan. `quantity_ordered` is then the quantity of EACH
 * one, not a total to divide between them: a weld assembly is built one unit per
 * work order, which is the whole reason this field exists. A nest-bearing
 * template refuses `count > 1` (409) — a laser job's quantity is DEFINED as the
 * sum of its nests' planned runs, so "more of it" means more runs, not more work
 * orders.
 *
 * `unit_numbers` is one entry per created work order, IN CREATION ORDER, so
 * `unit_numbers[0]` lands on `work_orders[0]`. Its length must equal `count` or
 * the server refuses 422; `null` (or a blank string, which the server trims to
 * null) is a legal entry for a work order that has no unit yet, so a gap in the
 * planner's list stays expressible. Repeated non-blank values are refused —
 * a unit number identifies one physical build — but only WITHIN the request:
 * `work_orders.unit_number` carries no unique constraint, because a rework work
 * order legitimately re-uses the unit it is reworking.
 */
export interface WorkOrderTemplateUsePayload {
  quantity_ordered?: number;
  due_date?: string | null;
  count?: number;
  unit_numbers?: (string | null)[];
}

/**
 * `POST /work-order-templates/{id}/use`.
 *
 * A STRICT SUPERSET of the duplicate envelope, mirroring the server schema,
 * which subclasses `WorkOrderDuplicateResponse` for the same reason: every
 * existing reader of `result.work_order` keeps compiling and keeps being right.
 * `work_orders[0]` IS `work_order` — the batch did not invent a second shape,
 * it added the rest of the list beside the first one.
 *
 * `skipped_operations` / `skipped_material_allocations` on the envelope are the
 * UNION across every copy, deduped by source id: the copies run the same plan,
 * so an omission is a property of the PLAN and applies to all of them. A caller
 * rendering them for a batch must say so rather than let them read as news about
 * the first work order alone.
 *
 * Both new fields are REQUIRED here because the server stamps them for a single
 * use too — one code path, so `created_count` is 1 and `work_orders` has one
 * entry rather than the fields being absent. Readers still guard on the list
 * being non-empty and fall back to `work_order`, which costs nothing and keeps
 * a truncated or hand-built envelope from blanking the result view.
 */
export interface WorkOrderTemplateUseResult extends WorkOrderDuplicateResult {
  created_count: number;
  /** Creation order, so it lines up with the `unit_numbers` that were sent. */
  work_orders: WorkOrder[];
}

export interface LaserNestPackagePreview {
  package_name: string;
  nest_count: number;
  total_planned_runs: number;
  nests: LaserNestPreviewRow[];
  /** Total page count when the upload was a bare (single/multi-page) PDF. */
  source_page_count?: number | null;
  /** Pages the AI segmentation classified as non-nest (cover/summary). */
  skipped_pages?: number[] | null;
  /** Set when segmentation degraded to one-page-per-nest. */
  segmentation_warning?: string | null;
  /**
   * Package-level rollups of the sheet-part match, as the SERVER saw it at
   * preview time: rows with a pre-fillable match, rows with only a shortlist,
   * and rows whose suggested sheet will not cover this package's demand.
   *
   * A SNAPSHOT, not live state. The wizard's own chips are derived from the
   * rows, because the planner accepts, re-picks and clears them as they review
   * — a count frozen at preview time would keep claiming work that is already
   * done. These stay on the type because they are what the response carries.
   */
  suggested_row_count?: number | null;
  shortlist_row_count?: number | null;
  short_stock_row_count?: number | null;
  /** The parts-table quantity cross-check, package-wide (advisory amber chips; PR 6). */
  parts_quantity_warnings?: string[] | null;
}

/**
 * One confirmed row sent back to `laser-nest-packages/import`. `source_file`
 * lets the backend match the row to its PDF bytes in the re-sent ZIP without a
 * second AI call. `planned_runs` stays an integer >= 1.
 */
export interface LaserNestImportRow {
  source_file: string;
  cnc_number: string;
  nest_name: string;
  planned_runs: number;
  material: string | null;
  thickness: string | null;
  sheet_size: string | null;
  /**
   * For PDF uploads: MUST be echoed back verbatim from the preview row — the
   * backend re-splits the re-sent PDF by these pages and 400s on a mismatch.
   * Omit for ZIP/CNC packages.
   */
  source_pages?: number[] | null;
  /**
   * Per-nest work-center override. Omit to fall back to the package-level
   * pick (or the server's auto-detect when no package pick was made).
   */
  work_center_id?: number | null;
  /**
   * Per-nest sheet-part tie. Omit to leave the nest untied.
   *
   * Always an EXPLICIT pick — never fuzzy-matched from the AI-extracted
   * `material` / `thickness` free text. A wrong auto-tie depletes the wrong
   * heat lot into an as-built record.
   */
  material_part_id?: number | null;
  /**
   * Sheets consumed per completed run on the tied nest operation (defaults to
   * 1.0 server-side). Meaningless without `material_part_id`.
   */
  qty_per_run?: number | null;
  /** The unit (assembly part) the parts-table find numbers are read against. Omit = the server's job match. */
  unit_part_id?: number | null;
  /** The unit count the planner typed for the quantity cross-check (advisory). Omit = no check. */
  units?: number | null;
  /**
   * The planner's decisions on the PDF's parts table. Omit to skip the parts table entirely (the
   * pre-PR-6 import); present (even empty) and the server re-reads the table and stores every row.
   */
  parts?: import('./nestParts').LaserNestImportPartDecision[];
  /**
   * PR 6d: the token from `POST /laser-nests/parts/ai-read` for this row, when its PDF has no text
   * layer. The server reads the rows from the token (verified against this exact upload and row), runs
   * the same matcher and stores them as proposals (`match_source = 'ai'`); a `parts` decision may not
   * confirm one (400). Omitted for a text-layer read (byte-identical import).
   */
  ai_read_token?: string;
}

/**
 * Result of a nest-package import (parented or standalone). `child_work_order`
 * is the laser-cutting WO the nests landed on: the auto-created child under an
 * assembly WO, the target WO itself when it is already laser_cutting, or — for
 * the standalone import — a fresh RELEASED laser WO with no parent and no part
 * whose `quantity_ordered` is the total planned sheet runs.
 */
export interface LaserNestPackageImportResult {
  package?: LaserNestPackagePreview;
  child_work_order?: {
    id: number;
    work_order_number: string;
    /**
     * The created/updated laser operations, one per nest. The payload is a full
     * `WorkOrderResponse` and has always carried these; the type simply never
     * exposed them. Optional so callers must null-check — an older server, or a
     * response shape change, must not crash the wizard.
     */
    operations?: Array<{
      id: number;
      operation_number?: string | null;
      laser_nest?: LaserNestInfo | null;
    }>;
  } | null;
}

export interface WorkOrderSummary {
  id: number;
  /**
   * Optimistic-lock counter, echoed back on PUT /work-orders/{id}. The backend now
   * declares this REQUIRED on the list shape; it stays optional here only because
   * existing list fixtures omit it (`WorkOrder.version` is required, so "same reason
   * as WorkOrder" would be wrong).
   *
   * On a list this is a WEAK guard: the page polls every 30s and on every broadcast,
   * so a stale version silently refreshes under an open editor. Anything editing from
   * the list must also hold its own baseline of the field being edited.
   */
  version?: number;
  work_order_number: string;
  /** NULL only for standalone laser-cutting (nest package) work orders. */
  part_id: number | null;
  parent_work_order_id?: number;
  work_order_type: string;
  /**
   * See `WorkOrder.sequential_operations`. Mirrored here because the backend
   * `WorkOrderSummary` carries it; optional on the TS side for the same reason
   * it is on `WorkOrder` (older responses, and existing list fixtures). Read it
   * as `?? false`.
   */
  sequential_operations?: boolean;
  /** Unit # this work order builds — null on the work orders that do not track one. */
  unit_number?: string | null;
  part_number?: string | null;
  part_name?: string | null;
  part_type?: string | null;
  /** Distinct assemblies / units this job's live nests are cutting for. */
  nest_units?: NestUnit[];
  status: WorkOrderStatus;
  priority: number;
  quantity_ordered: number;
  quantity_complete: number;
  operation_count?: number;
  operations_complete?: number;
  operation_progress_percent?: number;
  due_date?: string;
  customer_name?: string;
  current_operation?: string;
  customer_po?: string | null;
  po_line_item?: string | null;
  /**
   * Soft-delete provenance — populated ONLY by the deleted view
   * (`GET /work-orders/?deleted_only=true`), `undefined` on every live row.
   *
   * That tri-state is the contract, not an accident of the serializer: a client
   * reading "non-null `is_deleted` means this row came from the restore view" would
   * otherwise offer a Restore control on a live work order. The backend hand-builds
   * these three so a live row answers `null` rather than `false`. Do not fill them in
   * on a fixture for a live row.
   */
  is_deleted?: boolean | null;
  /** UTC ISO-8601 (`Z`). Render through `formatCentralDateTime`. */
  deleted_at?: string | null;
  /** Name of the actor who deleted it; null when that user row is gone. */
  deleted_by_name?: string | null;
}

// --- Material ties (work-order material allocations) ------------------------
// The OPTIONAL tie between a work order (or one of its operations) and stock
// material. Mirrors backend/app/schemas/work_order_material.py exactly.
//
// Consumption fires when an OPERATION completes (that operation's ties, and only
// those) — corrected here in PR 2.5; this block previously said "at WORK-ORDER
// completion", which under-stated it once the per-operation seam landed. It is
// still NOT per run: reporting 3 of 6 runs on a nest that is still open deducts
// nothing. `utils/materialTie.ts` is the single home for the client-side
// arithmetic and the copy — anchor every string on THIS OPERATION completing.

/** How the tie was created. Mirrors backend `AllocationSource`. */
export type MaterialAllocationSource = 'nest' | 'bom' | 'manual';

/**
 * Lifecycle of a tie — this IS the tombstone (rows are never physically
 * deleted, so the ledger's `allocation_id` back-reference always resolves).
 *
 * `closed` is RESERVED and never written by any code: a fully consumed tie
 * stays `open`. Derive "fully consumed" from `qty_consumed >= qty_planned`,
 * never from status. Readers that want the LIVE ties must filter `'open'`
 * explicitly.
 */
export type MaterialAllocationStatus = 'open' | 'closed' | 'cancelled';

/** One material tie on a work order (GET/POST/PATCH/DELETE responses). */
export interface MaterialAllocation {
  id: number;
  work_order_id: number;
  /**
   * Set => the tie is OPERATION-scoped and depletes per completed run (the
   * laser-nest case). `null` => work-order-scoped, one-shot at completion.
   */
  work_order_operation_id: number | null;
  operation_number: string | null;
  /**
   * The operation this tie pointed at before a nest re-import superseded it and
   * cleared the link. `null` for every tie that was never detached — without it
   * a detached tie is indistinguishable from one that was always
   * work-order-scoped (both read `work_order_operation_id: null`). Reporting
   * only; the audit chain remains the record of record.
   */
  detached_from_operation_id: number | null;
  /** The MATERIAL part consumed — never the part being produced. */
  part_id: number;
  part_number: string | null;
  part_name: string | null;
  /**
   * The tied part's catalog type, so a reader can tell a legitimate stock tie
   * from one pointing at a part the shop PRODUCES (`manufactured`/`assembly`).
   * Without it the client cannot distinguish the two — `part_number` and
   * `part_name` look identical either way — and a bad tie leaks straight back
   * into the pickers that are supposed to exclude it.
   *
   * NULLABLE, and absent entirely from an older server. A null is NOT evidence
   * of a production part: treat it as unknown and degrade to the pre-feature
   * behavior (see `utils/catalogGroups.ts` → `isProductionPartType`).
   */
  part_type?: PartType | null;

  source: MaterialAllocationSource;
  status: MaterialAllocationStatus;

  /** Material per completed run. Operation-scoped ties only; `null` otherwise. */
  qty_per_run: number | null;
  qty_planned: number;
  /** Snapshot of the part's UoM at tie time. Nothing converts units. */
  unit_of_measure: string;
  /**
   * CACHE, not a compliance figure. The authoritative consumed total is the sum
   * of `inventory_transactions` carrying this allocation's `allocation_id`.
   * Label it as such wherever it is shown.
   */
  qty_consumed: number;

  /** Consume from THIS lot. `null` => FIFO picks the lot at consume time. */
  pinned_inventory_item_id: number | null;
  pinned_lot_number: string | null;

  notes: string | null;
  created_by: number | null;
  /** UTC ISO (`Z`) — render via centralTime, never `new Date().toLocaleString()`. */
  created_at: string;
  updated_at: string;
}

/**
 * POST body. `part_id`, `work_order_operation_id` and `source` are fixed at
 * creation — changing what a tie points at after consumption posted would
 * rewrite genealogy, so untie and re-tie instead.
 */
export interface MaterialAllocationCreatePayload {
  /** The MATERIAL part consumed — never the part being produced. */
  part_id: number;
  /**
   * Set => OPERATION-scoped (per-run). Omit for a work-order-scoped, one-shot
   * tie.
   */
  work_order_operation_id?: number | null;
  /** Defaults to `'manual'` server-side. */
  source?: MaterialAllocationSource;
  /**
   * Operation-scoped ties ONLY (defaults to 1.0 when omitted). Sending it
   * without `work_order_operation_id` is a 422 — there are no runs to scale by.
   */
  qty_per_run?: number | null;
  /** Total material planned for this tie. Must be > 0. */
  qty_planned: number;
  /** Omit to leave the tie UNPINNED (FIFO at consume time). A held lot is 422. */
  pinned_inventory_item_id?: number | null;
  notes?: string | null;
}

/**
 * PATCH body — an OPEN tie only (409 otherwise). Omitted fields are untouched.
 *
 * `clear_pinned_inventory_item` is required-with-default on the backend: send
 * `true` to drop the pin and fall back to FIFO. Sending it together with a
 * `pinned_inventory_item_id` is a 422 (they ask for opposite things), as is
 * lowering `qty_planned` below `qty_consumed`.
 */
export interface MaterialAllocationUpdatePayload {
  qty_per_run?: number | null;
  qty_planned?: number | null;
  pinned_inventory_item_id?: number | null;
  clear_pinned_inventory_item?: boolean;
  notes?: string | null;
}

// --- Material RETURN (PR 3) --------------------------------------------------
// Consumption NEVER auto-reverses (invariant 6b): a negative delta is a no-op,
// so every "reverse consumption first" refusal needs an ACTOR to perform it,
// with a reason, on the record. That verb is the RETURN below. It appends a
// signed compensating `RETURN` inventory transaction per credited lot — it never
// mutates the historical ISSUE rows — mirroring the receiving correct/void
// pattern.
//
// What it does NOT unlock: nest package re-import stays refused after a full
// return. The original ISSUE rows and the new RETURN rows both still reference
// the operation a rebuild would delete, so the ledger — not the `qty_consumed`
// cache — is what the re-import guard reads. The remedy for a job whose nests
// must change is still a NEW work order.

/**
 * Which of the two named intents the actor is performing. There is deliberately
 * nothing in between: a return that would leave `qty_consumed` below the tie's
 * LIVE target with the tie still open is refused **422**, because the sum-delta
 * engine would simply re-consume it on the next completion — or on a
 * reconcile-on-read GET, which re-runs FIFO and can credit a DIFFERENT lot than
 * the material came from, fabricating heat/cert linkage in an as-built record.
 *
 * - `correct_over_consumption` — BOUNDED by `qty_consumed - target`, where
 *   `target` is recomputed live from operation state at return time (never from
 *   `qty_planned`). The tie stays OPEN and live. Afterwards `qty_consumed >=
 *   target`, so the engine's delta stays `<= 0` and it no-ops forever, on every
 *   path including GETs. This is exactly the negative delta the engine already
 *   computes and refuses to execute — now performed by a human, with a reason.
 * - `return_and_untie` — UNBOUNDED (return everything consumed) and sets the
 *   tie `status = 'cancelled'` in the SAME transaction, so the engine can never
 *   re-draw it.
 *
 * The 422 detail names which intent the caller wants; render it verbatim.
 */
export type MaterialReturnIntent = 'correct_over_consumption' | 'return_and_untie';

/**
 * POST body for the return.
 *
 * `reason` is REQUIRED and non-blank — validated at the Pydantic boundary
 * exactly like `ReceiptCorrection.reason` (min_length 1, max 500, plus a
 * strip-and-reject-whitespace validator), so a blank one comes back **422**
 * from FastAPI's own validation rather than a hand-rolled 400. It lands in the
 * ledger `notes` AND the audit `description` AND `extra_data.reason`.
 */
export interface MaterialReturnRequest {
  /** Total material to credit back, in the tie's `unit_of_measure`. Must be > 0. */
  quantity: number;
  intent: MaterialReturnIntent;
  /** Required, non-blank, <= 500 chars. Whitespace-only is a 422. */
  reason: string;
}

/**
 * One lot credited by a return.
 *
 * Mirrors the server's `MaterialReturnLot` (`schemas/work_order_material.py`)
 * FIELD FOR FIELD. It is deliberately NOT shared with `MaterialConsumptionLine`
 * below: the pre-confirm read answers "what has this lot issued and given back"
 * (`issued`/`returned`/`net`) while this answers "what did THIS return credit"
 * (`quantity`/`unit_cost`/the two transaction ids). Collapsing them would make
 * one of the two silently wrong.
 *
 * Material is ALWAYS returned to its SOURCE lots: the server walks the tie's own
 * ISSUE rows NEWEST-FIRST and credits each lot back, capped per lot at
 * issued-minus-already-returned. A single consumption can spill across several
 * FIFO lots, so one logical return is N of these rows. Crediting any other lot
 * would invent heat/cert linkage (AS9100D 8.5.2), which is why there is no
 * "return to a lot of your choosing" option.
 */
export interface MaterialReturnLotLine {
  inventory_item_id: number;
  /** The lot the material goes back to. `null` for a lot-less stock row. */
  lot_number: string | null;
  /** Quantity credited to THIS lot (positive). */
  quantity: number;
  /**
   * Copied from the ISSUE ROW being compensated, NOT the lot's current
   * `unit_cost` — a revaluation between consume and return would otherwise leave
   * residual (or negative) material cost on the job.
   */
  unit_cost: number;
  /** The appended `RETURN` inventory transaction this line created. */
  transaction_id: number;
  /** The ISSUE row it compensates. Historical rows are never mutated. */
  compensated_transaction_id: number;
}

/**
 * 200 response from the return — the server's `MaterialReturnResponse`, field
 * for field.
 *
 * This interface previously declared `lines` and an `allocation` object, neither
 * of which the server has ever sent. Because the only consumer read
 * `result.lines`, the per-lot count silently degraded to zero and the
 * confirmation toast dropped the "…to 2 lots" disclosure with no error anywhere.
 * Keep this shape pinned to the schema; `MaterialTiesPanel.test.tsx` fixtures
 * are built from the real response for exactly that reason.
 */
export interface MaterialReturnResult {
  allocation_id: number;
  work_order_id: number;
  part_id: number;
  part_number: string | null;
  intent: MaterialReturnIntent;
  /** The tie's unit of measure, echoed so a toast need not look it up. */
  unit_of_measure: string;
  /** Total credited back across every lot — the sum of `returned_lots[].quantity`. */
  quantity_returned: number;
  /** The tie's `qty_consumed` BEFORE this return. */
  qty_consumed_before: number;
  /**
   * The tie's `qty_consumed` AFTER the return. Still a CACHE: the authoritative
   * total is the sum of `inventory_transactions` carrying this `allocation_id`.
   */
  qty_consumed: number;
  /**
   * The tie's status AFTER the return: `'open'` for `correct_over_consumption`,
   * `'cancelled'` for `return_and_untie`.
   */
  status: MaterialAllocationStatus;
  /** Per-lot breakdown of what was actually credited, newest source lot first. */
  returned_lots: MaterialReturnLotLine[];
}

/**
 * One lot's consumption ledger for a tie — the pre-confirm read that answers
 * "where will this material land?" BEFORE anything moves.
 *
 * Rows are the tie's `inventory_transactions` grouped per lot. `net` is what is
 * still out on the job for that lot, and therefore the per-lot CAP on any
 * further return; the array is ordered newest source lot first, which is the
 * order the return itself credits in.
 */
export interface MaterialConsumptionLine {
  inventory_item_id: number;
  lot_number: string | null;
  /** Total ISSUEd from this lot against the tie (positive). */
  issued: number;
  /** Total already RETURNed to this lot against the tie (positive). */
  returned: number;
  /** `issued - returned` — still consumed, and the cap on a further return. */
  net: number;
}

// --- BOM/routing backflush: dry-run preview + opt-in readiness (PR 4.5) ------
//
// A SECOND, independent consumption path from the ties above. A tie is the
// explicit "this job eats that stock" link a planner draws; backflush is the
// automatic one, driven off the finished part's BOM and routing and gated on
// `Part.backflush_components`. Both legs post to the same ledger and both
// surface here, which is why the preview's lines carry `source` and
// `requires_opt_in` rather than assuming one origin.
//
// Both shapes below back PURE READS — `GET /work-orders/{id}/backflush-preview`
// and `GET /parts/{id}/backflush-readiness`. They write nothing: no ledger row,
// no audit row, no event. Polling them is free and records no reason.

/**
 * One thing the demand resolver could not answer cleanly about a BOM/routing.
 *
 * `severity` is what matters:
 *  - `blocking` — the resolved demand is wrong or absent. These are exactly the
 *    sentences the server joins into its 409 when a flip is refused, so they
 *    read as complete sentences on their own.
 *  - `advisory` — usable, but worth a human's attention, OR work-order-scoped
 *    and therefore not gateable at part opt-in at all.
 *
 * `code` is the stable machine key; `detail` is the operator-facing sentence.
 * Render `detail` — never a prettified `code` — so the UI cannot drift from the
 * refusal the server would actually produce.
 */
export interface BackflushDiagnostic {
  code: string;
  severity: 'blocking' | 'advisory' | string;
  detail: string;
  bom_item_id: number | null;
  component_part_id: number | null;
  component_part_number: string | null;
  operation_id: number | null;
}

/**
 * One ISSUE row a completion would post, in the order the draw walks them.
 *
 * `is_shortfall` marks the row for the part of the demand no permitted lot could
 * cover: the writer posts it as a SEPARATE issue against the last lot it drew
 * (or the first candidate lot if it drew nothing), driving that lot negative and
 * putting its lot number on the as-built record. A line can therefore list the
 * same `inventory_item_id` twice — the covered take, then the remainder.
 */
export interface BackflushPreviewLot {
  inventory_item_id: number;
  lot_number: string | null;
  location: string | null;
  quantity: number;
  unit_cost: number;
  is_shortfall: boolean;
}

/**
 * Which rule stopped a preview line from moving material. `null` when nothing did.
 *
 * Kept as a union of the server's own vocabulary (widened with `string` so a new
 * server value degrades to "suppressed, reason shown raw" rather than a type error).
 */
export type BackflushSuppressionReason =
  | 'converged'
  | 'already_issued'
  | 'ledger_consumed'
  | 'open_operation_tie'
  /** A blocking diagnostic stands, so the completion refuses this component and
   *  records a `BACKFLUSH_DEMAND_REFUSED` audit row instead of issuing it. */
  | 'blocking_diagnostic'
  | string;

/**
 * One component's whole decision: target, what already posted, and the lots it hits.
 *
 * `delta_quantity` (`required_quantity - already_issued`) is what would actually
 * post now. The leg reconciles to target and NEVER auto-reverses, so a
 * non-positive delta is a no-op rather than a credit — which is why a suppressed
 * line is normal rather than an error.
 *
 * `requires_opt_in` is true on BOM/routing lines (they move only once the part's
 * `backflush_components` is on) and false on work-order-scoped tie lines, where
 * the tie itself IS the opt-in and consumes regardless.
 */
export interface BackflushPreviewLine {
  component_part_id: number;
  component_part_number: string | null;
  component_part_name: string | null;
  unit_of_measure: string | null;
  /** `'bom_routing'` (needs the flag) or `'work_order_tie'` (its own opt-in). */
  source: 'bom_routing' | 'work_order_tie' | string;
  requires_opt_in: boolean;
  allocation_id: number | null;
  /** The reconcile TARGET for this component. */
  required_quantity: number;
  /** Signed ledger net already posted against it (ISSUE − RETURN). */
  already_issued: number;
  /** What would post now. `0` when suppressed. */
  delta_quantity: number;
  suppressed: boolean;
  suppression_reason: BackflushSuppressionReason | null;
  available_quantity: number;
  shortfall: number;
  would_go_negative: boolean;
  /**
   * Stock that IS on hand but segregated (hold / quarantine / rejected /
   * inactive) and therefore skipped. The difference between a purchasing signal
   * and an MRB signal. Always 0 on a PINNED line — there, the pin is why nothing
   * else was drawn.
   */
  held_quantity_skipped: number;
  held_lot_numbers: string[];
  pinned_inventory_item_id: number | null;
  pinned_lot_number: string | null;
  /**
   * The PINNED lot went on hold / quarantine / rejected / inactive after it was
   * pinned, and the completion will consume it anyway (recording
   * `HELD_MATERIAL_CONSUMED`). That draw is not short, so the `held_*` fields
   * above stay empty — this is the only warning for it.
   */
  pinned_lot_is_held: boolean;
  /**
   * No stock row for this part exists at all, so rather than driving a lot
   * negative the completion mints a lot-less placeholder row and posts against
   * it. Mutually exclusive with a trailing `is_shortfall` lot.
   */
  shortfall_creates_placeholder: boolean;
  lots: BackflushPreviewLot[];
}

/**
 * A dry run of one work order's component consumption. Nothing was written.
 *
 * `backflush_components` is the FINISHED part's current flag. BOM/routing lines
 * are reported whether or not it is set — the operator reading this is deciding
 * whether to set it — so read it together with each line's `requires_opt_in`.
 *
 * `basis` is `quantity_complete + operation scrap`. A work order that has
 * produced nothing has a basis of 0 and therefore no BOM lines at all; that is
 * the resolver's real behaviour, not a preview artefact.
 */
export interface BackflushPreviewResponse {
  work_order_id: number;
  work_order_number: string | null;
  part_id: number | null;
  part_number: string | null;
  backflush_components: boolean;
  basis: number;
  lines: BackflushPreviewLine[];
  blockers: BackflushDiagnostic[];
  advisories: BackflushDiagnostic[];
}

/**
 * Whether a part may opt into automatic backflush, and what refuses it if not.
 *
 * `eligible === (blockers.length === 0)`. It is **not authorisation and not
 * durable**: every input it reads (BOM lines, `is_alternate`/`is_optional`/
 * `item_type`/`quantity`, the routing's `component_part_id`) is mutable
 * afterwards by other people, so the identical check re-runs server-side on the
 * write that sets the flag. Never treat a stale `eligible: true` as permission —
 * make the call and render what comes back.
 *
 * Only the BOM half is answerable at part scope; routing conditions need a work
 * order and appear on the backflush preview instead.
 */
export interface PartBackflushReadiness {
  part_id: number;
  part_number: string | null;
  /** The part's CURRENT flag, so state and eligibility render together. */
  backflush_components: boolean;
  eligible: boolean;
  blockers: BackflushDiagnostic[];
  advisories: BackflushDiagnostic[];
}

/**
 * One BOM line whose STATED unit of measure contradicts its component part's.
 *
 * This is the shape behind the `unit_of_measure_mismatch` BLOCKING diagnostic:
 * nothing in the platform converts units, so a line stating `each` against a
 * part stocked in `sheets` would issue the wrong quantity of the right
 * material. Until every such line is corrected, `Part.backflush_components`
 * cannot be armed on the assembly.
 *
 * `line_unit_of_measure` / `component_unit_of_measure` are the NORMALISED
 * labels the server's comparison actually used, not the raw column text — what
 * the row shows is what the gate compared. In particular `ea` does not satisfy
 * `each`: that is a stored value a human should normalise, not a synonym the
 * report should paper over.
 */
export interface BOMLineUomMismatch {
  bom_id: number;
  bom_revision: string | null;
  bom_status: string | null;
  bom_is_active: boolean;
  /** The ASSEMBLY the BOM belongs to (the part someone is trying to arm). */
  part_id: number;
  part_number: string;
  bom_item_id: number;
  item_number: number | null;
  component_part_id: number;
  component_part_number: string;
  component_part_name: string | null;
  /**
   * Disclosed, not filtered. The readiness explosion resolves soft-deleted
   * components of this company on purpose (they raise their own blocking
   * diagnostic), so hiding them here would hide a row that still blocks.
   */
  component_is_deleted: boolean;
  /** What the BOM LINE says. */
  line_unit_of_measure: string;
  /** What the component part is actually STOCKED in. */
  component_unit_of_measure: string;
  /**
   * Whether the backflush would ever issue THIS LINE — false on alternate /
   * optional / reference lines, which raise no diagnostic and refuse nothing.
   *
   * **It answers the LINE, not the tree.** A line inside a `make`
   * sub-assembly reports `true` here and still refuses nothing when the parent
   * assembly is armed. The authoritative per-part answer is `blockers` on
   * `PartBackflushReadiness` (`GET /parts/{id}/backflush-readiness`).
   */
  blocks_backflush: boolean;
}

/**
 * The pre-arming remediation worklist for `Part.backflush_components`.
 *
 * `truncated` is load-bearing: the scan has a candidate ceiling, and when it is
 * hit `total` is a **FLOOR, not a count**. A UI that renders it as a plain
 * total lies about how much work is left — say so on screen and tell the user
 * to narrow the filters.
 */
export interface BOMUomMismatchReport {
  /** Every disagreeing line found under the requested filters — a FLOOR when `truncated`. */
  total: number;
  /** How many rows this page actually carries. */
  returned: number;
  truncated: boolean;
  items: BOMLineUomMismatch[];
}

/** Query params accepted by `GET /bom/uom-mismatches`. */
export interface BOMUomMismatchParams {
  /**
   * Lines on this assembly part's OWN BOM only. It does NOT follow nested
   * sub-assembly BOMs, which a readiness check for that part does reach — so
   * the UNFILTERED report is the authoritative pre-arming worklist and this is
   * for working one assembly at a time.
   */
  part_id?: number;
  bom_id?: number;
  component_part_id?: number;
  /** Default true server-side — the BOMs a backflush actually reads. */
  active_only?: boolean;
  skip?: number;
  /** Server default 100, max 500. */
  limit?: number;
}

export type TimeEntryType = 'setup' | 'run' | 'rework' | 'inspection' | 'downtime' | 'break';

export interface DashboardData {
  summary: {
    active_work_orders: number;
    due_today: number;
    overdue: number;
    signed_in_users: number;
    checked_in_users: number;
    idle_signed_in_users: number;
    completed_today?: number;
  };
  work_centers: WorkCenterStatus[];
  signed_in_users: SignedInUserStatus[];
  active_assignments: ActiveAssignment[];
  recent_completions: {
    work_order_number?: string;
    operation_name?: string;
    work_center_name?: string;
    operator_name?: string;
    completed_at?: string;
    quantity_complete: number;
  }[];
}

export interface WorkCenterStatus {
  id: number;
  code: string;
  name: string;
  type: WorkCenterType;
  status: string;
  active_operations: number;
  queued_operations: number;
  active_people_count: number;
  active_people: {
    user_id: number;
    name: string;
    employee_id: string;
    work_order_number: string;
    operation_name: string;
    clock_in: string;
  }[];
}

export interface SignedInUserStatus {
  id: number;
  employee_id: string;
  name: string;
  role: UserRole;
  department?: string;
  connected_since?: string;
  has_active_job: boolean;
  active_job_count: number;
  active_work_centers: string[];
  active_work_orders: string[];
}

export interface ActiveAssignment {
  time_entry_id: number;
  /**
   * The time entry's optimistic-lock version, for the Live Shop Activity "Close clock"
   * action (POST /shop-floor/time-entries/{id}/set-clock-out). Optional for deploy skew:
   * an older API omits it, and the action is then not offered.
   */
  time_entry_version?: number;
  clock_in: string;
  entry_type: TimeEntryType;
  user: {
    id: number;
    employee_id: string;
    name: string;
    /** Short display form ("First L.") supplied by the backend; fall back to deriving from `name`. */
    display_name?: string | null;
    role: UserRole;
    department?: string;
  };
  work_order: {
    id: number;
    work_order_number: string;
    status: WorkOrderStatus;
    part_number?: string;
    part_name?: string;
    customer_name?: string;
    priority?: number;
    due_date?: string;
    quantity_ordered?: number;
    quantity_complete?: number;
  };
  /**
   * The operation this entry is clocked into. The object is ALWAYS present, but
   * EVERY field in it is `null` TOGETHER when the time entry carries no operation
   * (indirect / setup labor) — the backend writes each one as
   * `entry.operation.X if entry.operation else None`. `id` is the field to test:
   * it is what tells an operation-scoped row from a work-order-scoped one, and
   * both halves of a progress fraction must follow that same test or they end up
   * on different scopes. Typed nullable so that test is meaningful rather than a
   * check TypeScript believes can never fail.
   */
  operation: {
    id: number | null;
    operation_number?: string | null;
    name: string | null;
    status: OperationStatus | null;
    sequence?: number | null;
    /** Nest identity for the dashboard; full details and PDF are fetched on demand. */
    laser_nest?: Pick<LaserNestInfo, 'id' | 'nest_name' | 'cnc_number' | 'cnc_file_name' | 'revision'> | null;
    /**
     * THIS operation's quantity target, resolved server-side by the one rule
     * (`operation_target_quantity`): a laser nest's own `planned_runs`, a batch/pool
     * line's own piece count, else the work order's `quantity_ordered`. It is the
     * denominator any operation-scoped progress figure must use — the sibling
     * `work_order.quantity_ordered` is the WHOLE JOB and reads a running nest as
     * "0/102" instead of "0/2".
     *
     * `null` when the time entry carries no operation (indirect/setup labor).
     *
     * OPTIONAL BECAUSE THE TWO HALVES OF THIS APP DEPLOY INDEPENDENTLY — the SPA
     * ships to Vercel and the API to Railway, so a frontend build carrying this
     * field can be live against a backend that does not send it yet. That window
     * is the ONLY way it goes missing, and `operationTargetQuantity` degrades it to
     * the work-order figure (the pre-fix behavior) rather than dividing by zero.
     * It is NOT about the ETag cache: `etagCache` is an in-memory Map
     * (services/api.ts:187) that starts empty on every page load, so a bundle that
     * reads this field can never find a payload older than itself in it. Said
     * explicitly because "the cache can't hold a stale shape" is a true statement
     * that makes the fallback look like dead code — delete it and the next
     * frontend-ahead-of-backend deploy renders 0/102 again with every test passing.
     */
    quantity_ordered?: number | null;
    /**
     * Raw target input, so the shared client mirror of the same rule can resolve it.
     * Also plain payload parity with the three sibling operation payloads
     * (`_kiosk_job_row`, `/my-active-job`, the operation detail), which all ship it.
     */
    component_quantity?: number | null;
    quantity_complete?: number | null;
    quantity_scrapped?: number | null;
  };
  work_center: {
    id: number;
    code?: string;
    name: string;
    status?: string;
    type?: WorkCenterType;
  };
}

export interface QueueItem {
  operation_id: number;
  work_order_id: number;
  work_order_number: string;
  /** Unit # this work order builds — absent on work orders that do not track one. */
  unit_number?: string | null;
  part_number?: string;
  part_name?: string;
  operation_number?: string;
  operation_name: string;
  status: OperationStatus;
  quantity_ordered: number;
  quantity_complete: number;
  priority: number;
  due_date?: string;
  setup_time_hours: number;
  run_time_hours: number;
  /**
   * Manager-dictated run order (Dispatch Board), 1..N per work center.
   * `null`/absent = unranked; the server already sorts ranked work first, so
   * the kiosks render server order and only DISPLAY this rank.
   */
  run_order?: number | null;
  /**
   * The WORK ORDER's status (`draft`, `released`, `in_progress`, `on_hold`, …).
   * Rides every queue and held row so a floor screen can say WHY a job cannot be
   * started without a second request. Optional: an SPA bundle can be live
   * against a backend that predates the field.
   */
  work_order_status?: string | null;
  /**
   * The server's verbatim refusal text when the WORK ORDER blocks every start —
   * not released yet (draft), held by a supervisor (on hold), or terminal. Render
   * it as-is; `utils/startBlock.ts` only picks the short button label.
   *
   * `null`/absent means "no work-order refusal", NEVER "startable": the
   * operation's own status, predecessors, the work center and open entries are
   * still decided by the server at the moment of the action.
   */
  start_blocked_reason?: string | null;
  clock_in_blockers?: string[] | null;
  complete_blockers?: string[] | null;
  gauge_blocked_reason?: string | null;
  steps_incomplete_reason?: string | null;
  has_qualification_exception?: boolean;
  qualification_exceptions?: Array<{ code?: string; message?: string; severity?: string }> | null;
}

/**
 * One ON_HOLD row of `GET /shop-floor/work-center-queue/{id}` — the `held` list.
 *
 * Identical to a `QueueItem` (the server builds both from ONE row builder, so a
 * held operation's identity IS a queued one's) plus the two keys that only ever
 * ride a held row: `startable: false` and the `hold` block explaining it.
 *
 * **The LIST BOUNDARY is the safety property, not `startable`.** `held` arrives
 * beside `queue`, never inside it, so no client iterating `queue` can render a
 * held operation as startable by accident — which is why this is a separate type
 * rather than optional fields bolted onto `QueueItem`. Never merge the two
 * lists. See `components/kiosk/heldOperations.ts`, rule 1.
 */
export interface HeldQueueItem extends QueueItem {
  /**
   * Stated by the server on held rows, with no `true` twin on queue rows on
   * purpose: whether a QUEUED operation may actually start is decided by the
   * server gates at the moment of the action, so a poll asserting
   * `startable: true` would make a claim this read cannot honor.
   *
   * The same holds for `start_blocked_reason` (inherited from `QueueItem`): a
   * held row carries it too, and a null reason means "no work-order refusal",
   * never "startable". A WORK-ORDER hold does not move rows onto this list — a
   * READY operation of an on-hold work order stays on `queue` with the reason
   * set; only an OPERATION-level hold lands here.
   */
  startable?: false;
  /**
   * WHY it is held, WHO placed it and WHEN. Every field inside is nullable and
   * `hold.blocker` is null for a BARE hold — exactly the accidental case. Read
   * the reason from `hold.blocker` and the attribution from `held_by_name` /
   * `held_at`; they are INDEPENDENT, never gate one on the other.
   */
  hold?: OperationHold | null;
}

/**
 * `GET /shop-floor/work-center-queue/{id}` as the DESK screens read it. The
 * kiosk twin, which carries the station-only extras (roster, step counts, job
 * guidance, scrap reason codes), is `KioskWorkCenterQueueResponse` in
 * `components/kiosk/kioskConstants.ts`.
 *
 * Every field but `queue` is optional so a frontend build can run against a
 * backend that predates it — the SPA and the API deploy independently.
 */
export interface WorkCenterQueueResponse {
  queue: QueueItem[];
  /** ON_HOLD operations at this work center, on their OWN list. Most-recently-held first. */
  held?: HeldQueueItem[];
  /** True when the server's cap (`MAX_HELD_OPERATIONS`) dropped older holds — say so. */
  held_truncated?: boolean;
  /** UTC ISO server clock at response time. */
  server_time?: string;
  /**
   * Dispatch v2: this work center's newest dispatch notice from the last 12
   * hours, or null. Optional so a pre-v2 backend payload still typechecks.
   */
  dispatch_notice?: DispatchNotice | null;
  qualification_alerts?: Array<{
    operation_id: number;
    work_order_number?: string | null;
    operation_number?: string | null;
    operation_name?: string | null;
    qualification_exceptions?: Array<{ code?: string; message?: string; severity?: string }>;
  }>;
}

/**
 * Laser-nest details carried on a Dispatch Board row.
 *
 * Deliberately mirrors the kiosk queue's `laser_nest` block (shape + naming) so
 * the two payloads stay recognisably the same thing; the board only needs the
 * sequencing-relevant subset, so this is NOT `LaserNestInfo` (no id, file, or
 * document fields). Every field is optional — a non-laser operation has
 * `laser_nest: null` rather than an empty object.
 */
export interface DispatchNestInfo {
  cnc_number?: string | null;
  material?: string | null;
  thickness?: string | null;
  sheet_size?: string | null;
  planned_runs?: number | null;
  completed_runs?: number | null;
  remaining_runs?: number | null;
  /** The nest's revision label ("A" until replaced). Absent from an older server = "A". */
  revision?: string | null;
}

/**
 * The material tie carried on a Dispatch Board row.
 *
 * OPERATION-SCOPED ties only. A work-order-scoped tie would fan out across every
 * card of that work order and read as N separate ties, so the board never shows
 * one. `null`/absent for an untied operation — render nothing at all, no
 * placeholder and no "not tied" nag.
 *
 * `qty_remaining`, `on_hand` and `short_by` are SERVER-DERIVED (the board is a
 * read path and must not recompute stock client-side). `short_by` is 0 when
 * stock covers the remainder; > 0 is the shortage chip — advisory only, a
 * shortage never blocks production.
 */
export interface DispatchMaterialTie {
  allocation_id: number;
  part_id: number;
  part_number: string | null;
  /** Snapshot of the part's UoM at tie time. Nothing converts units. */
  unit_of_measure: string;
  /** Material per completed run; `null` on a tie that never set one (=> 1.0). */
  qty_per_run: number | null;
  qty_planned: number;
  /** CACHE — the ledger (`inventory_transactions.allocation_id`) is authoritative. */
  qty_consumed: number;
  /** `qty_planned - qty_consumed`, floored at 0 server-side. */
  qty_remaining: number;
  /** On-hand stock of the tied part, company-scoped. */
  on_hand: number;
  /** `max(0, qty_remaining - on_hand)`. 0 = covered. */
  short_by: number;
  /**
   * How many open ties the operation carries. The card renders ONE chip, so
   * without this a second tied part is invisible on the board. Optional: a
   * pre-feature cached payload has no value, which reads as a single tie.
   */
  tie_count?: number;
  /**
   * True when ANY of the operation's ties is short — not only the one this chip
   * names. Chip tone and the column's "N short" rollup read this, so a shortage
   * on a tie the card had no room to draw still surfaces.
   */
  any_short?: boolean;
  pinned_inventory_item_id: number | null;
  pinned_lot_number: string | null;
}

/**
 * One queued operation on the Dispatch Board (GET /shop-floor/dispatch-board).
 *
 * Rows arrive server-sorted: ranked work first by `run_order`, then unranked by
 * priority -> due date -> sequence. `version` is the operation's optimistic-lock
 * version, required by the cross-machine move (PUT /work-orders/operations/{id}).
 */
export interface DispatchBoardRow {
  operation_id: number;
  run_order: number | null;
  version: number;
  work_order_id: number;
  work_order_number: string;
  /** Unit # this work order builds — null/absent on work orders that do not track one. */
  unit_number?: string | null;
  operation_number: string | number | null;
  operation_name: string | null;
  part_number: string | null;
  part_name: string | null;
  /**
   * The COMPONENT this operation builds, when it is not the work order's own part.
   *
   * On a BOM-exploded assembly, `part_number` above is the ASSEMBLY's — not what
   * gets made at this station. The component's number also appears inside
   * `operation_name` as a baked-in prefix, but that is a SNAPSHOT from when the
   * work order was raised; a renumber deliberately does not rewrite released
   * operation names, so the prefix can go stale while this stays live.
   *
   * Optional so pre-feature payloads still typecheck; null on the ordinary case.
   */
  component_part_number?: string | null;
  component_part_name?: string | null;
  status: string;
  priority: number | null;
  /** Date-only ISO string (YYYY-MM-DD) — format via centralTime, never `new Date()`. */
  due_date: string | null;
  quantity_ordered: number;
  quantity_complete: number;
  setup_time_hours: number | null;
  run_time_hours: number | null;
  /**
   * Laser-nest details for a nest operation; `null`/absent for every other
   * operation. This is what a planner sequences nests by (material + thickness
   * drive sheet swaps, assist-gas and nozzle/lens changes).
   */
  laser_nest?: DispatchNestInfo | null;
  /**
   * Operation-scoped material tie for this operation; `null`/absent when the
   * operation is untied (the byte-identical pre-feature case — render nothing).
   * Optional so pre-feature payloads and existing fixtures still typecheck.
   */
  material_tie?: DispatchMaterialTie | null;
  /**
   * Dispatch v2: the parent work order's gap-free position in the shop-wide
   * PLAN (1..N over live planned work orders), or null when the work order is
   * not in the plan — AND null when the work order is ON_HOLD (a held work order
   * sinks out of its plan block at every machine, so its row must not claim a
   * position it is not sorted by). The machine view draws its work-order bands
   * from this. Optional: absent on a pre-v2 payload and on existing fixtures.
   */
  dispatch_position?: number | null;
  /** Dispatch v2: routing step within the work order (10 before 20). */
  sequence?: number | null;
  /** Dispatch v2: the parent work order's status (`released`, `on_hold`, ...). */
  work_order_status?: WorkOrderStatus | null;
  /**
   * Someone holds an open time entry on this operation right now — the ONE machine-move
   * rule: the server refuses a move while this is true and allows it otherwise, so a
   * partly run (in_progress) operation nobody is clocked into can move. Optional for old
   * payloads/fixtures; absent reads as `false` (the server's 409 still backs it).
   */
  clocked_in?: boolean;
}

/** One work center column on the Dispatch Board. */
export interface DispatchBoardColumn {
  id: number;
  name: string;
  code: string;
  work_center_type: WorkCenterType;
  /** Machine status (`available`, `in_use`, `maintenance`, `offline`). Always sent; optional for old fixtures. */
  current_status?: string | null;
  /** false = deactivated WC that still has queued work; read-only on the board. */
  is_active: boolean;
  queue: DispatchBoardRow[];
  /**
   * Dispatch v2: Σ (setup_time_hours + run_time_hours) over `queue` — PLANNED
   * (not remaining) hours waiting at this machine. A load cue, not capacity.
   */
  queued_hours?: number;
}

export interface DispatchBoardResponse {
  work_centers: DispatchBoardColumn[];
  /** UTC ISO (`Z`) time the board was built. Always sent; optional for old fixtures. */
  generated_at?: string;
}

/**
 * PUT /shop-floor/work-centers/{id}/run-order returns the refreshed queue for
 * that work center. Accepts the bare row array or a wrapped column/queue object
 * so the client survives either envelope; `extractDispatchQueue` normalizes it.
 */
export type RunOrderUpdateResponse = DispatchBoardRow[] | { queue: DispatchBoardRow[] } | DispatchBoardColumn;

/**
 * Body of PUT /shop-floor/work-centers/{id}/run-order (the machine-column
 * rewrite). `operation_ids` is the FULL desired column order, rank 1 first.
 *
 * Dispatch v2 adds the optional compare-and-swap guard `expected_operation_ids`:
 * the column's queued operation ids exactly as the client last rendered them,
 * top to bottom. Omit it for the pre-v2 last-writer-wins behavior. Either way the
 * server now refuses 409 an order that puts a later-planned (or unplanned) work
 * order's operation ahead of an earlier-planned one.
 */
export interface RunOrderUpdateRequest {
  operation_ids: number[];
  expected_operation_ids?: number[] | null;
}

// ---------------------------------------------------------------------------
// Dispatch Board v2 — the work-order-first PLAN (migration 114).
//
// One shop-wide order of work orders (`dispatch_position`) that every machine
// queue follows; inside a planned work order the planner orders that work
// order's operations. ADVISORY everywhere: it orders and labels work, it never
// decides what may start. Server schemas: backend/app/schemas/dispatch.py.
// ---------------------------------------------------------------------------

/**
 * What the planner may do with a lane's operation order.
 * - `routing`: a sequenced routing — the routing IS the order; read-only (the
 *   operation-order PUT refuses 409 "This work order runs in routing sequence.").
 * - `pool`: operations at a machine are mutually startable; their order is a
 *   dispatch preference the planner may set.
 * - `laser`: a nest package — a pool with no predecessor gating at all.
 *
 * Decide from `mode` (or `is_laser`), never from `sequential_operations`: the
 * column is inert on a laser work order.
 */
export type DispatchLaneMode = 'routing' | 'pool' | 'laser';

/**
 * Why a machine's queue order changed (closed vocabulary, server
 * `DispatchChangeKind`). A machine move is `moved_out` at the old machine and
 * `moved_in` at the new one.
 */
export type DispatchChangeKind = 'work_order_order' | 'operation_order' | 'machine_order' | 'moved_in' | 'moved_out';

/** One person clocked into an operation right now (an open LABOR time entry). */
export interface DispatchCrewMember {
  user_id: number;
  /** Public-screen-safe "First L." form ("Maria L."), the same one the kiosk roster uses. */
  display_name: string | null;
}

/**
 * One operation of a work-order lane (server `DispatchLaneOperation`).
 *
 * Unlike the machine view, a lane carries EVERY live status — pending, ready,
 * in_progress, on_hold, complete — so a planner can see where the job is.
 * Operations backing a cancelled (soft-deleted) laser nest are left off.
 */
export interface DispatchLaneOp {
  operation_id: number;
  /** Optimistic-lock counter — required by the machine-move PUT (`updateOperation`). */
  version: number;
  sequence: number;
  /** Bare identifier ("10"); render with `formatOperationLabel`, never prefix by hand. */
  operation_number: string | null;
  operation_name: string;
  status: OperationStatus;
  work_center_id: number | null;
  work_center_code: string | null;
  /**
   * "RUN n" at its machine: the gap-free position in that machine's LIVE queue,
   * identical to the kiosk RUN chip and the machine view's `run_order`. Null for
   * an off-queue (pending / on_hold / complete) operation, and for a queued one
   * that is neither in a planned (non-held) work order nor manually ranked.
   */
  run_position: number | null;
  /**
   * PENDING only: a lower-sequence operation still has to finish first (the same
   * predecessor rule promotion and clock-in use). Always false on a laser lane.
   */
  blocked_by_predecessor: boolean;
  on_hold: boolean;
  /** Who is clocked in right now (open setup/run/rework/inspection entries). `[]` when nobody. */
  crew: DispatchCrewMember[];
  /**
   * Anyone holds an open time entry (ANY type, unlike `crew`): the machine-move rule. True =
   * the server refuses a move until they clock out. Optional for old payloads/fixtures.
   */
  clocked_in?: boolean;
  quantity_complete: number;
  /** The operation's piece target (component quantity for a BOM item, else the WO quantity). */
  quantity_target: number;
  setup_time_hours: number;
  run_time_hours: number;
  component_part_number: string | null;
  /** Nest details for a laser-nest operation; null for every other operation. */
  laser_nest: DispatchNestInfo | null;
  /** Open operation-scoped material tie; null when untied (render nothing) and always null on COMPLETE operations. */
  material_tie: DispatchMaterialTie | null;
}

/**
 * One live work order on the work-order-first board (server `DispatchWorkOrderLane`).
 * "Live" = not deleted and not complete / closed / cancelled — DRAFT included.
 */
export interface DispatchLane {
  work_order_id: number;
  work_order_number: string;
  /** The work order's optimistic-lock counter. The plan verbs do NOT bump it. */
  version: number;
  unit_number: string | null;
  /** Always a live status: `draft` | `released` | `in_progress` | `on_hold`. */
  status: WorkOrderStatus;
  /** `production` | `laser_cutting`. */
  work_order_type: string | null;
  /** Inert on a laser work order — read `mode` instead. */
  sequential_operations: boolean;
  is_laser: boolean;
  mode: DispatchLaneMode;
  /** Gap-free 1..N over every live planned work order; null = "Not in plan". */
  dispatch_position: number | null;
  /** 1 = highest, 10 = lowest. */
  priority: number | null;
  /** Date-only `YYYY-MM-DD` — format via centralTime, never `new Date()`. */
  due_date: string | null;
  /** Date-only `YYYY-MM-DD` ("Must Leave By"). */
  must_ship_by: string | null;
  /** The promise the shop is held to: `must_ship_by` when set, else `due_date`. Date-only. */
  promise_date: string | null;
  customer_name: string | null;
  /** Null on a part-less (standalone laser) work order. */
  part_number: string | null;
  part_name: string | null;
  quantity_ordered: number;
  quantity_complete: number;
  /** Operations shown on the lane (cancelled-nest tombstones excluded). */
  ops_total: number;
  ops_complete: number;
  /** Unresolved (open or acknowledged) blockers on this work order. */
  open_blocker_count: number;
  /** True when any operation's open material tie is short. */
  any_material_short: boolean;
  /**
   * `routing`: by (sequence, id). `pool` / `laser`: grouped by machine (work
   * center code), queued operations first in that machine's live queue order,
   * then off-queue ones by sequence. The operation-order PUT's
   * `expected_operation_ids` is the QUEUED (ready / in_progress) subset, in this order.
   */
  operations: DispatchLaneOp[];
}

/** A work center the client may label a lane operation with or move one to. */
export interface DispatchWorkCenterOption {
  id: number;
  code: string;
  name: string;
  work_center_type: WorkCenterType | null;
  /** false = deactivated; listed only because a live operation still sits there. NEVER a move target. */
  is_active: boolean;
  current_status: string | null;
}

/**
 * GET /shop-floor/dispatch-board/work-orders, and the response of
 * PUT /shop-floor/dispatch-board/work-order-order.
 *
 * `work_orders` is the plan first (`dispatch_position` 1..N, in order), then
 * every other live work order ("Not in plan") by priority, promise date (nulls
 * last) and number — so `ranked_count` is also the index where the unplanned
 * section starts.
 */
export interface DispatchWorkOrderBoardResponse {
  /** UTC ISO (`Z`). */
  generated_at: string;
  work_orders: DispatchLane[];
  ranked_count: number;
  unranked_count: number;
  /** Every active work center (code order), plus any inactive one a lane operation still sits on. */
  work_centers: DispatchWorkCenterOption[];
}

/**
 * Body of PUT /shop-floor/dispatch-board/work-order-order. Both lists are
 * REQUIRED (≤ 500 ids each; a missing key is a 422).
 */
export interface WorkOrderOrderUpdateRequest {
  /** The FULL desired plan, position 1 first. Omitted work orders leave the plan. `[]` clears it. */
  work_order_ids: number[];
  /** CAS guard: the planned work order ids exactly as last rendered (lanes with a `dispatch_position`, in order). */
  expected_work_order_ids: number[];
}

/**
 * Body of PUT /shop-floor/dispatch-board/work-orders/{id}/operation-order. Both
 * lists are REQUIRED (≤ 500 ids each).
 */
export interface OperationOrderUpdateRequest {
  /** Every READY / IN_PROGRESS operation of the work order, exactly once, in the desired order. */
  operation_ids: number[];
  /** CAS guard: the lane's ready / in_progress operation ids exactly as last rendered, in lane order. */
  expected_operation_ids: number[];
}

/**
 * The job a machine's queue said to run next, frozen when the notice was
 * written: the first READY operation of the queue (the head may be work already
 * running), else the first row. Never re-read, so a later edit cannot change
 * what a notice said.
 */
export interface DispatchNoticeNextUp {
  operation_id: number;
  work_order_number: string | null;
  unit_number: string | null;
  /** Bare identifier ("20"); render with `formatOperationLabel`. */
  operation_number: string | null;
  operation_name: string | null;
  part_number: string | null;
}

/**
 * The newest "the planner changed this machine's order" notice for ONE work
 * center (server `DispatchNotice`), from the last 12 hours.
 *
 * Rides the floor polls: `dispatch_notice` on the work-center queue,
 * `dispatch_notices` on my-active-job, and `dispatch_notices` on
 * /shop-floor/operations when filtered to one work center. `id` strictly
 * increases with every notice, so acknowledge by remembering the last id shown.
 * Exactly these keys reach an unattended crew station — nothing operator-typed.
 */
export interface DispatchNotice {
  id: number;
  /** UTC ISO (`Z`) — age it against the same payload's `server_time`; display in Central. */
  occurred_at: string;
  work_center_id: number;
  work_center_code: string | null;
  change_kind: DispatchChangeKind | null;
  /** The planner, "First L." ("Jon W."). */
  actor_display: string | null;
  next_up_before: DispatchNoticeNextUp | null;
  next_up_after: DispatchNoticeNextUp | null;
  /**
   * Operation ids AT THIS WORK CENTER that moved ahead of work they used to
   * follow, in queue order, at most 10. Relative only: an arrival or departure
   * alone moves nobody up (so a machine move usually carries `[]`).
   */
  moved_up: number[];
  /**
   * How many dispatch notices this work center received in the whole 12-hour
   * window (≥ 1) — NOT "since your last acknowledgement".
   */
  updates_in_window: number;
}

/**
 * The keys GET /shop-floor/operations adds ONLY when filtered to one work center
 * (`work_center_id`). An unfiltered list carries neither key.
 */
export interface ShopFloorOperationsDispatchFields {
  /** 0- or 1-item list: that machine's newest notice in the 12-hour window. */
  dispatch_notices?: DispatchNotice[];
  /** UTC ISO (`Z`) server clock — the age anchor for the notice. */
  server_time?: string;
}

// ---------------------------------------------------------------------------
// Kiosk shop-floor payload blocks (Kiosk Foundry Redesign, backend B1–B8).
// All additive + optional so pre-redesign backend payloads (and existing
// tests) still typecheck.
// ---------------------------------------------------------------------------

/**
 * A material tie carried on a kiosk queue row — the shop-floor-facing twin of
 * `DispatchMaterialTie` (types/index.ts), with the part NAME the operator reads
 * and without the pinned inventory id the office uses.
 *
 * Consumption posts when THIS OPERATION completes — a laser child WO carries
 * one operation per nest, so finishing nest 1 of 3 deducts nest 1's sheets
 * right then. It is still never per individual run WITHIN an operation:
 * reporting runs on a still-open operation posts nothing. `utils/materialTie.ts`
 * owns the operator-facing copy and the timing rules behind it — write and
 * change wording there, not here. `qty_remaining`, `on_hand` and `short_by` are
 * server-derived (the queue is a READ path; it must not compute stock, and it
 * must not write).
 */
export interface KioskMaterialTie {
  allocation_id: number;
  part_id: number;
  part_number: string | null;
  part_name: string | null;
  /** Snapshot of the part's UoM at tie time. Nothing converts units. */
  unit_of_measure: string;
  /** Material per completed run; `null` on a tie that never set one (=> 1.0). */
  qty_per_run: number | null;
  qty_planned: number;
  /** CACHE — the ledger (`inventory_transactions.allocation_id`) is authoritative. */
  qty_consumed: number;
  /** `qty_planned - qty_consumed`, floored at 0 server-side. */
  qty_remaining: number;
  /** On-hand stock of the tied part, company-scoped. */
  on_hand: number;
  /** `max(0, qty_remaining - on_hand)`. 0 = covered. Advisory: never blocks work. */
  short_by: number;
  /** Named lot the tie is pinned to; `null` = FIFO picks at consume time. */
  pinned_lot_number: string | null;
}

/**
 * The still-open blocker explaining a hold, nested inside `OperationHold`.
 *
 * Only ever the NEWEST still-open (open|acknowledged) blocker — resolved and
 * dismissed ones are excluded server-side, because the resolve/dismiss flow is
 * what auto-resumes an operation, so a closed blocker on a still-held operation
 * is stale narrative rather than the current reason. That is the same status
 * pair the resume endpoint warns on, so the reason shown BEFORE resuming and the
 * warning returned AFTER describe the same rows.
 *
 * `reported_at` is UTC ISO — render via utils/centralTime.
 *
 * **`title` and `note` are ABSENT on a crew-station response.** They are the only
 * unconstrained human-authored strings here, and a crew station is an unattended,
 * PIN-unlocked tablet with no operator identity and no idle logout — the same
 * audience the wallboard already withholds NCR titles and descriptions from. The
 * server does not send them (the keys are missing, not blanked, so a devtools
 * console on the tablet has nothing to read), and sets `free_text_withheld`. An
 * identified user session — the single-operator kiosk, the desktop — gets both.
 *
 * So render the note defensively: `has_note` says whether one EXISTS, which
 * is what lets a station say "a written reason was recorded" instead of implying
 * none was given.
 */
export interface OperationHoldBlocker {
  id: number;
  /** `WorkOrderBlockerCategory` value, e.g. "machine_down". Always sent. */
  category: string | null;
  /** `WorkOrderBlockerSeverity` value: low | medium | high | critical. Always sent. */
  severity: string | null;
  /** open | acknowledged — the only two that reach here. */
  status: string | null;
  /** Free text. Caller-supplied via the blocker API; server-composed only for a kiosk hold. Absent on a station. */
  title?: string | null;
  /** The operator's free-text note, verbatim. Absent on a station. */
  note?: string | null;
  /** Whether a `title`/`note` exists at all — a boolean, never the text. */
  has_note?: boolean;
  /** True when this response deliberately omitted `title`/`note` (station audience). */
  free_text_withheld?: boolean;
  reported_at: string | null;
  reported_by_user_id: number | null;
  reported_by_name: string | null;
}

/**
 * WHY an operation is on hold, WHO placed it and WHEN — the `hold` block on each
 * row of the queue response's `held` list.
 *
 * **Every field is nullable by design, and `blocker: null` is the case this
 * feature exists for.** There is no `held_by`/`held_at` column on
 * `work_order_operations`; the server reconstructs provenance from whichever
 * record the hold path happened to write, and the paths differ:
 *
 * - Ordinary nest holds keep their category, severity and note on the
 *   `operation_hold` event. Clearing the hold leaves no blocker to resolve.
 * - An explicitly reported blocker remains in `blocker` until resolved.
 *
 * So the reason and the attribution are INDEPENDENT: read the reason from
 * `blocker` when present, otherwise the top-level fields, and who/when from
 * `held_by_name` / `held_at`. Never gate one on the
 * other, or the mis-tap case renders as both anonymous and reasonless — which is
 * the one case that most needs to read as an accident.
 *
 * When neither record exists (a hold placed before either was written) the fields
 * are simply null: the server reports what was recorded and never infers a holder
 * from `operation.updated_at`. "Held by unknown, reason not recorded" is a REAL
 * state that must render sanely, not an error.
 */
export interface OperationHold {
  /** UTC ISO. */
  held_at: string | null;
  held_by_user_id: number | null;
  /** Display form, e.g. "Dana R.". */
  held_by_name: string | null;
  category?: string | null;
  severity?: string | null;
  /** Ordinary hold note. Absent on shared crew-station responses. */
  note?: string | null;
  has_note?: boolean;
  free_text_withheld?: boolean;
  blocker: OperationHoldBlocker | null;
}

/**
 * One STILL-OPEN blocker returned by `PUT /shop-floor/operations/{id}/resume`.
 *
 * Resuming deliberately does NOT resolve the blocker that caused the hold. The
 * backend returns these precisely so operation status and blocker status cannot
 * silently diverge — surface them, never swallow them. `note`, the reporter and
 * the timestamps never ride this shape; the richer one lives behind
 * /work-order-blockers, which a badge-minted kiosk token cannot reach.
 *
 * **`title` is ABSENT on a crew-station response**, exactly as it is on the
 * queue read's `OperationHoldBlocker`. It is caller-supplied free text (the
 * server composes one only when the caller supplies none), so an office-created
 * blocker can carry a customer name or an NCR description in it — and the screen
 * this drives persists until somebody taps it away on a shared, unattended
 * tablet. `has_note` / `free_text_withheld` come back in its place. An
 * identified session (single-operator kiosk, desktop) gets the title.
 */
export interface ResumeOpenBlocker {
  id: number;
  /** Free text. Absent on a crew-station response — render `category` instead. */
  title?: string | null;
  category: string;
  severity: string;
  /** Only "open" or "acknowledged" ever appear here. */
  status: string;
  /** Whether free text was recorded at all — a boolean, never the text. */
  has_note?: boolean;
  /** True when this response deliberately omitted `title` (station audience). */
  free_text_withheld?: boolean;
}

/** `PUT /shop-floor/operations/{id}/resume` response. */
export interface ResumeOperationResult {
  message?: string;
  /**
   * The operation's status AFTER the lift: "in_progress", "ready" — or **"pending"**.
   *
   * Resume RESTORES, it does not release. An operation with no labor evidence is
   * floored at PENDING and only lifted to READY by the server's own promotion
   * rule, so a hold placed on a PENDING op (or on one whose parent is still
   * DRAFT, or whose predecessor is incomplete) resumes to PENDING and stays off
   * the board. Treat "pending" as a success that did NOT put the job back in the
   * queue, and say so — a `warning` toast, not `success`.
   */
  status?: string;
  /** Always sent by the server; `[]` when the hold left nothing open. */
  open_blockers?: ResumeOpenBlocker[] | null;
}

/**
 * Last production-evidence telemetry for an operation ("LAST REPORT" tile).
 * Rides work-center-queue rows AND the my-active-job job dict. `at` is UTC
 * ISO — render via utils/centralTime.
 */
export interface KioskLastReport {
  at: string;
  good: number;
  scrap: number;
}

/**
 * The next operation in the WO routing after the current one ("ROUTES TO"
 * row). Rides the my-active-job job dict and the /complete response; null
 * when the current op is the last.
 */
export interface KioskNextOperation {
  operation_number: string | number | null;
  name: string | null;
  status: string;
  work_center: {
    id: number;
    code: string | null;
    name: string | null;
  } | null;
}

/**
 * Top-level `work_center` block on the work-center-queue response — feeds the
 * kiosk top bar (machine code + `name · description` line).
 */
export interface KioskQueueWorkCenter {
  id: number;
  code: string | null;
  name: string | null;
  description?: string | null;
  current_status?: string | null;
}

/**
 * The written guidance for a job, as carried by BOTH kiosk reads:
 * `GET /shop-floor/work-center-queue/{id}` rows and the
 * `GET /shop-floor/my-active-job` job dicts. Same five keys, same names, in
 * both — so one component (`components/kiosk/KioskJobNotes`) renders them on
 * every kiosk surface that shows a single operation.
 *
 * Every field is the stored text or `null`; the server normalizes
 * whitespace-only to `null`, so callers never have to test for `''`. All are
 * OPTIONAL here on purpose: pre-feature payloads (and every fixture written
 * before this shipped) must still typecheck.
 *
 * These are operator-authored free text and are rendered as TEXT — never
 * through React's raw-HTML escape hatch. There is deliberately no ingest sanitizer in this
 * system (see CLAUDE.md → "There is no ingest-time sanitization"), so the
 * escape-at-the-sink rule is what keeps them safe; author line breaks are
 * preserved with CSS (`whitespace-pre-wrap`), never by parsing the string.
 */
export interface KioskJobInstructions {
  /** Work-order Notes — the free-text field the office types the job's "Unit #" into. */
  work_order_notes?: string | null;
  /** Work-order Special Instructions. */
  work_order_special_instructions?: string | null;
  /** Operation description. */
  operation_description?: string | null;
  /** Operation setup instructions. */
  operation_setup_instructions?: string | null;
  /** Operation run instructions. */
  operation_run_instructions?: string | null;
}

/**
 * Short-count figures (owner ruling 1, 2026-11-05) every floor job payload carries —
 * the kiosk queue and held rows, `GET /shop-floor/my-active-job`, and
 * `GET /shop-floor/operations`. Server-derived, so no client re-implements the chain
 * credit; `utils/shortCount.ts` does only the per-operation arithmetic on them.
 *
 * - `upstream_quantity_short` — units of the target (`quantity_ordered`) that never
 *   reached this operation because an upstream close in its chain declared them short.
 *   0 almost everywhere; received = `quantity_ordered − upstream_quantity_short`.
 * - `quantity_good_ceiling` — the most good the server will accept here.
 * - `quantity_unaccounted` — received units recorded neither good nor scrapped: what a
 *   Complete must still account for.
 *
 * Optional because the SPA and API deploy independently — a payload without them reads
 * as "nothing lost upstream", which is what every pre-ruling row is.
 */
export interface OperationShortCountFields {
  upstream_quantity_short?: number | null;
  quantity_good_ceiling?: number | null;
  quantity_unaccounted?: number | null;
  /**
   * POOLED work order only: units an earlier whole-order operation already closed short.
   * NOT credited (no accounting change) — the screen warns not to report them as scrap a
   * second time and to have a supervisor turn on Sequential operations instead.
   */
  upstream_short_uncredited?: number | null;
}

/**
 * Body of `POST /shop-floor/operations/{id}/complete` (owner ruling 1). The floor verb is
 * a CLOSE: it books the good the floor already recorded (clock-out / Report production)
 * and refuses 409 — writing nothing — while any received unit is unaccounted for. The
 * server forbids unknown keys (422).
 */
export interface ShopFloorCompleteOperationRequest {
  /**
   * Deprecated: an expectation check only — the close never RAISES good to it, and a
   * value above the recorded good is a 409. Floor clients omit it.
   */
  quantity_complete?: number;
  /** Scrap declared AT the close (an additive delta), to cover a short. Needs a reason. */
  quantity_scrapped?: number;
  scrap_reason?: string;
  scrap_reason_code_id?: number;
  /**
   * The closer has seen who else is still clocked in: a SHORT close then clocks them out
   * too, and pieces they have not reported are not counted. Without it a short close is
   * refused while anyone else holds an open entry.
   */
  acknowledge_open_entries?: boolean;
  notes?: string;
  source?: string;
}

/**
 * Options of the OFFICE operation complete, `POST /work-orders/operations/{id}/complete`
 * (owner ruling 1). Query params on the wire; `api.completeWOOperation` maps them.
 *
 * The office verb closes only when good + scrap account for every unit that reached the
 * operation; otherwise it saves progress and leaves the operation open (or, when nothing
 * would change, writes nothing at all).
 */
export interface OfficeOperationCompleteOptions {
  /**
   * The scrap TOTAL, which never lowers on the server (max with what is recorded). `null`
   * / omitted leaves recorded scrap untouched — the default, so a plain call can never
   * touch the scrap the floor recorded. A rise needs a reason or a code.
   */
  quantityScrapped?: number | null;
  scrapReason?: string | null;
  scrapReasonCodeId?: number | null;
  /**
   * Why the desk books more good than the floor counted. The server requires it (422)
   * only on an operation someone clocked labor into; desk cleanup of never-clocked work
   * needs no reason (the owner's floor-requires-labor / office-exempt asymmetry).
   */
  overrideReason?: string | null;
  /**
   * The caller read the server's "still clocked in" refusal and chose to close anyway: a
   * SHORT close then clocks those operators out, and pieces they never reported are not
   * counted.
   */
  acknowledgeOpenEntries?: boolean;
}

/** One operator a short close the caller acknowledged clocked out. */
export interface ClosedTimeEntrySummary {
  time_entry_id: number;
  user_id: number | null;
  operator_name?: string | null;
}

/**
 * Response of the office operation complete. `is_fully_complete: false` means SAVED BUT
 * STILL OPEN (or, for the "No change — Op N left open" message, nothing was written): the
 * units still unaccounted for are `operation.quantity_unaccounted`.
 */
export interface OfficeOperationCompleteResult {
  message?: string;
  is_fully_complete?: boolean;
  operation?: {
    id: number;
    status: OperationStatus;
    quantity_complete: number;
    quantity_scrapped: number;
    upstream_quantity_short?: number | null;
    quantity_unaccounted?: number | null;
    quantity_short_declared?: number | null;
  };
  closed_time_entries?: ClosedTimeEntrySummary[];
  quality_exceptions?: unknown[];
}

export interface ActiveJob extends KioskJobInstructions, OperationShortCountFields {
  time_entry_id: number;
  clock_in: string;
  entry_type: TimeEntryType;
  work_order_id?: number;
  operation_id?: number;
  work_center_id?: number;
  work_order_number?: string;
  /** Unit # this work order builds — absent on work orders that do not track one. */
  unit_number?: string | null;
  part_number?: string;
  part_name?: string;
  operation_name?: string;
  operation_number?: string;
  work_center_name?: string;
  quantity_ordered?: number;
  work_order_quantity_ordered?: number;
  component_quantity?: number | null;
  quantity_complete?: number;
  laser_nest?: LaserNestInfo | null;
  /** Part.revision — the REV chip next to the part line (backend B1). */
  part_revision?: string | null;
  /** Last production-evidence telemetry for this operation (backend B4). */
  last_report?: KioskLastReport | null;
  /** Next op in the WO routing after this one; null when last (backend B5). */
  next_operation?: KioskNextOperation | null;
  /** Σ blocker downtime for this operation, minutes (backend B8). */
  downtime_minutes?: number;
  /** THIS open entry's session good count (backend B7) — AVG PER PC tile. */
  quantity_produced?: number;
  /** THIS open entry's session scrap count (backend B7). */
  quantity_scrapped?: number;
  /**
   * The OPERATION's running scrap total — deliberately a DIFFERENT key from
   * `quantity_scrapped` above, which is only THIS time entry's session count.
   * The consumption target is computed from the operation total, so feeding the
   * session figure into the deduction estimate would under-state any operation
   * worked across more than one sitting (or by a crew).
   */
  operation_quantity_scrapped?: number | null;
  /**
   * Open material ties on this operation. Present so the deduction notice still
   * renders when the running job is NOT in the queue the kiosk is displaying —
   * `activeQueueItem` is matched against the kiosk's SELECTED machine, so an
   * operator clocked onto a job at another work center resolves it `undefined`
   * and would otherwise lose the notice silently.
   */
  material_ties?: KioskMaterialTie[] | null;
  /**
   * Labor AI (migration 137): this entry's work center is a SINGLE-JOB machine (one job
   * at a time — clocking in to the next job there ends this one). Lets the floor offer
   * "clock out first" before a second clock-in at the same machine. Optional so a
   * pre-137 payload still typechecks.
   */
  single_job_work_center?: boolean;
  /** The work order's part (PR 5b) — null on a part-less laser work order. */
  part_id?: number | null;
  /**
   * Unverified engineering changes on this job (PR 5b, D19): label + title only. Absent or empty
   * renders nothing.
   */
  engineering_changes?: FloorChangeFlag[] | null;
}

/**
 * GET /shop-floor/my-active-job envelope. `server_time` (backend B2) anchors
 * the skew-corrected cycle timer/clock — compute skew once per poll.
 */
export interface MyActiveJobResponse {
  active_jobs?: ActiveJob[];
  /** Legacy single-job shape some callers still normalize from. */
  active_job?: ActiveJob | null;
  /** UTC ISO server clock at response time. */
  server_time?: string;
  /**
   * Dispatch v2: the newest dispatch notice (12-hour window) for each work
   * center where the CALLER holds an open LABOR entry (setup / run / rework /
   * inspection — never break or downtime), resolved through the operation's
   * CURRENT work center; newest first. `[]` when clocked in nowhere or nothing
   * changed. Optional so a pre-v2 backend payload still typechecks.
   */
  dispatch_notices?: DispatchNotice[];
  /**
   * Labor AI clock prompts for the CALLER (most urgent first): forgotten / superseded /
   * long-open clocks and, on the desk screens, "not clocked in". Server-computed; the
   * floor only renders them (`ClockPromptBanner`). Optional so a pre-137 payload still
   * typechecks.
   */
  clock_prompts?: ClockPrompt[];
}

// ---------------------------------------------------------------------------
// Kiosk doc viewer discovery (backend A1) — GET /shop-floor/operations/{id}/documents
// ---------------------------------------------------------------------------

export interface OperationDocumentsPart {
  id: number;
  part_number: string;
  name: string | null;
  revision: string | null;
}

/** Newest approved/released DRAWING Document for the operation's part. */
export interface OperationDocumentsDrawing {
  document_id: number;
  revision: string | null;
  title: string | null;
  status: string;
  /** UTC ISO, when present — the RELEASED right-rail row. */
  released_at: string | null;
  file_name: string | null;
}

/** The operation's active laser nest document reference, when one exists. */
export interface OperationDocumentsNest {
  laser_nest_id: number;
  nest_name: string | null;
  cnc_number: string | null;
  /** The nest's revision label ("A" until replaced). Absent from an older server = "A". */
  revision?: string | null;
  /** Null when the nest has no attached PDF. */
  document_id: number | null;
  file_name: string | null;
}

/** One critical SPC characteristic for the CRITICAL DIMS right-rail list. */
export interface OperationCriticalDim {
  id: number;
  name: string;
  nominal: number | null;
  usl: number | null;
  lsl: number | null;
  unit_of_measure: string | null;
}

/** Response of GET /shop-floor/operations/{id}/documents (viewer discovery). */
export interface OperationDocumentsResponse {
  part: OperationDocumentsPart | null;
  drawing: OperationDocumentsDrawing | null;
  nest: OperationDocumentsNest | null;
  /** LaserNest.material when a nest is present — the MATERIAL rail row. */
  material: string | null;
  critical_dims: OperationCriticalDim[];
  /**
   * Unverified engineering changes (PR 5b), split by the tab they belong on. Absent on an API
   * that predates the field, which reads as "nothing flagged".
   */
  changes?: OperationDocumentChanges | null;
}

/**
 * One row of the inventory ledger (`GET /inventory/transactions`).
 *
 * SIGN CONVENTION — the endpoint documents it and any consumer must honor it:
 * `receive` is positive, `issue` is negative, `adjust`/`count` carry the signed
 * delta, and `transfer` carries a POSITIVE quantity representing a ZERO net
 * change in on-hand (it names both `from_location` and `to_location`). So a
 * naive sum over a mixed set OVER-COUNTS — exclude `transfer` before totalling.
 *
 * `reference_number` is the load-bearing field for "what moved this?": every
 * work-order-driven movement stamps the WORK ORDER NUMBER there regardless of
 * which of the three reference shapes it posted under, so the UI can name the
 * job without resolving `reference_id` (which is an OPERATION id on the
 * per-operation consumption shape, not a work order id).
 */
export interface InventoryTransactionPartRef {
  id: number;
  part_number: string;
  name?: string | null;
  description?: string | null;
  revision?: string | null;
  unit_of_measure?: string | null;
}

export type InventoryTransactionType =
  | 'receive'
  | 'issue'
  | 'return'
  | 'adjust'
  | 'scrap'
  | 'transfer'
  | 'ship'
  | 'count';

export interface InventoryTransaction {
  id: number;
  company_id: number;
  inventory_item_id?: number | null;
  part_id: number;
  transaction_type: InventoryTransactionType;
  quantity: number;
  reference_type?: string | null;
  reference_id?: number | null;
  reference_number?: string | null;
  from_location?: string | null;
  to_location?: string | null;
  lot_number?: string | null;
  serial_number?: string | null;
  unit_cost?: number | null;
  total_cost?: number | null;
  notes?: string | null;
  reason_code?: string | null;
  created_at?: string | null;
  created_by?: number | null;
  part?: InventoryTransactionPartRef | null;
}

/** Query params accepted by `GET /inventory/transactions`. */
export interface InventoryTransactionParams {
  part_id?: number;
  transaction_type?: string;
  reference_type?: string;
  reference_id?: number;
  work_order_id?: number;
  lot_number?: string;
  /** UTC ISO-8601. Build from a Central wall clock via `centralWallClockToUtcISO`. */
  start_date?: string;
  end_date?: string;
  limit?: number;
  offset?: number;
}

/**
 * The receipt echoed back by `POST /receiving/receipt/{id}/clear-inspection`.
 *
 * The endpoint's `response_model` is the backend's full `ReceiptResponse`
 * (`backend/app/schemas/purchasing.py`) — the whole receipt, traceability
 * fields and quantities included. This declares only the subset the app relies
 * on, which is precisely the subset that makes the verb's OUTCOME checkable:
 *
 *  - `status` is `accepted` — the receipt has left the inspection queue;
 *  - `inspection_status` is `not_required`, NEVER `passed`. No incoming
 *    inspection happened, so the record must not assert one did (the AS9100D
 *    records-integrity rule flagged on PR #127), and `inspection_method` /
 *    `inspected_by` / `inspected_at` stay null for the same reason;
 *  - `requires_inspection` has flipped false — that flag is the ONLY record
 *    that stock was placed, and the correct/void reconciler reads it as
 *    `inventory_placed`.
 *
 * The index signature keeps the rest of the payload assignable rather than
 * pretending the endpoint returns nothing else.
 */
export interface ClearedReceipt {
  id: number;
  receipt_number: string;
  /** `accepted` after a successful clear. */
  status: string;
  /** `not_required` after a successful clear — never `passed`. */
  inspection_status: string;
  /** false after a successful clear. */
  requires_inspection: boolean;
  [key: string]: unknown;
}

// --- Part renumbering (in-place, with retired-number aliases) ----------------
// Mirrors backend/app/schemas/part_renumber.py.
//
// Renumbering a part changes the number ON THE PART. Everything pointing at it
// follows automatically (stock, open work orders, BOM lines, POs, ties, lots are
// all FKs on part_id) and the old number keeps resolving through
// `part_number_aliases`, so a traveler, MTR, customer PO or spreadsheet bearing it
// still finds the part.

/** One reason a renumber is refused, or one consequence worth disclosing. */
export interface RenumberDiagnostic {
  code: string;
  detail: string;
}

/**
 * What the laser-nest matcher reads out of the old number versus the new one.
 *
 * For sheet and plate the part number IS the material spec — thickness, size and
 * alloy are parsed out of the string, because Part carries no such columns. A
 * renumber therefore changes which physical sheet the matcher believes this part
 * is, or stops it recognizing it at all — after which the sheet simply stops being
 * SUGGESTED for nests, with no error anywhere.
 */
export interface SheetSpecDelta {
  is_sheet_like_before: boolean;
  is_sheet_like_after: boolean;
  thickness_before?: string | null;
  thickness_after?: string | null;
  sheet_size_before?: string | null;
  sheet_size_after?: string | null;
  alloy_before?: string | null;
  alloy_after?: string | null;
}

export interface PartRenumberImpact {
  part_id: number;
  current_part_number: string;
  normalized_new_part_number?: string | null;
  /**
   * `blockers.length === 0`. NOT a durable verdict — every input is mutable by
   * other people, so the server re-runs the identical probes on the write. Never
   * treat a stale `true` as authorization.
   */
  eligible: boolean;
  blockers: RenumberDiagnostic[];
  advisories: RenumberDiagnostic[];
  open_work_order_count: number;
  /**
   * Operations whose name still carries this number as a text prefix. Cosmetic —
   * those strings are deliberately never rewritten (an operation name on a
   * released work order is part of the released quality plan).
   */
  operations_with_stale_prefix: number;
  /**
   * The ACTIONABLE count: of the above, those with no component link yet, where
   * the prefix is still load-bearing. Reported separately so the screen does not
   * put a large alarming number in front of an operator for rows already fine.
   */
  operations_needing_repair: number;
  existing_aliases: string[];
  sheet: SheetSpecDelta;
}

export interface PartRenumberResult {
  part_id: number;
  part_number: string;
  previous_part_number: string;
  alias_id?: number | null;
  alias_created: boolean;
  /** True when renamed back INTO a number it previously carried (A → B → A). */
  alias_reclaimed: boolean;
  no_op: boolean;
  work_orders_repaired: number;
  operations_with_stale_prefix: number;
  sheet_spec_changed: boolean;
}

// --- Combining two SKUs into one, and the part activate/deactivate verbs -----
// Mirrors backend/app/schemas/inventory_combine.py and the parts activation verbs.
//
// A COMBINE folds the on-hand stock of one part (the SOURCE) onto another (the
// TARGET) when a numbering recut left two SKUs describing the same physical
// material. It is NOT a receipt and NOT an issue: each moved lot line writes a
// linked pair of `ADJUST` ledger rows that sum to zero, so the shop's total
// on-hand is unchanged and no fabricated work order ever appears in job costing.
// The source part is never hard-deleted — it stays in the catalog at qty 0.

/** One reason a combine is refused, or one consequence worth disclosing. */
export interface CombineDiagnostic {
  code: string;
  detail: string;
}

/**
 * One stock row on either side of the combine.
 *
 * `eligible` is the server's verdict on whether this row may be drained:
 * `is_active`, `status == "available"` and a live `quantity_on_hand -
 * quantity_allocated > 0`. An INELIGIBLE row is never silently folded — it
 * carries `ineligible_reason` so the screen can say why the material stayed put
 * (on hold, quarantined, rejected, fully allocated) instead of leaving an
 * operator to discover the leftover afterwards.
 */
export interface CombineStockLine {
  inventory_item_id: number;
  // Nullable to the letter of the server schema, which types every one of these
  // `Optional[str] = None`. Widening them here is not defensive noise: a null
  // `status` handed to `<StatusBadge>` calls `.replace()` on null, and an
  // exception thrown inside a modal unmounts the SPA to a blank page.
  location?: string | null;
  warehouse?: string | null;
  lot_number?: string | null;
  serial_number?: string | null;
  quantity_on_hand: number;
  quantity_allocated: number;
  quantity_available: number;
  unit_cost: number;
  status?: string | null;
  eligible: boolean;
  ineligible_reason?: string | null;
}

/** Everything the preview knows about one side of the fold. */
export interface CombinePartStockSummary {
  part_id: number;
  part_number: string;
  name: string;
  part_type?: string | null;
  unit_of_measure?: string | null;
  is_active: boolean;
  status?: string | null;
  is_deleted: boolean;
  total_on_hand: number;
  total_allocated: number;
  total_available: number;
  /** On-hand on ELIGIBLE rows only — the ceiling on what a combine can move. */
  eligible_available: number;
  lines: CombineStockLine[];
}

/**
 * A part whose number or name carries a word the owner asked to be careful
 * about ("test", "housing"). Matched on WORD boundaries, so `HOUSING-A` flags
 * and `WAREHOUSING` does not.
 *
 * This is an acknowledgement gate, not a ban — "housing" is a legitimate
 * manufacturing word (the Miratech housing), so refusing outright would be
 * wrong. The request must name the part in `acknowledge_flagged_part_ids`.
 * Two entries can share a `part_id` (the token matched both `part_number` and
 * `name`); the acknowledgement is per PART, not per match.
 */
export interface CombineFlaggedPart {
  part_id: number;
  part_number: string;
  matched_token: string;
  /** Which field the token matched — `part_number` or `name`. */
  field: string;
}

/**
 * An open work-order material tie naming the SOURCE part, with the demand it
 * still has outstanding. Folding stock away from underneath one of these is what
 * `open_work_order_reservation` refuses.
 */
export interface CombineOpenReservation {
  work_order_id: number;
  work_order_number: string;
  work_order_status: string;
  outstanding_quantity: number;
}

/**
 * What the two SKUs are carried at, side by side.
 *
 * Costs are NEVER reblended: a newly-created target stock row inherits the
 * SOURCE row's unit cost, and an EXISTING target row keeps its own untouched.
 * This block exists so the operator SEES the delta rather than discovering it in
 * a valuation report later; `note` is the server's own sentence about it.
 */
export interface CombineCostComparison {
  source_weighted_unit_cost: number;
  target_weighted_unit_cost: number;
  differs: boolean;
  note: string;
}

export interface InventoryCombinePreview {
  source: CombinePartStockSummary;
  target: CombinePartStockSummary;
  unit_of_measure_match: boolean;
  /** What to pre-fill: the source's whole eligible pile. */
  default_quantity: number;
  /**
   * The largest quantity that would NOT strand an open work-order tie. Offer
   * this number when the operator asks for more — a bare refusal makes them
   * guess at the safe figure the server already computed.
   */
  max_combinable_quantity: number;
  /**
   * `blockers.length === 0`. NOT a durable verdict — stock moves and parts get
   * renumbered by other people, so the server re-runs every probe on the write.
   * Never treat a stale `true` as authorization.
   */
  eligible: boolean;
  blockers: CombineDiagnostic[];
  advisories: CombineDiagnostic[];
  flagged_parts: CombineFlaggedPart[];
  open_source_reservations: CombineOpenReservation[];
  reserved_quantity: number;
  cost: CombineCostComparison;
}

export interface InventoryCombineRequest {
  source_part_id: number;
  target_part_id: number;
  quantity: number;
  reason: string;
  /**
   * Compare-and-swap preconditions. `Part` maps no optimistic-lock version, so
   * the part-number STRINGS are the only concurrency control there is: send what
   * the client last READ from the preview, and a 409 means somebody renumbered a
   * part while the dialog sat open.
   */
  expected_source_part_number: string;
  expected_target_part_number: string;
  acknowledge_flagged_part_ids: number[];
  /**
   * Also mark the source part inactive. Permitted ONLY when the source lands at
   * exactly 0 on-hand across ALL its stock rows — the ineligible ones included —
   * else 409 `source_still_has_stock`. It never sets `is_deleted`.
   */
  deactivate_source: boolean;
}

/** One lot line that actually moved, as the server posted it. */
export interface InventoryCombineResultLine {
  location?: string | null;
  lot_number?: string | null;
  quantity: number;
  unit_cost: number;
  source_inventory_item_id: number;
  target_inventory_item_id: number;
  /** True when the target had no row at this (location, lot) and one was made. */
  target_row_created: boolean;
}

export interface InventoryCombineResult {
  combine_id: number;
  combine_number: string;
  source_part_id: number;
  source_part_number: string;
  target_part_id: number;
  target_part_number: string;
  quantity_moved: number;
  lines_moved: number;
  source_quantity_before: number;
  source_quantity_after: number;
  target_quantity_before: number;
  target_quantity_after: number;
  source_deactivated: boolean;
  lines: InventoryCombineResultLine[];
  /** The 2N linked ADJUST rows. They sum to exactly zero, by construction. */
  transaction_ids: number[];
}

/**
 * The result of `POST /parts/{id}/activate` or `/deactivate`.
 *
 * Deliberately NOT a full `Part`: these two verbs are the only non-delete
 * writers of `parts.is_active`, and they write `is_active` and `status`
 * together so the pair can never disagree. `no_op` is true when the part was
 * already in the requested state — that is a success, not a failure.
 */
export interface PartActivationResult {
  part_id: number;
  part_number: string;
  is_active: boolean;
  status: string;
  no_op: boolean;
}

/** One row of a part's append-only revision history (GET /parts/{id}/revisions, newest first). */
export interface PartRevisionHistoryEntry {
  id: number;
  part_id: number;
  revision: string;
  previous_revision: string | null;
  reason: string;
  effective_at: string;
  source_document_id?: number | null;
  eco_id?: number | null;
  created_by?: number | null;
  created_by_name?: string | null;
  created_at?: string;
}

/** Body of POST /parts/{id}/revision. `reason` is required (422 without it). */
export interface PartRevisionBumpRequest {
  new_revision: string;
  reason: string;
  source_document_id?: number;
  eco_id?: number;
}

/**
 * Response of POST /parts/{id}/revision (Unit Change Log PR 11): the part, plus the ids of the open
 * all-units engineering changes the bump sent back to `needs_reconfirmation`. Optional so a client
 * talking to an API that predates PR 11 reads it as "nothing carried".
 */
export interface PartRevisionBumpResult extends Part {
  carried_forward_entry_ids?: number[];
}

/**
 * GET /parts/{id}/revision-carry-preview (PR 11): what the NEXT revision change of this part would
 * send back for re-confirmation. The same server query the bump runs, read without locks — a
 * pre-click disclosure, never authorization (the bump re-selects under its own locks).
 */
export interface PartRevisionCarryPreview {
  part_id: number;
  part_number: string;
  revision: string | null;
  entry_ids: number[];
  count: number;
  /** The entries' display labels, in id order. */
  labels: string[];
  /** True only for an API-token caller with anything to carry (the bump would answer 403). */
  token_would_be_refused: boolean;
}
