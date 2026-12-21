/**
 * Inline "why can't I..." copy for floor Check In / Complete.
 *
 * The REASON is always a server string, verbatim: `start_blocked_reason`,
 * `clock_in_blockers`, `complete_blockers`, or `steps_incomplete_reason`.
 * Gauge currency is a recording-time refusal (`GAUGE_OUT_OF_CAL` on the steps
 * panel), not a completion gate — a later expiry of a gauge that was current
 * when the measurement was recorded does not stop Complete. This helper only
 * picks which server string to show and the NEXT STEP / who can clear it.
 * Rewording a gating refusal is a compliance bug.
 */

import { startBlockKind } from './startBlock';

export const MSG_PREDECESSORS_INCOMPLETE = 'Previous operations must be completed first';
export const MSG_NO_LABOR_RECORDED =
  'Clock in to this operation before completing it — no one has clocked in to it yet.';
export const MSG_ON_HOLD_CANNOT_COMPLETE = 'Operation is on hold and cannot be completed';
export const MSG_NOT_READY_TO_START = 'Operation is not ready to start';
export const MSG_STEPS_INCOMPLETE =
  'Required process-sheet steps are missing conforming records for this operation';

export interface FloorRefusalFields {
  start_blocked_reason?: string | null;
  work_order_status?: string | null;
  clock_in_blockers?: string[] | null;
  complete_blockers?: string[] | null;
  gauge_blocked_reason?: string | null;
  steps_incomplete_reason?: string | null;
  blocked_by_previous_operations?: boolean;
  status?: string | null;
}

export interface FloorRefusalCopy {
  reason: string;
  nextStep: string;
}

const ALREADY_CLOCKED_IN = 'You are already clocked in to this operation.';

export function nextStepForReason(
  reason: string,
  workOrderStatus?: string | null
): string {
  const kind = startBlockKind(workOrderStatus, reason);
  if (kind === 'draft') return 'A supervisor releases this work order.';
  if (kind === 'on_hold' && /work order is on hold/i.test(reason)) {
    return 'A supervisor resumes the work order (Resume Work Order).';
  }
  if (reason === MSG_PREDECESSORS_INCOMPLETE || /previous operations must be completed first/i.test(reason)) {
    return 'Finish the earlier operations first, or ask a supervisor.';
  }
  if (
    reason === MSG_ON_HOLD_CANNOT_COMPLETE ||
    reason === MSG_NOT_READY_TO_START ||
    /operation is on hold/i.test(reason)
  ) {
    return 'Clear the hold (Clear Hold on the desk, Resume on the kiosk) before starting or completing.';
  }
  if (reason === MSG_NO_LABOR_RECORDED || /clock in to this operation before completing/i.test(reason)) {
    return 'Clock in to this operation first.';
  }
  if (/not calibration-current/i.test(reason) || /GAUGE_OUT_OF_CAL/i.test(reason)) {
    return 'Use a current gauge, or send this one to calibration.';
  }
  if (reason === MSG_STEPS_INCOMPLETE || /required process-sheet steps/i.test(reason)) {
    return 'Record the required process steps first.';
  }
  return 'Ask a supervisor to clear this before you continue.';
}

function firstUsable(reasons: string[] | null | undefined, skip: string[] = []): string | null {
  if (!reasons) return null;
  for (const reason of reasons) {
    const text = String(reason || '').trim();
    if (!text) continue;
    if (skip.includes(text)) continue;
    return text;
  }
  return null;
}

/** Why Check In / Clock in is refused on this row, or null. */
export function floorCheckInRefusal(row: FloorRefusalFields): FloorRefusalCopy | null {
  const start = String(row.start_blocked_reason ?? '').trim();
  if (start) {
    return { reason: start, nextStep: nextStepForReason(start, row.work_order_status) };
  }
  const fromGate = firstUsable(row.clock_in_blockers, [ALREADY_CLOCKED_IN]);
  if (fromGate) {
    return { reason: fromGate, nextStep: nextStepForReason(fromGate, row.work_order_status) };
  }
  if (row.blocked_by_previous_operations) {
    return {
      reason: MSG_PREDECESSORS_INCOMPLETE,
      nextStep: nextStepForReason(MSG_PREDECESSORS_INCOMPLETE, row.work_order_status),
    };
  }
  if (String(row.status ?? '').toLowerCase() === 'on_hold') {
    return {
      reason: MSG_NOT_READY_TO_START,
      nextStep: nextStepForReason(MSG_NOT_READY_TO_START, row.work_order_status),
    };
  }
  return null;
}

/** Why Complete is refused on this row, or null. */
export function floorCompleteRefusal(row: FloorRefusalFields): FloorRefusalCopy | null {
  const fromGate = firstUsable(row.complete_blockers);
  if (fromGate) {
    return { reason: fromGate, nextStep: nextStepForReason(fromGate, row.work_order_status) };
  }
  const steps = String(row.steps_incomplete_reason ?? '').trim();
  if (steps) {
    return { reason: steps, nextStep: nextStepForReason(steps, row.work_order_status) };
  }
  return null;
}

/**
 * Job-card reason: start refusal first, then a completion gate that is not
 * merely "clock in first". A startable READY card is a Check In action —
 * showing the Complete verb's labor text there would mark every ready job.
 */
export function floorJobCardRefusal(row: FloorRefusalFields): FloorRefusalCopy | null {
  const checkIn = floorCheckInRefusal(row);
  if (checkIn) return checkIn;
  const complete = floorCompleteRefusal(row);
  if (!complete) return null;
  if (complete.reason === MSG_NO_LABOR_RECORDED) {
    const status = String(row.status ?? '').toLowerCase();
    if (status === 'ready' || status === 'pending' || status === '') return null;
  }
  return complete;
}

export function viewerSeesQualificationAlerts(role?: string | null, isSuperuser?: boolean): boolean {
  if (isSuperuser) return true;
  const value = String(role ?? '').toLowerCase();
  return value === 'admin' || value === 'manager' || value === 'supervisor' || value === 'quality' || value === 'platform_admin';
}
