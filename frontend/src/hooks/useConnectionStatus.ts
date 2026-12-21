import { useEffect, useMemo, useState } from 'react';
import { useWebSocket } from './useWebSocket';
import { buildWsUrl, getAccessToken } from '../services/realtime';
/** Reports the update transport only; page-level timestamps describe data freshness. */
export function useConnectionStatus() {
  const [browserOnline, setBrowserOnline] = useState(() => navigator.onLine);
  const [token, setToken] = useState(getAccessToken);
  useEffect(() => {
    const network = () => setBrowserOnline(navigator.onLine);
    const auth = () => setToken(getAccessToken());
    const onVisible = () => {
      if (document.visibilityState === 'visible') network();
    };
    window.addEventListener('online', network);
    window.addEventListener('offline', network);
    window.addEventListener('pageshow', network);
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('werco:auth-token-changed', auth);
    return () => {
      window.removeEventListener('online', network);
      window.removeEventListener('offline', network);
      window.removeEventListener('pageshow', network);
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('werco:auth-token-changed', auth);
    };
  }, []);
  const url = useMemo(() => buildWsUrl('/ws/updates', token ? { token } : undefined), [token]);
  // Keep the socket enabled from the session token alone. `navigator.onLine` is
  // a hint: mobile browsers fire `offline` on sleep and network switches, and a
  // missed `online` event used to disable reconnects and pin the pill at OFFLINE.
  const connection = useWebSocket({ url, enabled: !!token });
  const connected = connection?.status === 'open';
  return {
    connected,
    label: connected
      ? 'CONNECTED'
      : !token
        ? 'NO SESSION'
        : !browserOnline
          ? 'OFFLINE'
          : connection?.status === 'connecting'
            ? 'CONNECTING'
            : 'RECONNECTING',
  };
}
