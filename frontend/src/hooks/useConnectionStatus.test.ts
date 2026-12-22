import { renderHook, act } from '@testing-library/react';
import { useConnectionStatus } from './useConnectionStatus';
import { useWebSocket } from './useWebSocket';

jest.mock('./useWebSocket', () => ({
  useWebSocket: jest.fn(),
}));

jest.mock('../services/realtime', () => ({
  getAccessToken: () => sessionStorage.getItem('token'),
  buildWsUrl: (path: string, params?: { token?: string }) =>
    `ws://localhost${path}${params?.token ? `?token=${params.token}` : ''}`,
}));

const mockedUseWebSocket = useWebSocket as jest.Mock;

describe('useConnectionStatus', () => {
  beforeEach(() => {
    sessionStorage.clear();
    sessionStorage.setItem('token', 'live-token');
    mockedUseWebSocket.mockReturnValue({ status: 'open' });
    Object.defineProperty(navigator, 'onLine', { configurable: true, value: true });
  });

  it('reports CONNECTED from an open socket even when navigator.onLine is false', () => {
    Object.defineProperty(navigator, 'onLine', { configurable: true, value: false });
    const { result } = renderHook(() => useConnectionStatus());
    expect(result.current.connected).toBe(true);
    expect(result.current.label).toBe('CONNECTED');
    expect(mockedUseWebSocket).toHaveBeenCalledWith(expect.objectContaining({ enabled: true }));
  });

  it('reports RECONNECTING when the socket is down and the browser is online', () => {
    mockedUseWebSocket.mockReturnValue({ status: 'closed' });
    const { result } = renderHook(() => useConnectionStatus());
    expect(result.current.connected).toBe(false);
    expect(result.current.label).toBe('RECONNECTING');
  });

  it('reports OFFLINE only when the socket is down and the browser reports offline', () => {
    mockedUseWebSocket.mockReturnValue({ status: 'closed' });
    Object.defineProperty(navigator, 'onLine', { configurable: true, value: false });
    const { result } = renderHook(() => useConnectionStatus());
    expect(result.current.label).toBe('OFFLINE');
  });

  it('keeps the updates socket enabled after a spurious offline event', () => {
    const { result } = renderHook(() => useConnectionStatus());
    act(() => {
      Object.defineProperty(navigator, 'onLine', { configurable: true, value: false });
      window.dispatchEvent(new Event('offline'));
    });
    expect(mockedUseWebSocket).toHaveBeenLastCalledWith(expect.objectContaining({ enabled: true }));
    expect(result.current.label).toBe('CONNECTED');
  });
});
