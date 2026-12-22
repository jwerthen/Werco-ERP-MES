const mockAxiosPost = jest.fn();

const mockAxiosInstance = {
  get: jest.fn(),
  post: jest.fn(),
  put: jest.fn(),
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
    default: { create, post: mockAxiosPost, isAxiosError: (error: { isAxiosError?: boolean }) => Boolean(error?.isAxiosError) },
    create,
    post: mockAxiosPost,
    isAxiosError: (error: { isAxiosError?: boolean }) => Boolean(error?.isAxiosError),
  };
});

import api from './api';
import { FLOOR_PIN_REAUTH_CODE } from './badgeSignOn';
import { consumeSignInNotice } from '../utils/signInNotice';

describe('ensureFreshAccessToken', () => {
  beforeEach(() => {
    sessionStorage.clear();
    mockAxiosPost.mockReset();
    api.logout();
  });

  afterEach(() => {
    jest.useRealTimers();
    api.logout();
  });

  it('returns the current token when it is not near expiry', async () => {
    api.setTokens('live-access', 'live-refresh', 900);
    await expect(api.ensureFreshAccessToken()).resolves.toBe('live-access');
    expect(mockAxiosPost).not.toHaveBeenCalled();
  });

  it('refreshes once when the access token is inside the 60-second window', async () => {
    api.setTokens('stale-access', 'live-refresh', 30);
    mockAxiosPost.mockResolvedValue({
      data: { access_token: 'new-access', refresh_token: 'new-refresh', expires_in: 900 },
    });

    await expect(api.ensureFreshAccessToken()).resolves.toBe('new-access');
    expect(mockAxiosPost).toHaveBeenCalledTimes(1);
    expect(sessionStorage.getItem('token')).toBe('new-access');
  });

  it('does not refresh again during the lock backoff window', async () => {
    jest.useFakeTimers();
    api.setTokens('stale-access', 'live-refresh', 30);
    const locked = {
      isAxiosError: true,
      response: { status: 403, data: { detail: 'Account is locked' } },
    };
    mockAxiosPost.mockRejectedValue(locked);

    await expect(api.ensureFreshAccessToken()).rejects.toBe(locked);
    await expect(api.ensureFreshAccessToken()).rejects.toBe(locked);
    expect(mockAxiosPost).toHaveBeenCalledTimes(1);
    expect(sessionStorage.getItem('token')).toBe('stale-access');

    jest.advanceTimersByTime(30_000);
    mockAxiosPost.mockResolvedValue({
      data: { access_token: 'new-access', refresh_token: 'new-refresh', expires_in: 900 },
    });
    await expect(api.ensureFreshAccessToken()).resolves.toBe('new-access');
    expect(mockAxiosPost).toHaveBeenCalledTimes(2);
    jest.useRealTimers();
  });

  it('shares one in-flight refresh across concurrent callers', async () => {
    api.setTokens('stale-access', 'live-refresh', 5);
    let finish!: (value: unknown) => void;
    mockAxiosPost.mockImplementation(
      () =>
        new Promise(resolve => {
          finish = resolve;
        })
    );

    const first = api.ensureFreshAccessToken();
    const second = api.ensureFreshAccessToken();
    finish({ data: { access_token: 'shared-access', refresh_token: 'shared-refresh', expires_in: 900 } });

    await expect(Promise.all([first, second])).resolves.toEqual(['shared-access', 'shared-access']);
    expect(mockAxiosPost).toHaveBeenCalledTimes(1);
  });
});

describe('endSessionIfRefreshRejected', () => {
  beforeEach(() => {
    sessionStorage.clear();
    mockAxiosPost.mockReset();
    api.logout();
    window.history.replaceState(null, '', '/kiosk');
  });

  it('ends a floor-PIN reauth refusal and does not treat it as retryable', () => {
    api.setTokens('badge-access', 'badge-refresh', 30);
    const error = {
      isAxiosError: true,
      response: {
        status: 401,
        data: { detail: { code: FLOOR_PIN_REAUTH_CODE, message: 'Sign in again with your Employee ID and PIN.' } },
      },
    };

    expect(api.endSessionIfRefreshRejected(error)).toBe(true);
    expect(sessionStorage.getItem('token')).toBeNull();
    expect(consumeSignInNotice()).toBe('Sign in again with your Employee ID and PIN.');
  });

  it('logs out an invalid or expired refresh token', () => {
    api.setTokens('stale-access', 'dead-refresh', 30);
    const error = {
      isAxiosError: true,
      response: { status: 401, data: { detail: 'Invalid or expired refresh token' } },
    };

    expect(api.endSessionIfRefreshRejected(error)).toBe(true);
    expect(sessionStorage.getItem('token')).toBeNull();
    expect(sessionStorage.getItem('refreshToken')).toBeNull();
  });

  it('leaves the session alone after a transient refresh failure', () => {
    api.setTokens('stale-access', 'live-refresh', 30);
    const error = { isAxiosError: true, message: 'Network Error' };

    expect(api.endSessionIfRefreshRejected(error)).toBe(false);
    expect(sessionStorage.getItem('token')).toBe('stale-access');
  });

  it('leaves the session alone when refresh is refused for a temporary account lock', () => {
    api.setTokens('live-access', 'live-refresh', 30);
    const error = {
      isAxiosError: true,
      response: { status: 403, data: { detail: 'Account is locked' } },
    };

    expect(api.endSessionIfRefreshRejected(error)).toBe(false);
    expect(sessionStorage.getItem('token')).toBe('live-access');
    expect(sessionStorage.getItem('refreshToken')).toBe('live-refresh');
  });

  it('leaves the session alone when refresh is refused with 429', () => {
    api.setTokens('live-access', 'live-refresh', 30);
    const error = {
      isAxiosError: true,
      response: { status: 429, data: { detail: 'Rate limit exceeded' } },
    };

    expect(api.endSessionIfRefreshRejected(error)).toBe(false);
    expect(sessionStorage.getItem('token')).toBe('live-access');
    expect(sessionStorage.getItem('refreshToken')).toBe('live-refresh');
  });
});
