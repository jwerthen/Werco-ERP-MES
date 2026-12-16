/**
 * The fixed dashboard at `/`: the same sections for everyone, no customization, no layout
 * read or write, every link pointed at the screen where you act (and plain text when the
 * viewer cannot open it), and a failed source contained to the section that reads it.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import api from '../services/api';
import type { DashboardData } from '../types';
import type {
  ActiveDowntimeEvent,
  CapacityHeatmapResponse,
  KpiDashboardResponse,
  KpiValue,
  QualitySummaryData,
} from '../types/dashboardWidgetData';
import type { WallboardResponse } from '../types/wallboard';
import type { WorkOrderBrowseResponse } from '../types/workOrderBrowse';
import type { WorkOrderDueDateRow, WorkOrderDueDatesResponse } from '../types/workOrderDueDates';
import { setCustomPermissions } from '../utils/permissions';
import { clearDashboardSourceCache } from '../components/dashboard/useDashboardSources';
import { daysBetween } from '../components/dueDates/dueDateMath';
import { getCentralTodayISODate } from '../utils/centralTime';
import Dashboard, { formatUpdatedAgo } from './Dashboard';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getDashboardWithCache: jest.fn(),
    getQualitySummary: jest.fn(),
    getCapacityHeatmap: jest.fn(),
    getWallboard: jest.fn(),
    browseWorkOrders: jest.fn(),
    getActiveDowntime: jest.fn(),
    getKPIDashboard: jest.fn(),
    getWorkOrderDueDates: jest.fn(),
  },
}));

let mockUser: { id: number; role: string; is_superuser: boolean } = { id: 1, role: 'admin', is_superuser: false };
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: mockUser, isAuthenticated: true, isLoading: false }),
}));
jest.mock('../hooks/useWebSocket', () => ({ useWebSocket: jest.fn() }));
jest.mock('../services/realtime', () => ({
  getAccessToken: () => 'test-token',
  buildWsUrl: () => 'ws://localhost/ws/test',
}));

const mockedApi = api as jest.Mocked<typeof api>;

const dashboardData: DashboardData = {
  summary: {
    active_work_orders: 42,
    due_today: 5,
    overdue: 3,
    signed_in_users: 2,
    checked_in_users: 1,
    idle_signed_in_users: 1,
    completed_today: 7,
  },
  work_centers: [
    {
      id: 1,
      code: 'LASER-1',
      name: 'Laser cell 1',
      type: 'laser',
      status: 'in_use',
      active_operations: 1,
      queued_operations: 3,
      active_people_count: 1,
      active_people: [],
    },
    {
      id: 2,
      code: 'BRK-1',
      name: 'Press brake 1',
      type: 'press_brake',
      status: 'available',
      active_operations: 0,
      queued_operations: 2,
      active_people_count: 0,
      active_people: [],
    },
  ],
  signed_in_users: [],
  active_assignments: [
    {
      time_entry_id: 101,
      clock_in: '2026-12-16T15:00:00Z',
      entry_type: 'run',
      user: { id: 11, employee_id: 'E011', name: 'Alex Reyes', role: 'operator', department: 'Production' },
      work_order: {
        id: 3041,
        work_order_number: 'WO-3041',
        status: 'in_progress',
        part_number: 'PN-880',
        part_name: 'Mount bracket',
        priority: 2,
        due_date: '2026-12-10',
        quantity_ordered: 100,
        quantity_complete: 70,
      },
      operation: { id: 1, operation_number: '10', name: 'Laser cut', status: 'in_progress', sequence: 1 },
      work_center: { id: 1, code: 'LASER-1', name: 'Laser cell 1', status: 'in_use', type: 'laser' },
    },
  ],
  recent_completions: [],
};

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
  on_time_delivery: kpi(88, 85),
  first_pass_yield: kpi(97),
  scrap_rate: kpi(1),
  open_ncrs: kpi(4),
  quote_win_rate: kpi(null),
  backlog_hours: kpi(200),
  inventory_turnover: kpi(5),
  on_time_delivery_ship: kpi(91.4, 89.4),
  period_start: '2026-11-16',
  period_end: '2026-12-16',
  generated_at: '2026-12-16T15:00:00Z',
};

const quality: QualitySummaryData = { open_ncrs: 4, open_cars: 2, pending_fais: 0, ncr_dispositions: {} };

const wallboard: WallboardResponse = {
  work_centers: [
    {
      id: 1,
      code: 'LASER-1',
      name: 'Laser cell 1',
      status: 'in_use',
      active_jobs: [],
      queued_count: 3,
      blocked_count: 0,
      down: null,
    },
    {
      id: 2,
      code: 'BRK-1',
      name: 'Press brake 1',
      status: 'available',
      active_jobs: [],
      queued_count: 2,
      blocked_count: 1,
      down: null,
    },
  ],
  late_wos: [],
  blocked_wos: [{ wo_number: 'WO-3050', category: 'material', age_hours: 5 }],
  blocked_total: 1,
  quality: { open_ncr_count: 4, newest_ncr_age_days: 2, wos_on_hold: 2 },
  today: {
    ops_completed: 7,
    pieces_completed: 120,
    wos_completed: 2,
    operators_on_clock: 4,
    hours_logged: 18.5,
    receipts: 3,
    scrap_events: 1,
  },
  jobs: [{ wo_number: 'WO-3041', running: true }],
  generated_at: '2026-12-16T15:00:00Z',
};

const downtime: ActiveDowntimeEvent[] = [];

const capacity: CapacityHeatmapResponse = {
  start_date: '2026-12-16',
  end_date: '2026-12-22',
  overload_cells: 0,
  overloaded_work_centers: [],
  work_centers: [
    {
      work_center_id: 1,
      work_center_code: 'LASER-1',
      work_center_name: 'Laser cell 1',
      capacity_hours_per_day: 8,
      days: [
        {
          date: '2026-12-16',
          scheduled_hours: 9,
          capacity_hours: 8,
          utilization_pct: 112.5,
          job_count: 3,
          overloaded: true,
        },
        {
          date: '2026-12-17',
          scheduled_hours: 4,
          capacity_hours: 8,
          utilization_pct: 50,
          job_count: 1,
          overloaded: false,
        },
      ],
    },
  ],
};

const dueRow = (overrides: Partial<WorkOrderDueDateRow>): WorkOrderDueDateRow => ({
  id: 1,
  work_order_number: 'WO-1',
  unit_number: null,
  customer_name: 'Acme Fab',
  customer_po: null,
  part_number: 'PN-1',
  part_name: null,
  status: 'in_progress',
  priority: 3,
  quantity_ordered: 10,
  quantity_complete: 0,
  due_date: '2026-12-16',
  must_ship_by: null,
  promise_date: '2026-12-16',
  basis_date: '2026-12-16',
  planned_start: null,
  planned_end: null,
  actual_start: null,
  actual_end: null,
  planned_start_date: null,
  planned_end_date: null,
  actual_start_date: null,
  actual_end_date: null,
  progress_percent: 40,
  current_operation: { operation_number: '20', name: 'Brake', work_center_name: 'Press brake 1' },
  risk: 'on_track',
  days_late: 0,
  is_overdue_carryover: false,
  ...overrides,
});

const dueDates: WorkOrderDueDatesResponse = {
  today: '2026-12-16',
  start: '2026-12-16',
  end: '2026-12-22',
  basis: 'promise',
  truncated: false,
  counts: { late: 1, at_risk: 1, on_track: 1, not_released: 0, complete: 0 },
  rows: [
    dueRow({
      id: 3041,
      work_order_number: 'WO-3041',
      promise_date: '2026-12-10',
      basis_date: '2026-12-10',
      risk: 'late',
      days_late: 6,
      is_overdue_carryover: true,
    }),
    dueRow({ id: 3050, work_order_number: 'WO-3050', risk: 'at_risk' }),
    dueRow({ id: 3060, work_order_number: 'WO-3060', promise_date: '2026-12-19', basis_date: '2026-12-19' }),
  ],
};

const overdue: WorkOrderBrowseResponse = {
  items: [
    {
      id: 3041,
      work_order_number: 'WO-3041',
      part_id: 1,
      work_order_type: 'standard',
      status: 'in_progress',
      priority: 2,
      quantity_ordered: 100,
      quantity_complete: 70,
      due_date: '2026-12-10',
    },
  ],
  total: 3,
  skip: 0,
  limit: 1,
  has_next: true,
  stats: { overdue: 3, in_progress: 1, due_today: 5 },
  customers: [],
  customers_truncated: false,
  group_totals: {},
  type_counts: {},
};

/** `scope=held_or_blocked`: three work orders, two of them held (the wallboard says 1 blocker + 2 held). */
const heldOrBlocked: WorkOrderBrowseResponse = {
  ...overdue,
  items: [],
  total: 3,
  stats: { overdue: 0, in_progress: 0, due_today: 0, on_hold: 2 },
};

