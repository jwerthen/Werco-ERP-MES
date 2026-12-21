import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import ShopFloorSimple from './ShopFloorSimple';
import api from '../services/api';
import { WorkCenter } from '../types';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getShopFloorOperations: jest.fn(),
    getWorkCenterQueue: jest.fn(),
    getWorkCenters: jest.fn(),
    getDashboard: jest.fn(),
    getMyActiveJob: jest.fn(),
    getOperationDetails: jest.fn(),
    clockOut: jest.fn(),
    reportOperationProduction: jest.fn(),
    holdOperation: jest.fn(),
    getOperationSteps: jest.fn(),
  },
}));

jest.mock('../hooks/usePermissions', () => ({
  usePermissions: () => ({ can: () => false }),
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { id: 1, company_id: 1, role: 'operator', first_name: 'Pat', last_name: 'Lee' } }),
}));

jest.mock('../context/CompanyContext', () => ({
  useCompany: () => ({ currentCompany: { id: 1 } }),
}));

const mockedApi = api as jest.Mocked<typeof api>;

const IN_PROGRESS_OP = {
  id: 101,
  work_order_id: 42,
  work_order_number: 'WO-2026-0042',
  part_number: 'PN-0099',
  part_name: 'Mount Plate',
  operation_number: 'OP10',
  operation_name: 'Laser Cut',
  description: null,
  work_center_id: 1,
  work_center_name: 'Laser 1',
  status: 'in_progress',
  quantity_ordered: 25,
  quantity_complete: 5,
  quantity_scrapped: 0,
  priority: 3,
  due_date: null,
  customer_name: null,
  customer_po: null,
  actual_start: null,
  setup_instructions: null,
  run_instructions: null,
  requires_inspection: false,
};

const ACTIVE_JOB = {
  time_entry_id: 501,
  clock_in: new Date(Date.now() - 60_000).toISOString(),
  entry_type: 'run',
  work_order_id: 42,
  operation_id: 101,
  work_center_id: 1,
  work_order_number: 'WO-2026-0042',
  part_number: 'PN-0099',
  part_name: 'Mount Plate',
  operation_name: 'Laser Cut',
  operation_number: 'OP10',
  quantity_ordered: 25,
  quantity_complete: 5,
};

const LASER_1: WorkCenter = {
  id: 1,
  version: 1,
  code: 'LASER1',
  name: 'Laser 1',
  work_center_type: 'laser',
  hourly_rate: 95,
  capacity_hours_per_day: 8,
  efficiency_factor: 0.85,
  is_active: true,
  current_status: 'available',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

function renderShopFloor() {
  return render(
    <MemoryRouter initialEntries={['/shop-floor/operations']}>
      <Routes>
        <Route path="/shop-floor/operations" element={<ShopFloorSimple />} />
      </Routes>
    </MemoryRouter>
  );
}

beforeAll(() => {
  window.HTMLElement.prototype.scrollIntoView = jest.fn();
});

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  sessionStorage.clear();
  mockedApi.getWorkCenters.mockResolvedValue([LASER_1]);
  mockedApi.getDashboard.mockResolvedValue({ work_centers: [] });
  mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
  mockedApi.getShopFloorOperations.mockResolvedValue({ operations: [IN_PROGRESS_OP] });
  mockedApi.getWorkCenterQueue.mockResolvedValue({ queue: [] });
  mockedApi.clockOut.mockResolvedValue({});
  mockedApi.reportOperationProduction.mockResolvedValue({});
  mockedApi.holdOperation.mockResolvedValue({});
  mockedApi.getOperationSteps.mockReturnValue(new Promise(() => undefined));
});

it('waits for a pending +1 save before opening Check Out', async () => {
  let finishSave!: (value: unknown) => void;
  mockedApi.reportOperationProduction.mockImplementation(
    () =>
      new Promise(resolve => {
        finishSave = resolve;
      })
  );

  renderShopFloor();
  await screen.findByTestId('shop-floor-op-101');
  const row = screen.getByTestId('shop-floor-op-101');
  fireEvent.click(within(row).getByRole('button', { name: /\+1 piece/i }));
  fireEvent.click(within(row).getByRole('button', { name: /check out/i }));

  expect(screen.queryByRole('heading', { name: /^check out$/i })).not.toBeInTheDocument();
  await waitFor(() => expect(mockedApi.reportOperationProduction).toHaveBeenCalledTimes(1));
  finishSave({});
  expect(await screen.findByRole('heading', { name: /^check out$/i })).toBeInTheDocument();
});

it('opens Check Out with the quantity the pending +1 just saved', async () => {
  let finishSave!: (value: unknown) => void;
  mockedApi.reportOperationProduction.mockImplementation(
    () =>
      new Promise(resolve => {
        finishSave = resolve;
      })
  );

  renderShopFloor();
  await screen.findByTestId('shop-floor-op-101');
  const row = screen.getByTestId('shop-floor-op-101');
  fireEvent.click(within(row).getByRole('button', { name: /\+1 piece/i }));
  fireEvent.click(within(row).getByRole('button', { name: /check out/i }));

  await waitFor(() => expect(mockedApi.reportOperationProduction).toHaveBeenCalledTimes(1));
  mockedApi.getShopFloorOperations.mockResolvedValue({
    operations: [{ ...IN_PROGRESS_OP, quantity_complete: 6 }],
  });
  mockedApi.getMyActiveJob.mockResolvedValue({
    active_jobs: [{ ...ACTIVE_JOB, quantity_complete: 6 }],
    active_job: { ...ACTIVE_JOB, quantity_complete: 6 },
  });
  finishSave({});

  expect(await screen.findByRole('heading', { name: /^check out$/i })).toBeInTheDocument();
  expect(screen.getByText(/Not yet accounted for:\s*19/)).toBeInTheDocument();
});

