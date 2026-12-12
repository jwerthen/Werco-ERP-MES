/**
 * CrewStationKiosk — Unit Change Log PR 5b, the "Changed — verify" badge on the crew station.
 *
 * The crew card and the job screen SHOW the unverified change (label + title only, owner decision
 * Q4) and say who verifies it. The crew station NEVER offers a verify control (owner decision Q2):
 * a crew badge token cannot reach /part-change-log, and must not be made to. Fictitious data.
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
  id: 3,
  label: 'Weld Bay Kiosk',
  work_center_id: 7,
  work_center_code: 'WELD1',
  work_center_name: 'Weld Bay 1',
};

const ITEM: KioskCrewQueueItem = {
  operation_id: 31,
  work_order_id: 9,
  work_order_number: 'WO-ZZ-0006',
  part_number: 'ZZ-100-TEST-A',
  part_name: 'Test skid',
  operation_number: 'Op 10',
  operation_name: 'Skid Fit',
  work_center_id: 7,
  status: 'in_progress',
  quantity_ordered: 50,
  quantity_complete: 12,
  quantity_scrapped: 0,
  priority: 5,
  due_date: null,
  roster: [],
  unit_number: 'TU-1000-A',
  engineering_changes: [{ entry_id: 11, label: 'CL-0011', title: 'Widen slot on item 7-1' }],
};

function queueRes(item: KioskCrewQueueItem) {
  return { queue: [item], server_time: new Date().toISOString(), station: STATION };
}

function renderKiosk() {
  return render(
    <MemoryRouter initialEntries={['/kiosk?kiosk=1&station=3']}>
      <CrewStationKiosk />
    </MemoryRouter>
  );
}

async function openJobDetail() {
  fireEvent.click(await screen.findByRole('button', { name: /WO-ZZ-0006/i }));
  return screen.findByRole('region', { name: /job detail/i });
}

beforeEach(() => {
  jest.clearAllMocks();
  mocked.getStationToken.mockReturnValue('station-token');
  mocked.getStoredStation.mockReturnValue(STATION);
  mocked.getQueue.mockResolvedValue(queueRes(ITEM));
  mocked.getMyActiveJob.mockResolvedValue({ active_jobs: [] });
});

describe('CrewStationKiosk — changed, verify', () => {
  it('flags the crew card', async () => {
    renderKiosk();
    expect(await screen.findByTestId('kiosk-changed-chip')).toBeInTheDocument();
  });

  it('lists the change on the job screen, says who verifies, and offers no verify control', async () => {
    renderKiosk();
    const detail = await openJobDetail();
    const list = within(detail).getByTestId('kiosk-change-list');
    expect(list).toHaveTextContent('CL-0011');
    expect(list).toHaveTextContent('Widen slot on item 7-1');
    expect(list).toHaveTextContent(/Supervisor or Quality/);
    expect(within(detail).queryByRole('button', { name: /verify/i })).not.toBeInTheDocument();
  });

  it('renders no change list for an unflagged job', async () => {
    mocked.getQueue.mockResolvedValue(queueRes({ ...ITEM, engineering_changes: [] }));
    renderKiosk();
    const detail = await openJobDetail();
    expect(within(detail).queryByTestId('kiosk-change-list')).not.toBeInTheDocument();
  });
});

describe('CrewStationKiosk — PR 13 old-revision jobs (still read-only at the crew station)', () => {
  const OLD_ITEM: KioskCrewQueueItem = {
    ...ITEM,
    engineering_changes: [
      {
        entry_id: 11,
        label: 'CL-0011',
        title: 'Widen slot on item 7-1',
        status: 'needs_reconfirmation',
        revision: 'A',
      },
    ],
  };

  beforeEach(() => {
    mocked.getQueue.mockResolvedValue(queueRes(OLD_ITEM));
  });

  it('the crew card reads "(rev A job)"', async () => {
    renderKiosk();
    expect(await screen.findByTestId('kiosk-changed-chip')).toHaveTextContent('Changed — verify (rev A job)');
  });

  it('the job screen explains it and still offers no verify control', async () => {
    renderKiosk();
    const detail = await openJobDetail();
    const list = within(detail).getByTestId('kiosk-change-list');
    expect(list).toHaveTextContent('Recorded at rev A. Engineering is re-confirming it for the new revision');
    expect(within(detail).queryByRole('button', { name: /verify/i })).not.toBeInTheDocument();
  });
});
