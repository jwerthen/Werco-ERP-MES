/**
 * ShopFloorSimple (/shop-floor/operations "Check In") — Labor AI on the desk check-in screen
 * (spec §8.4): the clock-prompt banner, and the single-job pre-check before a second check-in
 * on a machine that runs one job at a time.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import ShopFloorSimple from './ShopFloorSimple';
import api from '../services/api';
import type { ClockPrompt } from '../types/laborAi';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getShopFloorOperations: jest.fn(),
    getWorkCenterQueue: jest.fn(),
    getWorkCenters: jest.fn(),
    getDashboard: jest.fn(),
    getMyActiveJob: jest.fn(),
    getScrapReasonCodes: jest.fn(),
    startOperation: jest.fn(),
    clockIn: jest.fn(),
    clockOut: jest.fn(),
    answerClockPrompt: jest.fn(),
  },
}));

jest.mock('../hooks/usePermissions', () => ({
  usePermissions: () => ({ can: () => false }),
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { id: 1, company_id: 1, role: 'operator' } }),
}));

jest.mock('../context/CompanyContext', () => ({
  useCompany: () => ({ currentCompany: { id: 1 } }),
}));

const mockedApi = api as jest.Mocked<typeof api>;

const operation = (id: number) => ({
  id,
  work_order_id: id + 100,
  work_order_number: `WO-LZR-${id}`,
  part_number: 'PN-XXX',
  part_name: 'Bracket',
  operation_number: '10',
  operation_name: `Cut ${id}`,
  description: null,
  work_center_id: 1,
  work_center_name: 'Laser One',
  status: 'in_progress',
  quantity_ordered: 20,
  quantity_complete: 3,
  quantity_scrapped: 0,
  priority: 3,
  due_date: null,
  customer_name: null,
  customer_po: null,
  actual_start: null,
  setup_instructions: null,
  run_instructions: null,
  requires_inspection: false,
  can_check_in: true,
});

const operations = [operation(1), operation(2)];

const openJob = {
  ...operations[0],
  operation_id: 1,
  time_entry_id: 1001,
  clock_in: '2026-09-24T12:00:00Z',
  entry_type: 'run' as const,
  single_job_work_center: true,
};

const prompt: ClockPrompt = {
  kind: 'past_shift_end',
  severity: 'warning',
  time_entry_id: 1001,
  operation_id: 1,
  clock_in: '2026-09-24T12:00:00Z',
  work_order_number: 'WO-LZR-1',
  unit_number: null,
  operation_number: '10',
  operation_name: 'Cut 1',
  work_center_id: 1,
  work_center_name: 'Laser One',
  elapsed_minutes: 600,
  shift_end: '2026-09-24T21:00:00Z',
  expected_minutes: null,
  superseded_by: null,
  stale: false,
  still_working_confirmed_at: null,
  operator_stopped_confirmed_at: null,
  auto_close_at: null,
  can_answer: true,
};

function renderPage() {
  return render(
    <MemoryRouter>
      <ShopFloorSimple />
    </MemoryRouter>
  );
}

beforeEach(() => {
  jest.resetAllMocks();
  localStorage.clear();
  sessionStorage.clear();
  mockedApi.getShopFloorOperations.mockResolvedValue({ operations });
  mockedApi.getWorkCenters.mockResolvedValue([]);
  mockedApi.getDashboard.mockResolvedValue({ work_centers: [] });
  mockedApi.getWorkCenterQueue.mockResolvedValue({ queue: [] });
  mockedApi.getScrapReasonCodes.mockResolvedValue([]);
  mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [openJob] });
});

describe('clock-prompt banner', () => {
  it('shows the prompt and Clock out opens the check-out dialog without checking out', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [openJob], clock_prompts: [prompt] });
    renderPage();
    await screen.findByTestId('shop-floor-op-2');
    const strip = await screen.findByTestId('clock-prompt');
    expect(strip).toHaveAttribute('data-kind', 'past_shift_end');
    // Check In polls as the desk surface.
    expect(mockedApi.getMyActiveJob).toHaveBeenCalledWith('desk');
    fireEvent.click(within(strip).getByRole('button', { name: /^Clock out/ }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/WO-LZR-1/)).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'End time and save' })).toBeInTheDocument();
    expect(mockedApi.clockOut).not.toHaveBeenCalled();
  });

  it('posts Still working through the answer route', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [openJob], clock_prompts: [prompt] });
    mockedApi.answerClockPrompt.mockResolvedValue({
      time_entry_id: 1001,
      answer: 'still_working',
      answered_at: '2026-09-24T22:00:00Z',
      prompts_resume_at: null,
    });
    renderPage();
    const strip = await screen.findByTestId('clock-prompt');
    fireEvent.click(within(strip).getByRole('button', { name: /^Still working/ }));
    await waitFor(() => expect(mockedApi.answerClockPrompt).toHaveBeenCalledWith(1001, 'still_working'));
  });

  it('shows nothing when the server sends no prompts', async () => {
    renderPage();
    await screen.findByTestId('shop-floor-op-2');
    expect(screen.queryByTestId('clock-prompt-banner')).not.toBeInTheDocument();
  });
});

describe('single-job check-in pre-check', () => {
  it('asks first; Keep both checks in as before', async () => {
    mockedApi.clockIn.mockResolvedValue({});
    renderPage();
    const card = await screen.findByTestId('shop-floor-op-2');
    fireEvent.click(within(card).getByRole('button', { name: 'Check In' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('Clock out of WO-LZR-1 · Op 10 Cut 1 first?');
    expect(mockedApi.clockIn).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Keep both' }));
    await waitFor(() =>
      expect(mockedApi.clockIn).toHaveBeenCalledWith(expect.objectContaining({ operation_id: 2, work_center_id: 1 }))
    );
  });

  it('Clock out first opens the check-out for the open job and does not check in', async () => {
    renderPage();
    const card = await screen.findByTestId('shop-floor-op-2');
    fireEvent.click(within(card).getByRole('button', { name: 'Check In' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Clock out first' }));
    expect(await screen.findByRole('button', { name: 'End time and save' })).toBeInTheDocument();
    expect(mockedApi.clockIn).not.toHaveBeenCalled();
    expect(mockedApi.clockOut).not.toHaveBeenCalled();
  });

  it('does not ask when the machine is not single-job', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [{ ...openJob, single_job_work_center: false }] });
    mockedApi.clockIn.mockResolvedValue({});
    renderPage();
    const card = await screen.findByTestId('shop-floor-op-2');
    fireEvent.click(within(card).getByRole('button', { name: 'Check In' }));
    await waitFor(() => expect(mockedApi.clockIn).toHaveBeenCalled());
    expect(screen.queryByText(/first\?/)).not.toBeInTheDocument();
  });
});
