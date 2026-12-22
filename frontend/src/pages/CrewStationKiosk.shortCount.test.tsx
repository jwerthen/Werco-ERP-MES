/**
 * Crew-station short counts after Finish job was removed: a short stays open,
 * scrap needs a reason, recording the remaining good auto-finishes, and
 * sign-out leaves remaining quantity for the next operator.
 */

import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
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

const ROSTER = [
  {
    time_entry_id: 501,
    user_id: 11,
    operator_name: 'Bob T',
    employee_id: 'E011',
    entry_type: 'run',
    clock_in: '2026-11-07T15:00:00Z',
  },
];

const ITEM: KioskCrewQueueItem = {
  operation_id: 31,
  work_order_id: 9,
  work_order_number: 'WO-2026-0142',
  part_number: 'PN-7731',
  part_name: 'Weldment, frame',
  operation_number: '20',
  operation_name: 'Weld',
  work_center_id: 7,
  status: 'in_progress',
  quantity_ordered: 10,
  quantity_complete: 4,
  quantity_scrapped: 0,
  upstream_quantity_short: 0,
  quantity_good_ceiling: 10,
  quantity_unaccounted: 6,
  priority: 5,
  due_date: null,
  roster: ROSTER,
};

const queueWith = (item: KioskCrewQueueItem) => ({
  queue: [item],
  server_time: new Date().toISOString(),
  station: STATION,
  scrap_reason_codes: [],
});

const BOB_MINT = { access_token: 'op-token-bob', user: { id: 11, full_name: 'Bob T', employee_id: 'E011' } };

function renderKiosk() {
  return render(
    <MemoryRouter initialEntries={['/kiosk?kiosk=1&station=3']}>
      <CrewStationKiosk />
    </MemoryRouter>
  );
}

function scanBadge(id: string) {
  id.split('').forEach(key => fireEvent.keyDown(window, { key }));
  fireEvent.keyDown(window, { key: 'Enter' });
}

async function openRecordPieces() {
  fireEvent.click(await screen.findByRole('button', { name: /WO-2026-0142/i }));
  await screen.findByRole('region', { name: /job detail/i });
  fireEvent.click(screen.getByRole('button', { name: /record pieces/i }));
  await screen.findByRole('region', { name: /enter Employee ID to report production/i });
  scanBadge('E011');
  await screen.findByTestId('kiosk-qty-good');
}

function key(digits: string) {
  for (const d of digits) fireEvent.click(screen.getByTestId(`kiosk-key-${d}`));
}

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
  mocked.getStationToken.mockReturnValue('station-token');
  mocked.getStoredStation.mockReturnValue(STATION);
  mocked.getQueue.mockResolvedValue(queueWith(ITEM));
  mocked.getMyActiveJob.mockResolvedValue({ active_jobs: [] });
  mocked.mintBadgeToken.mockResolvedValue(BOB_MINT);
});

describe('CrewStationKiosk — short count without Finish job', () => {
  it('does not offer Finish job, and a short record stays on the job', async () => {
    mocked.reportProduction.mockResolvedValue({
      operation: { id: 31, status: 'in_progress', quantity_complete: 8, quantity_scrapped: 0, quantity_ordered: 10 },
    });
    renderKiosk();
    await openRecordPieces();

    expect(screen.queryByTestId('kiosk-qty-finish')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /finish job/i })).not.toBeInTheDocument();

    key('4');
    fireEvent.click(screen.getByTestId('kiosk-qty-confirm'));

    await waitFor(() =>
      expect(mocked.reportProduction).toHaveBeenCalledWith('op-token-bob', 31, {
        request_id: expect.any(String),
        quantity_complete_delta: 4,
        quantity_scrapped_delta: 0,
        source: 'kiosk',
      })
    );
    expect(mocked.completeOperation).not.toHaveBeenCalled();
    expect(await screen.findByRole('region', { name: /job detail/i })).toBeInTheDocument();
  });

  it('scrap still requires a reason before Record', async () => {
    renderKiosk();
    await openRecordPieces();
    fireEvent.click(screen.getByTestId('kiosk-qty-scrap'));
    key('2');
    expect(screen.getByTestId('kiosk-qty-confirm')).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Material defect' }));
    expect(screen.getByTestId('kiosk-qty-confirm')).toBeEnabled();
  });

  it('recording the remaining good auto-finishes and does not call complete', async () => {
    mocked.reportProduction.mockResolvedValue({
      operation_completed: true,
      operation: { id: 31, status: 'complete', quantity_complete: 10, quantity_scrapped: 0, quantity_ordered: 10 },
    });
    renderKiosk();
    await openRecordPieces();
    key('6');
    fireEvent.click(screen.getByTestId('kiosk-qty-confirm'));

    await waitFor(() => expect(mocked.reportProduction).toHaveBeenCalled());
    expect(mocked.completeOperation).not.toHaveBeenCalled();
    expect(await screen.findByText(/operation completed/i)).toBeInTheDocument();
  });

  it('LEAVE clocks the operator out and leaves remaining quantity on the job', async () => {
    mocked.clockOut.mockResolvedValue({ operation_status: 'in_progress' });
    renderKiosk();
    fireEvent.click(await screen.findByRole('button', { name: /WO-2026-0142/i }));
    await screen.findByRole('region', { name: /job detail/i });
    fireEvent.click(screen.getByRole('button', { name: /join \/ leave/i }));
    await screen.findByText(/enter Employee ID to join or leave/i);
    scanBadge('E011');
    expect(await screen.findByText(/clock out — bob t/i)).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('kiosk-qty-confirm'));

    await waitFor(() => expect(mocked.clockOut).toHaveBeenCalled());
    expect(mocked.completeOperation).not.toHaveBeenCalled();
    expect(await screen.findByText(/^Bob T clocked out$/)).toBeInTheDocument();
    expect(await screen.findByRole('region', { name: /job detail/i })).toBeInTheDocument();
  });
});
