import type { WorkOrderOperation } from '../types';
import {
  MANY_OPERATIONS_SEARCH_THRESHOLD,
  buildWorkOrderJumpMatches,
  filterWorkOrderJumpMatches,
  shouldShowWorkOrderJumpSearch,
} from './workOrderJumpSearch';

function op(overrides: Partial<WorkOrderOperation>): WorkOrderOperation {
  return {
    id: 1,
    sequence: 10,
    operation_number: 'Nest 1',
    name: 'Laser Cut - Housing-A',
    status: 'ready',
    ...overrides,
  } as WorkOrderOperation;
}

describe('workOrderJumpSearch', () => {
  const nestOp = op({
    id: 11,
    laser_nest: {
      id: 501,
      nest_name: 'Housing-A',
      cnc_number: '4101',
      cnc_file_name: 'Housing-A.nc',
      planned_runs: 8,
      completed_runs: 0,
      remaining_runs: 8,
      parts: [{ part_id: 9, part_number: 'WERCO-001-01', part_name: 'Housing blank' }],
    },
  });
  const otherNest = op({
    id: 12,
    operation_number: 'Nest 2',
    name: 'Laser Cut - Bracket-L',
    laser_nest: {
      id: 502,
      nest_name: 'Bracket-L',
      cnc_number: '4102',
      planned_runs: 4,
      completed_runs: 0,
      remaining_runs: 4,
    },
  });

  it('matches nest name, CNC number, program file, and part number', () => {
    const matches = buildWorkOrderJumpMatches([nestOp, otherNest]);
    expect(filterWorkOrderJumpMatches(matches, 'housing-a').map(m => m.nestId)).toEqual([501]);
    expect(filterWorkOrderJumpMatches(matches, '4102').map(m => m.nestId)).toEqual([502]);
    expect(filterWorkOrderJumpMatches(matches, 'Housing-A.nc').map(m => m.nestId)).toEqual([501]);
    expect(filterWorkOrderJumpMatches(matches, 'WERCO-001-01').map(m => m.nestId)).toEqual([501]);
  });

  it('returns no rows until the user types, and ignores cancelled nests', () => {
    const cancelled = op({
      id: 13,
      cancelled_nest_id: 99,
      laser_nest: { id: 503, nest_name: 'Gone', cnc_number: '4199', planned_runs: 1, completed_runs: 0, remaining_runs: 1 },
    });
    const matches = buildWorkOrderJumpMatches([nestOp, cancelled]);
    expect(matches).toHaveLength(1);
    expect(filterWorkOrderJumpMatches(matches, '   ')).toEqual([]);
    expect(filterWorkOrderJumpMatches(matches, 'nope')).toEqual([]);
  });

  it('shows on any nest job and on a long routing, not on a short one', () => {
    expect(shouldShowWorkOrderJumpSearch([nestOp])).toBe(true);
    const short = Array.from({ length: MANY_OPERATIONS_SEARCH_THRESHOLD - 1 }, (_, i) =>
      op({ id: 100 + i, laser_nest: undefined, name: `Step ${i}` })
    );
    expect(shouldShowWorkOrderJumpSearch(short)).toBe(false);
    expect(shouldShowWorkOrderJumpSearch([...short, op({ id: 200, laser_nest: undefined, name: 'Last' })])).toBe(true);
  });
});
