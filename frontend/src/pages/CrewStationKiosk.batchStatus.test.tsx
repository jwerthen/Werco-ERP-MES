/**
 * Crew job detail shows the same batch-child status as the board card.
 */
import React from 'react';
import { render, screen, fireEvent, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import CrewStationKiosk from './CrewStationKiosk';
import * as kioskClient from '../services/kioskStationClient';
import type { KioskCrewQueueItem } from '../components/kiosk/kioskConstants';

jest.mock('../services/kioskStationClient', () => {
  const actual = jest.requireActual('../services/kioskStationClient');
  return {
    __esModule: true,
    ...actual,
    getStationToken: jest.fn(),
    setStationToken: jest.fn(),
    clearStationToken: jest.fn(),
    getStoredStation: jest.fn(),
    stationLogin: jest.fn(),
    getQueue: jest.fn(),
    mintBadgeToken: jest.fn(),
    getMyActiveJob: jest.fn(),
    clockIn: jest.fn(),
    clockOut: jest.fn(),
    reportProduction: jest.fn(),
    reduceProduction: jest.fn(),
    completeOperation: jest.fn(),
    holdOperation: jest.fn(),
  };
});

const mocked = kioskClient as jest.Mocked<typeof kioskClient>;

const STATION = {
  id: 1,
  label: 'Assembly Status Demo',
  work_center_id: 10,
  work_center_code: 'ASM-01',
  work_center_name: 'Assembly',
};

const ITEM: KioskCrewQueueItem = {
  operation_id: 31,
  work_order_id: 10,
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
  batch: {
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
    ],
  },
};

beforeEach(() => {
  jest.clearAllMocks();
  mocked.getStationToken.mockReturnValue('station-token');
  mocked.getStoredStation.mockReturnValue(STATION);
  mocked.getQueue.mockResolvedValue({ queue: [ITEM], server_time: new Date().toISOString(), station: STATION });
  mocked.getMyActiveJob.mockResolvedValue({ active_jobs: [] });
});

describe('CrewStationKiosk batch status', () => {
  it('shows Brake, Roll and Weld-sub under the unit badge on job detail', async () => {
    render(
      <MemoryRouter initialEntries={['/kiosk?kiosk=1&station=1']}>
        <CrewStationKiosk />
      </MemoryRouter>
    );
    fireEvent.click(await screen.findByRole('button', { name: /WO-20261219-004/i }));
    const detail = await screen.findByRole('region', { name: /job detail/i });
    const list = within(detail).getByRole('list', { name: 'Batch job status' });
    expect(list).toHaveTextContent('Brake');
    expect(list).toHaveTextContent('Complete');
    expect(list).toHaveTextContent('Roll');
    expect(list).toHaveTextContent('In progress');
    expect(list).toHaveTextContent('Weld-sub');
    expect(list).toHaveTextContent('Not started');
  });
});
