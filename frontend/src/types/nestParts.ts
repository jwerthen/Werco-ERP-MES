/**
 * Laser nest parts (PR 6, migration 143): which parts a laser nest cuts.
 *
 * `laser_nest_parts` is THE nest <-> part link — one row per parts-table row of a live nest.
 * Every reader (the import wizard, the unmatched worklist, the part's Nests tab, the kiosk line,
 * the change-log link) reads it; there is no second link. A row is `proposed` (a machine or copy
 * suggestion — never a commitment), `confirmed` (a person accepted it) or `unmatched` (no part).
 *
 * Vocabularies (`status`, `flags`, `reason`, `event`, `match_source`) are typed as `string`, not
 * unions: the server owns them and may add values. Render them through a lookup with a default.
 */

/** A BOM line the planner may pick for a parts-table row (`NestPartCandidate`). */
export interface NestPartCandidate {
  bom_item_id: number;
  part_id: number;
  part_number?: string | null;
  part_name?: string | null;
  find_number?: string | null;
  quantity_per_unit?: number | null;
  /** Hardware / customer-supplied line: it is on the BOM, but a laser does not cut it. */
  not_laser_cut?: boolean;
}

/** The unit (assembly part) whose BOM the find numbers are read against (`NestPartUnit`). */
export interface NestPartUnit {
  part_id: number;
  part_number?: string | null;
  part_name?: string | null;
  drawing_number?: string | null;
}

/** One parts-table row as the PDF's text layer read it, with the matcher's proposal. */
export interface NestPartRowPreview {
  row_index: number;
  label_no: number;
  /** The raw Reference cell (cut at 40 characters by the nesting software). Office screens only. */
  reference_raw: string;
  find_number?: string | null;
  /** e.g. `dash_prefixed`, `maybe_truncated`, `ambiguous`, `no_find_number`, `not_laser_cut`. */
  flags: string[];
  description?: string | null;
  stated_qty_per_unit?: number | null;
  /** Pieces this program makes across ALL its runs — not per sheet. */
  sheet_qty: number;
  /** The whole job's pieces, repeated on every nest that cuts the part. Never sum it across nests. */
  total_qty: number;
  missing_qty: number;
  weight_raw?: string | null;
  dim_x_raw?: string | null;
  dim_y_raw?: string | null;
  /** Pieces per sheet run: `sheet_qty ÷ runs`, only when it divides exactly. */
  qty_per_run?: number | null;
  /** `proposed` only on an exact, unique find-number hit; otherwise `unmatched`. */
  status: string;
  part_id?: number | null;
  bom_item_id?: number | null;
  part_number?: string | null;
  part_name?: string | null;
  /** Why a row is unmatched: `no_unit`, `no_find_number`, `not_on_bom`, `ambiguous`, `splice_pieces`, `maybe_truncated`. */
  reason?: string | null;
  candidates: NestPartCandidate[];
  /** `ai` on a row an AI read produced (PR 6d); absent / `parsed` for the text-layer read. */
  match_source?: string | null;
}

/** `parts_table` on a nest-package preview row (`NestPartsTablePreview`). Advisory; writes nothing. */
export interface NestPartsTablePreview {
  text_found: boolean;
  table_found: boolean;
  job?: string | null;
  cnc_number?: string | null;
  runs?: number | null;
  sheet_x?: string | null;
  sheet_y?: string | null;
  thickness?: string | null;
  /** The CNC number printed in the parts table differs from the row's CNC number. */
  cnc_mismatch: boolean;
  rows: NestPartRowPreview[];
  warnings: string[];
  unit?: NestPartUnit | null;
  unit_candidates: NestPartUnit[];
  /**
   * Who read the table: absent / `text` = the PDF's text layer; `ai` = the explicit "Read with AI"
   * fallback for a PDF with no text layer (PR 6d). AI rows are proposals like any other.
   */
  source?: string | null;
}

