/**
 * OperatorKiosk — the floor Suggest verb (Unit Change Log PR 5a).
 *
 * The single-operator kiosk's session is the author, so Suggest posts straight to
 * `POST /shop-floor/operations/{id}/change-suggestions` with the operator's words
 * only. It is NOT a hold: production keeps running, so no hold, clock-out or
 * completion call may fire. Non-optimistic: a refusal stays in the overlay.
 */
import React from 'react';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import OperatorKiosk from './OperatorKiosk';
import api from '../services/api';
import { useAuth } from '../context/AuthContext';
import type { PartChangeEntryDetail } from '../types/partChange';

jest.mock('../context/CompanyContext', () => ({ useCompany: () => ({ currentCompany: null }) }));

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getWorkCenterQueue: jest.fn(),
    getMyActiveJob: jest.fn(),
    getWorkCenters: jest.fn(),
    getScrapReasonCodes: jest.fn(),
    clockIn: jest.fn(),
    clockOut: jest.fn(),
    completeOperation: jest.fn(),
    reportOperationProduction: jest.fn(),
    reduceOperationProduction: jest.fn(),
    holdOperation: jest.fn(),
    suggestPartChangeFromOperation: jest.fn(),
    uploadFloorSuggestionPhoto: jest.fn(),
  },
}));

jest.mock('../context/AuthContext', () => ({ useAuth: jest.fn() }));

const mockedApi = api as jest.Mocked<typeof api>;
const mockedUseAuth = useAuth as jest.Mock;

const ACTIVE_JOB = {
  time_entry_id: 501,
  clock_in: new Date(Date.now() - 60_000).toISOString(),
  entry_type: 'run',
  work_order_id: 9,
  operation_id: 31,
  work_center_id: 7,
  work_order_number: 'WO-TEST-0001',
  part_number: 'ZZ-100-TEST-A',
  part_name: 'Test unit',
  operation_name: 'Weld',
  operation_number: '10',
  quantity_ordered: 5,
  quantity_complete: 0,
};

/** The backend's `FLOOR_NO_PART_DETAIL` (owner ruling Q3), verbatim. */
const NO_PART_DETAIL =
  'This job has no part to suggest a change against, so the suggestion was not saved. Tell a supervisor.';

const ENTRY: PartChangeEntryDetail = {
  id: 12,
  label: 'CL-0012',
  part_id: 4,
  part_number: 'ZZ-100-TEST-A',
  part_revision: '0',
  kind: 'floor_suggestion',
  status: 'open',
  title: null,
  description: 'Add a gusset',
  work_order_id: 9,
  work_order_number: 'WO-TEST-0001',
  scope: 'all_units',
  author_id: 12,
  occurred_on: '2026-12-11',
  source: 'kiosk',
  created_at: '2026-12-11T15:00:00Z',
  updated_at: '2026-12-11T15:00:00Z',
  version: 1,
  events: [],
};

function renderKiosk() {
  return render(
    <MemoryRouter initialEntries={['/kiosk?kiosk=1&work_center_id=7&work_center_code=WELD1']}>
      <OperatorKiosk />
    </MemoryRouter>
  );
}

async function openSuggest() {
  const hero = await screen.findByRole('region', { name: /active job/i });
  const suggest = await within(hero).findByRole('button', { name: /^suggest$/i });
  expect(suggest).toBeEnabled();
  await userEvent.click(suggest);
  return screen.findByRole('dialog', { name: /suggest a change/i });
}

beforeEach(() => {
  jest.clearAllMocks();
  mockedUseAuth.mockReturnValue({
    user: { id: 3, first_name: 'Op', last_name: 'Test', employee_id: '9001', role: 'operator', email: 'o@x.y' },
    isAuthenticated: true,
    isLoading: false,
    loginWithEmployeeId: jest.fn(),
    logout: jest.fn(),
  });
  mockedApi.getWorkCenters.mockResolvedValue([]);
  mockedApi.getScrapReasonCodes.mockResolvedValue([]);
  mockedApi.getMyActiveJob.mockResolvedValue({ active_jobs: [ACTIVE_JOB], active_job: ACTIVE_JOB });
  mockedApi.getWorkCenterQueue.mockResolvedValue({ queue: [] });
});

