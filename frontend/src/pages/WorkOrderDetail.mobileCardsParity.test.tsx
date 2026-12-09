/**
 * WorkOrderDetail — the Operations card list offers EXACTLY what the table row offers,
 * across the states that gate an operation's actions.
 *
 * Every operation action on this page is server-gated, and the buttons mirror the
 * server's refusals (READY on a held work order, out of sequence, cancelled nest,
 * draft work order, role). The card list below `lg` must never drift from the table
 * in which actions it offers, when they are disabled, or what their hover text says
 * -- a card that offered a refused action, or hid an allowed one, is a correctness
 * defect, not a styling one.
 *
 * Each case renders the SAME fixture twice -- once with `matchMedia` answering
 * `false` (the desktop table) and once answering `true` for the below-desktop query
 * (the cards) -- and compares, per operation, every button (text, disabled, title,
 * aria-expanded, and the text its aria-describedby points at) plus the non-button
 * "Done" marker. Each case also asserts what the state is supposed to produce, so a
 * comparison of two empty sets can never pass for parity.
 *
 * The rest of the file covers what the parity matrix does not: the admin-only
 * started/completed attribution in the card, the role-gated absence of it, and the
 * page switching layouts live on a viewport change (rotation / resize).
 */

import React from 'react';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import api from '../services/api';
import WorkOrderDetail from './WorkOrderDetail';
import { ToastProvider } from '../components/ui/Toast';
import { BELOW_DESKTOP_QUERY } from '../hooks/useMediaQuery';
import { formatCentralDateTime, formatCompactCentralDateTime } from '../utils/centralTime';

jest.mock('../services/api', () => ({
  __esModule: true,
  default: {
    getWorkOrder: jest.fn(),
    getOperationDetails: jest.fn(),
    getMaterialRequirements: jest.fn(),
    getWorkOrderBlockers: jest.fn(),
    getActiveUsers: jest.fn(),
    getUsers: jest.fn(),
    getDocuments: jest.fn(),
    listComments: jest.fn().mockResolvedValue([]),
    getWatchState: jest.fn().mockResolvedValue({ watching: false, watcher_count: 0 }),
    getMaterialAllocations: jest.fn(),
    getWorkCenters: jest.fn(),
  },
}));

type MockUser = { id: number; role: string; is_superuser: boolean };
let mockUser: MockUser = { id: 1, role: 'admin', is_superuser: false };

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: mockUser,
    isAuthenticated: true,
    isLoading: false,
  }),
}));

jest.mock('../hooks/useWebSocket', () => ({
  useWebSocket: jest.fn(),
}));

jest.mock('../services/realtime', () => ({
  getAccessToken: () => 'test-token',
  buildWsUrl: () => 'ws://localhost/ws/test',
}));

jest.mock('../components/processSheets/OperationStepsPanel', () => ({
  __esModule: true,
  default: ({ operationId }: { operationId: number }) => <div data-testid={`steps-panel-${operationId}`} />,
}));

const mockedApi = api as jest.Mocked<typeof api>;

const HOLD_COMPLETE_TITLE = 'Resume the work order first — completing would start this operation';
const SEQUENCE_TITLE = /^Previous operations must be completed first/;

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const nest = (id: number, cnc: string) => ({
  id,
  nest_name: `nest-${cnc}`,
  cnc_number: cnc,
  cnc_file_name: `nest-${cnc}.pdf`,
  planned_runs: 12,
  completed_runs: 0,
  remaining_runs: 12,
  material: 'A36',
  thickness: '0.250',
  sheet_size: '60x144',
  has_document: false,
});

interface Op {
  id: number;
  sequence: number;
  name: string;
  status: string;
  [key: string]: unknown;
}

const op = (fields: Op) => ({
  work_order_id: 42,
  operation_number: String(fields.sequence),
  quantity_complete: 0,
  quantity_scrapped: 0,
  setup_time_hours: 0,
  run_time_hours: 1,
  ...fields,
});

const workOrder = (fields: Record<string, unknown>, operations: ReturnType<typeof op>[]) => ({
  id: 42,
  version: 1,
  work_order_number: 'WO-0042',
  part_id: 100,
  work_order_type: 'production',
  quantity_ordered: 10,
  quantity_complete: 0,
  quantity_scrapped: 0,
  status: 'in_progress',
  priority: 3,
  estimated_hours: 8,
  actual_hours: 0,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  sequential_operations: false,
  ...fields,
  operations,
});

