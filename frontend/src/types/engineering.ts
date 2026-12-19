// ── BOM Types ──────────────────────────────────────────────────────────────

export type LineType = 'component' | 'hardware' | 'consumable' | 'reference';
export type ItemType = 'make' | 'buy' | 'phantom';
export type BOMStatus = 'draft' | 'released' | 'obsolete';
/**
 * Where a BOM line's part comes from. Mirrors the backend CHECK on `bom_items.sourcing`.
 * `outsourced` = bought finished (requires item_type `buy`); `customer_supplied` must agree
 * with the component part's `customer_supplied` flag — the server refuses a mismatch (422).
 */
export type BOMSourcing = 'in_house' | 'outsourced' | 'customer_supplied';

export const BOM_SOURCING_LABELS: Record<BOMSourcing, string> = {
  in_house: 'In-house',
  outsourced: 'Outsourced',
  customer_supplied: 'Customer-supplied',
};

export interface BOMItemPart {
  id: number;
  part_number: string;
  name: string;
  revision: string;
  part_type: string;
  has_bom?: boolean;
  /** The component's drawing number. Optional: absent on responses from an API that predates it. */
  drawing_number?: string | null;
  /**
   * PR 12b: the component part is soft-deleted. Optional: absent on responses from an API that
   * predates it, and absent means live. Read before `is_active` (a deleted part is also inactive).
   */
  is_deleted?: boolean;
  /** PR 12b: false for a retired part (a NULL mask on the server counts as inactive). Absent = live. */
  is_active?: boolean;
}

/** Why a BOM line's component cannot be released: mirrors the backend `DeadComponentLine.reason`. */
export type DeadComponentReason = 'deleted' | 'inactive' | 'not_in_company';

/**
 * Mirrors `DeadComponentLine` (backend/app/schemas/bom_revision.py, PR 12b): a line of a BOM whose
 * component part is deleted, inactive, or not in the active company. For `not_in_company` the part
 * is never named: both `component_part_id` and `component_part_number` are null.
 */
export interface DeadComponentLine {
  bom_item_id: number;
  item_number?: number | null;
  find_number?: string | null;
  component_part_id?: number | null;
  component_part_number?: string | null;
  reason: DeadComponentReason;
}

export interface BOMItem {
  id: number;
  bom_id: number;
  component_part_id: number;
  item_number: number;
  quantity: number;
  item_type: ItemType;
  line_type: LineType;
  unit_of_measure: string;
  find_number?: string;
  /** Display-only grouping: the parent find # a splice piece belongs to ('27' for 27-1..27-4). */
  splice_group?: string | null;
  /** Absent on responses from an API that predates the field; read as `in_house`. */
  sourcing?: BOMSourcing;
  /**
   * Migration 149. `null` / absent is unset, not a mode. `batch` needs `release_group`.
   * `skip` has no group. The server does not fill this in.
   */
  release_mode?: 'batch' | 'skip' | null;
  /** Planner-typed key such as BRAKE, ROLL, or WELD-SUB. Only set when `release_mode` is `batch`. */
  release_group?: string | null;
  /** Optional machine. Batch release uses it when the component has no released routing. */
  work_center_id?: number | null;
  reference_designator?: string;
  notes?: string;
  torque_spec?: string;
  installation_notes?: string;
  scrap_factor: number;
  is_optional: boolean;
  is_alternate: boolean;
  component_part?: BOMItemPart;
  /**
   * Present only on the three BOM-LINE WRITE responses (add / update / delete), and only
   * when the edited BOM helps state demand for a part armed via `backflush_components`
   * — i.e. a part whose BOM components leave stock automatically at completion.
   *
   * It is a WARNING, never a refusal: the arming gate is a one-time check at the instant
   * of the flip, and the backend deliberately does NOT re-gate the engineering-edit path
   * (docs/MATERIAL_CONSUMPTION_PLAN.md → "Exposing the flag"). The write succeeded; the
   * sentence says which armed part to re-check.
   */
  backflush_armed_warning?: string | null;
  // Exploded view fields
  children?: BOMItem[];
  level?: number;
  extended_quantity?: number;
}

export interface BOM {
  id: number;
  part_id: number;
  revision: string;
  description?: string;
  bom_type: string;
  status: BOMStatus;
  is_active: boolean;
  part?: {
    id: number;
    part_number: string;
    name: string;
    revision: string;
    part_type: string;
  };
  items: BOMItem[];
}

// ── BOM per revision (Unit Change Log PR 7b) ─────────────────────────────────