describe('OperatorKiosk — Suggest', () => {
  it('sits on the running job with HOLD and Andon', async () => {
    renderKiosk();
    const hero = await screen.findByRole('region', { name: /active job/i });
    const hold = await within(hero).findByRole('button', { name: /^hold$/i });
    const andon = within(hero).getByRole('button', { name: /^andon$/i });
    const suggest = within(hero).getByRole('button', { name: /^suggest$/i });
    expect(hold.nextElementSibling).toBe(andon);
    expect(andon.nextElementSibling).toBe(suggest);
  });

  it('posts the words against the running operation and touches nothing about production', async () => {
    mockedApi.suggestPartChangeFromOperation.mockResolvedValue(ENTRY);
    renderKiosk();
    const dialog = await openSuggest();
    expect(within(dialog).getByText(/WO-TEST-0001 · Op 10 Weld/)).toBeInTheDocument();

    await userEvent.type(within(dialog).getByLabelText(/your suggestion/i), 'Move the tab inboard');
    await userEvent.click(within(dialog).getByTestId('kiosk-suggest-send'));

    await waitFor(() => expect(mockedApi.suggestPartChangeFromOperation).toHaveBeenCalledTimes(1));
    const [operationId, payload] = mockedApi.suggestPartChangeFromOperation.mock.calls[0];
    expect(operationId).toBe(31);
    expect(payload).toEqual({
      title: null,
      description: 'Move the tab inboard',
      request_key: expect.stringMatching(/^[A-Za-z0-9_-]{8,80}$/),
    });

    expect(await screen.findByText('Suggestion CL-0012 sent to engineering')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /suggest a change/i })).not.toBeInTheDocument());
    expect(mockedApi.holdOperation).not.toHaveBeenCalled();
    expect(mockedApi.clockOut).not.toHaveBeenCalled();
    expect(mockedApi.completeOperation).not.toHaveBeenCalled();
    // The running job is still on screen.
    expect(screen.getByRole('region', { name: /active job/i })).toBeInTheDocument();
  });

  it('keeps the overlay up with the server detail verbatim on a refusal, and retries with the same key', async () => {
    mockedApi.suggestPartChangeFromOperation.mockRejectedValueOnce({
      response: { status: 409, data: { detail: NO_PART_DETAIL } },
    });
    renderKiosk();
    const dialog = await openSuggest();
    await userEvent.type(within(dialog).getByLabelText(/your suggestion/i), 'Add a gusset');
    await userEvent.click(within(dialog).getByTestId('kiosk-suggest-send'));

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(NO_PART_DETAIL);
    expect(within(dialog).getByLabelText(/your suggestion/i)).toHaveValue('Add a gusset');
    expect(screen.queryByText(/sent to engineering/i)).not.toBeInTheDocument();

    mockedApi.suggestPartChangeFromOperation.mockResolvedValueOnce(ENTRY);
    await userEvent.click(within(dialog).getByTestId('kiosk-suggest-send'));
    await waitFor(() => expect(mockedApi.suggestPartChangeFromOperation).toHaveBeenCalledTimes(2));
    const keys = mockedApi.suggestPartChangeFromOperation.mock.calls.map(([, p]) => p.request_key);
    expect(keys[1]).toBe(keys[0]);
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /suggest a change/i })).not.toBeInTheDocument());
  });

  it('Cancel closes without a call', async () => {
    renderKiosk();
    const dialog = await openSuggest();
    await userEvent.click(within(dialog).getByRole('button', { name: /^cancel$/i }));
    expect(screen.queryByRole('dialog', { name: /suggest a change/i })).not.toBeInTheDocument();
    expect(mockedApi.suggestPartChangeFromOperation).not.toHaveBeenCalled();
  });

  describe('offline', () => {
    beforeEach(() => jest.useFakeTimers());
    afterEach(() => {
      act(() => jest.runOnlyPendingTimers());
      jest.useRealTimers();
    });

    it('is disabled while the station is offline', async () => {
      renderKiosk();
      expect(await screen.findByRole('button', { name: /^suggest$/i })).toBeEnabled();

      mockedApi.getWorkCenterQueue.mockRejectedValue(new Error('network down'));
      mockedApi.getMyActiveJob.mockRejectedValue(new Error('network down'));
      await act(async () => {
        jest.advanceTimersByTime(15_000);
      });

      expect(await screen.findByText(/actions are disabled until the connection is restored/i)).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /^suggest$/i })).toBeDisabled();
    });
  });

  describe('optional photo (PR 5c)', () => {
    const PHOTO = new File(['jpeg'], 'tab.jpg', { type: 'image/jpeg', lastModified: 1 });

    it('uploads the photo FIRST and sends its id as photo_document_id', async () => {
      mockedApi.uploadFloorSuggestionPhoto.mockResolvedValue({ document_id: 77 });
      mockedApi.suggestPartChangeFromOperation.mockResolvedValue(ENTRY);
      renderKiosk();
      const dialog = await openSuggest();
      await userEvent.type(within(dialog).getByLabelText(/your suggestion/i), 'Move the tab inboard');
      await userEvent.upload(within(dialog).getByLabelText(/take photo/i), PHOTO);
      await userEvent.click(within(dialog).getByTestId('kiosk-suggest-send'));

      await waitFor(() => expect(mockedApi.suggestPartChangeFromOperation).toHaveBeenCalledTimes(1));
      expect(mockedApi.uploadFloorSuggestionPhoto).toHaveBeenCalledWith(31, PHOTO);
      expect(mockedApi.uploadFloorSuggestionPhoto.mock.invocationCallOrder[0]).toBeLessThan(
        mockedApi.suggestPartChangeFromOperation.mock.invocationCallOrder[0]
      );
      expect(mockedApi.suggestPartChangeFromOperation.mock.calls[0][1]).toEqual(
        expect.objectContaining({ description: 'Move the tab inboard', photo_document_id: 77 })
      );
    });

    it('a refused upload sends no suggestion and stays in the overlay', async () => {
      mockedApi.uploadFloorSuggestionPhoto.mockRejectedValue({
        response: { status: 413, data: { detail: 'Attachment exceeds the 10 MB limit' } },
      });
      renderKiosk();
      const dialog = await openSuggest();
      await userEvent.type(within(dialog).getByLabelText(/your suggestion/i), 'Add a gusset');
      await userEvent.upload(within(dialog).getByLabelText(/take photo/i), PHOTO);
      await userEvent.click(within(dialog).getByTestId('kiosk-suggest-send'));
      expect(await within(dialog).findByRole('alert')).toHaveTextContent('Attachment exceeds the 10 MB limit');
      expect(mockedApi.suggestPartChangeFromOperation).not.toHaveBeenCalled();
    });

    it('a retry after a refused suggestion reuses the uploaded photo (one upload, same id and key)', async () => {
      mockedApi.uploadFloorSuggestionPhoto.mockResolvedValue({ document_id: 77 });
      mockedApi.suggestPartChangeFromOperation
        .mockRejectedValueOnce({ response: { status: 409, data: { detail: NO_PART_DETAIL } } })
        .mockResolvedValueOnce(ENTRY);
      renderKiosk();
      const dialog = await openSuggest();
      await userEvent.type(within(dialog).getByLabelText(/your suggestion/i), 'Add a gusset');
      await userEvent.upload(within(dialog).getByLabelText(/take photo/i), PHOTO);
      await userEvent.click(within(dialog).getByTestId('kiosk-suggest-send'));
      expect(await within(dialog).findByRole('alert')).toHaveTextContent(NO_PART_DETAIL);

      await userEvent.click(within(dialog).getByTestId('kiosk-suggest-send'));
      await waitFor(() => expect(mockedApi.suggestPartChangeFromOperation).toHaveBeenCalledTimes(2));
      expect(mockedApi.uploadFloorSuggestionPhoto).toHaveBeenCalledTimes(1);
      const [first, second] = mockedApi.suggestPartChangeFromOperation.mock.calls.map(([, p]) => p);
      expect(second.photo_document_id).toBe(77);
      expect(second.request_key).toBe(first.request_key);
    });
  });
});
