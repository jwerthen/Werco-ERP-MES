/**
 * OperatorKiosk — "My suggestions" (Unit Change Log PR 8).
 *
 * The /kiosk operator sees their own floor suggestions and the office's answers. What has to hold on a
 * SHARED operator tablet:
 *  - the header chip carries the server's open count and an amber dot for a new response;
 *  - opening it refetches and shows the full response text (a /kiosk session is never withheld);
 *  - the "Engineering responded" strip sits BELOW the dispatch notice, names only the entry (never the
 *    response text), and is hidden behind the doc viewer;
 *  - the strip's dismiss lasts for the session: it survives a workstation switch and is cleared by a
 *    user change;
 *  - a late answer for the previous operator never lands on the next one's screen;
 *  - a failed read keeps the last list and never flips the Online/Offline chip;
 *  - an older api without the function renders nothing.
 *
 * Fictitious data only (ZZ-100-TEST-A, TU-1000-A).
 */

import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import OperatorKiosk from './OperatorKiosk';
import api from '../services/api';
import { useAuth } from '../context/AuthContext';
import type { DispatchNotice } from '../types';
import type { MySuggestionItem, MySuggestionsResponse } from '../types/partChange';

jest.mock('../context/CompanyContext', () => ({ useCompany: () => ({ currentCompany: null }) }));

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getWorkCenterQueue: jest.fn(),
    getMyActiveJob: jest.fn(),
    getWorkCenters: jest.fn(),
    getScrapReasonCodes: jest.fn(),
    getOperationDocuments: jest.fn(),
    getMyChangeSuggestions: jest.fn(),
    clockIn: jest.fn(),
    clockOut: jest.fn(),
  },
}));

jest.mock('../context/AuthContext', () => ({ useAuth: jest.fn() }));

jest.mock('../components/kiosk/KioskDocViewer', () => ({
  __esModule: true,
  default: () => <div data-testid="mock-doc-viewer" />,
}));

const mockedApi = api as jest.Mocked<typeof api>;
const mockedUseAuth = useAuth as jest.Mock;

const SERVER_TIME = '2026-12-11T16:00:00Z';
const CENTERS = [
  { id: 7, code: 'DEBUR1', name: 'Deburr bench', is_active: true },
  { id: 12, code: 'LASER1', name: 'Laser table', is_active: true },
];
const QUEUE_ITEM = {
  operation_id: 32,
  work_order_id: 10,
  work_order_number: 'WO-TEST-0001',
  part_number: 'ZZ-100-TEST-A',
  part_name: 'Test plate',
  operation_number: '20',
  operation_name: 'Deburr',
  work_center_id: 7,
  status: 'ready',
  quantity_ordered: 5,
  quantity_complete: 0,
  priority: 5,
  due_date: null,
  laser_nest: {
    id: 7,
    nest_name: 'CNC0042',
    cnc_number: 'CNC-0042',
    planned_runs: 5,
    completed_runs: 0,
    remaining_runs: 5,
    material: 'A36',
    thickness: '0.25in',
    has_document: true,
    document_id: 22,
  },
};
const NOTICE: DispatchNotice = {
  id: 90231,
  occurred_at: '2026-12-11T15:50:00Z',
  work_center_id: 7,
  work_center_code: 'DEBUR1',
  change_kind: 'machine_order',
  actor_display: 'Xyz',
  next_up_before: null,
  next_up_after: {
    operation_id: 32,
    work_order_number: 'WO-TEST-0001',
    unit_number: null,
    operation_number: '20',
    operation_name: 'Deburr',
    part_number: 'ZZ-100-TEST-A',
  },
  moved_up: [32],
  updates_in_window: 1,
};

