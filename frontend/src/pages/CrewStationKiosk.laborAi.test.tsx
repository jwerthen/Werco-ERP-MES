/**
 * CrewStationKiosk — Labor AI on the crew station (spec §8.4 / §8.5):
 *  - JOIN on a single-job machine where the badge operator already holds a clock asks first
 *    ("Clock out of … first?"): Keep both joins as before, Clock out first opens that
 *    operator's own LEAVE flow, Escape does neither; elsewhere JOIN is unchanged;
 *  - the badge-first operator sheet shows that operator's clock prompts, answered under
 *    the operator's own badge token (never the station token).
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import CrewStationKiosk from './CrewStationKiosk';
import * as kioskClient from '../services/kioskStationClient';
import type { ClockPrompt } from '../types/laborAi';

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
    answerClockPrompt: jest.fn(),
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

const ITEM = {
  operation_id: 31,
  work_order_id: 9,
  work_order_number: 'WO-2026-0142',
  part_number: 'PN-7731',
  part_name: 'Weldment, frame',
  operation_number: '20',
  operation_name: 'Weld',
  work_center_id: 7,
  status: 'in_progress',
  quantity_ordered: 50,
  quantity_complete: 37,
  quantity_scrapped: 2,
  priority: 5,
  due_date: null,
  roster: [],
};

const QUEUE_RES = { queue: [ITEM], server_time: new Date().toISOString(), station: STATION };

const ALICE_MINT = { access_token: 'op-token-alice', user: { id: 13, full_name: 'Alice W', employee_id: 'E013' } };

const OPEN_JOB = {
  time_entry_id: 700,
  operation_id: 40,
  operation_number: '30',
  operation_name: 'Tack',
  work_order_number: 'WO-2026-0200',
  work_center_id: 7,
  work_center_name: 'Weld Bay 1',
  entry_type: 'run',
  single_job_work_center: true,
  clock_in: '2026-07-02T16:00:00Z',
};

const PROMPT: ClockPrompt = {
  kind: 'longer_than_usual',
  severity: 'info',
  time_entry_id: 700,
  operation_id: 40,
  clock_in: '2026-07-02T16:00:00Z',
  work_order_number: 'WO-2026-0200',
  unit_number: null,
  operation_number: '30',
  operation_name: 'Tack',
  work_center_id: 7,
  work_center_name: 'Weld Bay 1',
  elapsed_minutes: 190,
  shift_end: null,
  expected_minutes: 60,
  superseded_by: null,
  stale: false,
  still_working_confirmed_at: null,
  operator_stopped_confirmed_at: null,
  auto_close_at: null,
  can_answer: true,
};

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

async function joinAsAlice() {
  fireEvent.click(await screen.findByRole('button', { name: /WO-2026-0142/i }));
  await screen.findByRole('region', { name: /job detail/i });
  fireEvent.click(screen.getByRole('button', { name: /join \/ leave/i }));
  await screen.findByText(/enter Employee ID to join or leave/i);
  scanBadge('E013');
}

beforeEach(() => {
  jest.clearAllMocks();
  mocked.getStationToken.mockReturnValue('station-token');
  mocked.getStoredStation.mockReturnValue(STATION);
  mocked.getQueue.mockResolvedValue(QUEUE_RES);
  mocked.mintBadgeToken.mockResolvedValue(ALICE_MINT);
  mocked.getMyActiveJob.mockResolvedValue({ active_jobs: [OPEN_JOB] } as never);
});

describe('JOIN single-job pre-check', () => {
  it('asks first; Keep both joins as that operator', async () => {
    mocked.clockIn.mockResolvedValue({});
    renderKiosk();
    await joinAsAlice();
    const dialog = await screen.findByTestId('crew-single-job-confirm');
    expect(dialog).toHaveTextContent('Clock out of WO-2026-0200 · Op 30 Tack first?');
    expect(dialog).toHaveTextContent('Alice W:');
    expect(mocked.clockIn).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByTestId('crew-single-job-keep-both'));
    await waitFor(() =>
      expect(mocked.clockIn).toHaveBeenCalledWith('op-token-alice', expect.objectContaining({ operation_id: 31 }))
    );
  });

  it("Clock out first opens the operator's own LEAVE flow for the open clock", async () => {
    renderKiosk();
    await joinAsAlice();
    fireEvent.click(await screen.findByTestId('crew-single-job-clock-out-first'));
    expect(await screen.findByText(/clock out — alice w/i)).toBeInTheDocument();
    expect(screen.getByText(/WO-2026-0200 · Tack/)).toBeInTheDocument();
    expect(mocked.clockIn).not.toHaveBeenCalled();
    expect(mocked.clockOut).not.toHaveBeenCalled();
  });

  it('Escape does neither', async () => {
    renderKiosk();
    await joinAsAlice();
    await screen.findByTestId('crew-single-job-confirm');
    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('crew-single-job-confirm')).not.toBeInTheDocument());
    expect(mocked.clockIn).not.toHaveBeenCalled();
    expect(mocked.clockOut).not.toHaveBeenCalled();
  });

  it('joins without asking when the open clock is not on a single-job machine', async () => {
    mocked.getMyActiveJob.mockResolvedValue({ active_jobs: [{ ...OPEN_JOB, single_job_work_center: false }] } as never);
    mocked.clockIn.mockResolvedValue({});
    renderKiosk();
    await joinAsAlice();
    await waitFor(() => expect(mocked.clockIn).toHaveBeenCalled());
    expect(screen.queryByTestId('crew-single-job-confirm')).not.toBeInTheDocument();
  });
});

describe('operator sheet clock prompts', () => {
  it("shows the badge operator's prompts and answers under the badge token", async () => {
    mocked.getMyActiveJob.mockResolvedValue({ active_jobs: [OPEN_JOB], clock_prompts: [PROMPT] } as never);
    mocked.answerClockPrompt.mockResolvedValue({
      time_entry_id: 700,
      answer: 'still_working',
      answered_at: '2026-07-02T19:10:00Z',
      prompts_resume_at: null,
    });
    renderKiosk();
    await screen.findByRole('button', { name: /WO-2026-0142/i });
    scanBadge('E013');
    const strip = await screen.findByTestId('crew-clock-prompts');
    expect(strip).toHaveTextContent('Op 30 Tack has been open');
    fireEvent.click(within(strip).getByRole('button', { name: /^Still working/ }));
    await waitFor(() => expect(mocked.answerClockPrompt).toHaveBeenCalledWith('op-token-alice', 700, 'still_working'));
    // The badge sheet polls as the crew surface.
    expect(mocked.getMyActiveJob).toHaveBeenCalledWith('op-token-alice', 'crew');
  });

  it('acknowledges "I already stopped" at once (the badge sheet never re-polls)', async () => {
    const stale: ClockPrompt = { ...PROMPT, kind: 'past_shift_end', severity: 'warning', stale: true };
    mocked.getMyActiveJob.mockResolvedValue({ active_jobs: [OPEN_JOB], clock_prompts: [stale] } as never);
    mocked.answerClockPrompt.mockResolvedValue({
      time_entry_id: 700,
      answer: 'stopped',
      answered_at: '2026-07-02T19:10:00Z',
      prompts_resume_at: null,
    });
    renderKiosk();
    await screen.findByRole('button', { name: /WO-2026-0142/i });
    scanBadge('E013');
    const strip = await screen.findByTestId('crew-clock-prompts');
    fireEvent.click(within(strip).getByRole('button', { name: /^I already stopped/ }));
    await waitFor(() => expect(mocked.answerClockPrompt).toHaveBeenCalledWith('op-token-alice', 700, 'stopped'));
    expect(
      await within(strip).findByText('You told us you stopped. A supervisor or Labor AI will set the time.')
    ).toBeInTheDocument();
    expect(within(strip).queryByRole('button', { name: /^I already stopped/ })).not.toBeInTheDocument();
  });

  it('Clock out on a prompt opens that clock’s LEAVE flow', async () => {
    mocked.getMyActiveJob.mockResolvedValue({ active_jobs: [OPEN_JOB], clock_prompts: [PROMPT] } as never);
    renderKiosk();
    await screen.findByRole('button', { name: /WO-2026-0142/i });
    scanBadge('E013');
    const strip = await screen.findByTestId('crew-clock-prompts');
    fireEvent.click(within(strip).getByRole('button', { name: /^Clock out/ }));
    expect(await screen.findByText(/clock out — alice w/i)).toBeInTheDocument();
    expect(mocked.clockOut).not.toHaveBeenCalled();
  });

  it('shows no prompt strip when the server sends none', async () => {
    mocked.getMyActiveJob.mockResolvedValue({ active_jobs: [OPEN_JOB] } as never);
    renderKiosk();
    await screen.findByRole('button', { name: /WO-2026-0142/i });
    scanBadge('E013');
    await screen.findByRole('region', { name: /your jobs/i });
    expect(screen.queryByTestId('crew-clock-prompts')).not.toBeInTheDocument();
  });
});