/**
 * `POST /parts/{id}/customer-revision` — one server transaction: the part's revision moves through
 * the revision door, the ACTIVE BOM's lines are copied into a DRAFT, inactive BOM at the new label,
 * and every open all-units engineering change at the old revision moves to `needs_reconfirmation`.
 * "This unit only" changes do not carry (owner decision 4).
 */
export interface CustomerRevisionRequest {
  /** 1-5 letters / digits, never used on this part before (409 otherwise). */
  new_revision: string;
  reason: string;
  source_document_id?: number;
  eco_id?: number;
}

/** Mirrors `CustomerRevisionResponse` (backend/app/schemas/bom_revision.py). */
export interface CustomerRevisionResult {
  /** The part at its new revision (the full part read). */
  part: import('./index').Part;
  part_id: number;
  part_number: string;
  previous_revision: string;
  revision: string;
  part_revision_id: number;
  source_bom_id: number;
  source_bom_revision?: string | null;
  /** The new DRAFT, inactive BOM at the new revision. */
  new_bom_id: number;
  copied_line_count: number;
  /** Open all-units engineering changes at the previous revision, now `needs_reconfirmation`. */
  carried_forward_entry_ids: number[];
  /**
   * PR 12b: lines of the NEW draft BOM whose component is deleted, inactive or not in this company.
   * The copy is never refused for them; release refuses until they are replaced. Optional: absent
   * on responses from an API that predates it.
   */
  dead_component_lines?: DeadComponentLine[];
}

/**
 * `POST /parts/{id}/bom-revision-copy` (PR 9) — copy the part's ACTIVE BOM into a DRAFT, inactive
 * BOM at the part's CURRENT recorded revision. No bump, no carry-forward, no work order touched.
 * `expected_revision` is the compare-and-swap on `parts.revision`; `source_bom_id`, when sent, must
 * still be the active BOM (409 otherwise).
 */
export interface BOMRevisionCopyRequest {
  reason: string;
  /** The part revision the person saw (compared trimmed, case-folded). */
  expected_revision: string;
  /** The active BOM the person saw; `null` lets the server copy whichever BOM is active. */
  source_bom_id?: number | null;
}

/** Mirrors `BOMRevisionCopyResponse` (backend/app/schemas/bom_revision.py). */
export interface BOMRevisionCopyResult {
  part_id: number;
  part_number: string;
  /** The label the new BOM was created at: the part's recorded revision, upper-cased. */
  revision: string;
  source_bom_id: number;
  source_bom_revision?: string | null;
  new_bom_id: number;
  copied_line_count: number;
  status?: string;
  is_active?: boolean;
  /** PR 12b: as on `CustomerRevisionResult` — the new draft's dead lines; absent on an older API. */
  dead_component_lines?: DeadComponentLine[];
}

/** `POST /bom/{id}/activate` — mirrors `BOMActivateResponse`. */
export interface BOMActivateResult {
  bom_id: number;
  part_id: number;
  revision?: string | null;
  is_active: boolean;
  /** The BOM it replaced: kept released, now inactive. */
  previous_bom_id?: number | null;
  previous_bom_revision?: string | null;
  /** Parts armed for backflush whose demand this BOM states; each was re-checked and passed. */
  backflush_armed_parts: string[];
  part_revision?: string | null;
  part_revision_differs?: boolean;
}

// ── Routing Types ──────────────────────────────────────────────────────────

export type RoutingStatus = 'draft' | 'released' | 'obsolete';

export interface WorkCenter {
  id: number;
  code: string;
  name: string;
  work_center_type: string;
  hourly_rate: number;
}

export interface RoutingOperation {
  id: number;
  routing_id: number;
  sequence: number;
  operation_number: string;
  name: string;
  description?: string;
  work_center_id: number;
  work_center?: WorkCenter;
  setup_hours: number;
  run_hours_per_unit: number;
  move_hours: number;
  queue_hours: number;
  is_inspection_point: boolean;
  is_outside_operation: boolean;
  is_active: boolean;
}

export interface Routing {
  id: number;
  part_id: number;
  part?: {
    id: number;
    part_number: string;
    name: string;
    part_type: string;
  };
  revision: string;
  description?: string;
  status: RoutingStatus;
  is_active: boolean;
  total_setup_hours: number;
  total_run_hours_per_unit: number;
  total_labor_cost: number;
  total_overhead_cost: number;
  operations: RoutingOperation[];
  created_at: string;
}

// ── Import Types ───────────────────────────────────────────────────────────

