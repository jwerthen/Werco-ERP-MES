/**
 * MRP skipped-lines report — the one place the SPA reads it.
 *
 * An MRP run skips BOM lines whose component part is deleted, inactive, or not
 * in the active company: it plans no demand for them and reports each skip.
 * It also skips an open work order whose OWN part is deleted: that job's BOM is
 * not exploded at all, and the report carries one `work_order_part` entry for it
 * (the part fields then name the work order's part, not a component).
 * Every run object carries `total_skipped_lines`; only the single-run read
 * (`GET /mrp/runs/{id}`) carries the capped `skipped_lines` list.
 *
 * The SPA and API deploy separately, so every field is optional and an absent
 * value renders nothing new. If the backend's key names change, change them
 * here only.
 */

export type MRPSkipReason = 'deleted' | 'inactive' | 'not_in_company';

export type MRPSkipKind = 'bom_line' | 'work_order_part';

export interface MRPSkippedLine {
  /** Absent on an API that predates it; treat absent as `bom_line`. */
  kind?: MRPSkipKind | string | null;
  work_order_id?: number | null;
  work_order_number?: string | null;
  bom_id?: number | null;
  bom_revision?: string | null;
  bom_item_id?: number | null;
  item_number?: number | null;
  component_part_id?: number | null;
  component_part_number?: string | null;
  reason?: MRPSkipReason | string | null;
  quantity_skipped?: number | null;
  bom_level?: number | null;
}

/** The skip-report fields an MRP run object may carry. */
export interface MRPRunSkipFields {
  total_skipped_lines?: number | null;
  skipped_lines?: MRPSkippedLine[] | null;
}

const REASON_LABELS: Record<MRPSkipReason, string> = {
  deleted: 'Deleted part',
  inactive: 'Inactive part',
  not_in_company: 'Not in this company',
};

/** Total skipped lines on a run; 0 when absent or malformed. */
export function getTotalSkippedLines(run: MRPRunSkipFields | null | undefined): number {
  const value = run?.total_skipped_lines;
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : 0;
}

/** The run's skipped-line list, or null when the response carried none. */
export function getSkippedLines(run: MRPRunSkipFields | null | undefined): MRPSkippedLine[] | null {
  const value = run?.skipped_lines;
  return Array.isArray(value) ? value : null;
}

/** Readable label for a skip reason; unknown values pass through verbatim. */
export function skipReasonLabel(reason: string | null | undefined): string {
  if (!reason) return '—';
  return (REASON_LABELS as Record<string, string>)[reason] ?? reason;
}

/** True for an entry that reports a whole work order left unplanned (its own part deleted). */
export function isWorkOrderPartSkip(line: Pick<MRPSkippedLine, 'kind'> | null | undefined): boolean {
  return line?.kind === 'work_order_part';
}
