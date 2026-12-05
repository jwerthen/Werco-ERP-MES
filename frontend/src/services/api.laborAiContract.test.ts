/**
 * Labor AI client contract — what the Axios client actually puts on the wire for the
 * routes whose shapes the backend seals (`extra="forbid"` request schemas):
 *
 *  - GET /shop-floor/my-active-job carries `surface` (desk / kiosk / crew) only when the
 *    screen names one; omitted, the server derives it from the credential;
 *  - POST /shop-floor/time-entries/{id}/set-clock-out sends exactly SetClockOutRequest
 *    (clock_out, reason, version, accepted_labor_ai_suggestion);
 *  - POST /shop-floor/time-entries/bulk-approve sends `{ items: [{ id, version }] }` and
 *    returns the response as sent;
 *  - POST /shop-floor/clock-prompts/{id}/answer sends `{ answer }` only — never a time.
 *
 * axios is mocked at the module boundary (same pattern as api.spc.test.ts).
 */

const mockGet = jest.fn();
const mockPost = jest.fn();

const mockAxiosInstance = {
  get: mockGet,
  post: mockPost,
  put: jest.fn(),
  patch: jest.fn(),
  delete: jest.fn(),
  defaults: { headers: { common: {} as Record<string, string> } },
  interceptors: {
    request: { use: jest.fn() },
    response: { use: jest.fn() },
  },
};

jest.mock('axios', () => {
  const create = jest.fn(() => mockAxiosInstance);
  return {
    __esModule: true,
    default: { create, post: jest.fn() },
    create,
  };
});

import api from './api';
import { getMyActiveJob as kioskGetMyActiveJob } from './kioskStationClient';
import type { BulkApproveResponse } from '../types/laborAi';

const ok = (data: unknown) => ({ status: 200, data, headers: {} });

afterEach(() => jest.clearAllMocks());

describe('GET /shop-floor/my-active-job surface', () => {
  it.each(['desk', 'kiosk', 'crew'] as const)('sends surface=%s when the screen names it', async surface => {
    mockGet.mockResolvedValueOnce(ok({ active_jobs: [] }));
    await api.getMyActiveJob(surface);
    expect(mockGet).toHaveBeenCalledWith('/shop-floor/my-active-job', { params: { surface } });
  });

  it('sends no params when the caller names no surface', async () => {
    mockGet.mockResolvedValueOnce(ok({ active_jobs: [] }));
    await api.getMyActiveJob();
    expect(mockGet).toHaveBeenCalledWith('/shop-floor/my-active-job', undefined);
  });

  it('the badge client appends ?surface= under the operator token', async () => {
    const originalFetch = global.fetch;
    const fetchMock = jest.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({ active_jobs: [] }) });
    global.fetch = fetchMock as unknown as typeof fetch;
    try {
      await kioskGetMyActiveJob('op-token', 'crew');
      expect(fetchMock.mock.calls[0][0]).toMatch(/\/shop-floor\/my-active-job\?surface=crew$/);
      expect(fetchMock.mock.calls[0][1]).toEqual(
        expect.objectContaining({
          method: 'GET',
          headers: expect.objectContaining({ Authorization: 'Bearer op-token' }),
        })
      );
      await kioskGetMyActiveJob('op-token');
      expect(fetchMock.mock.calls[1][0]).toMatch(/\/shop-floor\/my-active-job$/);
    } finally {
      global.fetch = originalFetch;
    }
  });
});

describe('Labor Review writes', () => {
  it('set-clock-out sends exactly the SetClockOutRequest fields', async () => {
    mockPost.mockResolvedValueOnce(ok({ entry: {}, changed: true }));
    await api.setTimeEntryClockOut(21, {
      clock_out: '2026-11-20T23:10:00Z',
      reason: 'Labor AI suggestion: Closed at the handoff.',
      version: 3,
      accepted_labor_ai_suggestion: true,
    });
    expect(mockPost).toHaveBeenCalledWith('/shop-floor/time-entries/21/set-clock-out', {
      clock_out: '2026-11-20T23:10:00Z',
      reason: 'Labor AI suggestion: Closed at the handoff.',
      version: 3,
      accepted_labor_ai_suggestion: true,
    });
  });

  it('bulk approve sends { items: [{ id, version }] } and returns the response as sent', async () => {
    const response: BulkApproveResponse = {
      approved: 1,
      refused: 1,
      results: [
        { id: 31, outcome: 'approved', status_code: 200, detail: null, entry: { id: 31 } },
        {
          id: 32,
          outcome: 'refused',
          status_code: 409,
          detail: 'This entry changed since you loaded it.',
          entry: null,
        },
      ],
    };
    mockPost.mockResolvedValueOnce(ok(response));
    const result = await api.bulkApproveTimeEntries([
      { id: 31, version: 41 },
      { id: 32, version: 42 },
    ]);
    expect(mockPost).toHaveBeenCalledWith('/shop-floor/time-entries/bulk-approve', {
      items: [
        { id: 31, version: 41 },
        { id: 32, version: 42 },
      ],
    });
    expect(result).toEqual(response);
  });

  it('a clock-prompt answer carries the answer only, never a time', async () => {
    mockPost.mockResolvedValueOnce(
      ok({ time_entry_id: 501, answer: 'stopped', answered_at: '2026-11-21T02:00:00Z', prompts_resume_at: null })
    );
    await api.answerClockPrompt(501, 'stopped');
    expect(mockPost).toHaveBeenCalledWith('/shop-floor/clock-prompts/501/answer', { answer: 'stopped' });
  });
});