export interface ImportAssembly {
  part_number?: string;
  name?: string;
  revision?: string;
  description?: string;
  drawing_number?: string;
  part_type?: string;
  /**
   * Unit Setup (PR 4b): link the assembly to a customer record. The server validates a live
   * same-company customer and writes `customer_name` from it; never sent as a name.
   */
  customer_id?: number | null;
}

export interface ImportItem {
  /** Line SEQUENCE only. The item number as printed (`18a`, `29-2`) is `find_number`. */
  line_number?: number;
  part_number?: string;
  /** PART NAME column / AI `name` (PR 4b). Blank = the server falls back to the description. */
  name?: string;
  /** MATERIAL column / AI `material` (PR 4b); informational. */
  material?: string;
  description?: string;
  quantity?: number;
  unit_of_measure?: string;
  item_type?: string;
  line_type?: LineType;
  reference_designator?: string;
  find_number?: string;
  notes?: string;
  /** Optional; omitted = the server default `in_house`. */
  sourcing?: BOMSourcing;
  /** Optional; must equal the find # prefix before the first `-` (server-validated). */
  splice_group?: string;
  /**
   * Unit Setup only (owner decision D7): create a NEW component as customer-supplied. An
   * existing part is never flipped by an import; the server keeps its 422 for that.
   */
  customer_supplied?: boolean;
}

/**
 * An EXISTING part a Unit Setup import binds instead of creating (`ReusedPart`). Listed by the
 * dry run so nothing binds silently; `conflict` set = the real commit refuses 409 on this bind.
 */
export interface ImportReusedPart {
  find_number?: string | null;
  role: 'component' | 'assembly' | string;
  /** The number the import asked for (a computed `{drawing}-{find}`, or the typed one). */
  requested_number: string;
  part_id: number;
  part_number: string;
  revision?: string | null;
  customer_name?: string | null;
  drawing_number?: string | null;
  customer_supplied: boolean;
  /** The retired number the request named, when the bind went through a part-number alias. */
  matched_alias?: string | null;
  conflict?: string | null;
}

/** `POST /bom/import/commit` body (`BOMImportCommitRequest`). */
export interface ImportCommitRequest {
  document_type?: 'bom' | 'part';
  assembly: ImportAssembly;
  items: ImportItem[];
  create_missing_parts: boolean;
  /** Unit Setup: server numbers non-hardware components `{drawing}-{find}`; client part #s ignored. */
  number_components_from_drawing?: boolean;
  /** Unit Setup: revision for newly created components ("0" is valid). */
  component_revision?: string;
  /** Unit Setup: append new find #s to an existing DRAFT BOM (never edits or deletes a line). */
  reconcile_existing_draft?: boolean;
  /** Unit Setup mode even with no other unit field set. */
  unit_setup?: boolean;
  /** Plan only: resolve every number, list reused parts and conflicts, write nothing. */
  dry_run?: boolean;
}

export interface ImportCommitResponse {
  document_type: string;
  /** `null` only on a dry run that would create the assembly part. */
  assembly_part_id: number | null;
  assembly_part_number: string;
  bom_id?: number | null;
  created_parts: number;
  created_bom_items: number;
  extraction_confidence: string;
  warnings: string[];
  dry_run?: boolean;
  unit_setup?: boolean;
  /** Existing parts bound instead of created (Unit Setup and dry run only). */
  reused_parts?: ImportReusedPart[];
  /** Reconcile: find #s already on the draft BOM, left untouched. */
  skipped_find_numbers?: string[];
}

export interface ImportPreview {
  document_type: 'bom' | 'part';
  assembly: ImportAssembly;
  items: ImportItem[];
  extraction_confidence?: string;
  warnings?: string[];
  raw_columns?: string[];
  raw_rows?: string[][];
  suggested_mapping?: Record<string, number | null>;
  source_format?: string;
}

// ── Routing Import Types ─────────────────────────────────────────────────────
// Mirrors backend/app/schemas (RoutingImportResponse) for the routing import
// wizard. Both POST /routing/import/preview (dry-run) and
// POST /routing/import/commit return this identical shape, so the wizard can
// reuse a single render path for the preview and the committed result.

/**
 * One operation row parsed from the upload, surfaced in the preview so the user
 * can assign its work center. `work_center_id` is non-null when the file already
 * carried a resolvable `work_center_code`; `needs_work_center` is true when the
 * row has no work center yet and the user must pick one before commit.
 */
export interface RoutingImportOperation {
  /** Source row number (1-based, header-relative) — the assignments map key. */
  row: number;
  sequence: number;
  operation_name: string;
  work_center_code: string | null;
  work_center_id: number | null;
  work_center_name: string | null;
  needs_work_center: boolean;
  setup_hours: number;
  run_hours_per_unit: number;
  is_inspection_point: boolean;
  is_outside_operation: boolean;
}