/** The two browse reads the page makes, answered by scope. */
const browseByScope = (params?: { scope?: string }) =>
  Promise.resolve(params?.scope === 'held_or_blocked' ? heldOrBlocked : overdue);

function mockAllSources() {
  mockedApi.getDashboardWithCache.mockResolvedValue({
    data: dashboardData,
    fromCache: false,
    changed: true,
    stale: false,
  });
  mockedApi.getQualitySummary.mockResolvedValue(quality);
  mockedApi.getCapacityHeatmap.mockResolvedValue(capacity);
  mockedApi.getWallboard.mockResolvedValue(wallboard);
  mockedApi.browseWorkOrders.mockImplementation(browseByScope);
  mockedApi.getActiveDowntime.mockResolvedValue(downtime);
  mockedApi.getKPIDashboard.mockResolvedValue(kpis);
  mockedApi.getWorkOrderDueDates.mockResolvedValue(dueDates);
}

function renderDashboard() {
  return render(
    <MemoryRouter>
      <Dashboard />
    </MemoryRouter>
  );
}

async function renderLoaded() {
  renderDashboard();
  await screen.findByText('WO-3050', { selector: 'a, span' });
  await screen.findByText('Laser cell 1', { selector: 'a' });
}

const tile = (label: string) => document.querySelector(`[data-tile="${label}"]`) as HTMLElement;

