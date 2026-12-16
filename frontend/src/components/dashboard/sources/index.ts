/**
 * Every data source the dashboard's keyed loader fetches, beside the page heartbeat
 * (`GET /shop-floor/dashboard`, always fetched by the page itself). Each reads an endpoint
 * that already exists; nothing here writes.
 *
 * Each spec stores the RAW response; the sections derive what they show, so two sections
 * reading one source never disagree. The floors are cost controls, not freshness promises:
 * `wallboard` is ONE bounded, read-only request shared by several sections, and
 * `deliveryKpis` recomputes ten KPIs per hit, so it keeps a session-scoped cache that
 * survives remounts of `/` plus a one-minute hard minimum against manual refreshes.
 *
 * Wrap every api call (`() => api.x()`): the loader calls `spec.fetch({ forced })`, and an
 * api method passed by reference would receive that object as its first argument.
 */
import { addDays } from 'date-fns';
import api from '../../../services/api';
import type {
  ActiveDowntimeEvent,
  CapacityHeatmapResponse,
  KpiDashboardResponse,
  QualitySummaryData,
} from '../../../types/dashboardWidgetData';
import type { WallboardResponse } from '../../../types/wallboard';
import type { WorkOrderBrowseResponse } from '../../../types/workOrderBrowse';
import type { WorkOrderDueDatesResponse } from '../../../types/workOrderDueDates';
import { getCentralDateStamp, getCentralTodayDate } from '../../../utils/centralTime';
import type { DashboardSourceKey, SourceSpec } from '../widgetTypes';

const SECOND = 1_000;
const MINUTE = 60 * SECOND;

/** Days in the dashboard's forward window (today included): due dates and machine load. */
export const DASHBOARD_WINDOW_DAYS = 7;

/** Central today and the last day of the forward window, as `YYYY-MM-DD`. Recomputed per call. */
export function dashboardWindow(): { start: string; end: string } {
  const today = getCentralTodayDate();
  return {
    start: getCentralDateStamp(today),
    end: getCentralDateStamp(addDays(today, DASHBOARD_WINDOW_DAYS - 1)),
  };
}

/** Data type behind each source key. */
export interface DashboardSourceDataMap {
  quality: QualitySummaryData;
  capacity: CapacityHeatmapResponse;
  wallboard: WallboardResponse;
  workOrdersOverdue: WorkOrderBrowseResponse;
  workOrdersHeldOrBlocked: WorkOrderBrowseResponse;
  downtime: ActiveDowntimeEvent[];
  deliveryKpis: KpiDashboardResponse;
  dueDates: WorkOrderDueDatesResponse;
}

type SourceSpecs = { [K in DashboardSourceKey]: SourceSpec<DashboardSourceDataMap[K]> };

const SPECS: SourceSpecs = {
  quality: {
    label: 'Quality',
    fetch: () => api.getQualitySummary(),
    minIntervalMs: 0,
  },
  capacity: {
    label: 'Machine load',
    fetch: () => {
      // The window is recomputed per fetch so a dashboard left open overnight rolls forward.
      const { start, end } = dashboardWindow();
      return api.getCapacityHeatmap(start, end);
    },
    minIntervalMs: 0,
  },
  wallboard: {
    label: 'Shop status',
    fetch: () => api.getWallboard(),
    minIntervalMs: MINUTE,
  },
  workOrdersOverdue: {
    // Only the oldest overdue work order is shown (the tile's count is the heartbeat's).
    // `hide_cots: false` matches that count and the tile's `cots=1` link.
    label: 'Overdue work orders',
    fetch: () =>
      api.browseWorkOrders({ scope: 'overdue', sort: 'due_date', direction: 'asc', limit: 1, hide_cots: false }),
    minIntervalMs: MINUTE,
  },
  workOrdersHeldOrBlocked: {
    // The Blocked / on hold tile reads `total` (each work order once) and `stats.on_hold` from
    // this one response, so its headline and its split cannot disagree. Same filters as the
    // tile's `/work-orders?scope=held_or_blocked&cots=1` link, so the count is the list's.
    label: 'Held or blocked work orders',
    fetch: () => api.browseWorkOrders({ scope: 'held_or_blocked', limit: 1, hide_cots: false }),
    minIntervalMs: MINUTE,
  },
  downtime: {
    label: 'Active downtime',
    fetch: () => api.getActiveDowntime(),
    minIntervalMs: 0,
  },
  deliveryKpis: {
    label: 'Delivery KPIs',
    fetch: () => api.getKPIDashboard({ period: '30d' }),
    minIntervalMs: 10 * MINUTE,
    hardMinIntervalMs: MINUTE,
    cacheTtlMs: 10 * MINUTE,
  },
  dueDates: {
    // The Due Dates page's own request shape (promise basis, carryover included, COTS hidden by
    // the server default), so the numbers here match the board the tile and panel link to.
    label: 'Due dates',
    fetch: () => {
      const { start, end } = dashboardWindow();
      return api.getWorkOrderDueDates({ start, end, basis: 'promise', include_overdue: true, include_complete: false });
    },
    minIntervalMs: MINUTE,
  },
};

export const SOURCE_SPECS: Record<DashboardSourceKey, SourceSpec> = SPECS;

/** Spec lookup that cannot hit `Object.prototype`. */
export function getSourceSpec(
  key: string,
  specs: Partial<Record<string, SourceSpec>> = SOURCE_SPECS
): SourceSpec | undefined {
  return Object.prototype.hasOwnProperty.call(specs, key) ? specs[key] : undefined;
}
