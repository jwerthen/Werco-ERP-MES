/**
 * ShopFloor (/shop-floor "Time Clock") — Labor AI on the desk floor screen (spec §8.4).
 *
 * Pins: the clock-prompt banner rides the my-active-job poll; [Clock out] opens this page's
 * own clock-out modal (never a clock-out by itself); an answer posts through the answer route;
 * and Start on a single-job machine where the user already has a clock open asks first —
 * "Keep both" clocks in as before, "Clock out first" opens the clock-out for the open job.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import ShopFloor from './ShopFloor';
import type { ActiveJob, MyActiveJobResponse } from '../types';
import type { ClockPrompt } from '../types/laborAi';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getWorkCenters: jest.fn(),
    getMyActiveJob: jest.fn(),
    getWorkCenterQueue: jest.fn(),
    getWorkOrder: jest.fn(),
    clockIn: jest.fn(),
    clockOut: jest.fn(),
    answerClockPrompt: jest.fn(),
    updateWorkOrderPriority: jest.fn(),
    createWorkOrderBlocker: jest.fn(),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { id: 1, role: 'operator', is_superuser: false }, isAuthenticated: true, isLoading: false }),
}));
jest.mock('../hooks/useWebSocket', () => ({ useWebSocket: jest.fn() }));
jest.mock('../services/realtime', () => ({
  getAccessToken: () => 'test-token',
  buildWsUrl: () => 'ws://localhost/ws/test',
}));

const mockedApi = api as jest.Mocked<typeof api>;

const workCenter = {
  id: 7,
  version: 1,
  code: 'LASER-1',
  name: 'Laser One',
  work_center_type: 'laser',
  hourly_rate: 100,
  capacity_hours_per_day: 8,
  efficiency_factor: 1,
  is_active: true,
  current_status: 'available',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

const openJob: ActiveJob = {
  time_entry_id: 501,
  clock_in: '2026-11-20T13:05:00Z',
  entry_type: 'run',
  work_order_id: 1001,
  operation_id: 101,
  work_center_id: 7,
  work_order_number: 'WO-9001',
  operation_number: '10',
  operation_name: 'Cut',
  work_center_name: 'Laser One',
  single_job_work_center: true,
};

const prompt: ClockPrompt = {
  kind: 'longer_than_usual',
  severity: 'info',
  time_entry_id: 501,
  operation_id: 101,
  clock_in: '2026-11-20T13:05:00Z',
  work_order_number: 'WO-9001',
  unit_number: null,
  operation_number: '10',
  operation_name: 'Cut',
  work_center_id: 7,
  work_center_name: 'Laser One',
  elapsed_minutes: 200,
  shift_end: null,
  expected_minutes: 45,
  superseded_by: null,
  stale: false,
  still_working_confirmed_at: null,
  operator_stopped_confirmed_at: null,
  auto_close_at: null,
  can_answer: true,
};

const active = (overrides: Partial<MyActiveJobResponse> = {}): MyActiveJobResponse => ({
  active_jobs: [openJob],
  active_job: openJob,
  server_time: '2026-11-20T16:30:00Z',
  ...overrides,
});

const queueRow = {
  operation_id: 102,
  work_order_id: 1002,
  work_order_number: 'WO-9002',
  part_number: 'PN-XXX',
  part_name: 'Bracket',
  operation_number: '10',
  operation_name: 'Cut',
  status: 'ready',
  quantity_ordered: 10,
  quantity_complete: 0,
  setup_time_hours: 0,
  run_time_hours: 1,
  priority: 5,
  due_date: '2099-01-05',
};

const renderPage = () =>
  render(
    <MemoryRouter>
      <ShopFloor />
    </MemoryRouter>
  );

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  mockedApi.getWorkCenters.mockResolvedValue([workCenter]);
  mockedApi.getWorkCenterQueue.mockResolvedValue({ queue: [queueRow] });
});

it('shows the prompt; Clock out opens the clock-out modal without clocking out', async () => {
  mockedApi.getMyActiveJob.mockResolvedValue(active({ clock_prompts: [prompt] }));
  renderPage();
  const strip = await screen.findByTestId('clock-prompt');
  expect(strip).toHaveTextContent('Op 10 Cut has been open 3h 20m — it usually takes about 45 min.');
  // Time Clock polls as the desk surface (the only one that receives not_clocked_in).
  expect(mockedApi.getMyActiveJob).toHaveBeenCalledWith('desk');
  expect(mockedApi.getMyActiveJob.mock.calls.every(call => call[0] === 'desk')).toBe(true);
  fireEvent.click(within(strip).getByRole('button', { name: /^Clock out/ }));
  expect(await screen.findByRole('button', { name: /Complete Clock Out/ })).toBeInTheDocument();
  expect(mockedApi.clockOut).not.toHaveBeenCalled();
});

it('posts Still working through the answer route', async () => {
  mockedApi.getMyActiveJob.mockResolvedValue(active({ clock_prompts: [prompt] }));
  mockedApi.answerClockPrompt.mockResolvedValue({
    time_entry_id: 501,
    answer: 'still_working',
    answered_at: '2026-11-20T16:31:00Z',
    prompts_resume_at: '2026-11-20T18:31:00Z',
  });
  renderPage();
  const strip = await screen.findByTestId('clock-prompt');
  fireEvent.click(within(strip).getByRole('button', { name: /^Still working/ }));
  await waitFor(() => expect(mockedApi.answerClockPrompt).toHaveBeenCalledWith(501, 'still_working'));
  await waitFor(() => expect(screen.queryByTestId('clock-prompt')).not.toBeInTheDocument());
});

it('older backend: no prompts, no banner', async () => {
  mockedApi.getMyActiveJob.mockResolvedValue(active());
  renderPage();
  await screen.findAllByText('WO-9002');
  expect(screen.queryByTestId('clock-prompt-banner')).not.toBeInTheDocument();
});

describe('single-job clock-in pre-check', () => {
  it('Keep both clocks in as before', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue(active());
    mockedApi.clockIn.mockResolvedValue({});
    renderPage();
    await screen.findAllByText('WO-9002');
    fireEvent.click(screen.getAllByRole('button', { name: /^Start$/ })[0]);
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('Clock out of WO-9001 · Op 10 Cut first?');
    expect(mockedApi.clockIn).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Keep both' }));
    await waitFor(() =>
      expect(mockedApi.clockIn).toHaveBeenCalledWith(expect.objectContaining({ operation_id: 102, work_center_id: 7 }))
    );
  });

  it('Clock out first opens the clock-out for the open job and does not clock in', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue(active());
    renderPage();
    await screen.findAllByText('WO-9002');
    fireEvent.click(screen.getAllByRole('button', { name: /^Start$/ })[0]);
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Clock out first' }));
    expect(await screen.findByRole('button', { name: /Complete Clock Out/ })).toBeInTheDocument();
    expect(mockedApi.clockIn).not.toHaveBeenCalled();
    expect(mockedApi.clockOut).not.toHaveBeenCalled();
  });

  it('does not ask on a machine that is not single-job', async () => {
    mockedApi.getMyActiveJob.mockResolvedValue(
      active({ active_jobs: [{ ...openJob, single_job_work_center: false }] })
    );
    mockedApi.clockIn.mockResolvedValue({});
    renderPage();
    await screen.findAllByText('WO-9002');
    fireEvent.click(screen.getAllByRole('button', { name: /^Start$/ })[0]);
    await waitFor(() => expect(mockedApi.clockIn).toHaveBeenCalled());
    expect(screen.queryByText(/first\?/)).not.toBeInTheDocument();
  });
});