beforeEach(() => {
  jest.clearAllMocks();
  clearDashboardSourceCache();
  setCustomPermissions(null);
  mockUser = { id: 1, role: 'admin', is_superuser: false };
  mockAllSources();
});

afterEach(() => setCustomPermissions(null));

describe('Dashboard (fixed layout)', () => {
  it('renders every section in the fixed order, with no customization control', async () => {
    await renderLoaded();
    expect(screen.getByRole('heading', { level: 1, name: 'Dashboard' })).toBeInTheDocument();
    [
      'Overdue work orders',
      'Blocked / on hold',
      'Machines down',
      'Open NCRs',
      'On-time delivery · 30 days',
      'Due next 7 days',
      'Active work orders',
      'Operations done today',
    ].forEach(label => expect(tile(label)).not.toBeNull());
    ['Late and at-risk jobs', 'Machine status', "Today's output", 'Machine load · next 7 days'].forEach(title =>
      expect(screen.getByText(title)).toBeInTheDocument()
    );
    expect(screen.queryByRole('button', { name: /customize/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/customize/i)).not.toBeInTheDocument();
    expect(document.querySelector('[data-tour="dashboard-stats"]')).not.toBeNull();
    expect(screen.getByTestId('live-indicator')).toHaveTextContent(/Live · updated/);
  });

  it('never reads or writes a dashboard layout', async () => {
    await renderLoaded();
    // The api mock carries only the reads the fixed page makes; a layout call would throw.
    const called = Object.entries(mockedApi as unknown as Record<string, jest.Mock>)
      .filter(([, fn]) => fn.mock.calls.length > 0)
      .map(([name]) => name)
      .sort();
    expect(called).toEqual(
      [
        'browseWorkOrders',
        'getActiveDowntime',
        'getCapacityHeatmap',
        'getDashboardWithCache',
        'getKPIDashboard',
        'getQualitySummary',
        'getWallboard',
        'getWorkOrderDueDates',
      ].sort()
    );
    expect(called.some(name => /layout/i.test(name))).toBe(false);
  });

  it('shows the concrete detail on the exception and health tiles, colored only on exceptions', async () => {
    await renderLoaded();
    expect(tile('Overdue work orders')).toHaveTextContent('3');
    const daysPast = daysBetween('2026-12-10', getCentralTodayISODate());
    expect(tile('Overdue work orders')).toHaveTextContent(`Oldest WO-3041 · ${daysPast} days past due`);
    expect(tile('Overdue work orders').className).toMatch(/border-fd-red/);
    expect(tile('Blocked / on hold')).toHaveTextContent('3');
    expect(tile('Blocked / on hold')).toHaveTextContent('2 on hold · 1 blocked');
    expect(mockedApi.browseWorkOrders).toHaveBeenCalledWith({ scope: 'held_or_blocked', limit: 1, hide_cots: false });
    expect(tile('Machines down')).toHaveTextContent('All machines up');
    expect(tile('Machines down').className).toMatch(/border-fd-green/);
    expect(tile('Open NCRs')).toHaveTextContent('2 CARs open · newest 2 days old');
    expect(tile('On-time delivery · 30 days')).toHaveTextContent('91%');
    expect(tile('On-time delivery · 30 days')).toHaveTextContent('Shipped on time · ▲ 2.0 pts vs prior 30 days');
    expect(tile('On-time delivery · 30 days').className).toMatch(/border-fd-line/);
    // The carryover (already late) row is not "due soon".
    expect(tile('Due next 7 days')).toHaveTextContent('2');
    expect(tile('Due next 7 days')).toHaveTextContent('1 due today · 1 at risk');
    expect(tile('Active work orders')).toHaveTextContent('42');
    expect(tile('Operations done today')).toHaveTextContent('120 pieces · 2 work orders finished');
  });

  it('points every link at the screen where you act on it', async () => {
    await renderLoaded();
    const tileHrefs: Record<string, string> = {
      'Overdue work orders': '/work-orders?scope=overdue&cots=1',
      'Blocked / on hold': '/work-orders?scope=held_or_blocked&cots=1',
      'Machines down': '/downtime',
      'Open NCRs': '/quality?tab=ncr&filter=open',
      'On-time delivery · 30 days': '/analytics',
      'Due next 7 days': '/due-dates?view=board',
      'Active work orders': '/work-orders?status=in_progress&cots=1',
      'Operations done today': '/analytics/production',
    };
    Object.entries(tileHrefs).forEach(([label, href]) => {
      expect(tile(label).tagName).toBe('A');
      expect(tile(label)).toHaveAttribute('href', href);
    });

    const lateTable = screen.getByText('Late and at-risk jobs').closest('.card') as HTMLElement;
    expect(within(lateTable).getByRole('link', { name: 'WO-3041' })).toHaveAttribute('href', '/work-orders/3041');
    expect(within(lateTable).getByRole('link', { name: 'WO-3050' })).toHaveAttribute('href', '/work-orders/3050');
    expect(within(lateTable).queryByText('WO-3060')).not.toBeInTheDocument();
    expect(within(lateTable).getByText('Blocker: material')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open the due dates board' })).toHaveAttribute(
      'href',
      '/due-dates?view=board&only=risk'
    );

    const machines = screen.getByRole('list', { name: 'Machines' });
    expect(within(machines).getByRole('link', { name: 'Laser cell 1' })).toHaveAttribute(
      'href',
      '/dispatch?view=machines&machine=1'
    );
    expect(within(machines).getByRole('link', { name: 'Press brake 1' })).toHaveAttribute(
      'href',
      '/dispatch?view=machines&machine=2'
    );
    expect(within(machines).getByRole('link', { name: 'WO-3041' })).toHaveAttribute('href', '/work-orders/3041');
    expect(within(machines).getByText('Blocked')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open the dispatch board' })).toHaveAttribute(
      'href',
      '/dispatch?view=machines'
    );

    const outputHrefs: Record<string, string> = {
      'Operations done': '/analytics/production',
      'Pieces done': '/analytics/production',
      'WOs completed': '/work-orders?status=complete&cots=1',
      'On the clock': '/shop-floor',
      'Hours logged': '/labor-review',
      Receipts: '/receiving',
      'Scrap events': '/analytics/quality',
    };
    Object.entries(outputHrefs).forEach(([label, href]) =>
      expect(screen.getByText(label).closest('a')).toHaveAttribute('href', href)
    );
    expect(screen.getByRole('link', { name: 'Open production analytics' })).toHaveAttribute(
      'href',
      '/analytics/production'
    );

    expect(screen.getByRole('link', { name: /LASER-1 Laser cell 1: 81% loaded/ })).toHaveAttribute(
      'href',
      '/scheduling?work_center=1'
    );
    expect(screen.getByRole('link', { name: /LASER-1 .*Over capacity/ })).toHaveAttribute(
      'href',
      '/scheduling?work_center=1'
    );
    expect(screen.getByRole('link', { name: 'Open scheduling' })).toHaveAttribute('href', '/scheduling');
    expect(screen.getByRole('link', { name: /Shop Floor/ })).toHaveAttribute('href', '/shop-floor');
  });

  it('renders a link as plain text when the viewer cannot open its destination', async () => {
    // A manager whose overrides keep work orders (view only): no Quality, Analytics or Dispatch.
    mockUser = { id: 1, role: 'manager', is_superuser: false };
    setCustomPermissions({ manager: ['work_orders:view'] });
    await renderLoaded();
    expect(tile('Open NCRs').tagName).not.toBe('A');
    expect(tile('On-time delivery · 30 days').tagName).not.toBe('A');
    expect(tile('Operations done today').tagName).not.toBe('A');
    expect(tile('Overdue work orders')).toHaveAttribute('href', '/work-orders?scope=overdue&cots=1');
    // CARs belong to the Quality screen this viewer cannot open.
    expect(tile('Open NCRs')).not.toHaveTextContent('CAR');
    // A machine falls back to its Scheduling queue when Dispatch is out of reach.
    const machines = screen.getByRole('list', { name: 'Machines' });
    expect(within(machines).getByRole('link', { name: 'Laser cell 1' })).toHaveAttribute(
      'href',
      '/scheduling?work_center=1'
    );
    expect(screen.queryByRole('link', { name: 'Open the dispatch board' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open machine queues in scheduling' })).toHaveAttribute(
      'href',
      '/scheduling'
    );
    expect(screen.getByText('Receipts').closest('a')).toBeNull();
    expect(screen.queryByRole('link', { name: 'Open production analytics' })).not.toBeInTheDocument();
  });

  it('keeps a failed source inside its own section', async () => {
    mockedApi.getWorkOrderDueDates.mockRejectedValue(new Error('boom'));
    renderDashboard();
    await screen.findByText('Laser cell 1', { selector: 'a' });
    await waitFor(() => expect(screen.getAllByTestId('error-state')).toHaveLength(2));
    // The two sections reading due dates fail; nothing else does.
    expect(within(tile('Due next 7 days')).getByRole('button', { name: 'Retry' })).toBeInTheDocument();
    const late = screen.getByText('Late and at-risk jobs').closest('.card') as HTMLElement;
    expect(within(late).getByTestId('error-state')).toBeInTheDocument();
    expect(tile('Overdue work orders')).toHaveTextContent('Oldest WO-3041');
    expect(screen.getByText('Machine load · next 7 days')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /LASER-1 Laser cell 1/ })).toBeInTheDocument();
  });

  it('contains a failed wallboard to the sections that read it, and Retry refetches it', async () => {
    mockedApi.getWallboard.mockRejectedValueOnce(new Error('boom'));
    renderDashboard();
    await screen.findByText('Laser cell 1', { selector: 'a' });
    const output = screen.getByText("Today's output").closest('.card') as HTMLElement;
    await waitFor(() => expect(within(output).getByTestId('error-state')).toBeInTheDocument());
    // Sections that do not read the wallboard are untouched -- the Blocked / on hold tile
    // included: it counts work orders from the list, not the wallboard's blockers.
    expect(within(tile('Blocked / on hold')).queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
    expect(tile('Blocked / on hold')).toHaveTextContent('2 on hold · 1 blocked');
    expect(tile('Open NCRs')).toHaveTextContent('4');
    expect(tile('Machines down')).toHaveTextContent('All machines up');
    expect(screen.getByRole('link', { name: 'WO-3050' })).toBeInTheDocument();

    fireEvent.click(within(output).getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(screen.queryAllByTestId('error-state')).toHaveLength(0));
    expect(mockedApi.getWallboard).toHaveBeenCalledTimes(2);
    expect(within(output).getByText('Receipts')).toBeInTheDocument();
  });

  it('contains a failed held-or-blocked read to its own tile', async () => {
    mockedApi.browseWorkOrders.mockImplementation((params?: { scope?: string }) =>
      params?.scope === 'held_or_blocked' ? Promise.reject(new Error('boom')) : Promise.resolve(overdue)
    );
    await renderLoaded();
    await waitFor(() =>
      expect(within(tile('Blocked / on hold')).getByRole('button', { name: 'Retry' })).toBeInTheDocument()
    );
    expect(tile('Overdue work orders')).toHaveTextContent('Oldest WO-3041');
    expect(screen.getAllByTestId('error-state')).toHaveLength(1);
  });

  it('renders a server 403 as the role notice inside its own tile only', async () => {
    mockedApi.getQualitySummary.mockRejectedValue({ response: { status: 403, data: { detail: 'Forbidden' } } });
    await renderLoaded();
    await waitFor(() => expect(tile('Open NCRs')).toHaveTextContent('Not available for your role'));
    expect(within(tile('Open NCRs')).queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
    expect(screen.queryAllByTestId('error-state')).toHaveLength(0);
    expect(tile('Overdue work orders')).toHaveTextContent('3');
    expect(screen.getAllByText('Not available for your role')).toHaveLength(1);
  });

  it('says "Not available for your role" where the viewer is not offered a source', async () => {
    mockUser = { id: 1, role: 'viewer', is_superuser: false };
    await renderLoaded();
    expect(mockedApi.getKPIDashboard).not.toHaveBeenCalled();
    expect(tile('On-time delivery · 30 days')).toHaveTextContent('Not available for your role');
    // Only the KPI source is withheld from a viewer; every other section still loads.
    expect(screen.getAllByText('Not available for your role')).toHaveLength(1);
    expect(mockedApi.getWorkOrderDueDates).toHaveBeenCalled();
  });

  it('withholds every work-order source from a viewer without work_orders:view', async () => {
    mockUser = { id: 1, role: 'viewer', is_superuser: false };
    setCustomPermissions({ viewer: ['quality:view'] });
    renderDashboard();
    await screen.findByText('Late and at-risk jobs');
    await waitFor(() => expect(tile('Open NCRs')).toHaveTextContent('4'));
    [
      mockedApi.getWallboard,
      mockedApi.browseWorkOrders,
      mockedApi.getActiveDowntime,
      mockedApi.getWorkOrderDueDates,
      mockedApi.getKPIDashboard,
    ].forEach(fn => expect(fn).not.toHaveBeenCalled());
    ['Blocked / on hold', 'Machines down', 'Due next 7 days', 'On-time delivery · 30 days'].forEach(label =>
      expect(tile(label)).toHaveTextContent('Not available for your role')
    );
    const late = screen.getByText('Late and at-risk jobs').closest('.card') as HTMLElement;
    expect(within(late).getByText('Not available for your role')).toBeInTheDocument();
    expect(within(late).queryByRole('link', { name: 'Open the due dates board' })).not.toBeInTheDocument();
  });

  it('shows the page error with Retry when the shop heartbeat fails', async () => {
    mockedApi.getDashboardWithCache.mockRejectedValue(new Error('down'));
    renderDashboard();
    expect(await screen.findByText('Error loading dashboard')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });
});

describe('the api client', () => {
  it('no longer carries a dashboard-layout method', () => {
    const actual = jest.requireActual<{ default: Record<string, unknown> }>('../services/api').default;
    const methods = Object.keys(actual).concat(Object.getOwnPropertyNames(Object.getPrototypeOf(actual) ?? {}));
    expect(methods).toEqual(expect.arrayContaining(['getDashboardWithCache']));
    expect(methods.filter(name => /dashboardlayout|layout/i.test(name))).toEqual([]);
  });
});

describe('formatUpdatedAgo', () => {
  it('reads as seconds, then minutes, then hours', () => {
    expect(formatUpdatedAgo(0, 2_000)).toBe('just now');
    expect(formatUpdatedAgo(0, 12_000)).toBe('12s ago');
    expect(formatUpdatedAgo(0, 180_000)).toBe('3m ago');
    expect(formatUpdatedAgo(0, 7_200_000)).toBe('2h ago');
  });
});
