/**
 * The clock-in / JOIN pre-check shared by every floor screen (OperatorKiosk, CrewStationKiosk,
 * Time Clock, Check In): before an operator clocks in at a SINGLE-JOB work center (one an Admin
 * listed in Admin → Labor AI; none by default, owner ruling 2026-12-07), find a labor entry they
 * still have open at that same work center, so the screen can ask "Clock out of {op} first?"
 * instead of silently leaving two clocks running on one machine.
 *
 * Pure. The server flags each open job with `single_job_work_center`; this never guesses one.
 * Break / downtime entries are not job clocks and never conflict.
 */
import { formatOperationLabel, hasOperationNumber } from './operationLabel';

export interface OpenJobLike {
  time_entry_id: number;
  work_center_id?: number | null;
  operation_id?: number | null;
  entry_type?: string | null;
  single_job_work_center?: boolean | null;
  work_order_number?: string | null;
  operation_number?: string | null;
  operation_name?: string | null;
}

const NON_JOB_ENTRY_TYPES = new Set(['break', 'downtime']);

/**
 * The open job that would share a single-job machine with a new clock-in, or null.
 * `targetOperationId` skips the operation being clocked in to (re-joining it is not a conflict).
 */
export function findSingleJobConflict<T extends OpenJobLike>(
  openJobs: ReadonlyArray<T> | null | undefined,
  workCenterId: number | null | undefined,
  targetOperationId?: number | null
): T | null {
  if (!openJobs || workCenterId == null) return null;
  return (
    openJobs.find(
      job =>
        job.single_job_work_center === true &&
        job.work_center_id === workCenterId &&
        !NON_JOB_ENTRY_TYPES.has(String(job.entry_type ?? '')) &&
        (targetOperationId == null || job.operation_id !== targetOperationId)
    ) ?? null
  );
}

/** "WO-1234 · Op 20 Bend" for the dialog. */
export function openJobLabel(job: OpenJobLike): string {
  const name = (job.operation_name || '').trim();
  const op = hasOperationNumber(job.operation_number)
    ? `${formatOperationLabel(job.operation_number)}${name ? ` ${name}` : ''}`
    : name || 'the open job';
  return job.work_order_number ? `${job.work_order_number} · ${op}` : op;
}

/** The ConfirmDialog copy, one source for every screen. */
export function singleJobConflictDialog(job: OpenJobLike): { title: string; message: string } {
  const label = openJobLabel(job);
  return {
    title: `Clock out of ${label} first?`,
    message: `You are still clocked in to ${label} on this machine, which runs one job at a time.\n\nClock out first, or keep both clocks running.`,
  };
}