/** Placed on hold at the floor; `hold_context` is what the row discloses. */
const HOLD_CONTEXT = {
  held_at: '2026-08-11T19:14:00Z',
  held_by_user_id: 9,
  held_by_name: 'Test Operator A',
  blocker: null,
  category: 'material_shortage',
  severity: 'medium',
  note: 'Waiting for next sheet',
};

interface Scenario {
  name: string;
  fixture: ReturnType<typeof workOrder>;
  /** What the state must produce for an admin, so parity is never two empty sets. */
  adminExpectations: () => void;
}

const SCENARIOS: Scenario[] = [
  {
    name: 'READY operations on a held work order',
    fixture: workOrder({ status: 'on_hold' }, [
      op({
        id: 1,
        sequence: 10,
        name: 'Laser Cut - 06247',
        status: 'ready',
        operation_group: 'LASER',
        laser_nest: nest(501, '06247'),
      }),
      op({ id: 2, sequence: 20, name: 'Deburr', status: 'ready' }),
      op({ id: 3, sequence: 30, name: 'Bend', status: 'in_progress', quantity_complete: 2 }),
    ]),
    adminExpectations: () => {
      expect(within(root(1)).getByRole('button', { name: /Hold nest/ })).toBeEnabled();
      const readyComplete = within(root(2)).getByRole('button', { name: /Complete/ });
      expect(readyComplete).toBeDisabled();
      expect(readyComplete).toHaveAttribute('title', HOLD_COMPLETE_TITLE);
      // Labor already running when the job was held must always be closable.
      const runningComplete = within(root(3)).getByRole('button', { name: /Complete/ });
      expect(runningComplete).toBeEnabled();
      expect(runningComplete).toHaveAttribute('title', 'Complete Operation');
    },
  },
  {
    name: 'out-of-sequence operations on a sequenced routing',
    fixture: workOrder({ sequential_operations: true }, [
      op({ id: 11, sequence: 10, name: 'Saw', status: 'in_progress', quantity_complete: 4 }),
      op({ id: 12, sequence: 20, name: 'Drill', status: 'ready' }),
      op({ id: 13, sequence: 30, name: 'Tap', status: 'pending' }),
    ]),
    adminExpectations: () => {
      expect(within(root(11)).getByRole('button', { name: /Complete/ })).toBeEnabled();
      for (const id of [12, 13]) {
        const complete = within(root(id)).getByRole('button', { name: /Complete/ });
        expect(complete).toBeDisabled();
        expect(complete.getAttribute('title')).toMatch(SEQUENCE_TITLE);
      }
    },
  },
  {
    name: 'a held operation and a cancelled nest',
    fixture: workOrder({}, [
      op({ id: 21, sequence: 10, name: 'Weld', status: 'on_hold', hold_context: HOLD_CONTEXT }),
      op({
        id: 22,
        sequence: 20,
        name: 'Laser Cut - 06300',
        status: 'on_hold',
        operation_group: 'LASER',
        cancelled_nest_id: 900,
        laser_nest: nest(502, '06300'),
      }),
    ]),
    adminExpectations: () => {
      expect(within(root(21)).getByRole('button', { name: /Clear hold/ })).toBeEnabled();
      expect(within(root(22)).getByRole('button', { name: /Restore nest/ })).toBeEnabled();
      // A cancelled nest is restored, never resumed, completed or held again.
      expect(within(root(22)).queryByRole('button', { name: /Clear hold/ })).not.toBeInTheDocument();
      expect(within(root(22)).queryByRole('button', { name: /Complete/ })).not.toBeInTheDocument();
      expect(within(root(22)).queryByRole('button', { name: /Hold nest/ })).not.toBeInTheDocument();
      expect(within(root(22)).getByText('Nest cancelled')).toBeInTheDocument();
    },
  },
  {
    name: 'a complete operation and a skipped one',
    fixture: workOrder({}, [
      op({ id: 31, sequence: 10, name: 'Cut', status: 'complete', quantity_complete: 10 }),
      op({ id: 32, sequence: 20, name: 'Paint', status: 'skipped', skip_reason: 'Customer waived finish' }),
      op({ id: 33, sequence: 30, name: 'Pack', status: 'ready' }),
    ]),
    adminExpectations: () => {
      expect(within(root(31)).getByText('Done')).toBeInTheDocument();
      expect(within(root(31)).getByRole('button', { name: /Correct count/ })).toBeEnabled();
      expect(within(root(31)).queryByRole('button', { name: /Complete/ })).not.toBeInTheDocument();
      // A skipped step never ran: no material to tie, nothing to complete.
      expect(within(root(32)).queryByRole('button', { name: /Material/ })).not.toBeInTheDocument();
      expect(within(root(32)).queryByRole('button', { name: /Complete/ })).not.toBeInTheDocument();
      expect(within(root(33)).getByRole('button', { name: /Material/ })).toBeInTheDocument();
    },
  },
  {
    name: 'a draft work order',
    fixture: workOrder({ status: 'draft' }, [
      op({
        id: 41,
        sequence: 10,
        name: 'Laser Cut - 06400',
        status: 'pending',
        operation_group: 'LASER',
        laser_nest: nest(503, '06400'),
      }),
      op({ id: 42, sequence: 20, name: 'Form', status: 'pending' }),
    ]),
    adminExpectations: () => {
      // Release first: nothing on a draft is completable or holdable.
      for (const id of [41, 42]) {
        expect(within(root(id)).queryByRole('button', { name: /Complete/ })).not.toBeInTheDocument();
        expect(within(root(id)).getByRole('button', { name: /Steps/ })).toBeInTheDocument();
        expect(within(root(id)).getByRole('button', { name: /Material/ })).toBeInTheDocument();
      }
      expect(within(root(41)).queryByRole('button', { name: /Hold nest/ })).not.toBeInTheDocument();
    },
  },
];

