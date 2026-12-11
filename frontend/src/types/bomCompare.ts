/**
 * BOM revision compare (Unit Change Log PR 7c) — `GET /bom/compare?from_bom_id=&to_bom_id=`,
 * mirroring `BOMCompareResponse` in backend/app/schemas/bom.py.
 *
 * The server is the only place two BOMs are diffed: lines pair on the trimmed, upper-cased find #,
 * then on the item number when the find # is blank, then on key + component when a key repeats.
 * Lines it cannot tell apart come back in `unmatched` — never paired silently. The page renders
 * these rows as they arrive; no client re-diffs.
 */

export type BOMCompareRowStatus = 'added' | 'removed' | 'changed' | 'unchanged';

/** One of the two BOMs the compare reads. */
export interface BOMCompareSide {
  bom_id: number;
  revision: string | null;
  status: string | null;
  is_active: boolean;
  line_count: number;
}

/** One BOM line as the compare shows it (the component resolved tenant-scoped). */
export interface BOMCompareLine {
  bom_item_id: number;
  item_number: number | null;
  find_number: string | null;
  component_part_id: number;
  component_part_number: string | null;
  component_revision: string | null;
  component_name: string | null;
  quantity: number;
  unit_of_measure: string | null;
  item_type: string | null;
  line_type: string | null;
  sourcing: string | null;
  splice_group: string | null;
  reference_designator: string | null;
  is_optional: boolean;
}

export interface BOMCompareRow {
  key: string;
  /** `find_number`, `item_number`, or either with `+component` when the key alone repeated. */
  match_basis: string;
  status: BOMCompareRowStatus;
  from_line: BOMCompareLine | null;
  to_line: BOMCompareLine | null;
  /**
   * Every compared field that differs: `component`, `quantity`, `unit_of_measure`, `sourcing`,
   * `splice_group`, `item_type`, `line_type`, `reference_designator`, `is_optional`.
   */
  changed_fields: string[];
}

/** Lines sharing a key the component could not settle — shown side by side, never paired. */
export interface BOMCompareUnmatched {
  key: string;
  reason: string;
  from_lines: BOMCompareLine[];
  to_lines: BOMCompareLine[];
}

export interface BOMCompareSummary {
  added: number;
  removed: number;
  changed: number;
  unchanged: number;
  unmatched_from: number;
  unmatched_to: number;
}

export interface BOMCompareResult {
  part_id: number;
  part_number: string | null;
  from_bom: BOMCompareSide;
  to_bom: BOMCompareSide;
  summary: BOMCompareSummary;
  rows: BOMCompareRow[];
  unmatched: BOMCompareUnmatched[];
}