/**
 * `POST /laser-nests/parts/ai-read` (import review, multipart) and
 * `POST /laser-nests/{laser_nest_id}/parts/ai-read` (backfill, stored PDF) — PR 6d: an explicit,
 * egress-gated AI read of a text-less nest PDF's parts table. Writes nothing (usage telemetry aside).
 * The AI only transcribes cells; the server derives find numbers and runs the 6a matcher, so a row is
 * `proposed` only on an exact, unique find # on the unit's live BOM. Refusals arrive as a plain
 * `detail` (AI reading off for the company 403, a PDF with a text layer 409, too large / too many
 * pages 409, an API token / crew badge / badge-only sign-in 403) and are shown verbatim.
 *
 * To save the rows, send `ai_read_token` back on the import row / backfill nest. They are stored as
 * PROPOSALS (`match_source = 'ai'`) — a confirmed / accepted AI row is refused 400 — and a person
 * confirms each one afterwards on the Unmatched nest parts worklist.
 */
export interface NestPartsAiReadResponse {
  /** Always `ai`. */
  read_by: string;
  laser_nest_id?: number | null;
  document_id?: number | null;
  source_file?: string | null;
  parts_table: NestPartsTablePreview;
  quantity_warnings: string[];
  /** Null when no rows were read. Bound to the caller, the company and this exact PDF; ~2 h. */
  ai_read_token?: string | null;
  model: string;
  prompt_version: string;
}

/** Multipart body of the import-review AI read: the same upload the preview read, narrowed to one nest. */
export interface NestPartsAiReadUploadRequest {
  /** Required: the AI read is bound to the uploaded package (a server folder path cannot be AI-read). */
  file: File;
  /** The preview row's `source_file` (the nest within the package). */
  source_file: string;
  /** The preview row's page split, echoed verbatim (bare-PDF uploads). */
  source_pages?: number[] | null;
  unit_part_id?: number | null;
  units?: number | null;
  /** The row's CNC number, for the printed-CNC cross-check. */
  cnc_number?: string | null;
}

/**
 * The planner's decision on one parts-table row, sent on import (`LaserNestImportPartDecision`).
 *  - `part_id` + `confirm: true`  — a person confirmed that part;
 *  - `part_id` + `confirm: false` — stored as a proposal;
 *  - `part_id: null`              — the planner cleared the row (stored unmatched).
 * A row with no decision keeps the server's own proposal.
 */
export interface LaserNestImportPartDecision {
  row_index: number;
  part_id: number | null;
  confirm: boolean;
}

/** `POST /laser-nests/parts/match` — a pure read: re-run the matcher for a picked unit / unit count. */
export interface NestPartsMatchRequest {
  unit_part_id?: number | null;
  units?: number | null;
  nests: Array<{
    key: string;
    job?: string | null;
    runs?: number | null;
    rows: Array<{
      row_index: number;
      reference_raw: string;
      sheet_qty: number;
      total_qty: number;
      missing_qty: number;
    }>;
  }>;
}

export interface NestPartsMatchResponse {
  nests: Array<{
    key: string;
    unit?: NestPartUnit | null;
    unit_candidates: NestPartUnit[];
    rows: NestPartRowPreview[];
    warnings: string[];
  }>;
  quantity_warnings: string[];
}

/**
 * One stored `laser_nest_parts` row (`GET /laser-nests/{id}/parts`, the unmatched worklist, and the
 * response of `PUT /laser-nest-parts/{id}`).
 */
export interface LaserNestPartRow {
  id: number;
  laser_nest_id: number;
  row_index: number;
  status: string;
  match_source?: string | null;
  part_id?: number | null;
  part_number?: string | null;
  part_name?: string | null;
  unit_part_id?: number | null;
  unit_part_number?: string | null;
  bom_item_id?: number | null;
  find_number?: string | null;
  find_flags?: string[];
  reference_raw?: string | null;
  sheet_qty?: number | null;
  total_qty?: number | null;
  missing_qty?: number | null;
  runs_at_parse?: number | null;
  confirmed_by?: number | null;
  confirmed_by_name?: string | null;
  confirmed_at?: string | null;
  version: number;
}

/**
 * One row of the unmatched-parts worklist (`GET /laser-nests/parts/unmatched`): a parts-table row
 * a planner still has to decide. `reason` / `candidates` are the matcher re-run on the unit's LIVE
 * BOM at read time (advisory). `reference_raw` is null when the caller may not open the nest PDF.
 */