it('waits for a +1 tapped while Check Out is refreshing the saved count', async () => {
  let finishSave!: (value: unknown) => void;
  mockedApi.reportOperationProduction.mockImplementation(
    () =>
      new Promise(resolve => {
        finishSave = resolve;
      })
  );

  renderShopFloor();
  await screen.findByTestId('shop-floor-op-101');
  const row = screen.getByTestId('shop-floor-op-101');
  fireEvent.click(within(row).getByRole('button', { name: /\+1 piece/i }));
  fireEvent.click(within(row).getByRole('button', { name: /check out/i }));
  await waitFor(() => expect(mockedApi.reportOperationProduction).toHaveBeenCalledTimes(1));

  let releaseRefresh!: (value: { operations: typeof IN_PROGRESS_OP[] }) => void;
  mockedApi.getShopFloorOperations.mockImplementation(
    () =>
      new Promise(resolve => {
        releaseRefresh = resolve;
      })
  );
  mockedApi.getMyActiveJob.mockResolvedValue({
    active_jobs: [{ ...ACTIVE_JOB, quantity_complete: 6 }],
    active_job: { ...ACTIVE_JOB, quantity_complete: 6 },
  });
  finishSave({});
  await waitFor(() => expect(releaseRefresh).toEqual(expect.any(Function)));

  fireEvent.click(within(screen.getByTestId('shop-floor-op-101')).getByRole('button', { name: /\+1 piece/i }));
  releaseRefresh({ operations: [{ ...IN_PROGRESS_OP, quantity_complete: 6 }] });

  expect(screen.queryByRole('heading', { name: /^check out$/i })).not.toBeInTheDocument();
  await waitFor(() => expect(mockedApi.reportOperationProduction).toHaveBeenCalledTimes(2));
  mockedApi.getShopFloorOperations.mockResolvedValue({
    operations: [{ ...IN_PROGRESS_OP, quantity_complete: 7 }],
  });
  mockedApi.getMyActiveJob.mockResolvedValue({
    active_jobs: [{ ...ACTIVE_JOB, quantity_complete: 7 }],
    active_job: { ...ACTIVE_JOB, quantity_complete: 7 },
  });
  finishSave({});

  expect(await screen.findByRole('heading', { name: /^check out$/i })).toBeInTheDocument();
  expect(screen.getByText(/Not yet accounted for:\s*18/)).toBeInTheDocument();
});

it('waits for a pending +1 save before opening process steps', async () => {
  let finishSave!: (value: unknown) => void;
  mockedApi.reportOperationProduction.mockImplementation(
    () =>
      new Promise(resolve => {
        finishSave = resolve;
      })
  );
  mockedApi.getShopFloorOperations.mockResolvedValue({
    operations: [{ ...IN_PROGRESS_OP, steps_total: 2, steps_recorded: 0 }],
  });

  renderShopFloor();
  await screen.findByTestId('shop-floor-op-101');
  const row = screen.getByTestId('shop-floor-op-101');
  fireEvent.click(within(row).getByRole('button', { name: /\+1 piece/i }));
  fireEvent.click(screen.getByTestId('shop-floor-steps-101'));

  expect(screen.queryByRole('dialog', { name: /process steps/i })).not.toBeInTheDocument();
  await waitFor(() => expect(mockedApi.reportOperationProduction).toHaveBeenCalledTimes(1));
  finishSave({});
  expect(await screen.findByRole('dialog', { name: /process steps/i })).toBeInTheDocument();
});

it('waits for a pending +1 save before opening Hold', async () => {
  let finishSave!: (value: unknown) => void;
  mockedApi.reportOperationProduction.mockImplementation(
    () =>
      new Promise(resolve => {
        finishSave = resolve;
      })
  );

  renderShopFloor();
  await screen.findByTestId('shop-floor-op-101');
  const row = screen.getByTestId('shop-floor-op-101');
  fireEvent.click(within(row).getByRole('button', { name: /\+1 piece/i }));
  fireEvent.click(within(row).getByRole('button', { name: /^hold$/i }));

  expect(screen.queryByRole('heading', { name: /place on hold/i })).not.toBeInTheDocument();
  await waitFor(() => expect(mockedApi.reportOperationProduction).toHaveBeenCalledTimes(1));
  finishSave({});
  expect(await screen.findByRole('heading', { name: /place on hold/i })).toBeInTheDocument();
});

it('offers original-piece recovery after the job has left My Work', async () => {
  sessionStorage.setItem(
    'shop_floor_onetap_pending',
    JSON.stringify({
      key: '1:101',
      label: 'Pat Lee · WO-2026-0042 OP10',
      pieces: 2,
      requestId: 'original-key',
      lockedPieces: 2,
      identity: { operatorId: 1, operationId: 101 },
    })
  );
  mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [], active_job: null });
  mockedApi.getShopFloorOperations.mockResolvedValue({ operations: [] });

  renderShopFloor();
  expect(await screen.findByRole('button', { name: 'Check original pieces' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Check original pieces' }));

  await waitFor(() => expect(mockedApi.reportOperationProduction).toHaveBeenCalledTimes(1));
  expect(mockedApi.reportOperationProduction).toHaveBeenCalledWith(101, {
    request_id: 'original-key',
    quantity_complete_delta: 2,
    quantity_scrapped_delta: 0,
  });
});