// ---------------------------------------------------------------------------
// Harness
// ---------------------------------------------------------------------------

const originalMatchMedia = window.matchMedia;

/** A matchMedia whose below-desktop answer is controllable and fires 'change' like a browser. */
function installViewport(compact: boolean) {
  let below = compact;
  const listeners = new Set<() => void>();
  window.matchMedia = (query: string) =>
    ({
      get matches() {
        return query === BELOW_DESKTOP_QUERY ? below : false;
      },
      media: query,
      onchange: null,
      addListener: () => undefined,
      removeListener: () => undefined,
      addEventListener: (_type: string, listener: EventListenerOrEventListenerObject) => {
        if (query === BELOW_DESKTOP_QUERY && typeof listener === 'function') listeners.add(listener as () => void);
      },
      removeEventListener: (_type: string, listener: EventListenerOrEventListenerObject) => {
        if (typeof listener === 'function') listeners.delete(listener as () => void);
      },
      dispatchEvent: () => true,
    }) as MediaQueryList;
  return {
    resize(nextCompact: boolean) {
      below = nextCompact;
      Array.from(listeners).forEach(listener => listener());
    },
  };
}

function renderDetail() {
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/work-orders/42']}>
        <Routes>
          <Route path="/work-orders/:id" element={<WorkOrderDetail />} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>
  );
}

const root = (id: number) => {
  const el = document.getElementById(`operation-${id}`);
  if (!el) throw new Error(`operation-${id} not rendered`);
  return el;
};

const waitForOperations = (ids: number[]) =>
  waitFor(() => {
    for (const id of ids) root(id);
  });

/**
 * Everything a user can tell apart about an operation's actions: each button's text,
 * disabled state, hover title, expanded state and the text it is described by (the
 * described element must live in the same operation), plus the non-button "Done".
 */
function actionSignature(id: number): string[] {
  const operation = root(id);
  const buttons = within(operation)
    .queryAllByRole('button')
    .map(button => {
      const describedBy = button.getAttribute('aria-describedby');
      const described = describedBy ? document.getElementById(describedBy) : null;
      if (describedBy) expect(operation).toContainElement(described);
      return [
        `button:${button.textContent?.trim()}`,
        `disabled=${(button as HTMLButtonElement).disabled}`,
        `title=${button.getAttribute('title') ?? ''}`,
        `expanded=${button.getAttribute('aria-expanded') ?? ''}`,
        `describedBy=${described?.textContent?.trim() ?? ''}`,
      ].join('|');
    });
  const done = within(operation)
    .queryAllByText('Done', { exact: true })
    .map(() => 'marker:Done');
  return [...buttons, ...done].sort();
}

