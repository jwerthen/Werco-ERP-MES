/**
 * WorkOrderDetail — the Operations section below the `lg` breakpoint.
 *
 * Below 1024px (phones, iPad portrait) the Operations table cannot fit, so the
 * section renders one card per operation instead. What these tests pin:
 *
 * 1. **One layout or the other, never both.** jsdom ignores CSS, so rendering both
 *    behind `hidden lg:block` would duplicate every control and every
 *    `operation-<id>` anchor. The stubbed `matchMedia` (`matches: false`) is the
 *    desktop table, which is what keeps every other WorkOrderDetail suite on it.
 * 2. **The card carries the SAME actions as the table row.** The actions are
 *    server-gated and mirror the server's refusals, so a layout that offered a
 *    different set would be a correctness defect, not a styling one. Asserted by
 *    rendering the same fixture both ways and comparing every operation's buttons
 *    (name, disabled, title).
 * 3. **A laser nest card is compact.** No server-built description (it repeats the
 *    CNC file, planned runs and sheet); a sheet spec line and a small CNC# chip
 *    instead, with the runs carried by the progress row. The chip is the nest's
 *    PDF button when a PDF is attached, and the CNC file name is shown nowhere on
 *    the page (owner decision).
 */

import React from 'react';
import { render, screen, fireEvent, within } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import api from '../services/api';
import WorkOrderDetail from './WorkOrderDetail';
import { ToastProvider } from '../components/ui/Toast';
import { BELOW_DESKTOP_QUERY } from '../hooks/useMediaQuery';
import { laserNestSpecLine } from '../components/workorders/LaserNestSummary';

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

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, role: 'admin', is_superuser: false },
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

// The steps panel fetches its own view; only WHERE it mounts matters here.
jest.mock('../components/processSheets/OperationStepsPanel', () => ({
  __esModule: true,
  default: ({ operationId }: { operationId: number }) => <div data-testid={`steps-panel-${operationId}`} />,
}));

const mockedApi = api as jest.Mocked<typeof api>;

const NEST_DESCRIPTION = 'CNC: nest-p003.pdf | Planned runs: 12 | Material: A36 | Thickness: 0.25 | Sheet: 120 x 60';

const NEST_OP = {
  id: 81,
  work_order_id: 42,
  sequence: 10,
  operation_number: 'Nest 1',
  operation_group: 'LASER',
  name: 'Laser Cut - 06247',
  description: NEST_DESCRIPTION,
  status: 'in_progress',
  quantity_complete: 3,
  quantity_scrapped: 0,
  quantity_unaccounted: 0,
  setup_time_hours: 0.5,
  run_time_hours: 1.25,
  laser_nest: {
    id: 501,
    nest_name: 'nest-p003',
    cnc_number: '06247',
    cnc_file_name: 'nest-p003.pdf',
    planned_runs: 12,
    completed_runs: 3,
    remaining_runs: 9,
    material: 'A36',
    thickness: '0.25',
    sheet_size: '120 x 60',
    has_document: true,
  },
};

const DEBURR_OP = {
  id: 82,
  work_order_id: 42,
  sequence: 20,
  operation_number: '20',
  operation_group: 'BEND',
  name: 'Deburr',
  description: 'Deburr all edges and break every sharp corner before bending',
  status: 'in_progress',
  quantity_complete: 8,
  quantity_scrapped: 0,
  quantity_unaccounted: 2,
  component_quantity: 10,
  component_part_number: 'TP-100',
  component_part_name: 'Test Bracket',
  setup_time_hours: 0.25,
  run_time_hours: 0.5,
};

const HELD_OP = {
  id: 83,
  work_order_id: 42,
  sequence: 30,
  operation_number: '30',
  name: 'Weld',
  status: 'on_hold',
  quantity_complete: 0,
  hold_context: {
    held_at: '2026-08-11T19:14:00Z',
    held_by_user_id: 9,
    held_by_name: 'Test Operator A',
    blocker: null,
    category: 'material_shortage',
    severity: 'medium',
    note: 'Waiting for next sheet',
  },
};

const SKIPPED_OP = {
  id: 84,
  work_order_id: 42,
  sequence: 40,
  operation_number: '40',
  name: 'Paint',
  status: 'skipped',
  quantity_complete: 0,
  skip_reason: 'Customer waived finish',
  skipped_by_name: 'Test Operator B',
  skipped_at: '2026-08-12T15:00:00Z',
};

