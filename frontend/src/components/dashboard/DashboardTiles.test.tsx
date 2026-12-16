/**
 * The two tile rows on their own: the exception tiles' red / amber / green states at zero
 * and above zero (and neutral while the value is unknown), every tile's destination and its
 * plain-text fallback when `canOpen` refuses, and each tile's loading / failed / refused /
 * stale rendering kept inside the tile.
 */
import React from 'react';
import { fireEvent, screen, within } from '@testing-library/react';
import { readySource, renderWithDashboardContext } from '../../test-utils/dashboardWidgets';
import type { DashboardData } from '../../types';
import type {
  ActiveDowntimeEvent,
  KpiDashboardResponse,
  KpiValue,
  QualitySummaryData,
} from '../../types/dashboardWidgetData';
import type { WallboardResponse } from '../../types/wallboard';
import type { WorkOrderBrowseResponse } from '../../types/workOrderBrowse';
import type { WorkOrderDueDatesResponse } from '../../types/workOrderDueDates';
import { ExceptionTiles, HealthTiles, TILE_HREFS } from './DashboardTiles';
import { exceptionTone } from './DashboardTile';
import { EMPTY_SOURCE_STATE, type DashboardSourceKey, type SourceState } from './widgetTypes';

const heartbeat = (overdue: number): DashboardData => ({
  summary: {
    active_work_orders: 9,
    due_today: 0,
    overdue,
    signed_in_users: 0,
    checked_in_users: 0,
    idle_signed_in_users: 0,
    completed_today: 4,
  },
  work_centers: [],
  signed_in_users: [],
  active_assignments: [],
  recent_completions: [],
});

const wallboard = (blockers: number, held: number): WallboardResponse => ({
  work_centers: [],
  late_wos: [],
  blocked_wos: Array.from({ length: blockers }, (_, index) => ({
    wo_number: `WO-${index + 1}`,
    category: index === 0 ? 'tooling' : 'material_missing',
    age_hours: 2,
  })),
  blocked_total: blockers,
  quality: { open_ncr_count: 0, newest_ncr_age_days: 1, wos_on_hold: held },
  generated_at: '2026-11-11T15:00:00Z',
});

/** The `scope=held_or_blocked` browse response: `total` work orders, `onHold` of them held. */
const heldOrBlocked = (total: number, onHold: number | undefined): WorkOrderBrowseResponse => ({
  items: [],
  total,
  skip: 0,
  limit: 1,
  has_next: total > 1,
  stats: { overdue: 0, in_progress: 0, due_today: 0, ...(onHold === undefined ? {} : { on_hold: onHold }) },
  customers: [],
  customers_truncated: false,
  group_totals: {},
  type_counts: {},
});

const downtimeEvent = (id: number, workCenterId: number, start: string, name: string): ActiveDowntimeEvent => ({
  id,
  work_center_id: workCenterId,
  work_order_id: null,
  start_time: start,
  end_time: null,
  duration_minutes: null,
  category: 'breakdown',
  planned_type: 'unplanned',
  reason_code: null,
  description: null,
  resolution: null,
  reported_by: 1,
  resolved_by: null,
  created_at: null,
  updated_at: null,
  work_center: { id: workCenterId, code: `WC-${workCenterId}`, name },
  reporter: null,
  resolver: null,
  work_order: null,
});

const quality = (openNcrs: number): QualitySummaryData => ({
  open_ncrs: openNcrs,
  open_cars: 1,
  pending_fais: 0,
  ncr_dispositions: {},
});

const kpi = (value: number | null, prior: number | null = null): KpiValue => ({
  value,
  target: 95,
  prior_value: prior,
  change_pct: null,
  trend: 'flat',
  sparkline: [],
});

const kpis: KpiDashboardResponse = {
  oee: kpi(70),
  on_time_delivery: kpi(80, 84),
  first_pass_yield: kpi(97),
  scrap_rate: kpi(1),
  open_ncrs: kpi(0),
  quote_win_rate: kpi(null),
  backlog_hours: kpi(10),
  inventory_turnover: kpi(5),
  period_start: '2026-10-12',
  period_end: '2026-11-11',
  generated_at: '2026-11-11T15:00:00Z',
};

