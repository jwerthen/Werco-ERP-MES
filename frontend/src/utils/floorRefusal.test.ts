import {
  MSG_NO_LABOR_RECORDED,
  MSG_PREDECESSORS_INCOMPLETE,
  floorCheckInRefusal,
  floorCompleteRefusal,
  floorJobCardRefusal,
  nextStepForReason,
} from './floorRefusal';

const NOT_RELEASED =
  'This work order has not been released — release first. Work cannot start until a supervisor releases it.';
const WO_ON_HOLD =
  "This work order is on hold — work cannot start until a supervisor resumes it (Resume Work Order on the work order). Resuming or clearing an operation's hold does not lift it.";

describe('floorRefusal', () => {
  it('keeps the server start refusal verbatim and names who releases', () => {
    const copy = floorCheckInRefusal({
      start_blocked_reason: NOT_RELEASED,
      work_order_status: 'draft',
      clock_in_blockers: [NOT_RELEASED],
    });
    expect(copy?.reason).toBe(NOT_RELEASED);
    expect(copy?.nextStep).toMatch(/supervisor releases/i);
  });

  it('uses the predecessor gate text, not invented waiting copy', () => {
    const copy = floorCheckInRefusal({
      blocked_by_previous_operations: true,
      clock_in_blockers: [MSG_PREDECESSORS_INCOMPLETE],
    });
    expect(copy?.reason).toBe(MSG_PREDECESSORS_INCOMPLETE);
    expect(copy?.nextStep).toMatch(/earlier operations/i);
  });

  it('shows clock-in required on Complete from complete_blockers', () => {
    const copy = floorCompleteRefusal({
      complete_blockers: [MSG_NO_LABOR_RECORDED],
    });
    expect(copy?.reason).toBe(MSG_NO_LABOR_RECORDED);
    expect(copy?.nextStep).toMatch(/clock in/i);
  });

  it('prefers the work-order hold over a later complete blocker on the job card', () => {
    const copy = floorJobCardRefusal({
      start_blocked_reason: WO_ON_HOLD,
      work_order_status: 'on_hold',
      complete_blockers: [MSG_NO_LABOR_RECORDED],
    });
    expect(copy?.reason).toBe(WO_ON_HOLD);
  });

  it('does not paint a startable ready card with the Complete clock-in text', () => {
    expect(
      floorJobCardRefusal({
        status: 'ready',
        clock_in_blockers: [],
        complete_blockers: [MSG_NO_LABOR_RECORDED],
      })
    ).toBeNull();
  });

  it('names calibration as the next step for an out-of-cal gauge', () => {
    expect(nextStepForReason("Gauge 'Caliper' (CAL-1) is not calibration-current — use a current gauge or route this one to calibration")).toMatch(
      /calibration/i
    );
  });

  it('does not treat a later gauge expiry as a Complete refusal', () => {
    expect(
      floorCompleteRefusal({
        status: 'in_progress',
        complete_blockers: [],
        gauge_blocked_reason:
          "Gauge 'Caliper' (CAL-1) is not calibration-current — use a current gauge or route this one to calibration",
      })
    ).toBeNull();
  });
});
