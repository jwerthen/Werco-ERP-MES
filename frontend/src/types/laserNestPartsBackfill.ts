/**
 * Laser nest parts backfill (PR 6c) — re-read the parts table of nest PDFs
 * ALREADY STORED in the ERP for live nests that have no parts rows yet, and let
 * a planner accept the links.
 *
 * Contract (office only — ADMIN / MANAGER / SUPERVISOR, `work_orders:edit`):
 *
 * - `POST /laser-nests/parts/backfill/preview` (filters + paging in the BODY)
 *   — a PURE READ. Writes nothing (no row, no audit, no event). Only documents
 *   the caller may view are read; deterministic text parse only, no AI.
 * - `POST /laser-nests/parts/backfill/commit` — the planner's accepted rows
 *   only, per nest (all or nothing), with a CAS "this nest has no parts yet"
 *   and "same PDF" (409). Accepted rows are stored confirmed, every other row
 *   unmatched. Required audit tagged `source: backfill`. API tokens and
 *   crew-station badges are refused 403.
 * - `POST /laser-nests/parts/backfill/commit-unit` — tag the assembly / unit
 *   only. Every table row is stored unmatched with `unit_part_id`; no part is
 *   confirmed. Same CAS, visibility and required audit (`source: backfill_unit`).
 * - `POST /laser-nests/parts/match` (PR 6a) — the pure-read re-match used when
 *   the planner picks the unit or types the unit count.
 *
 * Row-level shapes mirror `backend/app/schemas/laser_nest_part.py`.
 */

/** What the matcher can say about a row. `proposed` = exact, unique find-# hit only. */
export type NestPartRowStatus = 'proposed' | 'unmatched' | 'confirmed';

/** Why a row is unmatched (backend `laser_nest_parts_matcher.REASON_*`). */
export type NestPartUnmatchedReason =
  | 'no_find_number'
  | 'not_on_bom'
  | 'ambiguous'
  | 'splice_pieces'
  | 'maybe_truncated'
  | 'no_unit';

export interface NestPartCandidate {
  bom_item_id: number;
  part_id: number;
  part_number: string | null;
  part_name: string | null;
  find_number: string | null;
  quantity_per_unit: number | null;
  not_laser_cut: boolean;
}

export interface NestPartUnit {
  part_id: number;
  part_number: string | null;
  part_name: string | null;
  drawing_number: string | null;
}

export interface NestPartRowPreview {
  row_index: number;
  label_no: number;
  reference_raw: string;
  find_number: string | null;
  /** `dash` / `maybe_truncated` / `not_laser_cut` ... */
  flags: string[];
  description?: string | null;
  stated_qty_per_unit?: number | null;
  sheet_qty: number;
  total_qty: number;
  missing_qty: number;
  weight_raw?: string | null;
  dim_x_raw?: string | null;
  dim_y_raw?: string | null;
  qty_per_run?: number | null;
  status: NestPartRowStatus | string;
  part_id: number | null;
  bom_item_id: number | null;
  part_number: string | null;
  part_name: string | null;
  reason: NestPartUnmatchedReason | string | null;
  candidates: NestPartCandidate[];
  /** `ai` on a row the explicit AI read produced (PR 6d). */
  match_source?: string | null;
}

export interface NestPartsTablePreview {
  text_found: boolean;
  table_found: boolean;
  job: string | null;
  cnc_number: string | null;
  runs: number | null;
  sheet_x?: string | null;
  sheet_y?: string | null;
  thickness?: string | null;
  cnc_mismatch: boolean;
  rows: NestPartRowPreview[];
  warnings: string[];
  unit: NestPartUnit | null;
  unit_candidates: NestPartUnit[];
  /** Absent / `text` = text-layer read; `ai` = the explicit AI read (PR 6d). */
  source?: string | null;
}

/** One live nest with a stored PDF and no parts rows yet. */
export interface NestPartsBackfillNest {
  laser_nest_id: number;
  /** The stored PDF that was read. Sent back on commit (409 if the nest's PDF changed). */
  document_id: number;
  document_file_name?: string | null;
  nest_name: string;
  cnc_number: string | null;
  revision?: string | null;
  planned_runs?: number | null;
  work_order_id: number;
  work_order_number: string | null;
  work_order_status?: string | null;
  unit_number?: string | null;
  /**
   * False when no parts table could be read from the stored PDF (no text
   * layer, no table): the nest needs manual linking — or, for a PDF with no
   * text layer, the planner's explicit "Read with AI" (PR 6d).
   */
  can_commit: boolean;
  /** The deterministic parse + the matcher's ADVISORY proposals. */
  parts_table: NestPartsTablePreview;
}