const dueDates: WorkOrderDueDatesResponse = {
  today: '2026-11-11',
  start: '2026-11-11',
  end: '2026-11-17',
  basis: 'promise',
  truncated: false,
  counts: { late: 0, at_risk: 0, on_track: 0, not_released: 0, complete: 0 },
  rows: [],
};

type Sources = Partial<Record<DashboardSourceKey, SourceState>>;

function sourcesFor({
  blockers = 0,
  held = 0,
  heldOrBlockedTotal = 0,
  heldOrBlockedOnHold = 0,
  downtime = [] as ActiveDowntimeEvent[],
  openNcrs = 0,
}: {
  blockers?: number;
  held?: number;
  heldOrBlockedTotal?: number;
  heldOrBlockedOnHold?: number;
  downtime?: ActiveDowntimeEvent[];
  openNcrs?: number;
} = {}): Sources {
  return {
    wallboard: readySource(wallboard(blockers, held)),
    workOrdersHeldOrBlocked: readySource(heldOrBlocked(heldOrBlockedTotal, heldOrBlockedOnHold)),
    downtime: readySource(downtime),
    quality: readySource(quality(openNcrs)),
    deliveryKpis: readySource(kpis),
    dueDates: readySource(dueDates),
  };
}

const tile = (label: string) => document.querySelector(`[data-tile="${label}"]`) as HTMLElement;

function renderRows(data: DashboardData, sources: Sources, env: Parameters<typeof renderWithDashboardContext>[1] = {}) {
  return renderWithDashboardContext(
    <>
      <ExceptionTiles data={data} />
      <HealthTiles data={data} />
    </>,
    { sources, ...env }
  );
}

describe('exceptionTone', () => {
  it('is the alarm color above zero, green at zero and neutral while unknown', () => {
    expect(exceptionTone(1, 'red')).toBe('red');
    expect(exceptionTone(5, 'amber')).toBe('amber');
    expect(exceptionTone(0, 'red')).toBe('green');
    expect(exceptionTone(0, 'amber')).toBe('green');
    expect(exceptionTone(null, 'red')).toBe('neutral');
    expect(exceptionTone(undefined, 'amber')).toBe('neutral');
  });
});