function item(overrides: Partial<MySuggestionItem> = {}): MySuggestionItem {
  return {
    id: 42,
    label: 'CL-0042',
    title: 'Add a chamfer',
    status: 'open',
    part_number: 'ZZ-100-TEST-A',
    part_revision: 'A',
    unit_number: 'TU-1000-A',
    created_at: '2026-12-09T15:00:00Z',
    has_response: true,
    response_text: 'Use <REF> dims from sheet 2.',
    response_text_withheld: false,
    response_by_name: 'Eng Xyz',
    response_on: '2026-12-11',
    responded_at: '2026-12-11T15:30:00Z',
    last_activity_at: '2026-12-11T15:30:00Z',
    has_new_response: true,
    ...overrides,
  };
}

function list(items: MySuggestionItem[], openCount = items.length, newCount?: number): MySuggestionsResponse {
  return {
    items,
    open_count: openCount,
    new_response_count: newCount ?? items.filter(it => it.has_new_response).length,
    server_time: SERVER_TIME,
  };
}

function signedInAs(id: number, firstName: string) {
  return {
    user: {
      id,
      first_name: firstName,
      last_name: 'Test',
      employee_id: `9001-${id}`,
      role: 'operator',
      email: `${id}@x.test`,
    },
    isAuthenticated: true,
    isLoading: false,
    loginWithEmployeeId: jest.fn(),
    logout: jest.fn(),
  };
}

const KIOSK_URL = '/kiosk?kiosk=1&work_center_id=7&work_center_code=DEBUR1';

function kioskTree() {
  return (
    <MemoryRouter initialEntries={[KIOSK_URL]}>
      <OperatorKiosk />
    </MemoryRouter>
  );
}

function followsInDocument(earlier: Element, later: Element): boolean {
  return Boolean(earlier.compareDocumentPosition(later) & Node.DOCUMENT_POSITION_FOLLOWING);
}