export interface UnmatchedNestPartRow {
  id: number;
  laser_nest_id: number;
  row_index: number;
  /** `unmatched` | `proposed`. */
  status: string;
  match_source: string;
  version: number;
  nest_label: string;
  nest_name?: string | null;
  cnc_number?: string | null;
  revision?: string | null;
  work_order_id: number;
  work_order_number: string;
  work_order_status?: string | null;
  parent_work_order_id?: number | null;
  unit_number?: string | null;
  unit_part_id?: number | null;
  unit_part_number?: string | null;
  unit_part_name?: string | null;
  find_number?: string | null;
  flags: string[];
  reference_raw?: string | null;
  sheet_qty?: number | null;
  total_qty?: number | null;
  missing_qty?: number | null;
  runs_at_parse?: number | null;
  part_id?: number | null;
  part_number?: string | null;
  part_name?: string | null;
  reason?: string | null;
  candidates: NestPartCandidate[];
  has_document: boolean;
  created_at?: string | null;
}

export type UnmatchedNestPartStatusFilter = 'unmatched' | 'proposed';

export interface UnmatchedNestPartListParams {
  status?: UnmatchedNestPartStatusFilter;
  work_order_id?: number;
  unit_part_id?: number;
  laser_nest_id?: number;
  limit?: number;
  offset?: number;
}

export interface UnmatchedNestPartListResponse {
  items: UnmatchedNestPartRow[];
  total: number;
  limit: number;
  offset: number;
  /** Each unit's BOM lines once per page, keyed by the unit part id as a string — the picker's options. */
  unit_lines: Record<string, NestPartCandidate[]>;
}

/** `PUT /laser-nest-parts/{id}`: assign / confirm / clear one row (required audit; API tokens 403). */
export interface LaserNestPartUpdate {
  part_id: number | null;
  confirm: boolean;
  version: number;
}

/**
 * One entry of `GET /parts/{id}/nests`. `live` is a current `laser_nest_parts` row (proposed or
 * confirmed) on a live nest of a live work order; `record` is the newest ledger record for a nest
 * with no such live row (`event` says why). A PDF the caller may not open is reported as no PDF
 * (`document_id` / `reference_raw` null, `has_document` false).
 */
export interface PartNestEntry {
  source: 'live' | 'record';
  laser_nest_id?: number | null;
  nest_exists: boolean;
  nest_label: string;
  nest_name?: string | null;
  cnc_number?: string | null;
  revision?: string | null;
  /** Live rows: `proposed` / `confirmed`. */
  status?: string | null;
  /** Record rows: `confirmed` / `replaced` / `superseded_by_import` / `work_order_deleted`. */
  event?: string | null;
  match_source?: string | null;
  row_index?: number | null;
  find_number?: string | null;
  reference_raw?: string | null;
  /** Pieces this program makes across all its runs (not per sheet). */
  sheet_qty?: number | null;
  qty_per_run?: number | null;
  /** The whole job's pieces, repeated on every nest of the job — never add it up across nests. */
  total_qty?: number | null;
  missing_qty?: number | null;
  planned_runs?: number | null;
  completed_runs?: number | null;
  work_order_id?: number | null;
  work_order_number?: string | null;
  work_order_status?: string | null;
  unit_number?: string | null;
  unit_part_id?: number | null;
  unit_part_number?: string | null;
  document_id?: number | null;
  has_document: boolean;
  confirmed_by?: number | null;
  confirmed_by_name?: string | null;
  /** UTC `Z`. */
  confirmed_at?: string | null;
  /** Record rows: when the ledger row was written. UTC `Z`. */
  recorded_at?: string | null;
  /** PR 10a: on an `include_same_as` read, the same-as member this row cuts. Null otherwise. */
  member_part_id?: number | null;
  member_part_number?: string | null;
}

export interface PartNestList {
  items: PartNestEntry[];
  total: number;
  live_count: number;
  record_count: number;
}

/**
 * One line on a floor nest payload (`LaserNestInfo.parts`). CONFIRMED links only, controlled part
 * identity plus the printed quantities: the raw Reference text and unmatched rows never reach a
 * floor screen, and the list is empty when the viewer may not open the nest PDF (KIOSK.md).
 */
export interface LaserNestFloorPart {
  find_number?: string | null;
  part_id: number;
  part_number: string;
  part_name?: string | null;
  /** Pieces this program makes across all its runs. */
  sheet_qty?: number | null;
  /** Pieces per sheet run, when it divides exactly. */
  qty_per_run?: number | null;
  total_qty?: number | null;
}
