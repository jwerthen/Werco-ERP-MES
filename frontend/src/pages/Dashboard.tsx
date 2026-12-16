/**
 * The landing page `/` — ONE fixed dashboard, the same for everyone, exceptions first:
 *
 *   header           Central date, a live / last-updated indicator, refresh, Shop Floor
 *   exceptions row   overdue · blocked / on hold · machines down · open NCRs (colored)
 *   health row       on-time delivery · due next 7 days · active WOs · ops done today
 *   panels           late and at-risk jobs (2/3) · machine status (1/3)
 *   bottom row       today's output · machine load next 7 days
 *
 * Nothing on it is customizable: there is no layout read or write. The shop-floor heartbeat
 * (`GET /shop-floor/dashboard`) gates the page; every other section has its own source in
 * the keyed loader (`useDashboardSources`), fetched only when the viewer is offered it
 * (`sourceEligibility.ts`), and fails, loads and refuses inside its own section.
 *
 * Refreshes every 30 s, on a pushed shop event (debounced) and once on return to a hidden
 * tab that missed one. Every tile, row and panel links to the screen where you act on it,
 * gated by `canOpen` (the PrivateRoute predicate), so a viewer is never offered a dead link.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowPathIcon, WrenchScrewdriverIcon } from '@heroicons/react/24/outline';
import { PageHeader } from '../components/ui/PageHeader';
import { SkeletonDashboard } from '../components/ui/Skeleton';
import { ErrorState } from '../components/ui';
import { DashboardWidgetProvider, type DashboardWidgetEnv } from '../components/dashboard/DashboardWidgetContext';
import { ExceptionTiles, HealthTiles } from '../components/dashboard/DashboardTiles';
import { LateJobsPanel } from '../components/dashboard/panels/LateJobsPanel';
import { MachineLoadPanel } from '../components/dashboard/panels/MachineLoadPanel';
import { MachineStatusPanel } from '../components/dashboard/panels/MachineStatusPanel';
import { TodaysOutputPanel } from '../components/dashboard/panels/TodaysOutputPanel';
import { eligibleSourceKeys, isSourceEligible } from '../components/dashboard/sourceEligibility';
import { useDashboardSessionScope } from '../components/dashboard/useDashboardSessionScope';
import { toNeededKey, useDashboardSources } from '../components/dashboard/useDashboardSources';
import { useWidgetEligibility } from '../components/dashboard/useWidgetEligibility';
import type { DashboardSourceKey } from '../components/dashboard/widgetTypes';
import { useWebSocket } from '../hooks/useWebSocket';
import api from '../services/api';
import { buildWsUrl, getAccessToken } from '../services/realtime';
import type { DashboardData } from '../types';
import { formatCentralDate, formatCentralTime } from '../utils/centralTime';

const POLL_MS = 30_000;
const REALTIME_DEBOUNCE_MS = 750;
const REALTIME_EVENTS = ['dashboard_update', 'work_order_update', 'shop_floor_update', 'quality_alert', 'notification'];

const isTabHidden = () => document.visibilityState !== 'visible';

/** "just now" / "12s ago" / "3m ago" / "2h ago". */
export function formatUpdatedAgo(updatedMs: number, nowMs: number): string {
  const seconds = Math.max(0, Math.floor((nowMs - updatedMs) / 1000));
  if (seconds < 5) return 'just now';
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  return `${Math.floor(minutes / 60)}h ago`;
}

/** Ticks on its own so the rest of the page does not re-render every few seconds. */
function LiveIndicator({
  lastUpdated,
  stale,
  refreshing,
}: {
  lastUpdated: Date | null;
  stale: boolean;
  refreshing: boolean;
}) {
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    const interval = setInterval(() => setNowMs(Date.now()), 5_000);
    return () => clearInterval(interval);
  }, []);
  useEffect(() => setNowMs(Date.now()), [lastUpdated]);
  const live = !stale && lastUpdated != null;
  return (
    <span className="inline-flex items-center gap-1.5" data-testid="live-indicator">
      <span
        aria-hidden="true"
        className={`h-1.5 w-1.5 rounded-full ${live ? 'bg-fd-green' : stale ? 'bg-fd-amber' : 'bg-slate-500'}`}
      />
      {refreshing ? (
        <span role="status">Refreshing…</span>
      ) : stale ? (
        <span>Connection interrupted · showing last verified data</span>
      ) : lastUpdated ? (
        <span title={`Checked ${formatCentralTime(lastUpdated, { timeZoneName: 'short' })}`}>
          Live · updated {formatUpdatedAgo(lastUpdated.getTime(), nowMs)}
        </span>
      ) : (
        <span>Connecting…</span>
      )}
    </span>
  );
}