/** One creatable routing grouped from the uploaded operation rows. */
export interface RoutingImportResult {
  /** Source row numbers (1-based, header-relative) that fed this routing. */
  rows: number[];
  part_number: string;
  routing_revision: string;
  /** Populated only on a successful commit; null in dry-run. */
  routing_id: number | null;
  operation_count: number;
  total_setup_hours: number;
  total_run_hours_per_unit: number;
  status: 'draft';
  /** Per-operation detail for the assignment step. */
  operations: RoutingImportOperation[];
}

/** Row-level rejection. The whole routing the row belonged to is skipped. */
export interface RoutingImportError {
  row: number;
  part_number: string | null;
  reason: string;
}

export interface RoutingImportResponse {
  dry_run: boolean;
  total_rows: number;
  parts_detected: number;
  routings_created: number;
  total_operations: number;
  skipped_count: number;
  /** How many operations across all routings still lack a work center (initial state). */
  operations_needing_work_center: number;
  created_ids: number[];
  results: RoutingImportResult[];
  errors: RoutingImportError[];
}

// ── Display Helpers ────────────────────────────────────────────────────────

export const lineTypeColors: Record<string, string> = {
  component: 'bg-blue-100 text-blue-800',
  hardware: 'bg-amber-100 text-amber-800',
  consumable: 'bg-orange-100 text-orange-800',
  reference: 'bg-gray-100 text-gray-600',
};

export const lineTypeLabels: Record<string, string> = {
  component: 'Component',
  hardware: 'Hardware',
  consumable: 'Consumable',
  reference: 'Reference',
};

export const partTypeColors: Record<string, string> = {
  manufactured: 'bg-blue-100 text-blue-800',
  purchased: 'bg-green-100 text-green-800',
  assembly: 'bg-purple-100 text-purple-800',
  raw_material: 'bg-yellow-100 text-yellow-800',
  hardware: 'bg-amber-100 text-amber-800',
  consumable: 'bg-orange-100 text-orange-800',
};

export const itemTypeBadge: Record<string, string> = {
  make: 'bg-blue-100 text-blue-800',
  buy: 'bg-gray-100 text-gray-700',
  phantom: 'bg-purple-100 text-purple-800',
};

export const statusColors: Record<string, string> = {
  active: 'bg-green-100 text-green-800',
  draft: 'bg-yellow-100 text-yellow-800',
  released: 'bg-green-100 text-green-800',
  obsolete: 'bg-gray-100 text-gray-800',
  pending_approval: 'bg-yellow-100 text-yellow-800',
};

export function formatHours(hours: number): string {
  if (hours === 0) return '0 min';
  if (hours < 1) return `${Math.round(hours * 60)} min`;
  return `${hours.toFixed(2)} hr`;
}

export interface BOMExploded {
  bom_id: number;
  part_id: number;
  part_number: string;
  part_name: string;
  revision: string;
  total_levels: number;
  items: BOMItem[];
}

// ── Part workspace (Related tab) ───────────────────────────────────────────

/** One BOM line that uses the part — a row of `GET /parts/{id}/where-used` (single level). */
export interface PartWhereUsedRow {
  bom_item_id: number;
  bom_id: number;
  bom_revision: string | null;
  bom_status: BOMStatus | null;
  /**
   * PR 10b: this row's BOM is the parent's ACTIVE revision (what it builds today). False when the
   * parent is listed under an older or draft revision only. Absent from older API builds.
   */
  bom_is_active?: boolean;
  parent_part_id: number;
  parent_part_number: string;
  parent_part_name: string | null;
  parent_part_revision: string | null;
  find_number: string | null;
  item_number: number;
  splice_group: string | null;
  sourcing: BOMSourcing;
  quantity: number;
  unit_of_measure: string | null;
  item_type: ItemType | null;
}

/** `GET /parts/{id}/where-used`: rows sorted by parent part number, then find / item number. */
export interface PartWhereUsedResponse {
  part_id: number;
  part_number: string;
  used_in: PartWhereUsedRow[];
}

/**
 * The fields of an ECO (`GET /eco/eco/?part_id=`) the part workspace reads. A summary on
 * purpose: the tab never renders an ECO's affected documents.
 */
export interface PartEcoSummary {
  id: number;
  eco_number: string;
  title: string;
  status: string;
  eco_type?: string;
  priority?: string;
  created_at?: string;
}