async function signaturesFor(fixture: Scenario['fixture'], compact: boolean) {
  mockedApi.getWorkOrder.mockResolvedValue(fixture);
  installViewport(compact);
  const view = renderDetail();
  const ids = fixture.operations.map(operation => operation.id);
  await waitForOperations(ids);
  // Right layout, so the comparison is genuinely table-vs-card.
  expect(root(ids[0]).tagName).toBe(compact ? 'LI' : 'TR');
  const signatures = Object.fromEntries(ids.map(id => [id, actionSignature(id)]));
  return { signatures, unmount: view.unmount };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: 1, role: 'admin', is_superuser: false };
  window.matchMedia = originalMatchMedia;
  mockedApi.getOperationDetails.mockResolvedValue({ all_operations: [] });
  mockedApi.getMaterialRequirements.mockResolvedValue(null);
  mockedApi.getWorkOrderBlockers.mockResolvedValue([]);
  mockedApi.getActiveUsers.mockResolvedValue([]);
  mockedApi.getUsers.mockResolvedValue([]);
  mockedApi.getDocuments.mockResolvedValue([]);
  mockedApi.getMaterialAllocations.mockResolvedValue([]);
  mockedApi.getWorkCenters.mockResolvedValue([]);
});

afterAll(() => {
  window.matchMedia = originalMatchMedia;
});

// ---------------------------------------------------------------------------
// Parity matrix
// ---------------------------------------------------------------------------

describe('Operations card list — action parity with the table', () => {
  const roles: Array<[string, MockUser]> = [
    ['admin', { id: 1, role: 'admin', is_superuser: false }],
    ['supervisor', { id: 2, role: 'supervisor', is_superuser: false }],
    // QUALITY may complete an operation but may not tie material or correct counts.
    ['quality', { id: 3, role: 'quality', is_superuser: false }],
    // OPERATOR completes from the floor, never from this page.
    ['operator', { id: 4, role: 'operator', is_superuser: false }],
  ];

  const cases = SCENARIOS.flatMap(scenario =>
    roles.map(([roleName, user]) => [scenario.name, roleName, scenario, user] as const)
  );

  it.each(cases)('%s, as %s: the card offers the same actions as the row', async (_name, roleName, scenario, user) => {
    mockUser = user;
    const desktop = await signaturesFor(scenario.fixture, false);
    if (roleName === 'admin') scenario.adminExpectations();
    desktop.unmount();

    const compact = await signaturesFor(scenario.fixture, true);
    if (roleName === 'admin') scenario.adminExpectations();
    for (const operation of scenario.fixture.operations) {
      expect({ id: operation.id, actions: compact.signatures[operation.id] }).toEqual({
        id: operation.id,
        actions: desktop.signatures[operation.id],
      });
    }
  });

  it('withholds the role-gated actions from a role without work_orders:edit, in both layouts', async () => {
    mockUser = { id: 3, role: 'quality', is_superuser: false };
    const fixture = SCENARIOS[3].fixture; // complete + skipped + ready
    for (const compact of [false, true]) {
      const { unmount } = await signaturesFor(fixture, compact);
      for (const id of [31, 32, 33]) {
        expect(within(root(id)).queryByRole('button', { name: /Material/ })).not.toBeInTheDocument();
        expect(within(root(id)).queryByRole('button', { name: /Correct count/ })).not.toBeInTheDocument();
      }
      // ...while what QUALITY is allowed stays offered.
      expect(within(root(33)).getByRole('button', { name: /Complete/ })).toBeEnabled();
      expect(within(root(31)).getByText('Done')).toBeInTheDocument();
      unmount();
    }
  });

  it('offers an operator no Complete, Material or Correct count in either layout', async () => {
    mockUser = { id: 4, role: 'operator', is_superuser: false };
    const fixture = SCENARIOS[3].fixture;
    for (const compact of [false, true]) {
      const { unmount } = await signaturesFor(fixture, compact);
      expect(within(root(33)).queryByRole('button', { name: /Complete/ })).not.toBeInTheDocument();
      expect(within(root(33)).queryByRole('button', { name: /Material/ })).not.toBeInTheDocument();
      expect(within(root(31)).queryByRole('button', { name: /Correct count/ })).not.toBeInTheDocument();
      expect(within(root(33)).getByRole('button', { name: /Steps/ })).toBeInTheDocument();
      unmount();
    }
  });
});

// ---------------------------------------------------------------------------
// Admin attribution
// ---------------------------------------------------------------------------