const Dashboard: React.FC = () => {
  const scope = useDashboardSessionScope();
  const { eligibility, canOpen } = useWidgetEligibility();
  const neededKey = useMemo(() => toNeededKey(eligibleSourceKeys(eligibility)), [eligibility]);
  const { sources, refresh: refreshSources } = useDashboardSources(neededKey, { scope });
  const refreshSourcesRef = useRef(refreshSources);
  refreshSourcesRef.current = refreshSources;

  const [data, setData] = useState<DashboardData | null>(null);
  const dataRef = useRef<DashboardData | null>(null);
  dataRef.current = data;
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [stale, setStale] = useState(false);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const isRefreshingRef = useRef(false);
  isRefreshingRef.current = isRefreshing;
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const requestRef = useRef(0);
  const missedRefreshRef = useRef(false);
  const realtimeRefreshRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const realtimeUrl = useMemo(() => {
    const token = getAccessToken();
    return buildWsUrl('/ws/updates', token ? { token } : undefined);
  }, []);

  useEffect(() => {
    const interval = setInterval(() => setNowMs(Date.now()), POLL_MS);
    return () => clearInterval(interval);
  }, []);

  /** The heartbeat (guarded by `requestRef`) plus every section source (each keyed). `forced` = a user action. */
  const loadDashboard = useCallback(async (isInitial = false, forced = false) => {
    const request = ++requestRef.current;
    const current = () => request === requestRef.current;
    setIsRefreshing(true);
    const main = async () => {
      try {
        const result = await api.getDashboardWithCache();
        if (!current()) return;
        if (result.changed || isInitial || !dataRef.current) setData(result.data);
        setStale(Boolean(result.stale));
        if (!result.stale) setLastUpdated(new Date());
        setError('');
      } catch {
        if (!current()) return;
        setStale(true);
        setError('Could not load shop data.');
      } finally {
        if (current()) setLoading(false); // Slow sections never gate the page.
      }
    };
    await Promise.allSettled([main(), refreshSourcesRef.current(forced)]);
    if (current()) setIsRefreshing(false);
  }, []);

  /** Poll and push refreshes skip a hidden tab and run once when it is shown again. */
  const backgroundRefresh = useCallback(() => {
    if (isTabHidden()) {
      missedRefreshRef.current = true;
      return;
    }
    void loadDashboard(false);
  }, [loadDashboard]);

  useWebSocket({
    url: realtimeUrl,
    enabled: true,
    onMessage: message => {
      if (!REALTIME_EVENTS.includes(message.type) || realtimeRefreshRef.current) return;
      realtimeRefreshRef.current = setTimeout(() => {
        realtimeRefreshRef.current = null;
        backgroundRefresh();
      }, REALTIME_DEBOUNCE_MS);
    },
  });

  useEffect(() => {
    void loadDashboard(true);
    const interval = setInterval(backgroundRefresh, POLL_MS);
    return () => {
      clearInterval(interval);
      ++requestRef.current;
    };
  }, [loadDashboard, backgroundRefresh]);

  useEffect(() => {
    const onVisibilityChange = () => {
      if (!isTabHidden() && missedRefreshRef.current) {
        missedRefreshRef.current = false;
        void loadDashboard(false);
      }
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => document.removeEventListener('visibilitychange', onVisibilityChange);
  }, [loadDashboard]);

  useEffect(
    () => () => {
      if (realtimeRefreshRef.current) clearTimeout(realtimeRefreshRef.current);
    },
    []
  );

  const handleManualRefresh = useCallback(() => {
    if (!isRefreshingRef.current) void loadDashboard(false, true);
  }, [loadDashboard]);

  /** A section's Retry is the page's manual refresh; a section's own non-forced ask refreshes the sources only. */
  const refreshFromSection = useCallback(
    (forced: boolean) => {
      if (forced) handleManualRefresh();
      else void refreshSourcesRef.current(false);
    },
    [handleManualRefresh]
  );
  const isEligible = useCallback((key: DashboardSourceKey) => isSourceEligible(key, eligibility), [eligibility]);
  const env = useMemo<DashboardWidgetEnv>(
    () => ({ sources, canOpen, isEligible, nowMs, refresh: refreshFromSection }),
    [sources, canOpen, isEligible, nowMs, refreshFromSection]
  );

  const header = (
    <PageHeader
      title="Dashboard"
      description={formatCentralDate(new Date(nowMs), { weekday: 'long' })}
      metadata={<LiveIndicator lastUpdated={lastUpdated} stale={stale && data != null} refreshing={isRefreshing} />}
      actions={
        <>
          <button
            type="button"
            onClick={handleManualRefresh}
            disabled={loading || isRefreshing}
            className="btn-ghost btn-sm"
            title="Refresh dashboard"
            aria-label="Refresh dashboard"
          >
            <ArrowPathIcon aria-hidden="true" className={`h-5 w-5 ${isRefreshing ? 'animate-spin' : ''}`} />
          </button>
          {canOpen('/shop-floor') && (
            <Link to="/shop-floor" className="btn-primary">
              <WrenchScrewdriverIcon aria-hidden="true" className="mr-2 h-5 w-5" />
              Shop Floor
            </Link>
          )}
        </>
      }
    />
  );

  let body: React.ReactNode;
  if (loading) {
    body = (
      <>
        <p role="status" className="sr-only">
          Loading dashboard…
        </p>
        <SkeletonDashboard />
      </>
    );
  } else if (!data) {
    body = (
      <ErrorState
        title="Error loading dashboard"
        message={error || 'Could not load shop data.'}
        onRetry={() => void loadDashboard(true, true)}
      />
    );
  } else {
    body = (
      <DashboardWidgetProvider value={env}>
        <ExceptionTiles data={data} />
        <HealthTiles data={data} />
        <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-3">
          <div className="min-w-0 lg:col-span-2">
            <LateJobsPanel />
          </div>
          <div className="min-w-0">
            <MachineStatusPanel data={data} />
          </div>
        </div>
        <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-2">
          <div className="min-w-0">
            <TodaysOutputPanel data={data} />
          </div>
          <div className="min-w-0">
            <MachineLoadPanel />
          </div>
        </div>
      </DashboardWidgetProvider>
    );
  }

  return (
    <div className="space-y-4">
      {header}
      {body}
    </div>
  );
};

export default Dashboard;
