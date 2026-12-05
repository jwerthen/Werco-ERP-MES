import { findSingleJobConflict, openJobLabel, singleJobConflictDialog } from './singleJobConflict';

const job = (overrides = {}) => ({
  time_entry_id: 1,
  work_center_id: 4,
  operation_id: 900,
  entry_type: 'run',
  single_job_work_center: true,
  work_order_number: 'WO-1042',
  operation_number: '20',
  operation_name: 'Bend',
  ...overrides,
});

describe('findSingleJobConflict', () => {
  it('finds an open job on the same single-job work center', () => {
    expect(findSingleJobConflict([job()], 4, 901)?.time_entry_id).toBe(1);
  });

  it('ignores other work centers, non-single-job machines, the same operation and break/downtime', () => {
    expect(findSingleJobConflict([job({ work_center_id: 5 })], 4, 901)).toBeNull();
    expect(findSingleJobConflict([job({ single_job_work_center: false })], 4, 901)).toBeNull();
    expect(findSingleJobConflict([job({ single_job_work_center: undefined })], 4, 901)).toBeNull();
    expect(findSingleJobConflict([job()], 4, 900)).toBeNull();
    expect(findSingleJobConflict([job({ entry_type: 'break' })], 4, 901)).toBeNull();
    expect(findSingleJobConflict([job({ entry_type: 'downtime' })], 4, 901)).toBeNull();
    expect(findSingleJobConflict([job()], null, 901)).toBeNull();
    expect(findSingleJobConflict(undefined, 4, 901)).toBeNull();
  });
});

describe('copy', () => {
  it('labels the job and words the dialog', () => {
    expect(openJobLabel(job())).toBe('WO-1042 · Op 20 Bend');
    expect(singleJobConflictDialog(job()).title).toBe('Clock out of WO-1042 · Op 20 Bend first?');
  });
});