describe('OperatorKiosk my suggestions', () => {
  const originalFetcher = mockedApi.getMyChangeSuggestions;

  beforeEach(() => {
    jest.clearAllMocks();
    window.localStorage.clear();
    window.sessionStorage.clear();
    (mockedApi as { getMyChangeSuggestions: unknown }).getMyChangeSuggestions = originalFetcher;
    mockedUseAuth.mockReturnValue(signedInAs(3, 'Rosa'));
    mockedApi.getWorkCenters.mockResolvedValue(CENTERS as never);
    mockedApi.getScrapReasonCodes.mockResolvedValue([] as never);
    mockedApi.getMyActiveJob.mockResolvedValue({
      active_jobs: [],
      active_job: null,
      server_time: SERVER_TIME,
    } as never);
    mockedApi.getWorkCenterQueue.mockResolvedValue({ queue: [QUEUE_ITEM], server_time: SERVER_TIME } as never);
  });

  afterAll(() => {
    (mockedApi as { getMyChangeSuggestions: unknown }).getMyChangeSuggestions = originalFetcher;
  });

  it('shows the server open count on the header chip, with the dot only for a new response', async () => {
    mockedApi.getMyChangeSuggestions.mockResolvedValue(
      list([item(), item({ id: 43, label: 'CL-0043', has_new_response: false })], 5)
    );
    const view = render(kioskTree());

    const chip = await screen.findByTestId('kiosk-my-suggestions-chip');
    expect(chip).toHaveTextContent('5');
    expect(chip).toHaveAccessibleName('My suggestions, 5 open, new response');
    expect(within(chip).getByTestId('kiosk-my-suggestions-new-dot')).toBeInTheDocument();
    view.unmount();

    mockedApi.getMyChangeSuggestions.mockResolvedValue(list([item({ has_new_response: false })], 1, 0));
    render(kioskTree());
    const quiet = await screen.findByTestId('kiosk-my-suggestions-chip');
    expect(quiet).toHaveAccessibleName('My suggestions, 1 open');
    expect(within(quiet).queryByTestId('kiosk-my-suggestions-new-dot')).toBeNull();
  });

  it('hides the chip when the operator has no suggestions', async () => {
    mockedApi.getMyChangeSuggestions.mockResolvedValue(list([], 0, 0));
    render(kioskTree());
    await waitFor(() => expect(mockedApi.getMyChangeSuggestions).toHaveBeenCalled());
    await screen.findByRole('button', { name: /^work order WO-TEST-0001/i });
    expect(screen.queryByTestId('kiosk-my-suggestions-chip')).not.toBeInTheDocument();
    expect(screen.queryByTestId('kiosk-my-suggestions-strip')).not.toBeInTheDocument();
  });

  it('opens the modal from the chip, refetches, and shows the full response text', async () => {
    mockedApi.getMyChangeSuggestions.mockResolvedValue(list([item()]));
    render(kioskTree());
    fireEvent.click(await screen.findByTestId('kiosk-my-suggestions-chip'));

    const dialog = await screen.findByRole('dialog', { name: 'My suggestions' });
    expect(mockedApi.getMyChangeSuggestions).toHaveBeenCalledTimes(2);
    const response = within(dialog).getByTestId('kiosk-my-suggestion-response');
    expect(response).toHaveTextContent('Use <REF> dims from sheet 2.');
    expect(response).toHaveTextContent('Eng Xyz');
    expect(within(dialog).getByTestId('kiosk-my-suggestion-new')).toBeInTheDocument();
  });

  it('puts the strip BELOW the dispatch notice, names only the entry, and opens the modal from View', async () => {
    mockedApi.getWorkCenterQueue.mockResolvedValue({
      queue: [QUEUE_ITEM],
      dispatch_notice: NOTICE,
      server_time: SERVER_TIME,
    } as never);
    mockedApi.getMyChangeSuggestions.mockResolvedValue(list([item()]));
    render(kioskTree());

    const strip = await screen.findByTestId('kiosk-my-suggestions-strip');
    const notice = await screen.findByTestId('dispatch-notice');
    expect(followsInDocument(notice, strip)).toBe(true);
    expect(strip).toHaveTextContent('Engineering responded to CL-0042');
    // The shared screen's strip never carries the office's words.
    expect(strip).not.toHaveTextContent('REF');

    fireEvent.click(within(strip).getByTestId('kiosk-my-suggestions-strip-view'));
    expect(await screen.findByRole('dialog', { name: 'My suggestions' })).toBeInTheDocument();
  });

  it('hides the strip behind the doc viewer', async () => {
    mockedApi.getMyChangeSuggestions.mockResolvedValue(list([item()]));
    render(kioskTree());
    await screen.findByTestId('kiosk-my-suggestions-strip');

    const card = await screen.findByRole('button', { name: /^work order WO-TEST-0001/i });
    fireEvent.click(within(card).getByRole('button', { name: /open nest pdf/i }));
    expect(await screen.findByTestId('mock-doc-viewer')).toBeInTheDocument();
    expect(screen.queryByTestId('kiosk-my-suggestions-strip')).not.toBeInTheDocument();
  });

  it('keeps the session dismiss across a workstation switch', async () => {
    mockedApi.getMyChangeSuggestions.mockResolvedValue(list([item()]));
    render(kioskTree());
    fireEvent.click(await screen.findByTestId('kiosk-my-suggestions-strip-dismiss'));
    expect(screen.queryByTestId('kiosk-my-suggestions-strip')).not.toBeInTheDocument();

    fireEvent.click(await screen.findByRole('button', { name: 'Change workstation' }));
    fireEvent.click(await screen.findByRole('button', { name: /LASER1 Laser table/i }));
    await waitFor(() => expect(mockedApi.getWorkCenterQueue).toHaveBeenLastCalledWith(12));

    // Still the same operator's session: the dismiss holds, the chip stays.
    expect(screen.queryByTestId('kiosk-my-suggestions-strip')).not.toBeInTheDocument();
    expect(screen.getByTestId('kiosk-my-suggestions-chip')).toBeInTheDocument();
  });

  it('clears the dismiss on a user change', async () => {
    mockedApi.getMyChangeSuggestions.mockResolvedValue(list([item()]));
    const view = render(kioskTree());
    fireEvent.click(await screen.findByTestId('kiosk-my-suggestions-strip-dismiss'));
    expect(screen.queryByTestId('kiosk-my-suggestions-strip')).not.toBeInTheDocument();

    // Ben badges in on the same tablet: his own new response shows.
    mockedApi.getMyChangeSuggestions.mockResolvedValue(list([item({ id: 77, label: 'CL-0077' })]));
    mockedUseAuth.mockReturnValue(signedInAs(4, 'Ben'));
    view.rerender(kioskTree());
    expect(await screen.findByTestId('kiosk-my-suggestions-strip')).toHaveTextContent('CL-0077');

    // Rosa coming back is a NEW session: the dismiss did not outlive hers.
    mockedApi.getMyChangeSuggestions.mockResolvedValue(list([item()]));
    mockedUseAuth.mockReturnValue(signedInAs(3, 'Rosa'));
    view.rerender(kioskTree());
    expect(await screen.findByTestId('kiosk-my-suggestions-strip')).toHaveTextContent('CL-0042');
  });

  it('drops a late answer for the previous operator after a user change', async () => {
    let finishRosa: (value: MySuggestionsResponse) => void = () => undefined;
    mockedApi.getMyChangeSuggestions
      .mockImplementationOnce(() => new Promise<MySuggestionsResponse>(resolve => (finishRosa = resolve)))
      .mockResolvedValue(
        list([
          item({ id: 77, label: 'CL-0077', title: 'Ben idea', response_text: 'Ben answer.', has_new_response: false }),
        ])
      );
    const view = render(kioskTree());
    await waitFor(() => expect(mockedApi.getMyChangeSuggestions).toHaveBeenCalledTimes(1));

    mockedUseAuth.mockReturnValue(signedInAs(4, 'Ben'));
    view.rerender(kioskTree());
    fireEvent.click(await screen.findByTestId('kiosk-my-suggestions-chip'));
    const dialog = await screen.findByRole('dialog', { name: 'My suggestions' });
    expect(within(dialog).getByText('Ben idea')).toBeInTheDocument();

    await act(async () => {
      finishRosa(list([item({ title: 'Rosa idea', response_text: 'Rosa answer.' })]));
    });
    expect(screen.queryByText('Rosa idea')).not.toBeInTheDocument();
    expect(screen.queryByText('Rosa answer.')).not.toBeInTheDocument();
    expect(screen.queryByTestId('kiosk-my-suggestions-strip')).not.toBeInTheDocument();
    expect(within(dialog).getByText('Ben idea')).toBeInTheDocument();
  });

  it('keeps the last list on a failed read and never flips the Offline chip', async () => {
    mockedApi.getMyChangeSuggestions
      .mockResolvedValueOnce(list([item()]))
      .mockRejectedValueOnce(new Error('network down'));
    render(kioskTree());
    fireEvent.click(await screen.findByTestId('kiosk-my-suggestions-chip'));
    await waitFor(() => expect(mockedApi.getMyChangeSuggestions).toHaveBeenCalledTimes(2));

    const dialog = await screen.findByRole('dialog', { name: 'My suggestions' });
    expect(within(dialog).getByText('Add a chamfer')).toBeInTheDocument();
    expect(screen.getByText('Online')).toBeInTheDocument();
    expect(screen.queryByText('Offline')).not.toBeInTheDocument();
  });

  it('renders nothing when the api has no getMyChangeSuggestions (older mock or bundle)', async () => {
    (mockedApi as { getMyChangeSuggestions: unknown }).getMyChangeSuggestions = undefined;
    render(kioskTree());
    await screen.findByRole('button', { name: /^work order WO-TEST-0001/i });
    expect(screen.queryByTestId('kiosk-my-suggestions-chip')).not.toBeInTheDocument();
    expect(screen.queryByTestId('kiosk-my-suggestions-strip')).not.toBeInTheDocument();
  });
});