const INSPECT_OP = {
  id: 85,
  work_order_id: 42,
  sequence: 50,
  operation_number: '50',
  name: 'Final Inspect',
  status: 'complete',
  quantity_complete: 10,
  requires_inspection: true,
  inspection_complete: false,
};

const OPERATIONS = [NEST_OP, DEBURR_OP, HELD_OP, SKIPPED_OP, INSPECT_OP];

const workOrderFixture = {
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
  operations: OPERATIONS,
};

const originalMatchMedia = window.matchMedia;

/** Answer `matches: true` for the below-desktop query only, as a phone or iPad would. */
function emulateCompactViewport() {
  window.matchMedia = (query: string) =>
    ({
      matches: query === BELOW_DESKTOP_QUERY,
      media: query,
      onchange: null,
      addListener: () => undefined,
      removeListener: () => undefined,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      dispatchEvent: () => true,
    }) as MediaQueryList;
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

const operationRoot = (id: number) => {
  const el = document.getElementById(`operation-${id}`);
  if (!el) throw new Error(`operation-${id} not rendered`);
  return el;
};

/** Every button an operation offers, by what a user can tell apart about it. */
const operationButtons = (id: number) =>
  within(operationRoot(id))
    .queryAllByRole('button')
    .map(button => `${button.textContent?.trim()}|${(button as HTMLButtonElement).disabled}|${button.title}`)
    .sort();

beforeEach(() => {
  jest.clearAllMocks();
  window.matchMedia = originalMatchMedia;
  mockedApi.getWorkOrder.mockResolvedValue(workOrderFixture);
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

describe('WorkOrderDetail operations — layout switch', () => {
  it('renders the table, and no card list, at desktop width', async () => {
    renderDetail();
    await screen.findByText('Deburr');
    expect(operationRoot(82).tagName).toBe('TR');
    expect(screen.queryByRole('list', { name: 'Operations' })).not.toBeInTheDocument();
  });

  it('renders one card per operation, and no table, below desktop width', async () => {
    emulateCompactViewport();
    renderDetail();
    await screen.findByText('Deburr');
    const list = screen.getByRole('list', { name: 'Operations' });
    const cards = within(list).getAllByRole('listitem');
    expect(cards).toHaveLength(OPERATIONS.length);
    // Deep links (#operation-<id>) still land, on exactly one element.
    for (const op of OPERATIONS) {
      expect(operationRoot(op.id).tagName).toBe('LI');
      expect(document.querySelectorAll(`#operation-${op.id}`)).toHaveLength(1);
    }
    expect(within(operationRoot(82)).getByRole('heading', { name: 'Deburr' })).toBeInTheDocument();
    expect(screen.getByRole('listitem', { name: 'Deburr' })).toBe(operationRoot(82));
    expect(document.querySelector('#operation-82')?.closest('table')).toBeNull();
  });
});

describe('WorkOrderDetail operations — the card offers what the row offers', () => {
  it('renders the same action buttons, disabled states and titles in both layouts', async () => {
    const desktop = renderDetail();
    await screen.findByText('Deburr');
    const tableButtons = Object.fromEntries(OPERATIONS.map(op => [op.id, operationButtons(op.id)]));
    desktop.unmount();

    emulateCompactViewport();
    renderDetail();
    await screen.findByText('Deburr');
    for (const op of OPERATIONS) {
      expect(operationButtons(op.id)).toEqual(tableButtons[op.id]);
    }
    // The fixture exercises the gated actions, so the comparison is not vacuous.
    expect(tableButtons[81].join()).toMatch(/Hold nest/);
    expect(tableButtons[82].join()).toMatch(/Complete/);
    expect(tableButtons[82].join()).toMatch(/Correct count/);
    expect(tableButtons[83].join()).toMatch(/Clear hold/);
    expect(tableButtons[85].join()).toMatch(/Sign off/i);
  });

  it('keeps the unaccounted chip and the Complete button wired together', async () => {
    emulateCompactViewport();
    renderDetail();
    await screen.findByText('Deburr');
    const card = operationRoot(82);
    expect(within(card).getByTestId('op-unaccounted-82')).toHaveTextContent('2 unaccounted');
    expect(within(card).getByTitle('Complete Operation')).toHaveAccessibleDescription('2 unaccounted');
  });

  it('shows the hold reason and the skip reason on the card', async () => {
    emulateCompactViewport();
    renderDetail();
    await screen.findByText('Deburr');
    expect(within(operationRoot(83)).getByText('Waiting for next sheet')).toBeInTheDocument();
    expect(within(operationRoot(84)).getByTestId('op-skipped-84')).toHaveTextContent('Customer waived finish');
  });

  it('wraps a long unbroken hold note inside the card instead of letting it overflow', async () => {
    // A pasted reference with no break opportunity. The table scrolls sideways; the
    // card list cannot (html/body clip overflow-x), so the notice wrapper must allow a
    // break anywhere. jsdom cannot measure layout, so the wrapping rule is pinned by class.
    const longNote = `DWG-104455-REV-C/NCR-2026-00042/${'X'.repeat(120)}`;
    mockedApi.getWorkOrder.mockResolvedValue({
      ...workOrderFixture,
      operations: OPERATIONS.map(op =>
        op.id === HELD_OP.id ? { ...HELD_OP, hold_context: { ...HELD_OP.hold_context, note: longNote } } : op
      ),
    });
    emulateCompactViewport();
    renderDetail();
    await screen.findByText('Deburr');
    const note = within(operationRoot(83)).getByText(longNote);
    const wrapper = note.closest('[data-testid="op-card-notices-83"]');
    expect(wrapper).not.toBeNull();
    expect(wrapper).toHaveClass('min-w-0', '[overflow-wrap:anywhere]');
    // The skip notice goes through the same wrapper.
    expect(
      within(operationRoot(84)).getByTestId('op-skipped-84').closest('[data-testid="op-card-notices-84"]')
    ).toHaveClass('[overflow-wrap:anywhere]');
  });

  it('gives card actions a 44px touch target and leaves the table buttons unchanged', async () => {
    const desktop = renderDetail();
    await screen.findByText('Deburr');
    const tableRow = operationRoot(82);
    for (const title of ['Process steps evidence', 'Complete Operation']) {
      expect(within(tableRow).getByTitle(title)).not.toHaveClass('min-h-[44px]');
    }
    // The desktop table never carries the card-only notice wrapper either.
    expect(document.querySelector('[data-testid^="op-card-notices-"]')).toBeNull();
    desktop.unmount();

    emulateCompactViewport();
    renderDetail();
    await screen.findByText('Deburr');
    const card = operationRoot(82);
    for (const title of ['Process steps evidence', 'Complete Operation']) {
      expect(within(card).getByTitle(title)).toHaveClass('min-h-[44px]');
    }
  });

  it('opens the process-steps panel inside the card it belongs to', async () => {
    emulateCompactViewport();
    renderDetail();
    await screen.findByText('Deburr');
    const card = operationRoot(82);
    const steps = within(card).getByTitle('Process steps evidence');
    expect(steps).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(steps);
    expect(steps).toHaveAttribute('aria-expanded', 'true');
    expect(within(card).getByTestId('steps-panel-82')).toBeInTheDocument();
  });
});

describe('WorkOrderDetail operations — card content', () => {
  it('shows a laser nest as a spec line and a compact CNC# chip, not the server description', async () => {
    emulateCompactViewport();
    renderDetail();
    await screen.findByText('Deburr');
    const card = operationRoot(81);
    expect(within(card).getByTestId('laser-nest-spec').textContent).toBe('A36 · 0.25 · 120 x 60');
    const chip = within(card).getByRole('button', { name: 'View PDF for CNC# 06247' });
    expect(chip).toHaveAttribute('title', 'View nest PDF');
    expect(chip).toHaveTextContent('CNC# 06247');
    // The runs live in the progress row, never in the chip.
    expect(chip).not.toHaveTextContent('3/12');
    expect(card).toHaveTextContent('3/12 runs');
    // Nothing that repeats the CNC file or the planned runs.
    expect(card).not.toHaveTextContent(NEST_DESCRIPTION);
    expect(card).not.toHaveTextContent('nest-p003.pdf');
    expect(card).not.toHaveTextContent('Planned runs');
    expect(within(card).getByText('Nest 1')).toBeInTheDocument();
    // Nor anywhere else on the page, the Laser Nest Package card included.
    expect(document.body.innerHTML).not.toContain('nest-p003.pdf');
    expect(within(card).getByText('LASER')).toBeInTheDocument();
  });

  it('clamps a non-nest description and shows the part line and progress', async () => {
    emulateCompactViewport();
    renderDetail();
    await screen.findByText('Deburr');
    const card = operationRoot(82);
    expect(within(card).getByText(DEBURR_OP.description)).toHaveClass('line-clamp-2');
    expect(within(card).getByText('TP-100')).toBeInTheDocument();
    expect(within(card).getByText('Test Bracket')).toBeInTheDocument();
    expect(card).toHaveTextContent('8/10');
    expect(card).not.toHaveTextContent('8/10 runs');
    expect(within(card).getByText('Op 20')).toBeInTheDocument();
    // Admin view: estimated hours plus who started / completed it.
    expect(card).toHaveTextContent('Est. 0.75 h');
    expect(card).toHaveTextContent('Started: -');
  });
});

describe('WorkOrderDetail operations — desktop table content', () => {
  it('shows a laser nest row as the same spec line and compact CNC# chip as the card', async () => {
    renderDetail();
    await screen.findByText('Deburr');
    const row = operationRoot(81);
    expect(row.tagName).toBe('TR');
    expect(within(row).getByTestId('laser-nest-spec').textContent).toBe('A36 · 0.25 · 120 x 60');
    const chip = within(row).getByRole('button', { name: 'View PDF for CNC# 06247' });
    expect(chip).toHaveAttribute('title', 'View nest PDF');
    expect(chip).toHaveAttribute('aria-haspopup', 'dialog');
    expect(within(row).queryByRole('link')).not.toBeInTheDocument();
    // The runs live in the Qty column, never in the chip.
    expect(chip).not.toHaveTextContent('3/12');
    expect(row).toHaveTextContent('3/12 runs');
    // Nothing that repeats the CNC file, the planned runs or the sheet a second time
    // (the Laser Nest Package card below carries the full detail).
    expect(row).not.toHaveTextContent(NEST_DESCRIPTION);
    expect(row).not.toHaveTextContent('nest-p003.pdf');
    expect(row).not.toHaveTextContent('Planned runs');
    expect(row).not.toHaveTextContent('File:');
    expect(row).not.toHaveTextContent('Runs:');
    expect(row).not.toHaveTextContent('Sheet:');
    // The nest detail itself is still on the page, once, in the package card --
    // which names no CNC file either: the file name appears nowhere on the page.
    const packageEntry = document.getElementById('nest-501');
    expect(packageEntry).not.toBeNull();
    expect(packageEntry).not.toHaveTextContent('File:');
    expect(packageEntry).not.toHaveTextContent('nest-p003.pdf');
    expect(document.body.innerHTML).not.toContain('nest-p003.pdf');
  });

  it('renders the nest summary with the same markup in the table and on the card', async () => {
    const desktop = renderDetail();
    await screen.findByText('Deburr');
    const tableChip = within(operationRoot(81)).getByRole('button', { name: 'View PDF for CNC# 06247' });
    const tableSummary = tableChip.parentElement!.innerHTML;
    desktop.unmount();

    emulateCompactViewport();
    renderDetail();
    await screen.findByText('Deburr');
    const cardChip = within(operationRoot(81)).getByRole('button', { name: 'View PDF for CNC# 06247' });
    expect(cardChip.parentElement!.innerHTML).toBe(tableSummary);
  });

  it('keeps the nest runs in the Qty column, and only on the nest row', async () => {
    renderDetail();
    await screen.findByText('Deburr');
    const nestRow = operationRoot(81) as HTMLTableRowElement;
    const deburrRow = operationRoot(82) as HTMLTableRowElement;
    const headers = Array.from(nestRow.closest('table')!.querySelectorAll('thead th')).map(th =>
      th.textContent?.trim()
    );
    const qtyIndex = headers.indexOf('Qty');
    const operationIndex = headers.indexOf('Operation');
    expect(qtyIndex).toBeGreaterThan(-1);
    expect(operationIndex).toBeGreaterThan(-1);
    const nestQty = nestRow.cells[qtyIndex];
    expect(nestQty).toHaveTextContent('3/12');
    expect(within(nestQty).getByText('runs')).toBeInTheDocument();
    // The Operation cell carries no second copy of the runs.
    const nestOperationCell = nestRow.cells[operationIndex];
    expect(nestOperationCell).not.toHaveTextContent('3/12');
    expect(nestOperationCell).not.toHaveTextContent(/runs/i);
    expect(deburrRow.cells[qtyIndex]).not.toHaveTextContent('runs');
  });

  it('falls back to the nest name in the table chip when the nest has no CNC#', async () => {
    mockedApi.getWorkOrder.mockResolvedValue({
      ...workOrderFixture,
      operations: [
        { ...NEST_OP, laser_nest: { ...NEST_OP.laser_nest, cnc_number: null, has_document: false } },
        DEBURR_OP,
      ],
    });
    renderDetail();
    await screen.findByText('Deburr');
    const row = operationRoot(81);
    const chip = within(row).getByRole('link', { name: 'nest-p003' });
    expect(chip).toHaveAttribute('href', '#nest-501');
    expect(chip).toHaveAttribute('title', 'View nest detail in Laser Nest Package');
    expect(row).not.toHaveTextContent('CNC#');
    expect(row).not.toHaveTextContent('nest-p003.pdf');
    // Without a PDF the chip is the quiet cross-link: no file icon, no PDF button.
    expect(chip.querySelector('svg')).toBeNull();
    expect(within(row).queryByRole('button', { name: /View PDF/ })).not.toBeInTheDocument();
    expect(row).not.toHaveTextContent(NEST_DESCRIPTION);
  });

  it('skips a missing descriptor in the table spec line', async () => {
    mockedApi.getWorkOrder.mockResolvedValue({
      ...workOrderFixture,
      operations: [{ ...NEST_OP, laser_nest: { ...NEST_OP.laser_nest, thickness: null } }, DEBURR_OP],
    });
    renderDetail();
    await screen.findByText('Deburr');
    const row = operationRoot(81);
    expect(within(row).getByTestId('laser-nest-spec').textContent).toBe('A36 · 120 x 60');
    expect(row).not.toHaveTextContent('•');
  });

  it('shows the same chip text and spec line on the card and in the table for one nest', async () => {
    const summaryOf = (root: HTMLElement) => {
      const chip = within(root).getByRole('button', { name: 'View PDF for CNC# 06247' });
      return {
        chip: chip.textContent,
        title: chip.getAttribute('title'),
        spec: within(root).getByTestId('laser-nest-spec').textContent,
      };
    };
    const desktop = renderDetail();
    await screen.findByText('Deburr');
    expect(operationRoot(81).tagName).toBe('TR');
    const table = summaryOf(operationRoot(81));
    desktop.unmount();

    emulateCompactViewport();
    renderDetail();
    await screen.findByText('Deburr');
    expect(operationRoot(81).tagName).toBe('LI');
    expect(summaryOf(operationRoot(81))).toEqual(table);
    expect(table).toEqual({
      chip: 'CNC# 06247',
      title: 'View nest PDF',
      spec: 'A36 · 0.25 · 120 x 60',
    });
    expect(table.spec).toBe(laserNestSpecLine(NEST_OP.laser_nest));
  });

  it("keeps a non-nest row's description, unclamped", async () => {
    renderDetail();
    await screen.findByText('Deburr');
    const row = operationRoot(82);
    const description = within(row).getByText(DEBURR_OP.description);
    expect(description).not.toHaveClass('line-clamp-2');
    expect(within(row).queryByTitle('View nest detail in Laser Nest Package')).not.toBeInTheDocument();
    expect(within(row).queryByTitle('View nest PDF')).not.toBeInTheDocument();
    expect(row).not.toHaveTextContent('CNC#');
  });
});

describe('laserNestSpecLine', () => {
  it('joins the descriptors verbatim and skips missing ones', () => {
    expect(laserNestSpecLine({ material: 'A36', thickness: '0.250', sheet_size: '144 x 60' })).toBe(
      'A36 · 0.250 · 144 x 60'
    );
    expect(laserNestSpecLine({ material: '304 SS', thickness: null, sheet_size: '60x120' })).toBe('304 SS · 60x120');
    expect(laserNestSpecLine({ material: null, thickness: undefined, sheet_size: '' })).toBe('');
  });
});
