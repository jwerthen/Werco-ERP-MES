/**
 * Crew-station lost production reports: no confirmation banner, the original
 * request id is replayed on the next Employee ID scan, and retries do not
 * double-count.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import CrewStationKiosk from './CrewStationKiosk';
import * as kioskClient from '../services/kioskStationClient';
import { KioskApiError } from '../services/kioskStationClient';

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
    reportProduction: jest.fn(),
    getOperation: jest.fn(),
  };
});

const mocked = kioskClient as jest.Mocked<typeof kioskClient>;

const STATION = {
  id: 3,
  label: 'Laser kiosk',
  work_center_id: 7,
  work_center_code: 'LAS-01',
  work_center_name: 'Ermaksan 6KW',
};

const BOB_MINT = { access_token: 'op-token-bob', user: { id: 11, full_name: 'Bob T', employee_id: 'E011' } };
const ANN_MINT = { access_token: 'op-token-ann', user: { id: 22, full_name: 'Ann R', employee_id: 'E022' } };

const REPORT = {
  operatorId: 11,
  operationId: 2299,
  body: { request_id: 'original-report-2299', quantity_complete_delta: 2, quantity_scrapped_delta: 0, source: 'kiosk' },
};

const PIECES = {
  key: 'user:11|op:2300',
  label: 'Levi Barnes · WO-20261209-002 · Nest 30 Laser Cut - 06768',
  pieces: 1,
  requestId: 'original-pieces-2300',
  lockedPieces: 1,
  identity: { operatorId: 11, operationId: 2300 },
};

function renderKiosk() {
  return render(
    <MemoryRouter initialEntries={['/kiosk?kiosk=1&station=3']}>
      <CrewStationKiosk />
    </MemoryRouter>
  );
}

function scanBadge(id: string) {
  id.split('').forEach((key) => fireEvent.keyDown(window, { key }));
  fireEvent.keyDown(window, { key: 'Enter' });
}

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
  mocked.getStationToken.mockReturnValue('station-token');
  mocked.getStoredStation.mockReturnValue(STATION);
  mocked.getQueue.mockResolvedValue({ queue: [], held: [], server_time: new Date().toISOString(), station: STATION } as never);
  mocked.getMyActiveJob.mockResolvedValue({ active_jobs: [] });
  mocked.mintBadgeToken.mockResolvedValue(BOB_MINT as never);
  mocked.reportProduction.mockResolvedValue({ replayed: true } as never);
  mocked.getOperation.mockResolvedValue({ operation: { id: 2299, status: 'complete' } } as never);
});

test('a pending report does not trap the board behind a confirmation banner', async () => {
  sessionStorage.setItem('kiosk_production_unconfirmed_crew', JSON.stringify(REPORT));
  sessionStorage.setItem('kiosk_onetap_pending_crew', JSON.stringify(PIECES));
  renderKiosk();

  await screen.findByText(/queue · \d+ job/i);
  expect(screen.queryByRole('button', { name: 'Check original report' })).not.toBeInTheDocument();
  expect(screen.queryByText(/Production report needs confirmation/i)).not.toBeInTheDocument();
  expect(sessionStorage.getItem('kiosk_production_unconfirmed_crew')).not.toBeNull();
});

test('the original operator scanning at the board replays the original report id', async () => {
  sessionStorage.setItem('kiosk_production_unconfirmed_crew', JSON.stringify(REPORT));
  renderKiosk();
  await screen.findByText(/queue · \d+ job/i);

  scanBadge('E011');
  await waitFor(() => expect(mocked.reportProduction).toHaveBeenCalledWith('op-token-bob', 2299, REPORT.body));
  await waitFor(() => expect(sessionStorage.getItem('kiosk_production_unconfirmed_crew')).toBeNull());
});

test('another Employee ID does not claim the original report', async () => {
  sessionStorage.setItem('kiosk_production_unconfirmed_crew', JSON.stringify(REPORT));
  mocked.mintBadgeToken.mockResolvedValue(ANN_MINT as never);
  renderKiosk();
  await screen.findByText(/queue · \d+ job/i);

  scanBadge('E022');
  await waitFor(() => expect(mocked.mintBadgeToken).toHaveBeenCalled());
  expect(mocked.reportProduction).not.toHaveBeenCalled();
  expect(JSON.parse(sessionStorage.getItem('kiosk_production_unconfirmed_crew')!)).toEqual(REPORT);
});

test('a terminal refusal after the receipt lookup clears the pending report without a Clear button', async () => {
  sessionStorage.setItem('kiosk_production_unconfirmed_crew', JSON.stringify(REPORT));
  mocked.reportProduction.mockRejectedValue(
    new KioskApiError(400, 'Operation must be in progress to add completed quantity', 'Operation must be in progress to add completed quantity')
  );
  renderKiosk();
  await screen.findByText(/queue · \d+ job/i);

  scanBadge('E011');
  await waitFor(() => expect(mocked.reportProduction).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole('button', { name: 'Clear unconfirmed report' })).not.toBeInTheDocument();
  await waitFor(() => expect(sessionStorage.getItem('kiosk_production_unconfirmed_crew')).toBeNull());
});

test('a 404 does not drop the pending report because it does not prove the original failed', async () => {
  sessionStorage.setItem('kiosk_production_unconfirmed_crew', JSON.stringify(REPORT));
  mocked.reportProduction.mockRejectedValue(new KioskApiError(404, 'Operation not found', 'Operation not found'));
  renderKiosk();
  await screen.findByText(/queue · \d+ job/i);

  scanBadge('E011');
  await waitFor(() => expect(mocked.reportProduction).toHaveBeenCalledTimes(1));
  expect(sessionStorage.getItem('kiosk_production_unconfirmed_crew')).not.toBeNull();
});

test('pending one-tap pieces replay under the original Employee ID without a confirmation banner', async () => {
  sessionStorage.setItem('kiosk_onetap_pending_crew', JSON.stringify(PIECES));
  renderKiosk();
  await screen.findByText(/queue · \d+ job/i);
  expect(screen.queryByRole('button', { name: 'Check original pieces' })).not.toBeInTheDocument();

  scanBadge('E011');
  await waitFor(() =>
    expect(mocked.reportProduction).toHaveBeenCalledWith('op-token-bob', 2300, {
      request_id: 'original-pieces-2300',
      quantity_complete_delta: 1,
      quantity_scrapped_delta: 0,
      source: 'kiosk',
    })
  );
});
