/**
 * WorkOrderDetail — laser nest replacement (migration 138).
 *
 *  1. The Laser Nest Package card offers "Replace nest" to the nest-manager roles,
 *     never on a complete nest, and never to an operator.
 *  2. A replaced nest carries a "Rev B" chip (card and operation row); an unrevised
 *     nest carries none. The chip opens the nest's change history.
 *  3. A replace whose response lists matching templates re-reads the work order and
 *     then offers "update them too?", which applies the revision by id.
 *
 * Harness mirrors WorkOrderDetail.nestDispatch.test.tsx.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import api from '../services/api';
import WorkOrderDetail from './WorkOrderDetail';
import { ToastProvider } from '../components/ui/Toast';
import type { LaserNestReplaceResult, LaserNestRevision } from '../types';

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
    extractLaserNestFromPdf: jest.fn(),
    replaceLaserNest: jest.fn(),
    replaceWorkOrderTemplateNest: jest.fn(),
    getLaserNestRevisions: jest.fn(),
    getLaserNestParts: jest.fn().mockResolvedValue([]),
  },
}));

let mockUser: { id: number; role: string; is_superuser: boolean } = { id: 1, role: 'manager', is_superuser: false };

jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: mockUser, isAuthenticated: true, isLoading: false }),
}));

jest.mock('../hooks/useWebSocket', () => ({ useWebSocket: jest.fn() }));

jest.mock('../services/realtime', () => ({
  getAccessToken: () => 'test-token',
  buildWsUrl: () => 'ws://localhost/ws/test',
}));

const mockedApi = api as jest.Mocked<typeof api>;

const nestOp = (id: number, nestId: number, cnc: string, overrides: Record<string, unknown> = {}) => ({
  id,
  version: 1,
  work_order_id: 42,
  work_center_id: 5,
  work_center_name: 'Fiber Laser',
  sequence: id,
  operation_number: String(id),
  name: `Laser: ${cnc}`,
  status: 'ready',
  quantity_complete: 0,
  quantity_scrapped: 0,
  estimated_hours: 1,
  ...overrides,
  laser_nest: {
    id: nestId,
    nest_name: `Sheet ${cnc}`,
    cnc_number: cnc,
    planned_runs: 10,
    completed_runs: 0,
    remaining_runs: 10,
    material: 'A36',
    thickness: '0.250',
    sheet_size: '60 x 120',
    has_document: true,
    document_id: 11,
    document_file_name: `nest-${cnc}.pdf`,
    revision: 'A',
    ...((overrides.laser_nest as Record<string, unknown>) ?? {}),
  },
});

const workOrder = (operations: ReturnType<typeof nestOp>[]) => ({
  id: 42,
  version: 2,
  work_order_number: 'WO-0042',
  part_id: null,
  work_order_type: 'laser_cutting',
  quantity_ordered: 30,
  quantity_complete: 0,
  quantity_scrapped: 0,
  status: 'released',
  priority: 3,
  estimated_hours: 1,
  actual_hours: 0,
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
  operations,
});

const REVISION: LaserNestRevision = {
  id: 900,
  subject_type: 'work_order_nest',
  laser_nest_id: 501,
  work_order_id: 42,
  work_order_number: 'WO-0042',
  template_id: null,
  template_nest_key: null,
  nest_label: '4471',
  previous_revision_label: 'A',
  revision_label: 'B',
  reason_code: 'program_optimized',
  change_notes: 'Re-nested',
  changed_fields: { material: { old: 'A36', new: '304 SS' } },
  old_document_id: 11,
  old_document_file_name: 'nest-4471.pdf',
  new_document_id: 12,
  new_document_file_name: 'nest-4471-b.pdf',
  applied_from_revision_id: null,
  runs_completed_at_replacement: 0,
  planned_runs_at_replacement: 10,
  operation_status_at_replacement: 'ready',
  runs_started_acknowledged: false,
  created_by: 1,
  created_by_name: 'Test Planner',
  created_at: '2026-12-08T18:00:00Z',
};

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

const nestCard = (nestId: number) => document.getElementById(`nest-${nestId}`) as HTMLElement;

// The nest list keeps each nest's actions behind its row's "More"; open it (once).
async function expandNestRow(cnc: string) {
  const more = await screen.findByRole('button', { name: `More for CNC# ${cnc}` });
  if (more.getAttribute('aria-expanded') !== 'true') fireEvent.click(more);
}

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: 1, role: 'manager', is_superuser: false };
  mockedApi.getWorkOrder.mockResolvedValue(
    workOrder([
      nestOp(71, 501, '4471'),
      nestOp(72, 502, '4472', { laser_nest: { revision: 'B' } }),
      nestOp(73, 503, '4473', { status: 'complete', quantity_complete: 10, laser_nest: { completed_runs: 10 } }),
    ])
  );
  mockedApi.getOperationDetails.mockResolvedValue({ all_operations: [] });
  mockedApi.getMaterialRequirements.mockResolvedValue(null);
  mockedApi.getWorkOrderBlockers.mockResolvedValue([]);
  mockedApi.getActiveUsers.mockResolvedValue([]);
  mockedApi.getUsers.mockResolvedValue([]);
  mockedApi.getDocuments.mockResolvedValue([]);
  mockedApi.getMaterialAllocations.mockResolvedValue([]);
  mockedApi.getWorkCenters.mockResolvedValue([]);
});

describe('WorkOrderDetail — nest replacement', () => {
  it('with nests, pins the left-to-cut strip and moves the Laser Nest Package above Operations', async () => {
    renderDetail();
    await screen.findByRole('heading', { name: 'WO-0042' });
    expect(screen.getByRole('region', { name: 'Laser nests left to cut' })).toBeInTheDocument();
    const pkg = screen.getByRole('heading', { name: 'Laser Nest Package' });
    const ops = screen.getByRole('heading', { name: /^Operations/ });
    expect(pkg.compareDocumentPosition(ops) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // The old per-nest card list is gone: one compact row per nest.
    expect(screen.getByTestId('laser-nest-cut-list')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^preview nest/i })).not.toBeInTheDocument();
  });

  it('offers Replace nest on open nests only, and a revision chip only on the replaced nest', async () => {
    renderDetail();
    await screen.findByRole('heading', { name: 'WO-0042' });
    await expandNestRow('4471');
    // The completed nest is folded under "1 finished nest"; unfold it first.
    fireEvent.click(screen.getByRole('button', { name: /1 finished nest/i }));
    await expandNestRow('4473');

    expect(within(nestCard(501)).getByRole('button', { name: 'Replace nest 4471' })).toBeInTheDocument();
    expect(within(nestCard(503)).queryByRole('button', { name: /replace nest/i })).not.toBeInTheDocument();

    expect(within(nestCard(502)).getByRole('button', { name: /rev b of 4472/i })).toBeInTheDocument();
    expect(within(nestCard(501)).queryByRole('button', { name: /^rev /i })).not.toBeInTheDocument();
    // The operation row carries the same chip (shared LaserNestSummary).
    expect(screen.getByRole('button', { name: /rev b of cnc# 4472/i })).toBeInTheDocument();
  });

  it('hides Replace nest from an operator', async () => {
    mockUser = { id: 2, role: 'operator', is_superuser: false };
    renderDetail();
    await screen.findByRole('heading', { name: 'WO-0042' });
    expect(screen.queryByRole('button', { name: /replace nest/i })).not.toBeInTheDocument();
  });

  it('opens the change history from the revision chip', async () => {
    const user = userEvent.setup();
    mockedApi.getLaserNestRevisions.mockResolvedValue({
      revisions: [{ ...REVISION, laser_nest_id: 502, nest_label: '4472' }],
      total: 1,
      limit: 1,
      offset: 0,
    });
    renderDetail();
    await screen.findByRole('heading', { name: 'WO-0042' });

    await user.click(within(nestCard(502)).getByRole('button', { name: /rev b of 4472/i }));
    expect(await screen.findByRole('dialog', { name: /change history — cnc# 4472/i })).toBeInTheDocument();
    expect(mockedApi.getLaserNestRevisions).toHaveBeenCalledWith(502);
    expect(await screen.findByText('Re-nested')).toBeInTheDocument();
  });

  it('replaces, re-reads the work order, then offers the matching templates and applies by revision id', async () => {
    const user = userEvent.setup();
    mockedApi.extractLaserNestFromPdf.mockResolvedValue({
      cnc_number: '4471',
      material: '304 SS',
      thickness: null,
      sheet_size: null,
      planned_runs: null,
      confidence: 'high',
      source: 'ai',
      warning: null,
    });
    const result: LaserNestReplaceResult = {
      nest: {
        id: 501,
        nest_name: 'Sheet 4471',
        cnc_number: '4471',
        planned_runs: 10,
        completed_runs: 0,
        remaining_runs: 10,
        revision: 'B',
      },
      revision: REVISION,
      matching_templates: [{ template_id: 7, template_name: 'Bracket nest group', nest_key: 31, nest_label: '4471' }],
      tie_review_needed: false,
      warnings: [],
    };
    mockedApi.replaceLaserNest.mockResolvedValue(result);
    mockedApi.replaceWorkOrderTemplateNest.mockRejectedValue({
      response: { status: 409, data: { detail: 'That revision belongs to a different nest.' } },
    });

    renderDetail();
    await screen.findByRole('heading', { name: 'WO-0042' });
    await expandNestRow('4471');
    await user.click(within(nestCard(501)).getByRole('button', { name: 'Replace nest 4471' }));

    const dialog = await screen.findByRole('dialog', { name: /replace nest cnc# 4471/i });
    fireEvent.change(within(dialog).getByLabelText(/nest pdf/i), {
      target: { files: [new File(['%PDF'], 'nest-4471-b.pdf', { type: 'application/pdf' })] },
    });
    await waitFor(() => expect(within(dialog).queryByText(/reading the pdf/i)).not.toBeInTheDocument());
    await user.selectOptions(within(dialog).getByLabelText(/^reason/i), 'program_optimized');
    await user.type(within(dialog).getByLabelText(/what changed/i), 'Re-nested');
    const loadsBefore = mockedApi.getWorkOrder.mock.calls.length;
    await user.click(within(dialog).getByRole('button', { name: /replace nest/i }));

    await waitFor(() => expect(mockedApi.replaceLaserNest).toHaveBeenCalledWith(501, expect.anything()));
    expect(mockedApi.replaceLaserNest.mock.calls[0][1].values).toEqual({ material: '304 SS' });
    await waitFor(() => expect(mockedApi.getWorkOrder.mock.calls.length).toBeGreaterThan(loadsBefore));

    const followUp = await screen.findByRole('dialog', { name: /update templates too/i });
    const checkbox = within(followUp).getByRole('checkbox', { name: /bracket nest group/i });
    expect(checkbox).not.toBeChecked();
    await user.click(checkbox);
    await user.click(within(followUp).getByRole('button', { name: /update 1 template/i }));

    await waitFor(() =>
      expect(mockedApi.replaceWorkOrderTemplateNest).toHaveBeenCalledWith(7, 31, { apply_revision_id: 900 })
    );
    // The server's refusal, verbatim, for that template.
    expect(
      await within(followUp).findByText('Not updated: That revision belongs to a different nest.')
    ).toBeInTheDocument();
  });
});
