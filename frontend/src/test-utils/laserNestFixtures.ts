import type { LaserNestInfo, WorkOrderOperation } from '../types';
import type { LaserNestEntry } from '../components/laser/laserNestRemaining';

/** A nest + its operation for the laser nest cut-list tests. Ids are unique per call. */
let nextId = 1;
export function nestEntry(
  status: string,
  nest: Partial<LaserNestInfo> = {},
  op: Partial<WorkOrderOperation> = {}
): LaserNestEntry {
  const id = nextId++;
  const planned = nest.planned_runs ?? 10;
  const completed = nest.completed_runs ?? 0;
  return {
    operation: { id: 1000 + id, sequence: id * 10, status, ...op } as WorkOrderOperation,
    nest: {
      id,
      nest_name: `N-${id}`,
      cnc_number: `C${id}`,
      planned_runs: planned,
      completed_runs: completed,
      remaining_runs: planned - completed,
      material: 'A36',
      thickness: '0.250',
      sheet_size: '120 x 60',
      ...nest,
    } as LaserNestInfo,
  };
}
