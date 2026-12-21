import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../../services/api';
import WorkOrderBatchStatus from './WorkOrderBatchStatus';
import type { WorkOrderBatchStatus as WorkOrderBatchStatusPayload } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    bulkReleaseWorkOrders: jest.fn(),
  },
}));

const mockedApi = api as jest.Mocked<typeof api>;

const BATCH: WorkOrderBatchStatusPayload = {
  batch_id: 4,
  member_role: 'unit',
  release_group: null,
  members: [
    {
      work_order_id: 23,
      work_order_number: 'WO-WELD',
      member_role: 'batch_child',
      release_group: 'WELD-SUB',
      status: 'draft',
      operation_count: 0,
      operations_complete: 0,
      operation_progress_percent: 0,
    },
  ],
};

const CURRENT = {
  id: 42,
  work_order_number: 'WO-UNIT',
  status: 'draft',
  unit_number: '1',
  operation_count: 1,
  operations_complete: 0,
  operation_progress_percent: 0,
};

beforeEach(() => {
  jest.clearAllMocks();
});

it('names each refused draft and the server reason on a partial release', async () => {
  mockedApi.bulkReleaseWorkOrders.mockResolvedValue({
    released_count: 1,
    error_count: 1,
    results: [
      { work_order_id: 42, work_order_number: 'WO-UNIT', status: 'released', detail: null },
      {
        work_order_id: 23,
        work_order_number: 'WO-WELD',
        status: 'error',
        detail: 'Work order must have at least one operation',
      },
    ],
  });
  const onReleased = jest.fn();
  render(
    <MemoryRouter>
      <WorkOrderBatchStatus batch={BATCH} currentWorkOrder={CURRENT} canRelease onReleased={onReleased} />
    </MemoryRouter>
  );

  fireEvent.click(screen.getByRole('button', { name: 'Release all draft jobs' }));
  fireEvent.click(screen.getByRole('button', { name: 'Confirm release 2' }));

  expect(await screen.findByRole('alert')).toHaveTextContent('Released 1 draft job. 1 could not be released.');
  expect(screen.getByText('WO-WELD: Work order must have at least one operation')).toBeInTheDocument();
  expect(onReleased).toHaveBeenCalledTimes(1);
});

it('does not reload the previous job after the open work order changes', async () => {
  let resolveRelease: (value: {
    released_count: number;
    error_count: number;
    results: [];
  }) => void = () => undefined;
  mockedApi.bulkReleaseWorkOrders.mockImplementation(
    () =>
      new Promise((resolve) => {
        resolveRelease = resolve;
      })
  );
  const onReleased = jest.fn();
  const view = render(
    <MemoryRouter>
      <WorkOrderBatchStatus batch={BATCH} currentWorkOrder={CURRENT} canRelease onReleased={onReleased} />
    </MemoryRouter>
  );

  fireEvent.click(screen.getByRole('button', { name: 'Release all draft jobs' }));
  fireEvent.click(screen.getByRole('button', { name: 'Confirm release 2' }));
  await waitFor(() => expect(mockedApi.bulkReleaseWorkOrders).toHaveBeenCalled());
  expect(screen.queryByRole('link', { name: /Weld-sub/ })).not.toBeInTheDocument();

  view.rerender(
    <MemoryRouter>
      <WorkOrderBatchStatus
        batch={BATCH}
        currentWorkOrder={{ ...CURRENT, id: 23, work_order_number: 'WO-WELD', unit_number: null }}
        canRelease
        onReleased={onReleased}
      />
    </MemoryRouter>
  );

  resolveRelease({ released_count: 2, error_count: 0, results: [] });
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Released 2 draft jobs in Batch #4.'));
  expect(onReleased).not.toHaveBeenCalled();
});
