import React from 'react';
import { render, screen } from '@testing-library/react';
import KioskCrewJobCard from './KioskCrewJobCard';
import { KioskCrewQueueItem } from './kioskConstants';
import type { WorkOrderBatchStatus } from '../../types';

const NOW_MS = Date.parse('2026-12-18T18:00:00Z');

const ITEM: KioskCrewQueueItem = {
  operation_id: 31,
  work_order_id: 9,
  work_order_number: 'WO-20261219-004',
  unit_number: '1',
  part_number: 'M3-HSG-STATUS',
  part_name: 'Miratech Housing',
  operation_number: '10',
  operation_name: 'Skid Fit',
  work_center_id: 10,
  status: 'ready',
  quantity_ordered: 1,
  quantity_complete: 0,
  priority: 5,
  due_date: null,
  roster: [],
};

const BATCH: WorkOrderBatchStatus = {
  batch_id: 1,
  member_role: 'unit',
  release_group: null,
  members: [
    {
      work_order_id: 7,
      work_order_number: 'WO-20261219-001',
      member_role: 'batch_child',
      release_group: 'BRAKE',
      status: 'complete',
      unit_number: null,
      operation_count: 1,
      operations_complete: 1,
      operation_progress_percent: 100,
    },
    {
      work_order_id: 8,
      work_order_number: 'WO-20261219-002',
      member_role: 'batch_child',
      release_group: 'ROLL',
      status: 'in_progress',
      unit_number: null,
      operation_count: 1,
      operations_complete: 0,
      operation_progress_percent: 40,
    },
    {
      work_order_id: 9,
      work_order_number: 'WO-20261219-003',
      member_role: 'batch_child',
      release_group: 'WELD-SUB',
      status: 'draft',
      unit_number: null,
      operation_count: 1,
      operations_complete: 0,
      operation_progress_percent: 0,
    },
    {
      work_order_id: 11,
      work_order_number: 'WO-20261219-005',
      member_role: 'unit',
      release_group: null,
      status: 'released',
      unit_number: '2',
      operation_count: 3,
      operations_complete: 0,
      operation_progress_percent: 0,
    },
  ],
};

describe('KioskCrewJobCard batch status', () => {
  it('shows child status under the unit badge on a unit traveler', () => {
    render(<KioskCrewJobCard item={{ ...ITEM, batch: BATCH }} nowMs={NOW_MS} onSelect={jest.fn()} />);
    const list = screen.getByRole('list', { name: 'Batch job status' });
    expect(list).toHaveTextContent('Brake');
    expect(list).toHaveTextContent('Complete');
    expect(list).toHaveTextContent('Roll');
    expect(list).toHaveTextContent('In progress');
    expect(list).toHaveTextContent('Weld-sub');
    expect(list).toHaveTextContent('Not started');
    expect(list).not.toHaveTextContent('Unit 2');
  });

  it('labels a cancelled child Cancelled on the unit traveler', () => {
    render(
      <KioskCrewJobCard
        item={{
          ...ITEM,
          batch: {
            ...BATCH,
            members: BATCH.members.map(member =>
              member.release_group === 'BRAKE' ? { ...member, status: 'cancelled' } : member
            ),
          },
        }}
        nowMs={NOW_MS}
        onSelect={jest.fn()}
      />
    );
    const list = screen.getByRole('list', { name: 'Batch job status' });
    expect(list).toHaveTextContent('Brake · Cancelled');
    expect(list).not.toHaveTextContent('Brake · Complete');
  });

  it('does not list units on a batch-child card', () => {
    render(
      <KioskCrewJobCard
        item={{ ...ITEM, unit_number: null, batch: { ...BATCH, member_role: 'batch_child', release_group: 'BRAKE' } }}
        nowMs={NOW_MS}
        onSelect={jest.fn()}
      />
    );
    expect(screen.queryByRole('list', { name: 'Batch job status' })).not.toBeInTheDocument();
  });

  it('renders nothing when the job is not in a batch', () => {
    render(<KioskCrewJobCard item={ITEM} nowMs={NOW_MS} onSelect={jest.fn()} />);
    expect(screen.queryByRole('list', { name: 'Batch job status' })).not.toBeInTheDocument();
  });
});
