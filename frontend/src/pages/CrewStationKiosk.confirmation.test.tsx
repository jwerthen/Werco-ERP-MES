/**
 * Crew-station pending confirmation: each banner owns its badge scan, a
 * committed receipt clears even after the operation leaves IN_PROGRESS, and a
 * refused uncommitted check can be cleared without posting quantities.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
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

test('checking original pieces posts that banner operation, not the other pending report', async () => {
  sessionStorage.setItem('kiosk_production_unconfirmed_crew', JSON.stringify(REPORT));
  sessionStorage.setItem('kiosk_onetap_pending_crew', JSON.stringify(PIECES));
  renderKiosk();

  expect(await screen.findByRole('button', { name: 'Check original report' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Check original pieces' }));
  expect(screen.getByRole('button', { name: 'Check original report' })).toBeDisabled();
  expect(screen.getByText(/Nest 30 Laser Cut - 06768 · 1 piece · operation 2300/)).toBeInTheDocument();

  scanBadge('E011');
  await waitFor(() => expect(mocked.reportProduction).toHaveBeenCalledTimes(1));
  expect(mocked.reportProduction).toHaveBeenCalledWith('op-token-bob', 2300, {
    request_id: 'original-pieces-2300',
    quantity_complete_delta: 1,
    quantity_scrapped_delta: 0,
    source: 'kiosk',
  });
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Check original pieces' })).not.toBeInTheDocument());
  expect(screen.getByRole('button', { name: 'Check original report' })).toBeInTheDocument();
  expect(sessionStorage.getItem('kiosk_production_unconfirmed_crew')).not.toBeNull();
});

test('a committed original report clears after the operation is already complete', async () => {
  sessionStorage.setItem('kiosk_production_unconfirmed_crew', JSON.stringify(REPORT));
  mocked.reportProduction.mockResolvedValue({ replayed: true } as never);
  renderKiosk();

  fireEvent.click(await screen.findByRole('button', { name: 'Check original report' }));
  scanBadge('E011');
  await waitFor(() => expect(mocked.reportProduction).toHaveBeenCalledWith('op-token-bob', 2299, REPORT.body));
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Check original report' })).not.toBeInTheDocument());
  expect(sessionStorage.getItem('kiosk_production_unconfirmed_crew')).toBeNull();
});

test('an uncommitted report on a completed operation can be cleared without posting again', async () => {
  sessionStorage.setItem('kiosk_production_unconfirmed_crew', JSON.stringify(REPORT));
  mocked.reportProduction.mockRejectedValue(
    new KioskApiError(400, 'Operation must be in progress to add completed quantity', 'Operation must be in progress to add completed quantity')
  );
  renderKiosk();

  fireEvent.click(await screen.findByRole('button', { name: 'Check original report' }));
  const region = await screen.findByRole('region', { name: 'Confirm original production report' });
  scanBadge('E011');
  await waitFor(() => expect(within(region).getByRole('alert')).toHaveTextContent('Operation must be in progress'));
  expect(await screen.findByText(/Operation 2299 is complete/)).toBeInTheDocument();
  expect(mocked.reportProduction).toHaveBeenCalledTimes(1);

  fireEvent.click(screen.getByRole('button', { name: 'Clear unconfirmed report' }));
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Check original report' })).not.toBeInTheDocument());
  expect(sessionStorage.getItem('kiosk_production_unconfirmed_crew')).toBeNull();
  expect(mocked.reportProduction).toHaveBeenCalledTimes(1);
});

test('a 404 does not offer Clear because it does not prove the original report failed', async () => {
  sessionStorage.setItem('kiosk_production_unconfirmed_crew', JSON.stringify(REPORT));
  mocked.reportProduction.mockRejectedValue(new KioskApiError(404, 'Operation not found', 'Operation not found'));
  renderKiosk();

  fireEvent.click(await screen.findByRole('button', { name: 'Check original report' }));
  scanBadge('E011');
  await waitFor(() => expect(mocked.reportProduction).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole('button', { name: 'Clear unconfirmed report' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Check original report' })).toBeInTheDocument();
  expect(sessionStorage.getItem('kiosk_production_unconfirmed_crew')).not.toBeNull();
});

test('a badge-scan 404 does not offer Clear', async () => {
  sessionStorage.setItem('kiosk_production_unconfirmed_crew', JSON.stringify(REPORT));
  mocked.mintBadgeToken.mockRejectedValue(new KioskApiError(404, 'Badge not found', 'Badge not found'));
  renderKiosk();

  fireEvent.click(await screen.findByRole('button', { name: 'Check original report' }));
  scanBadge('E011');
  await waitFor(() => expect(mocked.mintBadgeToken).toHaveBeenCalled());
  expect(mocked.reportProduction).not.toHaveBeenCalled();
  expect(screen.queryByRole('button', { name: 'Clear unconfirmed report' })).not.toBeInTheDocument();
  expect(sessionStorage.getItem('kiosk_production_unconfirmed_crew')).not.toBeNull();
});

test('Clear hides after a later inconclusive retry', async () => {
  sessionStorage.setItem('kiosk_production_unconfirmed_crew', JSON.stringify(REPORT));
  mocked.reportProduction.mockRejectedValueOnce(
    new KioskApiError(400, 'Operation must be in progress to add completed quantity', 'Operation must be in progress to add completed quantity')
  );
  renderKiosk();

  fireEvent.click(await screen.findByRole('button', { name: 'Check original report' }));
  scanBadge('E011');
  expect(await screen.findByRole('button', { name: 'Clear unconfirmed report' })).toBeInTheDocument();

  mocked.reportProduction.mockRejectedValueOnce(new Error('network lost'));
  scanBadge('E011');
  await waitFor(() => expect(mocked.reportProduction).toHaveBeenCalledTimes(2));
  expect(screen.queryByRole('button', { name: 'Clear unconfirmed report' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Check original report' })).toBeInTheDocument();
  expect(sessionStorage.getItem('kiosk_production_unconfirmed_crew')).not.toBeNull();
});

test('uncommitted pieces on a completed operation can be cleared without adding quantity', async () => {
  sessionStorage.setItem('kiosk_onetap_pending_crew', JSON.stringify(PIECES));
  mocked.reportProduction.mockRejectedValue(
    new KioskApiError(400, 'Operation must be in progress to add completed quantity', 'Operation must be in progress to add completed quantity')
  );
  mocked.getOperation.mockResolvedValue({ operation: { id: 2300, status: 'complete' } } as never);
  renderKiosk();

  fireEvent.click(await screen.findByRole('button', { name: 'Check original pieces' }));
  scanBadge('E011');
  expect(await screen.findByText(/Operation 2300 is complete/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Clear unconfirmed pieces' }));
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Check original pieces' })).not.toBeInTheDocument());
  expect(sessionStorage.getItem('kiosk_onetap_pending_crew')).toBeNull();
  expect(mocked.reportProduction).toHaveBeenCalledTimes(1);
});
