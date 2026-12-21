/**
 * A live password session whose account was just reset must be sent to
 * `/change-password` on the gate's 403. Badge sessions skip that gate.
 */

const responseUse = jest.fn();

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
    default: { create, post: jest.fn() },
    create,
  };
});

import api from './api';
import { MUST_CHANGE_PASSWORD_DETAIL } from '../utils/passwordChangeGate';

type RejectionHandler = (error: unknown) => Promise<unknown>;

function rejectionHandler(): RejectionHandler {
  expect(responseUse).toHaveBeenCalled();
  return responseUse.mock.calls[0][1] as RejectionHandler;
}

const NAV_NOT_IMPLEMENTED = /Not implemented: navigation/;

describe('api response interceptor — must_change_password', () => {
  let errorSpy: jest.SpyInstance<void, unknown[]>;

  beforeEach(() => {
    sessionStorage.clear();
    errorSpy = jest.spyOn(console, 'error').mockImplementation(() => undefined);
    window.history.replaceState(null, '', '/work-orders');
  });

  afterEach(() => {
    errorSpy.mockRestore();
    window.history.replaceState(null, '', '/');
  });

  const gate403 = {
    response: { status: 403, data: { detail: MUST_CHANGE_PASSWORD_DETAIL } },
    config: { url: '/work-orders/' },
  };

  it('sends a password session to change-password and marks the stored user', async () => {
    sessionStorage.setItem('auth_sign_in_method', 'password');
    sessionStorage.setItem('user', JSON.stringify({ id: 3, role: 'quality', must_change_password: false }));

    await expect(rejectionHandler()(gate403)).rejects.toBe(gate403);

    expect(JSON.parse(sessionStorage.getItem('user') || '{}').must_change_password).toBe(true);
    expect(errorSpy.mock.calls.some(call => call.some(arg => NAV_NOT_IMPLEMENTED.test(String(arg))))).toBe(true);
  });

  it('leaves a badge session on the current page', async () => {
    sessionStorage.setItem('auth_sign_in_method', 'employee');
    sessionStorage.setItem('user', JSON.stringify({ id: 3, role: 'operator', must_change_password: true }));

    await expect(rejectionHandler()(gate403)).rejects.toBe(gate403);

    expect(errorSpy.mock.calls.some(call => call.some(arg => NAV_NOT_IMPLEMENTED.test(String(arg))))).toBe(false);
  });
});

void api;
