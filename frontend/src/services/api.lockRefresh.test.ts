/**
 * A temporary account lock must not clear the session on the HTTP refresh path.
 *
 * After the access token expires, the response interceptor refreshes. `/auth/refresh`
 * answers 403 `Account is locked` while the lock is in force. That refusal is not a
 * dead refresh token, so the interceptor must keep both tokens and reject the request.
 */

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
    request: { use: jest.fn() },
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

function rejectionHandler(): RejectionHandler {
  expect(responseUse).toHaveBeenCalled();
  return responseUse.mock.calls[0][1] as RejectionHandler;
}

const NAV_NOT_IMPLEMENTED = /Not implemented: navigation/;
type ConsoleErrorSpy = jest.SpyInstance<void, unknown[]>;
const navigationAttempts = (spy: ConsoleErrorSpy) =>
  spy.mock.calls.filter(call => call.some(arg => NAV_NOT_IMPLEMENTED.test(String(arg)))).length;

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
  });

  it('keeps the session when refresh is refused because the account is locked', async () => {
    const lockError = {
      response: { status: 403, data: { detail: 'Account is locked' } },
      config: { url: '/auth/refresh' },
    };
    rawAxiosPost.mockRejectedValueOnce(lockError);

    const expired = {
      response: { status: 401, data: { detail: 'Could not validate credentials' } },
      config: { url: '/work-orders/316' },
    };
    await expect(rejectionHandler()(expired)).rejects.toBe(lockError);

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

    const expired = {
      response: { status: 401, data: { detail: 'Could not validate credentials' } },
      config: { url: '/work-orders/316' },
    };
    await expect(rejectionHandler()(expired)).rejects.toBe(deadRefresh);

    expect(sessionStorage.getItem('token')).toBeNull();
    expect(sessionStorage.getItem('refreshToken')).toBeNull();
    expect(navigationAttempts(errorSpy)).toBe(0);
  });
});
