/**
 * A temporary account lock must not clear the session on the HTTP refresh path.
 *
 * After the access token expires, the response interceptor refreshes. `/auth/refresh`
 * answers 403 `Account is locked` while the lock is in force. That refusal is not a
 * dead refresh token, so the interceptor must keep both tokens and reject the request.
 * Later requests must not refresh again until the backoff ends, and a refresh 429
 * must keep the session the same way.
 */

const requestUse = jest.fn();
const responseUse = jest.fn();
const rawAxiosPost = jest.fn();

const mockAxiosInstance = {
  get: jest.fn(),
  post: jest.fn(),
  put: jest.fn(),
  patch: jest.fn(),
  delete: jest.fn(),
  defaults: { headers: { common: {} as Record<string, string> } },
  interceptors: {
    request: { use: requestUse },
    response: { use: responseUse },
  },
};

jest.mock('axios', () => {
  const create = jest.fn(() => mockAxiosInstance);
  return {
    __esModule: true,
    default: { create, post: rawAxiosPost },
    create,
  };
});

import api from './api';

type RejectionHandler = (error: unknown) => Promise<unknown>;
type RequestHandler = (config: { url?: string; headers: Record<string, string> }) => Promise<unknown>;

function rejectionHandler(): RejectionHandler {
  expect(responseUse).toHaveBeenCalled();
  return responseUse.mock.calls[0][1] as RejectionHandler;
}

function requestHandler(): RequestHandler {
  expect(requestUse).toHaveBeenCalled();
  return requestUse.mock.calls[0][0] as RequestHandler;
}

const NAV_NOT_IMPLEMENTED = /Not implemented: navigation/;
type ConsoleErrorSpy = jest.SpyInstance<void, unknown[]>;
const navigationAttempts = (spy: ConsoleErrorSpy) =>
  spy.mock.calls.filter(call => call.some(arg => NAV_NOT_IMPLEMENTED.test(String(arg)))).length;

const lockError = {
  response: { status: 403, data: { detail: 'Account is locked' } },
  config: { url: '/auth/refresh' },
};

const rateLimited = {
  response: { status: 429, data: { detail: 'Rate limit exceeded' } },
  config: { url: '/auth/refresh' },
};

function expiredRequest(url = '/work-orders/316') {
  return {
    response: { status: 401, data: { detail: 'Could not validate credentials' } },
    config: { url },
  };
}

describe('api response interceptor — temporary account lock', () => {
  let errorSpy: ConsoleErrorSpy;

  beforeEach(() => {
    sessionStorage.clear();
    rawAxiosPost.mockReset();
    api.setTokens('expired-access', 'live-refresh', 30);
    errorSpy = jest.spyOn(console, 'error').mockImplementation(() => undefined);
    window.history.replaceState(null, '', '/work-orders/316');
  });

  afterEach(() => {
    errorSpy.mockRestore();
    window.history.replaceState(null, '', '/');
    api.logout();
    jest.useRealTimers();
  });

  it('keeps the session when refresh is refused because the account is locked', async () => {
    rawAxiosPost.mockRejectedValueOnce(lockError);

    await expect(rejectionHandler()(expiredRequest())).rejects.toBe(lockError);

    expect(rawAxiosPost).toHaveBeenCalledTimes(1);
    expect(sessionStorage.getItem('token')).toBe('expired-access');
    expect(sessionStorage.getItem('refreshToken')).toBe('live-refresh');
    expect(navigationAttempts(errorSpy)).toBe(0);
  });

  it('does not refresh again on later requests while the account is locked', async () => {
    jest.useFakeTimers();
    api.setTokens('expired-access', 'live-refresh', 30);
    rawAxiosPost.mockRejectedValue(lockError);

    await expect(rejectionHandler()(expiredRequest())).rejects.toBe(lockError);
    await expect(rejectionHandler()(expiredRequest('/parts/'))).rejects.toBe(lockError);
    await requestHandler()({ url: '/inventory/', headers: {} });

    expect(rawAxiosPost).toHaveBeenCalledTimes(1);
    expect(sessionStorage.getItem('token')).toBe('expired-access');
    expect(sessionStorage.getItem('refreshToken')).toBe('live-refresh');
    expect(navigationAttempts(errorSpy)).toBe(0);

    jest.advanceTimersByTime(30_000);
    rawAxiosPost.mockResolvedValueOnce({
      data: { access_token: 'new-access', refresh_token: 'new-refresh', expires_in: 900 },
    });

    await expect(api.ensureFreshAccessToken()).resolves.toBe('new-access');
    expect(rawAxiosPost).toHaveBeenCalledTimes(2);
    expect(sessionStorage.getItem('token')).toBe('new-access');
  });

  it('keeps the session when refresh is refused with 429 and does not retry immediately', async () => {
    jest.useFakeTimers();
    api.setTokens('expired-access', 'live-refresh', 30);
    rawAxiosPost.mockRejectedValue(rateLimited);

    await expect(rejectionHandler()(expiredRequest())).rejects.toBe(rateLimited);
    await expect(rejectionHandler()(expiredRequest('/parts/'))).rejects.toBe(rateLimited);

    expect(rawAxiosPost).toHaveBeenCalledTimes(1);
    expect(sessionStorage.getItem('token')).toBe('expired-access');
    expect(sessionStorage.getItem('refreshToken')).toBe('live-refresh');
    expect(navigationAttempts(errorSpy)).toBe(0);
  });

  it('still logs out when refresh is refused because the refresh token is invalid', async () => {
    window.history.replaceState(null, '', '/kiosk');
    const deadRefresh = {
      response: { status: 401, data: { detail: 'Invalid or expired refresh token' } },
      config: { url: '/auth/refresh' },
    };
    rawAxiosPost.mockRejectedValueOnce(deadRefresh);

    await expect(rejectionHandler()(expiredRequest())).rejects.toBe(deadRefresh);

    expect(sessionStorage.getItem('token')).toBeNull();
    expect(sessionStorage.getItem('refreshToken')).toBeNull();
    expect(navigationAttempts(errorSpy)).toBe(0);
  });
});
