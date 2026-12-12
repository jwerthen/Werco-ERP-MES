import { KioskApiError, getMyChangeSuggestions } from './kioskStationClient';

function jsonResponse(body: unknown, status = 200): Response {
  return { ok: status >= 200 && status < 300, status, json: async () => body } as Response;
}

describe('kioskStationClient.getMyChangeSuggestions (Unit Change Log PR 8)', () => {
  let fetchMock: jest.Mock;
  const originalFetch = global.fetch;

  beforeEach(() => {
    localStorage.clear();
    fetchMock = jest.fn();
    global.fetch = fetchMock as typeof fetch;
  });

  afterEach(() => {
    global.fetch = originalFetch;
    localStorage.clear();
  });

  it('GETs the in-fence route under the badge (operator) token, never the station or user session', async () => {
    localStorage.setItem('access_token', 'normal-user-token');
    const body = { items: [{ id: 42, label: 'CL-0042' }], open_count: 1, new_response_count: 0, server_time: 'x' };
    fetchMock.mockResolvedValueOnce(jsonResponse(body));

    expect(await getMyChangeSuggestions('operator-token-9001')).toEqual(body);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toMatch(/\/shop-floor\/my-change-suggestions$/);
    expect(init.method).toBe('GET');
    expect(init.headers.Authorization).toBe('Bearer operator-token-9001');
    expect(JSON.stringify(init.headers)).not.toContain('normal-user-token');
    expect(init.body).toBeUndefined();
  });

  it('a refusal throws KioskApiError with the server status', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ detail: 'Not authenticated' }, 401));
    const err = await getMyChangeSuggestions('operator-token-9001').catch(e => e);
    expect(err).toBeInstanceOf(KioskApiError);
    expect(err.status).toBe(401);
  });
});
