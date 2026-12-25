/**
 * CrewStationKiosk — the floor Suggest verb (Unit Change Log PR 5a).
 *
 * The station token cannot write, so Suggest copies HOLD's order exactly —
 * the words first, then a badge scan, a token minted for THAT badge, and the
 * call made with it — so the badge holder is the author. It copies none of
 * HOLD's effect: no hold call, no clock-out; production keeps running.
 */
import React from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import CrewStationKiosk from './CrewStationKiosk';
import * as kioskClient from '../services/kioskStationClient';
import type { KioskCrewQueueItem } from '../components/kiosk/kioskConstants';
import type { PartChangeEntryDetail } from '../types/partChange';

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
    suggestPartChange: jest.fn(),
    uploadSuggestionPhoto: jest.fn(),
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
  status: 'in_progress',
  quantity_ordered: 5,
  quantity_complete: 1,
  quantity_scrapped: 0,
  priority: 5,
  due_date: null,
  roster: [],
};

const BADGE_A = { access_token: 'operator-token-a', user: { id: 12, full_name: 'Op Test', employee_id: '9001' } };
const BADGE_B = { access_token: 'operator-token-b', user: { id: 13, full_name: 'Op Two', employee_id: '9002' } };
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
    <MemoryRouter initialEntries={['/kiosk?kiosk=1&station=3']}>
      <CrewStationKiosk />
    </MemoryRouter>
  );
}

async function composeAndReachBadge(text = 'Add a gusset') {
  await userEvent.click(await screen.findByRole('button', { name: /WO-TEST-0001/i }));
  const detail = await screen.findByRole('region', { name: /job detail/i });
  const suggest = within(detail).getByRole('button', { name: /^suggest$/i });
  expect(suggest).toBeEnabled();
  await userEvent.click(suggest);
  const dialog = await screen.findByRole('dialog', { name: /suggest a change/i });
  await userEvent.type(within(dialog).getByLabelText(/your suggestion/i), text);
  await userEvent.click(within(dialog).getByTestId('kiosk-suggest-send'));
  await within(dialog).findByTestId('kiosk-suggest-badge-display');
  return dialog;
}

beforeEach(() => {
  jest.clearAllMocks();
  mocked.getStationToken.mockReturnValue('station-token');
  mocked.getStoredStation.mockReturnValue(STATION);
  mocked.getQueue.mockResolvedValue({ queue: [ITEM], server_time: new Date().toISOString(), station: STATION });
  mocked.getMyActiveJob.mockResolvedValue({ active_jobs: [] });
});