/** Sent in the BODY of the preview POST. */
export interface NestPartsBackfillPreviewRequest {
  work_order_id?: number | null;
  unit_part_id?: number | null;
  units?: number | null;
  /** 1..25 (server default 10). */
  limit?: number;
  offset?: number;
}

export interface NestPartsBackfillPreviewResponse {
  /** Nests awaiting a backfill under this filter (PDF visible to the caller). */
  total: number;
  limit: number;
  offset: number;
  nests: NestPartsBackfillNest[];
  quantity_warnings: string[];
}

/** One accepted row. Only accepted rows are ever sent. */
export interface NestPartsBackfillAcceptedRow {
  row_index: number;
  part_id: number;
}

export interface NestPartsBackfillCommitNest {
  laser_nest_id: number;
  /** The PDF the preview read (compare-and-swap). */
  document_id: number;
  unit_part_id: number | null;
  /** The unit count the planner typed for the quantity check; null skipped it. */
  units: number | null;
  /** Accepted rows; every other row of the table is stored unmatched by the server. */
  accepted: NestPartsBackfillAcceptedRow[];
  /**
   * PR 6d: the token from `POST /laser-nests/{id}/parts/ai-read` for a nest whose stored PDF has no
   * text layer. Its rows are stored as PROPOSALS (`match_source = 'ai'`, audit `source: ai`), never
   * confirmed: send `accepted: []` with it (400 otherwise). Omitted for a text read.
   */
  ai_read_token?: string;
}

/** Body of `POST /laser-nests/{laser_nest_id}/parts/ai-read` (PR 6d). */
export interface NestPartsBackfillAiReadRequest {
  unit_part_id: number | null;
  units: number | null;
}

/** Response of the backfill AI read (the server's `LaserNestPartsAiReadResponse`). */
export interface NestPartsBackfillAiReadResponse {
  read_by: string;
  laser_nest_id?: number | null;
  document_id?: number | null;
  parts_table: NestPartsTablePreview;
  quantity_warnings: string[];
  /** Null when no rows were read. Send it on the commit to store the rows as proposals. */
  ai_read_token?: string | null;
  model: string;
  prompt_version: string;
}

/** All or nothing: a refusal on any nest writes nothing. At most 25 nests. */
export interface NestPartsBackfillCommitRequest {
  nests: NestPartsBackfillCommitNest[];
}

export interface NestPartsBackfillCommitNestResult {
  laser_nest_id: number;
  rows_written: number;
  confirmed: number;
  unmatched: number;
}

export interface NestPartsBackfillCommitResponse {
  nests: NestPartsBackfillCommitNestResult[];
}

export interface NestPartsBackfillCommitUnitNest {
  laser_nest_id: number;
  document_id: number;
  unit_part_id: number;
  units: number | null;
}

export interface NestPartsBackfillCommitUnitRequest {
  nests: NestPartsBackfillCommitUnitNest[];
}

export interface NestPartsBackfillCommitUnitNestResult {
  laser_nest_id: number;
  rows_written: number;
  confirmed: number;
  unmatched: number;
  unit_part_id?: number | null;
}

export interface NestPartsBackfillCommitUnitResponse {
  nests: NestPartsBackfillCommitUnitNestResult[];
}

// --- Pure-read re-match (POST /laser-nests/parts/match, PR 6a) -------------

export interface NestPartsMatchRowInput {
  row_index: number;
  reference_raw: string;
  sheet_qty: number;
  total_qty: number;
  missing_qty: number;
}

export interface NestPartsMatchNestInput {
  key: string;
  job: string | null;
  runs: number | null;
  rows: NestPartsMatchRowInput[];
}

export interface NestPartsMatchRequest {
  unit_part_id: number | null;
  units: number | null;
  nests: NestPartsMatchNestInput[];
}

export interface NestPartsMatchNestResult {
  key: string;
  unit: NestPartUnit | null;
  unit_candidates: NestPartUnit[];
  rows: NestPartRowPreview[];
  warnings: string[];
}

export interface NestPartsMatchResponse {
  nests: NestPartsMatchNestResult[];
  quantity_warnings: string[];
}
