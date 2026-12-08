/**
 * TemplateNestsModal — the laser nests a template's stored plan holds.
 *
 * Lists each nest with its revision chip (only once replaced), run count, sheet and
 * PDF; History opens the change record carried on the list response; Replace opens
 * the shared ReplaceNestDialog in template mode, guarded by the list's
 * `plan_captured_at`, and a success re-reads the list and tells the catalog.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import TemplateNestsModal from './TemplateNestsModal';
import api from '../../services/api';
import { ToastProvider } from '../ui';
import type {
  LaserNestRevision,
  TemplateNest,
  TemplateNestList,
  TemplateNestReplaceResult,
  WorkOrderTemplate,
} from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    getWorkOrderTemplateNests: jest.fn(),
    replaceWorkOrderTemplateNest: jest.fn(),
    extractLaserNestFromPdf: jest.fn(),
    getLaserNestRevisions: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

const TEMPLATE: WorkOrderTemplate = {
  id: 7,
  name: 'Bracket nest group',
  notes: null,
  source_work_order_id: 42,
  default_quantity: null,
  created_at: '2026-11-30T12:00:00Z',
  updated_at: '2026-11-30T12:00:00Z',
  created_by: 3,
  plan: {
    available: true,
    operation_count: 2,
    nest_count: 2,
    planned_runs_total: 14,
    open_material_tie_count: 0,
    work_centers: ['LSR-1'],
    plan_captured_at: '2026-12-01T15:00:00Z',
    plan_stored: true,
  },
};

const HISTORY: LaserNestRevision = {
  id: 950,
  subject_type: 'template_nest',
  laser_nest_id: null,
  work_order_id: null,
  work_order_number: null,
  template_id: 7,
  template_nest_key: 31,
  nest_label: '4471',
  previous_revision_label: 'A',
  revision_label: 'B',
  reason_code: 'customer_revision',
  change_notes: 'Customer moved a hole.',
  changed_fields: {},
  old_document_id: null,
  old_document_file_name: null,
  new_document_id: null,
  new_document_file_name: null,
  applied_from_revision_id: null,
  runs_completed_at_replacement: null,
  planned_runs_at_replacement: null,
  operation_status_at_replacement: null,
  runs_started_acknowledged: false,
  created_by: 3,
  created_by_name: 'Test Planner',
  created_at: '2026-12-02T15:00:00Z',
};

const nest = (overrides: Partial<TemplateNest> = {}): TemplateNest => ({
  nest_key: 31,
  source_operation_id: 3,
  nest_name: 'Bracket sheet 1',
  cnc_number: '4471',
  cnc_file_name: null,
  planned_runs: 10,
  material: 'A36',
  thickness: '0.250',
  sheet_size: '60 x 120',
  revision: 'B',
  document_id: 12,
  document_file_name: 'nest-4471-b.pdf',
  has_document: true,
  revisions: [HISTORY],
  ...overrides,
});

const LIST: TemplateNestList = {
  template_id: 7,
  template_name: 'Bracket nest group',
  plan_captured_at: '2026-12-02T15:00:00Z',
  plan_stored: true,
  nests: [
    nest(),
    nest({
      nest_key: 32,
      cnc_number: '4472',
      nest_name: 'Bracket sheet 2',
      planned_runs: 4,
      revision: 'A',
      revisions: [],
      document_id: null,
      document_file_name: null,
      has_document: false,
    }),
  ],
};

function renderModal() {
  const onClose = jest.fn();
  const onChanged = jest.fn();
  render(
    <ToastProvider>
      <TemplateNestsModal template={TEMPLATE} onClose={onClose} onChanged={onChanged} />
    </ToastProvider>
  );
  return { onClose, onChanged };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getWorkOrderTemplateNests.mockResolvedValue(LIST);
});

describe('TemplateNestsModal', () => {
  it('lists the template nests, with a revision chip only on the replaced one', async () => {
    renderModal();
    const replaced = await screen.findByTestId('template-nest-31');
    expect(mockApi.getWorkOrderTemplateNests).toHaveBeenCalledWith(7);
    expect(within(replaced).getByText('CNC# 4471')).toBeInTheDocument();
    expect(within(replaced).getByRole('button', { name: /rev b of cnc# 4471/i })).toBeInTheDocument();
    expect(within(replaced).getByText('nest-4471-b.pdf')).toBeInTheDocument();

    const unrevised = screen.getByTestId('template-nest-32');
    expect(within(unrevised).queryByText(/rev a/i)).not.toBeInTheDocument();
    expect(within(unrevised).queryByRole('button', { name: /history/i })).not.toBeInTheDocument();
    expect(within(unrevised).getByText('none')).toBeInTheDocument();
  });

  it('opens a nest’s change history from the list response', async () => {
    const user = userEvent.setup();
    renderModal();
    await user.click(await screen.findByRole('button', { name: /change history for cnc# 4471/i }));
    expect(await screen.findByText('Customer moved a hole.')).toBeInTheDocument();
    expect(screen.getByText('Customer revision')).toBeInTheDocument();
    expect(mockApi.getLaserNestRevisions).not.toHaveBeenCalled();
  });

  it('replaces a nest in template mode with the list’s plan guard, then re-reads', async () => {
    const user = userEvent.setup();
    mockApi.extractLaserNestFromPdf.mockResolvedValue({
      cnc_number: '4472',
      material: null,
      thickness: null,
      sheet_size: null,
      planned_runs: 6,
      confidence: 'high',
      source: 'ai',
      warning: null,
    });
    const result: TemplateNestReplaceResult = {
      template_id: 7,
      template_name: 'Bracket nest group',
      plan_captured_at: '2026-12-08T18:00:00Z',
      nest: nest({ nest_key: 32, revision: 'B' }),
      revision: { ...HISTORY, id: 960, template_nest_key: 32, nest_label: '4472' },
      tie_review_needed: false,
      warnings: [],
    };
    mockApi.replaceWorkOrderTemplateNest.mockResolvedValue(result);
    const { onChanged } = renderModal();

    await user.click(await screen.findByRole('button', { name: /replace cnc# 4472/i }));
    const dialog = await screen.findByRole('dialog', { name: /replace nest cnc# 4472/i });
    fireEvent.change(within(dialog).getByLabelText(/nest pdf/i), {
      target: { files: [new File(['%PDF'], 'nest-4472-b.pdf', { type: 'application/pdf' })] },
    });
    await waitFor(() => expect(mockApi.extractLaserNestFromPdf).toHaveBeenCalled());
    await waitFor(() => expect(within(dialog).queryByText(/reading the pdf/i)).not.toBeInTheDocument());
    await user.selectOptions(within(dialog).getByLabelText(/^reason/i), 'customer_revision');
    await user.type(within(dialog).getByLabelText(/what changed/i), 'Two more sheets');
    await user.click(within(dialog).getByRole('button', { name: /replace nest/i }));

    await waitFor(() => expect(mockApi.replaceWorkOrderTemplateNest).toHaveBeenCalledTimes(1));
    const [templateId, nestKey, payload] = mockApi.replaceWorkOrderTemplateNest.mock.calls[0];
    expect([templateId, nestKey]).toEqual([7, 32]);
    expect(payload.expected_plan_captured_at).toBe('2026-12-02T15:00:00Z');
    expect(payload.values).toEqual({ planned_runs: 6 });
    await waitFor(() => expect(mockApi.getWorkOrderTemplateNests).toHaveBeenCalledTimes(2));
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it('shows an error with Retry when the nests cannot be read', async () => {
    mockApi.getWorkOrderTemplateNests.mockRejectedValueOnce({
      response: { status: 404, data: { detail: 'Work order template not found' } },
    });
    renderModal();
    expect(await screen.findByText('Work order template not found')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByTestId('template-nest-31')).toBeInTheDocument();
  });
});