describe('CrewStationKiosk — Suggest', () => {
  it('sits on the job detail screen with HOLD / NEED HELP and Suggest', async () => {
    renderKiosk();
    // The work-order card is not on screen while "Loading queue…" is up.
    // Wait for that line to leave and the card to render before clicking.
    // The default one-second role query gives up during a slow first load.
    const card = await waitFor(
      () => {
        expect(screen.queryByText(/loading queue/i)).not.toBeInTheDocument();
        return screen.getByRole('button', { name: /WO-TEST-0001/i });
      },
      { timeout: 8000 }
    );
    await userEvent.click(card);
    const detail = await screen.findByRole('region', { name: /job detail/i });
    const hold = within(detail).getByRole('button', { name: /hold \/ need help/i });
    const suggest = within(detail).getByRole('button', { name: /^suggest$/i });
    expect(hold.nextElementSibling).toBe(suggest);
    expect(within(detail).queryByRole('button', { name: /^andon$/i })).not.toBeInTheDocument();
  });

  it('text first, then the badge: mints for THAT badge and posts with its token, never the station token', async () => {
    mocked.mintBadgeToken.mockResolvedValue(BADGE_A);
    mocked.suggestPartChange.mockResolvedValue(ENTRY);
    renderKiosk();
    await composeAndReachBadge();
    expect(mocked.mintBadgeToken).not.toHaveBeenCalled();

    await userEvent.keyboard('9001{Enter}');

    await waitFor(() => expect(mocked.suggestPartChange).toHaveBeenCalledTimes(1));
    expect(mocked.mintBadgeToken).toHaveBeenCalledTimes(1);
    expect(mocked.mintBadgeToken.mock.calls[0][0]).toBe('9001');
    const [token, operationId, payload] = mocked.suggestPartChange.mock.calls[0];
    expect(token).toBe('operator-token-a');
    expect(operationId).toBe(31);
    expect(payload).toEqual({
      title: null,
      description: 'Add a gusset',
      request_key: expect.stringMatching(/^[A-Za-z0-9_-]{8,80}$/),
    });

    expect(await screen.findByText('Suggestion CL-0012 sent to engineering')).toBeInTheDocument();
    // Back on the job: production keeps running.
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /suggest a change/i })).not.toBeInTheDocument());
    expect(screen.getByRole('region', { name: /job detail/i })).toBeInTheDocument();
    expect(mocked.holdOperation).not.toHaveBeenCalled();
    expect(mocked.clockOut).not.toHaveBeenCalled();
    expect(mocked.completeOperation).not.toHaveBeenCalled();
  });

  it('keeps the overlay up with the refusal verbatim; a re-scan of the same badge mints again and re-sends the same key', async () => {
    mocked.mintBadgeToken.mockResolvedValueOnce(BADGE_A).mockResolvedValueOnce(BADGE_B);
    mocked.suggestPartChange
      .mockRejectedValueOnce(new kioskClient.KioskApiError(409, NO_PART_DETAIL, NO_PART_DETAIL))
      .mockResolvedValueOnce(ENTRY);
    renderKiosk();
    const dialog = await composeAndReachBadge();

    await userEvent.keyboard('9001{Enter}');
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(NO_PART_DETAIL);
    expect(screen.getByRole('dialog', { name: /suggest a change/i })).toBeInTheDocument();

    // A fresh token for the same badge (a different badge would take a fresh key; see the modal test).
    await userEvent.keyboard('9001{Enter}');
    await waitFor(() => expect(mocked.suggestPartChange).toHaveBeenCalledTimes(2));
    expect(mocked.mintBadgeToken).toHaveBeenCalledTimes(2);
    expect(mocked.suggestPartChange.mock.calls[1][0]).toBe('operator-token-b');
    expect(mocked.suggestPartChange.mock.calls[1][2].request_key).toBe(
      mocked.suggestPartChange.mock.calls[0][2].request_key
    );
  });

  it('a badge the server refuses never reaches the suggest call', async () => {
    mocked.mintBadgeToken.mockRejectedValueOnce(
      new kioskClient.KioskApiError(401, 'Badge not recognized', 'Badge not recognized')
    );
    renderKiosk();
    const dialog = await composeAndReachBadge();
    await userEvent.keyboard('9999{Enter}');
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Badge not recognized');
    expect(mocked.suggestPartChange).not.toHaveBeenCalled();
  });

  it('Cancel returns to the job without a badge or a call', async () => {
    renderKiosk();
    await userEvent.click(await screen.findByRole('button', { name: /WO-TEST-0001/i }));
    const detail = await screen.findByRole('region', { name: /job detail/i });
    await userEvent.click(within(detail).getByRole('button', { name: /^suggest$/i }));
    const dialog = await screen.findByRole('dialog', { name: /suggest a change/i });
    await userEvent.click(within(dialog).getByRole('button', { name: /^cancel$/i }));
    expect(screen.queryByRole('dialog', { name: /suggest a change/i })).not.toBeInTheDocument();
    expect(await screen.findByRole('region', { name: /job detail/i })).toBeInTheDocument();
    expect(mocked.mintBadgeToken).not.toHaveBeenCalled();
    expect(mocked.suggestPartChange).not.toHaveBeenCalled();
  });

  describe('optional photo (PR 5c)', () => {
    const PHOTO = new File(['jpeg'], 'gusset.jpg', { type: 'image/jpeg', lastModified: 1 });

    async function composeWithPhotoAndReachBadge() {
      await userEvent.click(await screen.findByRole('button', { name: /WO-TEST-0001/i }));
      const detail = await screen.findByRole('region', { name: /job detail/i });
      await userEvent.click(within(detail).getByRole('button', { name: /^suggest$/i }));
      const dialog = await screen.findByRole('dialog', { name: /suggest a change/i });
      await userEvent.type(within(dialog).getByLabelText(/your suggestion/i), 'Add a gusset');
      await userEvent.upload(within(dialog).getByLabelText(/take photo/i), PHOTO);
      await userEvent.click(within(dialog).getByTestId('kiosk-suggest-send'));
      await within(dialog).findByTestId('kiosk-suggest-badge-display');
      return dialog;
    }

    it('uploads under the SCANNED badge token, then links it on the suggestion', async () => {
      mocked.mintBadgeToken.mockResolvedValue(BADGE_A);
      mocked.uploadSuggestionPhoto.mockResolvedValue({ document_id: 88 });
      mocked.suggestPartChange.mockResolvedValue(ENTRY);
      renderKiosk();
      await composeWithPhotoAndReachBadge();
      expect(mocked.uploadSuggestionPhoto).not.toHaveBeenCalled();

      await userEvent.keyboard('9001{Enter}');
      await waitFor(() => expect(mocked.suggestPartChange).toHaveBeenCalledTimes(1));
      expect(mocked.uploadSuggestionPhoto).toHaveBeenCalledWith('operator-token-a', 31, PHOTO);
      const [token, , payload] = mocked.suggestPartChange.mock.calls[0];
      expect(token).toBe('operator-token-a');
      expect(payload).toEqual(expect.objectContaining({ description: 'Add a gusset', photo_document_id: 88 }));
    });

    it('a re-scan of the same badge after a refusal reuses the upload; a different badge uploads its own', async () => {
      mocked.mintBadgeToken
        .mockResolvedValueOnce(BADGE_A)
        .mockResolvedValueOnce(BADGE_A)
        .mockResolvedValueOnce(BADGE_B);
      mocked.uploadSuggestionPhoto
        .mockResolvedValueOnce({ document_id: 88 })
        .mockResolvedValueOnce({ document_id: 89 });
      mocked.suggestPartChange
        .mockRejectedValueOnce(new kioskClient.KioskApiError(409, NO_PART_DETAIL, NO_PART_DETAIL))
        .mockRejectedValueOnce(new kioskClient.KioskApiError(409, NO_PART_DETAIL, NO_PART_DETAIL))
        .mockResolvedValueOnce(ENTRY);
      renderKiosk();
      const dialog = await composeWithPhotoAndReachBadge();

      await userEvent.keyboard('9001{Enter}');
      expect(await within(dialog).findByRole('alert')).toHaveTextContent(NO_PART_DETAIL);
      await userEvent.keyboard('9001{Enter}');
      await waitFor(() => expect(mocked.suggestPartChange).toHaveBeenCalledTimes(2));
      expect(mocked.uploadSuggestionPhoto).toHaveBeenCalledTimes(1);
      expect(mocked.suggestPartChange.mock.calls[1][2].photo_document_id).toBe(88);

      await userEvent.keyboard('9002{Enter}');
      await waitFor(() => expect(mocked.suggestPartChange).toHaveBeenCalledTimes(3));
      expect(mocked.uploadSuggestionPhoto).toHaveBeenCalledTimes(2);
      expect(mocked.uploadSuggestionPhoto.mock.calls[1][0]).toBe('operator-token-b');
      expect(mocked.suggestPartChange.mock.calls[2][2].photo_document_id).toBe(89);
    });
  });
});
