import type { LaserNestInfo, WorkOrderOperation } from '../../types';
import { laserNestSpecLine } from '../workorders/LaserNestSummary';

/**
 * The pure "what's left to cut" arithmetic for a work order's laser nests.
 *
 * ONE implementation shared by the pinned summary strip (`LaserNestRemainingStrip`)
 * and the compact nest list (`LaserNestCutList`), so the totals at the top of the
 * page and the rows in the Laser Nest Package card can never disagree. Pure
 * display: nothing here decides what the server allows.
 */

export interface LaserNestEntry {
  operation: WorkOrderOperation;
  nest: LaserNestInfo;
}

/** Label for nests whose material / thickness / sheet size were never recorded. */
export const NO_SHEET_SPEC_LABEL = 'Sheet not specified';

const FINISHED_OPERATION_STATUSES = new Set(['complete', 'skipped']);

function nonNegative(value: unknown): number {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

/** Runs still to cut on this nest (never negative). */
export function nestRunsLeft(nest: Pick<LaserNestInfo, 'remaining_runs'>): number {
  return nonNegative(nest.remaining_runs);
}

/**
 * A cancelled nest rides an ON_HOLD operation with `cancelled_nest_id` set. The work
 * order read hides its `laser_nest`, so it normally never reaches these helpers; the
 * check is kept so a cancelled one can never be counted as work left.
 */
export function nestIsCancelled(entry: LaserNestEntry): boolean {
  return entry.operation.cancelled_nest_id != null;
}

/**
 * Finished: the operation is complete or skipped, or the nest was cancelled. Run
 * counts never decide this: a nest whose runs all read as cut but whose operation
 * is still in progress or on hold is still open (it can still be held, resumed or
 * closed), it just has 0 runs left.
 */
export function nestIsFinished(entry: LaserNestEntry): boolean {
  return nestIsCancelled(entry) || FINISHED_OPERATION_STATUSES.has(entry.operation.status);
}

/** Open (still to cut) and held. */
export function nestIsHeld(entry: LaserNestEntry): boolean {
  return !nestIsFinished(entry) && entry.operation.status === 'on_hold';
}

/** Sheet grouping key: the shared spec line, or the "not specified" label. */
export function nestSheetLabel(nest: LaserNestInfo): string {
  return laserNestSpecLine(nest) || NO_SHEET_SPEC_LABEL;
}

function statusRank(status: string): number {
  if (status === 'in_progress') return 0;
  if (status === 'ready' || status === 'pending') return 1;
  if (status === 'on_hold') return 2;
  return 3;
}

/**
 * Default order: cutting now, then ready / pending, then on hold; inside each, the
 * most runs left first; ties keep routing order (sequence, then id). Pure: returns a
 * new array.
 */
export function sortNestEntries(entries: readonly LaserNestEntry[]): LaserNestEntry[] {
  return [...entries].sort((a, b) => {
    const byStatus = statusRank(a.operation.status) - statusRank(b.operation.status);
    if (byStatus !== 0) return byStatus;
    const byLeft = nestRunsLeft(b.nest) - nestRunsLeft(a.nest);
    if (byLeft !== 0) return byLeft;
    const bySeq = (a.operation.sequence ?? 0) - (b.operation.sequence ?? 0);
    if (bySeq !== 0) return bySeq;
    return a.nest.id - b.nest.id;
  });
}

export interface LaserNestSheetGroup {
  label: string;
  runsLeft: number;
  openNests: number;
}

export interface LaserNestRemainingSummary {
  /** Runs left across open nests. */
  runsLeft: number;
  /** Planned runs across every nest that is not cancelled. */
  runsPlanned: number;
  nestsOpen: number;
  /** Every nest that is not cancelled. */
  nestsTotal: number;
  cutting: number;
  held: number;
  finishedCount: number;
  /** Runs cut on the finished nests (completed runs, cancelled excluded). */
  finishedRunsCut: number;
  /** Open nests only, by sheet, most runs left first (then label). */
  bySheet: LaserNestSheetGroup[];
}

export function summarizeLaserNests(entries: readonly LaserNestEntry[]): LaserNestRemainingSummary {
  const summary: LaserNestRemainingSummary = {
    runsLeft: 0,
    runsPlanned: 0,
    nestsOpen: 0,
    nestsTotal: 0,
    cutting: 0,
    held: 0,
    finishedCount: 0,
    finishedRunsCut: 0,
    bySheet: [],
  };
  const sheets = new Map<string, LaserNestSheetGroup>();

  for (const entry of entries) {
    const cancelled = nestIsCancelled(entry);
    if (!cancelled) {
      summary.nestsTotal += 1;
      summary.runsPlanned += nonNegative(entry.nest.planned_runs);
    }
    if (nestIsFinished(entry)) {
      summary.finishedCount += 1;
      if (!cancelled) summary.finishedRunsCut += nonNegative(entry.nest.completed_runs);
      continue;
    }
    const left = nestRunsLeft(entry.nest);
    summary.nestsOpen += 1;
    summary.runsLeft += left;
    if (entry.operation.status === 'in_progress') summary.cutting += 1;
    if (entry.operation.status === 'on_hold') summary.held += 1;

    const label = nestSheetLabel(entry.nest);
    const group = sheets.get(label) ?? { label, runsLeft: 0, openNests: 0 };
    group.runsLeft += left;
    group.openNests += 1;
    sheets.set(label, group);
  }

  summary.bySheet = Array.from(sheets.values()).sort(
    (a, b) => b.runsLeft - a.runsLeft || a.label.localeCompare(b.label)
  );
  return summary;
}
