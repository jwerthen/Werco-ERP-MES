/**
 * Labor Review — the Labor AI additions (spec §8.1).
 *
 * What these pin:
 *  - the default view: Labor AI on → the list the person sees is Needs you; off → All, and an
 *    explicit `view=all` is never sent;
 *  - Accept suggestion is offered only for a one-click suggestion and is NON-optimistic: it
 *    calls the ordinary set-clock-out verb with Labor AI's time, the "Labor AI suggestion: "
 *    reason and `accepted_labor_ai_suggestion`, then re-reads; a refusal is shown verbatim;
 *  - the Edit path (Close clock) pre-fills the dialog with the suggestion;
 *  - bulk approve sends {id, version} pairs, reports refusals as a warning, and the selection
 *    does not survive a page change;
 *  - the shadow / stale strips and the Admin link gate;
 *  - the Learned times tab lives in the URL and loads its own list.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import api from '../services/api';
import { ToastProvider } from '../components/ui';
import LaborReview, { LABOR_REVIEW_PAGE_SIZE, acceptReason, describeBulkResult } from './LaborReview';
import type { LaborReviewEntry, LaborReviewListResponse, SetClockOutResponse } from '../types/laborReview';
import type {
  BulkApproveResponse,
  LaborAiAssessment,
  LaborAiPreview,
  LaborAiSummary,
  LaborStandardsListResponse,
} from '../types/laborAi';
import type { UserRole } from '../types';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    listLaborReviewEntries: jest.fn(),
    getWorkCenters: jest.fn(),
    approveTimeEntry: jest.fn(),
    unapproveTimeEntry: jest.fn(),
    setTimeEntryClockOut: jest.fn(),
    bulkApproveTimeEntries: jest.fn(),
    getLaborAiSummary: jest.fn(),
    getLaborAiPreview: jest.fn(),
    listLaborStandards: jest.fn(),
  },
}));

let mockRole: UserRole = 'supervisor';
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, role: mockRole, is_superuser: false },
    isAuthenticated: true,
    isLoading: false,
  }),
}));

const mockedApi = api as jest.Mocked<typeof api>;

const assessment = (overrides: Partial<LaborAiAssessment> = {}): LaborAiAssessment => ({
  verdict: 'auto_closable',
  effective_verdict: 'needs_review',
  reasons: ['past_shift_end'],
  explanation: 'Still open 3h after the shift ended; the next clock-in on this machine was at 5:10 PM.',
  confidence: 0.92,
  suggested_clock_out: '2026-11-20T23:10:00Z',
  suggestion_action: 'close',
  one_click: true,
  anchor: 'next_clock_in_same_wc',
  lower_bound: null,
  upper_bound: null,
  expected_hours: null,
  standard: null,
  action_due_at: null,
  will_act_automatically: false,
  closed_by_labor_ai: false,
  approved_by_labor_ai: false,
  ...overrides,
});

const makeEntry = (id: number, employee_name: string, overrides: Partial<LaborReviewEntry> = {}): LaborReviewEntry => ({
  id,
  version: 3,
  user_id: 7,
  employee_name,
  employee_id: 'E-007',
  work_order_id: 42,
  work_order_number: 'WO-1042',
  work_order_status: 'in_progress',
  operation_id: 900,
  operation_number: '10',
  operation_name: 'Deburr',
  operation_status: 'in_progress',
  work_center_id: 3,
  work_center_name: 'Bench',
  entry_type: 'run',
  source: 'kiosk',
  clock_in: '2026-11-20T13:00:00Z',
  clock_out: null,
  duration_hours: null,
  elapsed_hours: 10,
  is_open: true,
  quantity_produced: 0,
  quantity_scrapped: 0,
  approved: null,
  approved_by: null,
  approved_by_name: null,
  production_day: '2026-11-20',
  shift_name: 'First',
  shift_end: '2026-11-20T21:30:00Z',
  flags: [],
  can_approve: false,
  can_unapprove: false,
  can_set_clock_out: true,
  backfill_detected: false,
  backfill_signal: null,
  labor_ai: null,
  ...overrides,
});

const makeList = (
  items: LaborReviewEntry[],
  overrides: Partial<LaborReviewListResponse> = {}
): LaborReviewListResponse => ({
  items,
  total: items.length,
  page: 1,
  page_size: LABOR_REVIEW_PAGE_SIZE,
  has_next: false,
  start_date: '2026-11-17',
  end_date: '2026-11-23',
  flag_counts: {},
  long_entry_hours: 12,
  long_zero_pieces_hours: 4,
  ...overrides,
});

const summary = (overrides: Partial<LaborAiSummary> = {}): LaborAiSummary => ({
  enabled: true,
  auto_approve: false,
  auto_close: false,
  state: {
    last_learned_at: null,
    last_learn_summary: null,
    last_sweep_at: null,
    last_sweep_summary: null,
    sweep_stale: false,
  },
  needs_review_open: 1,
  needs_review_closed: 0,
  ready_to_approve: 2,
  last_7_days: {
    auto_closed: 0,
    auto_approved: 0,
    reverted: 0,
    overridden: 0,
    shadow_would_close: 4,
    shadow_would_approve: 9,
    accepted: 0,
    edited: 0,
  },
  standards: { total: 0, laser_programs: 0, part_operations: 0, newest_sample_at: null },
  ...overrides,
});

const preview: LaborAiPreview = {
  would_close_now: 2,
  would_close_hard: 1,
  would_approve_now: 5,
  backlog_open_due: 3,
  needs_review: 4,
  shadow_last_7_days: { close: 4, approve: 9 },
  close_accuracy: null,
  acceptance_rate: null,
};

const aiOn = (overrides: Partial<LaborReviewListResponse> = {}): Partial<LaborReviewListResponse> => ({
  labor_ai_enabled: true,
  labor_ai_auto_approve: false,
  labor_ai_auto_close: false,
  labor_ai_sweep_stale: false,
  ai_counts: { needs_review: 1, auto_approvable: 2 },
  ...overrides,
});

let currentSearch = '';
function LocationProbe() {
  currentSearch = useLocation().search;
  return null;
}

const renderPage = (path = '/labor-review') =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <ToastProvider>
        <Routes>
          <Route
            path="/labor-review"
            element={
              <>
                <LaborReview />
                <LocationProbe />
              </>
            }
          />
        </Routes>
      </ToastProvider>
    </MemoryRouter>
  );

const listCalls = () => mockedApi.listLaborReviewEntries.mock.calls.map(call => call[0] ?? {});

beforeEach(() => {
  jest.clearAllMocks();
  mockRole = 'supervisor';
  currentSearch = '';
  mockedApi.getWorkCenters.mockResolvedValue([]);
  mockedApi.getLaborAiSummary.mockResolvedValue(summary());
  mockedApi.getLaborAiPreview.mockResolvedValue(preview);
});

describe('pure helpers', () => {
  it('builds the Accept reason from the explanation, capped at 500', () => {
    expect(acceptReason('Closed at the handoff.')).toBe('Labor AI suggestion: Closed at the handoff.');
    expect(acceptReason('x'.repeat(600))).toHaveLength(500);
  });

  it('words a bulk result with refusals as a warning naming the refused ids', () => {
    const response: BulkApproveResponse = {
      approved: 2,
      refused: 1,
      results: [
        { id: 1, outcome: 'approved', status_code: 200, detail: null, entry: null },
        { id: 2, outcome: 'approved', status_code: 200, detail: null, entry: null },
        { id: 3, outcome: 'refused', status_code: 403, detail: 'You cannot approve your own time.', entry: null },
      ],
    };
    const result = describeBulkResult(response);
    expect(result.kind).toBe('warning');
    expect(result.text).toContain('Approved 2');
    expect(result.text).toContain('#3: You cannot approve your own time.');
  });
});

describe('default view', () => {
  it('shows Needs you when Labor AI is on and no view is in the URL', async () => {
    mockedApi.listLaborReviewEntries.mockImplementation(async params =>
      params?.view === 'needs_you'
        ? makeList([makeEntry(11, 'Avery Example', { labor_ai: assessment() })], aiOn())
        : makeList([makeEntry(12, 'Blake Sample')], aiOn())
    );
    renderPage();
    expect(await screen.findAllByText('Avery Example')).not.toHaveLength(0);
    expect(screen.queryByText('Blake Sample')).not.toBeInTheDocument();
    expect(listCalls().some(params => params.view === 'needs_you')).toBe(true);
    const viewGroup = screen.getByRole('group', { name: 'Labor AI view' });
    expect(within(viewGroup).getByRole('button', { name: /Needs you/ })).toHaveAttribute('aria-pressed', 'true');
  });

  it('stays on All and never sends a view when Labor AI is off', async () => {
    mockedApi.listLaborReviewEntries.mockResolvedValue(
      makeList([makeEntry(12, 'Blake Sample')], { labor_ai_enabled: false })
    );
    renderPage();
    expect(await screen.findAllByText('Blake Sample')).not.toHaveLength(0);
    expect(listCalls().every(params => params.view === undefined)).toBe(true);
    expect(screen.queryByRole('group', { name: 'Labor AI view' })).not.toBeInTheDocument();
    expect(screen.queryByTestId('labor-ai-shadow-strip')).not.toBeInTheDocument();
  });

  it('an explicit view=all is honored without a view param on the wire', async () => {
    mockedApi.listLaborReviewEntries.mockResolvedValue(makeList([makeEntry(12, 'Blake Sample')], aiOn()));
    renderPage('/labor-review?view=all');
    expect(await screen.findAllByText('Blake Sample')).not.toHaveLength(0);
    expect(listCalls().every(params => params.view === undefined)).toBe(true);
  });

  it('keeps status=open working alongside Labor AI', async () => {
    mockedApi.listLaborReviewEntries.mockResolvedValue(makeList([makeEntry(12, 'Blake Sample')], aiOn()));
    renderPage('/labor-review?view=all&status=open');
    await screen.findAllByText('Blake Sample');
    expect(listCalls()[0]).toEqual(expect.objectContaining({ status: 'open' }));
  });
});

describe('Accept suggestion', () => {
  it('is offered only for a one-click suggestion the person may apply', async () => {
    mockedApi.listLaborReviewEntries.mockResolvedValue(
      makeList(
        [
          makeEntry(21, 'Avery Example', { labor_ai: assessment() }),
          makeEntry(22, 'Blake Sample', { labor_ai: assessment({ one_click: false }) }),
          makeEntry(23, 'Casey Demo', { labor_ai: assessment(), can_set_clock_out: false }),
        ],
        aiOn()
      )
    );
    renderPage('/labor-review?view=needs_you');
    await screen.findAllByText('Avery Example');
    expect(
      screen.getAllByRole('button', { name: /Accept Labor AI suggestion for Avery Example/ }).length
    ).toBeGreaterThan(0);
    expect(
      screen.queryByRole('button', { name: /Accept Labor AI suggestion for Blake Sample/ })
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Accept Labor AI suggestion for Casey Demo/ })).not.toBeInTheDocument();
  });

  it('applies the suggestion through set-clock-out, labelled, then re-reads (non-optimistic)', async () => {
    const entry = makeEntry(21, 'Avery Example', { labor_ai: assessment() });
    mockedApi.listLaborReviewEntries.mockResolvedValue(makeList([entry], aiOn()));
    let resolveSave: (value: SetClockOutResponse) => void = () => undefined;
    mockedApi.setTimeEntryClockOut.mockImplementation(
      () =>
        new Promise<SetClockOutResponse>(resolve => {
          resolveSave = resolve;
        })
    );
    renderPage('/labor-review?view=needs_you');
    await screen.findAllByText('Avery Example');
    const callsBefore = mockedApi.listLaborReviewEntries.mock.calls.length;

    fireEvent.click(screen.getAllByRole('button', { name: /Accept Labor AI suggestion for Avery Example/ })[0]);
    expect(mockedApi.setTimeEntryClockOut).toHaveBeenCalledWith(21, {
      clock_out: '2026-11-20T23:10:00Z',
      reason: acceptReason(entry.labor_ai?.explanation),
      version: 3,
      accepted_labor_ai_suggestion: true,
    });
    // Nothing re-read or changed on screen until the server answers.
    expect(mockedApi.listLaborReviewEntries.mock.calls.length).toBe(callsBefore);

    await act(async () => {
      resolveSave({
        entry: { ...entry, is_open: false, clock_out: '2026-11-20T23:10:00Z' },
        changed: true,
        previous_clock_out: null,
        previous_duration_hours: null,
        hours: null,
      });
    });
    await waitFor(() => expect(mockedApi.listLaborReviewEntries.mock.calls.length).toBeGreaterThan(callsBefore));
    expect(await screen.findByText(/Clock-out set for Avery Example/)).toBeInTheDocument();
  });

  it('shows a refusal verbatim', async () => {
    mockedApi.listLaborReviewEntries.mockResolvedValue(
      makeList([makeEntry(21, 'Avery Example', { labor_ai: assessment() })], aiOn())
    );
    mockedApi.setTimeEntryClockOut.mockRejectedValue({
      response: { status: 409, data: { detail: 'This entry was approved meanwhile.' } },
    });
    renderPage('/labor-review?view=needs_you');
    await screen.findAllByText('Avery Example');
    fireEvent.click(screen.getAllByRole('button', { name: /Accept Labor AI suggestion for Avery Example/ })[0]);
    expect(await screen.findByText('This entry was approved meanwhile.')).toBeInTheDocument();
  });

  it('pre-fills the Close clock dialog with the suggestion', async () => {
    mockedApi.listLaborReviewEntries.mockResolvedValue(
      makeList([makeEntry(21, 'Avery Example', { labor_ai: assessment({ one_click: false }) })], aiOn())
    );
    renderPage('/labor-review?view=needs_you');
    await screen.findAllByText('Avery Example');
    fireEvent.click(screen.getAllByRole('button', { name: 'Close clock for Avery Example' })[0]);
    expect(await screen.findByText(/Pre-filled with Labor AI's suggestion/)).toBeInTheDocument();
    const reason = screen.getByLabelText(/Reason/) as HTMLTextAreaElement;
    expect(reason.value.startsWith('Labor AI suggestion: ')).toBe(true);
  });
});

describe('bulk approve', () => {
  const ready = (id: number, name: string) =>
    makeEntry(id, name, {
      version: 10 + id,
      is_open: false,
      clock_out: '2026-11-20T21:00:00Z',
      duration_hours: 8,
      can_approve: true,
      labor_ai: assessment({
        verdict: 'auto_approvable',
        effective_verdict: 'auto_approvable',
        suggested_clock_out: null,
        one_click: false,
      }),
    });

  it('sends {id, version} pairs and reports refusals as a warning', async () => {
    mockedApi.listLaborReviewEntries.mockResolvedValue(
      makeList([ready(31, 'Avery Example'), ready(32, 'Blake Sample')], aiOn())
    );
    mockedApi.bulkApproveTimeEntries.mockResolvedValue({
      approved: 1,
      refused: 1,
      results: [
        { id: 31, outcome: 'approved', status_code: 200, detail: null, entry: null },
        {
          id: 32,
          outcome: 'refused',
          status_code: 409,
          detail: 'This entry changed since you loaded it.',
          entry: null,
        },
      ],
    });
    renderPage('/labor-review?view=ready');
    await screen.findAllByText('Avery Example');
    fireEvent.click(screen.getAllByRole('checkbox', { name: "Select Avery Example's entry" })[0]);
    fireEvent.click(screen.getAllByRole('checkbox', { name: "Select Blake Sample's entry" })[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Approve selected (2)' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Approve 2 entries?')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: /Approve/ }));
    await waitFor(() =>
      expect(mockedApi.bulkApproveTimeEntries).toHaveBeenCalledWith([
        { id: 31, version: 41 },
        { id: 32, version: 42 },
      ])
    );
    expect(await screen.findByText(/#32: This entry changed since you loaded it\./)).toBeInTheDocument();
  });

  it('clears the selection on a page change', async () => {
    mockedApi.listLaborReviewEntries.mockImplementation(async params =>
      makeList([ready(31, 'Avery Example')], aiOn({ has_next: true, total: 60, page: params?.page ?? 1 }))
    );
    renderPage('/labor-review?view=ready');
    await screen.findAllByText('Avery Example');
    fireEvent.click(screen.getAllByRole('checkbox', { name: "Select Avery Example's entry" })[0]);
    expect(screen.getByRole('button', { name: 'Approve selected (1)' })).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: /next/i })[0]);
    await waitFor(() => expect(currentSearch).toContain('page=2'));
    await waitFor(() => expect(screen.queryByRole('button', { name: /Approve selected/ })).not.toBeInTheDocument());
  });

  it('offers no selection on the Needs you view', async () => {
    mockedApi.listLaborReviewEntries.mockResolvedValue(makeList([ready(31, 'Avery Example')], aiOn()));
    renderPage('/labor-review?view=needs_you');
    await screen.findAllByText('Avery Example');
    expect(screen.queryByRole('checkbox', { name: "Select Avery Example's entry" })).not.toBeInTheDocument();
  });
});

describe('strips', () => {
  it('shadow strip uses the summary for a supervisor and hides the Admin link', async () => {
    mockedApi.listLaborReviewEntries.mockResolvedValue(makeList([], aiOn()));
    renderPage('/labor-review?view=all');
    const strip = await screen.findByTestId('labor-ai-shadow-strip');
    await waitFor(() => expect(strip).toHaveTextContent('would have closed 4 and approved 9'));
    expect(mockedApi.getLaborAiPreview).not.toHaveBeenCalled();
    expect(within(strip).queryByRole('link')).not.toBeInTheDocument();
  });

  it('shadow strip uses the live preview and links to Admin for an admin', async () => {
    mockRole = 'admin';
    mockedApi.listLaborReviewEntries.mockResolvedValue(makeList([], aiOn()));
    renderPage('/labor-review?view=all');
    const strip = await screen.findByTestId('labor-ai-shadow-strip');
    await waitFor(() => expect(strip).toHaveTextContent('It would close 2 and approve 5 right now.'));
    expect(within(strip).getByRole('link', { name: /Turn on in Admin/ })).toHaveAttribute(
      'href',
      '/admin/settings?tab=laborai'
    );
  });

  it('warns when the background sweep is stale', async () => {
    mockedApi.listLaborReviewEntries.mockResolvedValue(makeList([], aiOn({ labor_ai_sweep_stale: true })));
    renderPage('/labor-review?view=all');
    expect(await screen.findByTestId('labor-ai-sweep-stale')).toHaveTextContent('background sweep is not running');
  });
});

describe('Learned times tab', () => {
  it('lives in the URL and loads the standards list instead of entries', async () => {
    mockedApi.listLaborReviewEntries.mockResolvedValue(makeList([], aiOn()));
    const standards: LaborStandardsListResponse = { items: [], total: 0, page: 1, page_size: 50, has_next: false };
    mockedApi.listLaborStandards.mockResolvedValue(standards);
    renderPage('/labor-review?view=all');
    await waitFor(() => expect(mockedApi.listLaborReviewEntries).toHaveBeenCalled());
    fireEvent.click(screen.getByRole('tab', { name: 'Learned times' }));
    await waitFor(() => expect(currentSearch).toContain('tab=learned'));
    // The tab opens on laser nests (owner ruling A, 2026-12-07).
    expect(await screen.findByText('No laser nest has a learned time yet.')).toBeInTheDocument();
    expect(mockedApi.listLaborStandards).toHaveBeenCalledWith(expect.objectContaining({ key_group: 'nest' }));
  });
});
