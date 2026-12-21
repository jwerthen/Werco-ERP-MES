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
    default: { create, post: mockAxiosPost },
    create,
    post: mockAxiosPost,
  };
});

import api from './api';

describe('ensureFreshAccessToken', () => {
  beforeEach(() => {
    sessionStorage.clear();
    mockAxiosPost.mockReset();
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
