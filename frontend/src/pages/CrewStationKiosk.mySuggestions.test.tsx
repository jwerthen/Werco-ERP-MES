/**
 * CrewStationKiosk — "Your suggestions" on the badge "My jobs" sheet (Unit Change Log PR 8).
 *
 * The station token has no person, so the list is read with the token minted for THE badge just
 * scanned — the same one my-active-job uses, never the station token. Owner decision Q1
 * (2026-12-11): a badge minted without a floor PIN gets no response TEXT from the server, and the
 * sheet says where to read it. One shot per scan; the 90 s idle reset discards it.
 *
 * Fictitious data only (badge 9001, ZZ-100-TEST-A, TU-1000-A).
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import CrewStationKiosk from './CrewStationKiosk';
import * as kioskClient from '../services/kioskStationClient';
import { RESPONSE_WITHHELD_CREW } from '../components/kiosk/KioskMySuggestionsList';
import type { KioskCrewQueueItem } from '../components/kiosk/kioskConstants';
import type { MySuggestionItem, MySuggestionsResponse } from '../types/partChange';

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
    getMyChangeSuggestions: jest.fn(),
    clockIn: jest.fn(),
    clockOut: jest.fn(),
  };
});

const mocked = kioskClient as jest.Mocked<typeof kioskClient>;

const STATION = {
  id: 3,
  label: 'Test Kiosk',
  work_center_id: 7,
  work_center_code: 'WELD1',
  work_center_name: 'Weld Bay 1',
};

const ITEM: KioskCrewQueueItem = {
  operation_id: 31,
  work_order_id: 9,
  work_order_number: 'WO-TEST-0001',
  part_number: 'ZZ-100-TEST-A',
  part_name: 'Test unit',
  operation_number: '10',
  operation_name: 'Weld',
  work_center_id: 7,
  status: 'ready',
  quantity_ordered: 5,
  quantity_complete: 0,
  quantity_scrapped: 0,
  priority: 5,
  due_date: null,
  roster: [],
};

const BADGE = { access_token: 'operator-token-9001', user: { id: 12, full_name: 'Op Test', employee_id: '9001' } };

const OPEN_JOB = {
  time_entry_id: 501,
  clock_in: new Date().toISOString(),
  entry_type: 'run',
  work_order_id: 9,
  operation_id: 31,
  work_center_id: 7,
  work_order_number: 'WO-TEST-0001',
  part_number: 'ZZ-100-TEST-A',
  operation_name: 'Weld',
  operation_number: '10',
};

function suggestion(overrides: Partial<MySuggestionItem> = {}): MySuggestionItem {
  return {
    id: 42,
    label: 'CL-0042',
    title: 'Add a chamfer',
    status: 'under_review',
    part_number: 'ZZ-100-TEST-A',
    part_revision: 'A',
    unit_number: 'TU-1000-A',
    created_at: '2026-12-09T15:00:00Z',
    has_response: true,
    response_text: null,
    // Badge alone: the server withholds the office's words, never the fact of an answer.
    response_text_withheld: true,
    response_by_name: 'Eng Xyz',
    response_on: '2026-12-11',
    responded_at: '2026-12-11T15:30:00Z',
    last_activity_at: '2026-12-11T15:30:00Z',
    has_new_response: true,
    ...overrides,
  };
}

function suggestions(items: MySuggestionItem[]): MySuggestionsResponse {
  return { items, open_count: items.length, new_response_count: 1, server_time: '2026-12-11T16:00:00Z' };
}

function renderKiosk() {
  return render(
    <MemoryRouter initialEntries={['/kiosk?kiosk=1&station=3']}>
      <CrewStationKiosk />
    </MemoryRouter>
  );
}

async function scanMyJobs(user = userEvent) {
  await user.click(await screen.findByRole('button', { name: /my jobs/i }));
  await user.keyboard('9001{Enter}');
}

describe('CrewStationKiosk — your suggestions on the My jobs sheet', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mocked.getStationToken.mockReturnValue('station-token');
    mocked.getStoredStation.mockReturnValue(STATION);
    mocked.getQueue.mockResolvedValue({
      queue: [ITEM],
      held: [],
      server_time: new Date().toISOString(),
      station: STATION,
    } as never);
    mocked.mintBadgeToken.mockResolvedValue(BADGE as never);
    mocked.getMyActiveJob.mockResolvedValue({ active_jobs: [OPEN_JOB] } as never);
    mocked.getMyChangeSuggestions.mockResolvedValue(suggestions([suggestion()]));
  });

  it('mints ONE token for badge 9001 and reads both lists with it, never the station token', async () => {
    renderKiosk();
    await scanMyJobs();

    await screen.findByTestId('crew-my-suggestions');
    expect(mocked.mintBadgeToken).toHaveBeenCalledTimes(1);
    expect(mocked.mintBadgeToken.mock.calls[0][0]).toBe('9001');
    expect(mocked.getMyActiveJob).toHaveBeenCalledWith('operator-token-9001', 'crew');
    expect(mocked.getMyChangeSuggestions).toHaveBeenCalledTimes(1);
    expect(mocked.getMyChangeSuggestions).toHaveBeenCalledWith('operator-token-9001');
    expect(mocked.getMyChangeSuggestions).not.toHaveBeenCalledWith('station-token');
  });

  it('renders the section with the status chip and context, and a badge-only scan shows "Engineering responded"', async () => {
    renderKiosk();
    await scanMyJobs();

    const section = await screen.findByTestId('crew-my-suggestions');
    expect(section).toHaveTextContent('Your suggestions · 1');
    expect(within(section).getByText('CL-0042')).toBeInTheDocument();
    expect(within(section).getByTestId('kiosk-my-suggestion-status')).toHaveTextContent('Under review');
    expect(within(section).getByText('ZZ-100-TEST-A Rev A · Unit TU-1000-A')).toBeInTheDocument();
    expect(within(section).getByTestId('kiosk-my-suggestion-response-withheld')).toHaveTextContent(
      RESPONSE_WITHHELD_CREW
    );
    expect(RESPONSE_WITHHELD_CREW).toBe('Engineering responded — open it at /kiosk or a desk');
    expect(within(section).queryByTestId('kiosk-my-suggestion-response')).toBeNull();
  });

  it('shows the response text when the server sent it (a badge + PIN scan)', async () => {
    mocked.getMyChangeSuggestions.mockResolvedValue(
      suggestions([suggestion({ response_text: 'Use <REF> dims.', response_text_withheld: false })])
    );
    renderKiosk();
    await scanMyJobs();

    const section = await screen.findByTestId('crew-my-suggestions');
    expect(within(section).getByTestId('kiosk-my-suggestion-response')).toHaveTextContent('Use <REF> dims.');
    expect(within(section).queryByTestId('kiosk-my-suggestion-response-withheld')).toBeNull();
  });

  it('a failed suggestions read still opens the sheet with the jobs, and no section', async () => {
    mocked.getMyChangeSuggestions.mockRejectedValue(new Error('network down'));
    renderKiosk();
    await scanMyJobs();

    expect(await screen.findByText(/your open jobs · 1/i)).toBeInTheDocument();
    expect(screen.queryByTestId('crew-my-suggestions')).not.toBeInTheDocument();
  });

  it('an empty list renders no section (no "Your suggestions · 0" on every scan)', async () => {
    mocked.getMyChangeSuggestions.mockResolvedValue(suggestions([]));
    renderKiosk();
    await scanMyJobs();

    expect(await screen.findByText(/your open jobs · 1/i)).toBeInTheDocument();
    expect(screen.queryByTestId('crew-my-suggestions')).not.toBeInTheDocument();
  });

  it('a failed jobs read still shows the suggestions', async () => {
    mocked.getMyActiveJob.mockRejectedValue(new Error('network down'));
    renderKiosk();
    await scanMyJobs();

    expect(await screen.findByTestId('crew-my-suggestions')).toBeInTheDocument();
    expect(screen.getByText(/your open jobs · 0/i)).toBeInTheDocument();
  });

  it('an older client module without the function still opens the sheet', async () => {
    const original = mocked.getMyChangeSuggestions;
    (mocked as { getMyChangeSuggestions: unknown }).getMyChangeSuggestions = undefined;
    try {
      renderKiosk();
      await scanMyJobs();
      expect(await screen.findByText(/your open jobs · 1/i)).toBeInTheDocument();
      expect(screen.queryByTestId('crew-my-suggestions')).not.toBeInTheDocument();
    } finally {
      (mocked as { getMyChangeSuggestions: unknown }).getMyChangeSuggestions = original;
    }
  });

  describe('idle flow reset', () => {
    beforeEach(() => jest.useFakeTimers());
    afterEach(() => {
      act(() => jest.runOnlyPendingTimers());
      jest.useRealTimers();
    });

    it('discards the list after 90 s idle, and a new scan reads again', async () => {
      const user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime });
      renderKiosk();
      await act(async () => {});
      await scanMyJobs(user as unknown as typeof userEvent);
      expect(await screen.findByTestId('crew-my-suggestions')).toBeInTheDocument();

      await act(async () => {
        jest.advanceTimersByTime(91_000);
      });
      expect(screen.queryByTestId('crew-my-suggestions')).not.toBeInTheDocument();
      expect(screen.queryByRole('region', { name: /your jobs/i })).not.toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: /my jobs/i }));
      await user.keyboard('9001{Enter}');
      await waitFor(() => expect(mocked.getMyChangeSuggestions).toHaveBeenCalledTimes(2));
    });
  });
});
