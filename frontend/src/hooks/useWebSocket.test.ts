import { renderHook, act, waitFor } from '@testing-library/react';
import api from '../services/api';
import { resetWebSocketConnectionsForTests, useWebSocket } from './useWebSocket';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    ensureFreshAccessToken: jest.fn(),
    endSessionIfRefreshRejected: jest.fn(),
  },
}));

const ensureFreshAccessToken = api.ensureFreshAccessToken as jest.Mock;
const endSessionIfRefreshRejected = api.endSessionIfRefreshRejected as jest.Mock;

class FakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  url: string;
  readyState = FakeWebSocket.CONNECTING;
  onopen: ((event: Event) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  send() {}

  close() {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.({ code: 1000 } as CloseEvent);
  }

  open() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.(new Event('open'));
  }
}

describe('useWebSocket token refresh', () => {
  const OriginalWebSocket = global.WebSocket;

  beforeEach(() => {
    jest.useFakeTimers();
    sessionStorage.clear();
    sessionStorage.setItem('token', 'fresh-token');
    FakeWebSocket.instances = [];
    ensureFreshAccessToken.mockReset();
    endSessionIfRefreshRejected.mockReset();
    ensureFreshAccessToken.mockResolvedValue('fresh-token');
    endSessionIfRefreshRejected.mockReturnValue(false);
    (global as any).WebSocket = FakeWebSocket;
    resetWebSocketConnectionsForTests();
  });

  afterEach(() => {
    resetWebSocketConnectionsForTests();
    (global as any).WebSocket = OriginalWebSocket;
    jest.useRealTimers();
  });

  it('refreshes the access token before opening a socket', async () => {
    const { unmount } = renderHook(() =>
      useWebSocket({ url: 'ws://localhost/ws/updates?token=stale-token' })
    );

    await waitFor(() => expect(ensureFreshAccessToken).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    expect(FakeWebSocket.instances[0].url).toContain('token=fresh-token');
    expect(FakeWebSocket.instances[0].url).not.toContain('stale-token');
    unmount();
  });

  it('does not open a socket with a stale token when refresh fails', async () => {
    ensureFreshAccessToken.mockRejectedValueOnce(new Error('refresh failed'));
    const { unmount } = renderHook(() =>
      useWebSocket({ url: 'ws://localhost/ws/updates?token=stale-token', reconnectMinDelayMs: 1000 })
    );

    await waitFor(() => expect(ensureFreshAccessToken).toHaveBeenCalledTimes(1));
    expect(FakeWebSocket.instances).toHaveLength(0);

    ensureFreshAccessToken.mockResolvedValue('fresh-token');
    await act(async () => {
      jest.advanceTimersByTime(1500);
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    expect(FakeWebSocket.instances[0].url).toContain('token=fresh-token');
    unmount();
  });

  it('refreshes again before reconnecting after a drop', async () => {
    const { unmount } = renderHook(() =>
      useWebSocket({ url: 'ws://localhost/ws/work-order/316?token=stale-token', reconnectMinDelayMs: 1000 })
    );

    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    act(() => {
      FakeWebSocket.instances[0].open();
    });

    sessionStorage.setItem('token', 'rotated-token');
    ensureFreshAccessToken.mockImplementation(async () => {
      sessionStorage.setItem('token', 'rotated-token');
      return 'rotated-token';
    });

    act(() => {
      FakeWebSocket.instances[0].close();
    });
    await act(async () => {
      jest.advanceTimersByTime(1500);
    });

    await waitFor(() => expect(FakeWebSocket.instances.length).toBeGreaterThan(1));
    expect(ensureFreshAccessToken.mock.calls.length).toBeGreaterThan(1);
    expect(FakeWebSocket.instances.at(-1)?.url).toContain('token=rotated-token');
    unmount();
  });

  it('ends a PIN-reauth session instead of retrying refresh', async () => {
    const pinError = { response: { status: 401, data: { detail: { code: 'floor_pin_reauth_required' } } } };
    ensureFreshAccessToken.mockRejectedValue(pinError);
    endSessionIfRefreshRejected.mockReturnValue(true);
    const { unmount } = renderHook(() =>
      useWebSocket({ url: 'ws://localhost/ws/updates?token=stale-token', reconnectMinDelayMs: 1000 })
    );

    await waitFor(() => expect(ensureFreshAccessToken).toHaveBeenCalledTimes(1));
    expect(endSessionIfRefreshRejected).toHaveBeenCalledWith(pinError);
    expect(FakeWebSocket.instances).toHaveLength(0);

    await act(async () => {
      jest.advanceTimersByTime(5000);
    });
    expect(ensureFreshAccessToken).toHaveBeenCalledTimes(1);
    expect(FakeWebSocket.instances).toHaveLength(0);
    unmount();
  });

  it('retries refresh after a temporary account lock without ending the session', async () => {
    const locked = { response: { status: 403, data: { detail: 'Account is locked' } } };
    ensureFreshAccessToken.mockRejectedValueOnce(locked);
    endSessionIfRefreshRejected.mockReturnValue(false);
    const { unmount } = renderHook(() =>
      useWebSocket({ url: 'ws://localhost/ws/updates?token=stale-token', reconnectMinDelayMs: 1000 })
    );

    await waitFor(() => expect(ensureFreshAccessToken).toHaveBeenCalledTimes(1));
    expect(endSessionIfRefreshRejected).toHaveBeenCalledWith(locked);
    expect(FakeWebSocket.instances).toHaveLength(0);

    ensureFreshAccessToken.mockResolvedValue('fresh-token');
    await act(async () => {
      jest.advanceTimersByTime(1500);
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    expect(FakeWebSocket.instances[0].url).toContain('token=fresh-token');
    unmount();
  });

  it('logs out a dead refresh token instead of retrying refresh', async () => {
    const deadRefresh = { response: { status: 401, data: { detail: 'Invalid or expired refresh token' } } };
    ensureFreshAccessToken.mockRejectedValue(deadRefresh);
    endSessionIfRefreshRejected.mockReturnValue(true);
    const { unmount } = renderHook(() =>
      useWebSocket({ url: 'ws://localhost/ws/updates?token=stale-token', reconnectMinDelayMs: 1000 })
    );

    await waitFor(() => expect(ensureFreshAccessToken).toHaveBeenCalledTimes(1));
    expect(endSessionIfRefreshRejected).toHaveBeenCalledWith(deadRefresh);
    expect(FakeWebSocket.instances).toHaveLength(0);

    await act(async () => {
      jest.advanceTimersByTime(5000);
    });
    expect(ensureFreshAccessToken).toHaveBeenCalledTimes(1);
    expect(FakeWebSocket.instances).toHaveLength(0);
    unmount();
  });

  it('reconnects dropped sockets when the tab becomes visible', async () => {
    const { unmount } = renderHook(() =>
      useWebSocket({ url: 'ws://localhost/ws/updates?token=fresh-token', reconnect: false })
    );

    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    act(() => {
      FakeWebSocket.instances[0].open();
    });
    act(() => {
      FakeWebSocket.instances[0].readyState = FakeWebSocket.CLOSED;
      FakeWebSocket.instances[0].onclose?.({ code: 1006 } as CloseEvent);
    });

    await act(async () => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
      document.dispatchEvent(new Event('visibilitychange'));
    });

    await waitFor(() => expect(FakeWebSocket.instances.length).toBeGreaterThan(1));
    unmount();
  });
});