describe('Operations card list — started / completed attribution', () => {
  const STARTED_AT = '2026-08-11T19:14:00Z';
  const ENDED_AT = '2026-08-12T15:30:00Z';
  const fixture = workOrder({}, [
    op({
      id: 51,
      sequence: 10,
      name: 'Shear',
      status: 'complete',
      quantity_complete: 10,
      started_by: 7,
      actual_start: STARTED_AT,
      completed_by: 8,
      actual_end: ENDED_AT,
    }),
    op({ id: 52, sequence: 20, name: 'Roll', status: 'in_progress', quantity_complete: 1, actual_start: STARTED_AT }),
    op({ id: 53, sequence: 30, name: 'Crate', status: 'pending' }),
  ]);
  const at = (value: string) => formatCentralDateTime(value, { timeZoneName: 'short' });

  beforeEach(() => {
    mockedApi.getWorkOrder.mockResolvedValue(fixture);
    mockedApi.getUsers.mockResolvedValue([
      { id: 7, first_name: 'Test', last_name: 'Operator A', email: 'a@example.test' },
      { id: 8, first_name: 'Test', last_name: 'Operator B', email: 'b@example.test' },
    ]);
  });

  it('shows who started and completed it, and when, to the admin view', async () => {
    installViewport(true);
    renderDetail();
    await waitFor(() => expect(root(51)).toHaveTextContent('Started: Test Operator A'));
    expect(root(51)).toHaveTextContent(`Started: Test Operator A · ${at(STARTED_AT)}`);
    expect(root(51)).toHaveTextContent(`Completed: Test Operator B · ${at(ENDED_AT)}`);
    // Time known, actor not: the time alone, no dangling separator.
    expect(root(52)).toHaveTextContent(`Started: ${at(STARTED_AT)}`);
    expect(root(52)).not.toHaveTextContent('Started: · ');
    expect(root(52)).toHaveTextContent('Completed: -');
    // Neither known: the table's bare "-".
    expect(root(53)).toHaveTextContent('Started: -');
    expect(root(53)).toHaveTextContent('Completed: -');
  });

  it('shows the same names and times the admin table columns show', async () => {
    installViewport(false);
    const desktop = renderDetail();
    await waitFor(() => expect(root(51)).toHaveTextContent('Test Operator A'));
    // The compact table stacks who over a short one-line time; the full Central
    // date-time (the value the card prints) rides that line's tooltip.
    const row = within(root(51));
    expect(row.getByText('Test Operator A')).toBeInTheDocument();
    expect(row.getByText('Test Operator B')).toBeInTheDocument();
    expect(row.getByTitle(at(STARTED_AT))).toHaveTextContent(formatCompactCentralDateTime(STARTED_AT));
    expect(row.getByTitle(at(ENDED_AT))).toHaveTextContent(formatCompactCentralDateTime(ENDED_AT));
    desktop.unmount();

    installViewport(true);
    renderDetail();
    await waitFor(() => expect(root(51)).toHaveTextContent('Test Operator A'));
    for (const value of ['Test Operator A', at(STARTED_AT), 'Test Operator B', at(ENDED_AT)]) {
      expect(root(51)).toHaveTextContent(value);
    }
  });

  it('withholds the attribution from a non-admin, as the table withholds its columns', async () => {
    mockUser = { id: 2, role: 'supervisor', is_superuser: false };
    installViewport(true);
    renderDetail();
    await waitForOperations([51, 52, 53]);
    for (const id of [51, 52, 53]) {
      expect(root(id)).not.toHaveTextContent('Started:');
      expect(root(id)).not.toHaveTextContent('Completed:');
    }
    expect(mockedApi.getUsers).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// Live layout switch
// ---------------------------------------------------------------------------

describe('Operations section — follows the viewport live', () => {
  it('swaps the table for the cards (and back) when the viewport crosses the breakpoint', async () => {
    const fixture = SCENARIOS[3].fixture;
    mockedApi.getWorkOrder.mockResolvedValue(fixture);
    const viewport = installViewport(false);
    renderDetail();
    await waitForOperations([31, 32, 33]);
    expect(root(31).tagName).toBe('TR');

    act(() => viewport.resize(true)); // rotate an iPad to portrait
    expect(root(31).tagName).toBe('LI');
    expect(screen.getByRole('list', { name: 'Operations' })).toBeInTheDocument();
    expect(document.querySelectorAll('#operation-31')).toHaveLength(1);

    act(() => viewport.resize(false)); // and back to landscape
    expect(root(31).tagName).toBe('TR');
    expect(screen.queryByRole('list', { name: 'Operations' })).not.toBeInTheDocument();
  });
});