describe('exception tiles', () => {
  it('are all green when every count is zero', () => {
    renderRows(heartbeat(0), sourcesFor());
    ['Overdue work orders', 'Blocked / on hold', 'Machines down', 'Open NCRs'].forEach(label => {
      expect(tile(label)).toHaveTextContent('0');
      expect(tile(label).className).toMatch(/border-fd-green/);
      expect(tile(label).className).not.toMatch(/border-fd-(red|amber)/);
    });
    expect(tile('Overdue work orders')).toHaveTextContent('Nothing past its due date');
    expect(tile('Machines down')).toHaveTextContent('All machines up');
    expect(tile('Open NCRs')).toHaveTextContent('1 CAR open');
  });

  it('turn red (overdue, machines down) or amber (blocked / on hold, open NCRs) above zero', () => {
    renderRows(
      heartbeat(2),
      sourcesFor({
        // The wallboard's per-blocker numbers no longer feed the tile: 3 blockers + 1 held
        // would have read 4; the work-order count is 3 (one held job also has a blocker).
        blockers: 3,
        held: 1,
        heldOrBlockedTotal: 3,
        heldOrBlockedOnHold: 1,
        openNcrs: 5,
        downtime: [
          downtimeEvent(1, 7, '2026-11-11T14:30:00Z', 'Mill 7'),
          downtimeEvent(2, 8, '2026-11-11T12:00:00Z', 'Saw 8'),
          downtimeEvent(3, 8, '2026-11-11T13:00:00Z', 'Saw 8'),
        ],
      })
    );
    expect(tile('Overdue work orders')).toHaveTextContent('2');
    expect(tile('Overdue work orders').className).toMatch(/border-fd-red/);

    expect(within(tile('Blocked / on hold')).getByText('3')).toBeInTheDocument();
    expect(tile('Blocked / on hold')).toHaveTextContent('1 on hold · 2 blocked');
    expect(tile('Blocked / on hold')).not.toHaveTextContent('most:');
    expect(tile('Blocked / on hold').className).toMatch(/border-fd-amber/);

    // Two machines (three events): the one down longest leads, the rest are counted.
    expect(tile('Machines down')).toHaveTextContent('2');
    expect(tile('Machines down')).toHaveTextContent('Saw 8 · breakdown · 3h 0m · +1 more');
    expect(tile('Machines down').className).toMatch(/border-fd-red/);

    expect(tile('Open NCRs')).toHaveTextContent('5');
    expect(tile('Open NCRs')).toHaveTextContent('1 CAR open · newest 1 day old');
    expect(tile('Open NCRs').className).toMatch(/border-fd-amber/);
  });

  it('counts held work orders with no open blocker', () => {
    renderRows(heartbeat(0), sourcesFor({ heldOrBlockedTotal: 2, heldOrBlockedOnHold: 2 }));
    expect(tile('Blocked / on hold')).toHaveTextContent('2');
    expect(tile('Blocked / on hold')).toHaveTextContent('2 on hold · 0 blocked');
    expect(tile('Blocked / on hold').className).toMatch(/border-fd-amber/);
  });

  it('counts each work order once, whatever the wallboard says about blockers', () => {
    // Five blockers and two held on the wallboard, but only two work orders held or blocked.
    renderRows(heartbeat(0), sourcesFor({ blockers: 5, held: 2, heldOrBlockedTotal: 2, heldOrBlockedOnHold: 1 }));
    expect(tile('Blocked / on hold')).toHaveTextContent('1 on hold · 1 blocked');
    expect(within(tile('Blocked / on hold')).getByText('2')).toBeInTheDocument();
  });

  it('says nothing is held or blocked at zero', () => {
    renderRows(heartbeat(0), sourcesFor());
    expect(tile('Blocked / on hold')).toHaveTextContent('Nothing on hold or blocked');
  });

  it('keeps the headline but drops the split when the API predates stats.on_hold', () => {
    renderRows(heartbeat(0), {
      ...sourcesFor(),
      workOrdersHeldOrBlocked: readySource(heldOrBlocked(4, undefined)),
    });
    expect(tile('Blocked / on hold')).toHaveTextContent('4');
    expect(tile('Blocked / on hold')).not.toHaveTextContent('on hold ·');
  });

  it('stay neutral while their source is loading, failed or refused', () => {
    renderRows(heartbeat(0), {
      wallboard: EMPTY_SOURCE_STATE,
      workOrdersHeldOrBlocked: EMPTY_SOURCE_STATE,
      downtime: { ...EMPTY_SOURCE_STATE, loading: false, error: 'Could not refresh' },
      quality: { ...EMPTY_SOURCE_STATE, loading: false, forbidden: true },
    });
    ['Blocked / on hold', 'Machines down', 'Open NCRs'].forEach(label =>
      expect(tile(label).className).not.toMatch(/border-fd-(red|amber|green)/)
    );
    expect(within(tile('Blocked / on hold')).getByText('Loading')).toBeInTheDocument();
  });

  it('keep the heartbeat overdue count when the oldest-row lookup fails', () => {
    renderRows(heartbeat(3), {
      ...sourcesFor(),
      workOrdersOverdue: { ...EMPTY_SOURCE_STATE, loading: false, error: 'Could not refresh' },
    });
    expect(tile('Overdue work orders')).toHaveTextContent('3');
    expect(tile('Overdue work orders')).toHaveTextContent('Past their due date');
    expect(tile('Overdue work orders').className).toMatch(/border-fd-red/);
    expect(within(tile('Overdue work orders')).queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
  });
});

describe('tile links', () => {
  const labels: Record<string, string> = {
    'Overdue work orders': TILE_HREFS.overdue,
    'Blocked / on hold': TILE_HREFS.blocked,
    'Machines down': TILE_HREFS.machinesDown,
    'Open NCRs': TILE_HREFS.openNcrs,
    'On-time delivery · 30 days': TILE_HREFS.onTime,
    'Due next 7 days': TILE_HREFS.dueSoon,
    'Active work orders': TILE_HREFS.activeWorkOrders,
    'Operations done today': TILE_HREFS.completedToday,
  };

  it('link every tile to the screen where it is acted on', () => {
    renderRows(heartbeat(1), sourcesFor());
    expect(TILE_HREFS).toEqual({
      overdue: '/work-orders?scope=overdue&cots=1',
      blocked: '/work-orders?scope=held_or_blocked&cots=1',
      machinesDown: '/downtime',
      openNcrs: '/quality?tab=ncr&filter=open',
      onTime: '/analytics',
      dueSoon: '/due-dates?view=board',
      activeWorkOrders: '/work-orders?status=in_progress&cots=1',
      completedToday: '/analytics/production',
    });
    Object.entries(labels).forEach(([label, href]) => {
      expect(tile(label).tagName).toBe('A');
      expect(tile(label)).toHaveAttribute('href', href);
    });
  });

  it.each(Object.entries(labels))('render "%s" as plain text when its destination is refused', (label, href) => {
    renderRows(heartbeat(1), sourcesFor(), { env: { canOpen: candidate => candidate !== href } });
    expect(tile(label).tagName).toBe('DIV');
    expect(tile(label)).not.toHaveAttribute('href');
    expect(within(tile(label)).queryByRole('link')).not.toBeInTheDocument();
    // The content stays; only the link goes.
    expect(tile(label)).toHaveTextContent(label);
  });

  it('render no link at all when the viewer can open nothing', () => {
    renderRows(heartbeat(1), sourcesFor(), { env: { canOpen: () => false } });
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });
});

describe('tile source states', () => {
  it('show Retry inside a failed tile, which is not a link, and ask for a forced refresh', () => {
    const { refresh } = renderRows(heartbeat(0), {
      ...sourcesFor(),
      quality: { ...EMPTY_SOURCE_STATE, loading: false, error: 'Could not refresh' },
    });
    const ncr = tile('Open NCRs');
    expect(ncr.tagName).toBe('DIV');
    expect(within(ncr).getByText("Couldn't load quality")).toBeInTheDocument();
    fireEvent.click(within(ncr).getByRole('button', { name: 'Retry' }));
    expect(refresh).toHaveBeenCalledWith(true);
    // No other tile failed.
    expect(screen.getAllByRole('button', { name: 'Retry' })).toHaveLength(1);
  });

  it('say "Not available for your role" for a 403 and for a source the viewer is not offered', () => {
    renderRows(
      heartbeat(0),
      { ...sourcesFor(), downtime: { ...EMPTY_SOURCE_STATE, loading: false, forbidden: true } },
      { env: { isEligible: key => key !== 'deliveryKpis' } }
    );
    expect(tile('Machines down')).toHaveTextContent('—');
    expect(tile('Machines down')).toHaveTextContent('Not available for your role');
    expect(tile('Machines down')).not.toHaveTextContent('All machines up');
    expect(tile('On-time delivery · 30 days')).toHaveTextContent('Not available for your role');
    expect(tile('On-time delivery · 30 days')).not.toHaveTextContent('80%');
  });

  it('keep the last verified value with a stale note when a refresh fails', () => {
    renderRows(heartbeat(0), {
      ...sourcesFor({ openNcrs: 6 }),
      quality: readySource(quality(6), { error: 'Could not refresh' }),
    });
    expect(tile('Open NCRs')).toHaveTextContent('6');
    expect(tile('Open NCRs')).toHaveTextContent('Last verified · refresh failed');
    expect(tile('Open NCRs').className).toMatch(/border-fd-amber/);
  });

  it('fall back to completion-based on-time delivery when the server sends no shipped figure', () => {
    renderRows(heartbeat(0), sourcesFor());
    expect(tile('On-time delivery · 30 days')).toHaveTextContent('80%');
    expect(tile('On-time delivery · 30 days')).toHaveTextContent('Completed on time · ▼ 4.0 pts vs prior 30 days');
  });
});
