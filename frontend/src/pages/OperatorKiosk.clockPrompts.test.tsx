/**
 * OperatorKiosk — Labor AI on the single-operator kiosk (spec §8.4 / §8.5):
 *  - Log out with a job clock still open at this station asks first, and says logging out
 *    does not clock you out; with nothing open it logs out as before;
 *  - the idle countdown names the open clock;
 *  - clocking in on a single-job machine where a clock is already open asks first;
 *  - a STALE running job loses its action bar: the stale prompt takes its place, and no
 *    Clock out is offered (a clock-out now would stamp the wrong time).
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import OperatorKiosk from './OperatorKiosk';
import api from '../services/api';
import { useAuth } from '../context/AuthContext';
import type { ClockPrompt } from '../types/laborAi';

jest.mock('../context/CompanyContext', () => ({ useCompany: () => ({ currentCompany: null }) }));

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getWorkCenterQueue: jest.fn(),
    getMyActiveJob: jest.fn(),
    getWorkCenters: jest.fn(),
    clockIn: jest.fn(),
    clockOut: jest.fn(),
    completeOperation: jest.fn(),
    reportOperationProduction: jest.fn(),
    reduceOperationProduction: jest.fn(),
    holdOperation: jest.fn(),
    answerClockPrompt: jest.fn(),
  },
}));

jest.mock('../context/AuthContext', () => ({
  useAuth: jest.fn(),
}));

const mockedApi = api as jest.Mocked<typeof api>;
const mockedUseAuth = useAuth as jest.Mock;

const ACTIVE_JOB = {
  time_entry_id: 501,
  clock_in: new Date(Date.now() - 60_000).toISOString(),
  entry_type: 'run',
  work_order_id: 9,
  operation_id: 31,
  work_center_id: 7,
  work_order_number: 'WO-2026-0142',
  part_number: 'PN-7731',
  part_name: 'Bracket, hinge',
  operation_name: 'Deburr',
  operation_number: '20',
  quantity_ordered: 50,
  quantity_complete: 5,
  single_job_work_center: true,
};

const OTHER_ITEM = {
  operation_id: 32,
  work_order_id: 10,
  work_order_number: 'WO-2026-0150',
  part_number: 'PN-7740',
  part_name: 'Plate',
  operation_number: '10',
  operation_name: 'Deburr',
  work_center_id: 7,
  status: 'ready',
  quantity_ordered: 20,
  quantity_complete: 0,
  priority: 5,
  due_date: null,
};

const stalePrompt: ClockPrompt = {
  kind: 'past_shift_end',
  severity: 'warning',
  time_entry_id: 501,
  operation_id: 31,
  clock_in: ACTIVE_JOB.clock_in,
  work_order_number: 'WO-2026-0142',
  unit_number: null,
  operation_number: '20',
  operation_name: 'Deburr',
  work_center_id: 7,
  work_center_name: 'Deburr One',
  elapsed_minutes: 900,
  shift_end: '2026-11-20T23:00:00Z',
  expected_minutes: null,
  superseded_by: null,
  stale: true,
  still_working_confirmed_at: null,
  operator_stopped_confirmed_at: null,
  auto_close_at: null,
  can_answer: true,
};

let logout: jest.Mock;

function renderKiosk(extra = '') {
  return render(
    <MemoryRouter initialEntries={[`/kiosk?kiosk=1&work_center_id=7&work_center_code=DEBUR1${extra}`]}>
      <OperatorKiosk />
    </MemoryRouter>
  );
}

const withOpenJob = (job = ACTIVE_JOB, prompts?: ClockPrompt[]) =>
  mockedApi.getMyActiveJob.mockResolvedValue({
    active_jobs: [job],
    active_job: job,
    ...(prompts ? { clock_prompts: prompts } : {}),
  } as never);

beforeEach(() => {
  jest.clearAllMocks();
  logout = jest.fn();
  mockedUseAuth.mockReturnValue({
    user: { id: 3, first_name: 'Rosa', last_name: 'Vega', employee_id: 'EMP-4217', role: 'operator', email: 'r@x.y' },
    isAuthenticated: true,
    isLoading: false,
    loginWithEmployeeId: jest.fn(),
    logout,
  });
  mockedApi.getWorkCenters.mockResolvedValue([]);
  mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [], active_job: null });
  mockedApi.getWorkCenterQueue.mockResolvedValue({ queue: [OTHER_ITEM] });
});

describe('logout confirm', () => {
  it('logs out directly when no clock is open at this station', async () => {
    renderKiosk();
    await screen.findByRole('button', { name: /WO-2026-0150/ });
    // The operator kiosk polls as the kiosk surface (no not_clocked_in nudge there).
    expect(mockedApi.getMyActiveJob).toHaveBeenCalledWith('kiosk');
    fireEvent.click(screen.getByRole('button', { name: /log out/i }));
    expect(screen.queryByTestId('kiosk-logout-confirm')).not.toBeInTheDocument();
    await waitFor(() => expect(logout).toHaveBeenCalled());
  });

  it('asks first when a clock is open; "Stay clocked in & log out" logs out without clocking out', async () => {
    withOpenJob();
    renderKiosk();
    await screen.findByRole('button', { name: /report production/i });
    fireEvent.click(screen.getByRole('button', { name: /log out/i }));
    const dialog = await screen.findByTestId('kiosk-logout-confirm');
    expect(dialog).toHaveTextContent('You are still clocked in to WO-2026-0142 · Op 20 Deburr.');
    expect(dialog).toHaveTextContent('Logging out does not clock you out.');
    expect(logout).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByTestId('kiosk-logout-stay-clocked-in'));
    await waitFor(() => expect(logout).toHaveBeenCalled());
    expect(mockedApi.clockOut).not.toHaveBeenCalled();
  });

  it('"Clock out first" opens the clock-out flow and does not log out', async () => {
    withOpenJob();
    renderKiosk();
    await screen.findByRole('button', { name: /report production/i });
    fireEvent.click(screen.getByRole('button', { name: /log out/i }));
    fireEvent.click(await screen.findByTestId('kiosk-logout-clock-out-first'));
    expect(await screen.findByTestId('kiosk-complete-leave-open-confirm')).toBeInTheDocument();
    expect(screen.queryByTestId('kiosk-logout-confirm')).not.toBeInTheDocument();
    expect(logout).not.toHaveBeenCalled();
    expect(mockedApi.clockOut).not.toHaveBeenCalled();
  });

  it('Escape closes the confirm and does neither', async () => {
    withOpenJob();
    renderKiosk();
    await screen.findByRole('button', { name: /report production/i });
    fireEvent.click(screen.getByRole('button', { name: /log out/i }));
    await screen.findByTestId('kiosk-logout-confirm');
    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('kiosk-logout-confirm')).not.toBeInTheDocument());
    expect(logout).not.toHaveBeenCalled();
    expect(screen.queryByTestId('kiosk-complete-leave-open-confirm')).not.toBeInTheDocument();
  });
});

describe('idle countdown', () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => {
    act(() => jest.runOnlyPendingTimers());
    jest.useRealTimers();
  });

  it('names the clock still open at this station', async () => {
    withOpenJob();
    renderKiosk('&idle_logout_s=45');
    await act(async () => {});
    await act(async () => {
      jest.advanceTimersByTime(16_000);
    });
    expect(screen.getByTestId('kiosk-idle-countdown')).toHaveTextContent(
      /Logging out in (29|30)s\. You are still clocked in to WO-2026-0142 · Op 20 Deburr\. Tap anywhere to stay logged in\./
    );
  });

  it('keeps the plain text when nothing is open', async () => {
    renderKiosk('&idle_logout_s=45');
    await act(async () => {});
    await act(async () => {
      jest.advanceTimersByTime(16_000);
    });
    expect(screen.getByTestId('kiosk-idle-countdown')).not.toHaveTextContent(/still clocked in/);
  });
});

describe('single-job clock-in pre-check', () => {
  const tapClockIn = async () => {
    fireEvent.click(await screen.findByRole('button', { name: /WO-2026-0150/ }));
    await screen.findByRole('region', { name: /confirm clock in/i });
    fireEvent.click(screen.getByRole('button', { name: /^clock in$/i }));
  };

  it('asks first; Keep both clocks in as before', async () => {
    withOpenJob();
    mockedApi.clockIn.mockResolvedValue({ id: 777 });
    renderKiosk();
    await tapClockIn();
    const dialog = await screen.findByTestId('kiosk-single-job-confirm');
    expect(dialog).toHaveTextContent('Clock out of WO-2026-0142 · Op 20 Deburr first?');
    expect(mockedApi.clockIn).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByTestId('kiosk-single-job-keep-both'));
    await waitFor(() =>
      expect(mockedApi.clockIn).toHaveBeenCalledWith(expect.objectContaining({ operation_id: 32, work_center_id: 7 }))
    );
  });

  it('Clock out first opens the clock-out for the open job and does not clock in', async () => {
    withOpenJob();
    renderKiosk();
    await tapClockIn();
    fireEvent.click(await screen.findByTestId('kiosk-single-job-clock-out-first'));
    expect(await screen.findByTestId('kiosk-complete-leave-open-confirm')).toBeInTheDocument();
    expect(mockedApi.clockIn).not.toHaveBeenCalled();
    expect(mockedApi.clockOut).not.toHaveBeenCalled();
  });

  it('does not ask on a machine that is not single-job', async () => {
    withOpenJob({ ...ACTIVE_JOB, single_job_work_center: false });
    mockedApi.clockIn.mockResolvedValue({ id: 777 });
    renderKiosk();
    await tapClockIn();
    await waitFor(() => expect(mockedApi.clockIn).toHaveBeenCalled());
    expect(screen.queryByTestId('kiosk-single-job-confirm')).not.toBeInTheDocument();
  });
});

describe('stale running job', () => {
  it('replaces the action bar with the stale prompt and offers no Clock out', async () => {
    withOpenJob(ACTIVE_JOB, [stalePrompt]);
    mockedApi.answerClockPrompt.mockResolvedValue({
      time_entry_id: 501,
      answer: 'stopped',
      answered_at: '2026-11-21T13:00:00Z',
      prompts_resume_at: null,
    });
    renderKiosk();
    const stale = await screen.findByTestId('kiosk-active-stale');
    expect(screen.queryByRole('button', { name: /report production/i })).not.toBeInTheDocument();
    expect(within(stale).queryByRole('button', { name: /^Clock out/ })).not.toBeInTheDocument();
    expect(within(stale).getByRole('button', { name: /^Report pieces/ })).toBeInTheDocument();
    // Shown once — in the hero, not again in the top banner.
    expect(screen.getAllByTestId('clock-prompt')).toHaveLength(1);
    fireEvent.click(within(stale).getByRole('button', { name: /^I already stopped/ }));
    await waitFor(() => expect(mockedApi.answerClockPrompt).toHaveBeenCalledWith(501, 'stopped'));
    // The stale hero stays (no Clock out comes back) and acknowledges the answer.
    expect(
      await within(stale).findByText('You told us you stopped. A supervisor or Labor AI will set the time.')
    ).toBeInTheDocument();
    expect(within(stale).queryByRole('button', { name: /^I already stopped/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /report production/i })).not.toBeInTheDocument();
  });
});
