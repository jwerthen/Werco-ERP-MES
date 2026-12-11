/**
 * ReplaceNestDialog — replace a laser nest with a new PDF, recording what changed.
 *
 * Pinned here:
 *  1. Choosing the PDF runs the stateless extraction and prefills the New column;
 *     a value the extraction could not read leaves the form's value as it is, a value
 *     the planner typed is never overwritten, and a mere re-spelling of what the form
 *     holds (whitespace, case, 0.25 for 0.250) is not taken.
 *  2. A row whose New differs from Current is highlighted (data-changed), and ONLY
 *     those fields go into `values` — an untouched field is absent, never resent.
 *  3. The PDF, a reason and the "What changed" notes are required before any request.
 *  4. A partly-cut nest needs the explicit acknowledgment (the button stays disabled
 *     until it is checked, and the request carries it) — shown up front when the page
 *     knows, and after the server's 409 when it did not.
 *  5. A refusal's `detail` is shown verbatim; nothing is reported as saved.
 *  6. Success toasts success; server warnings / a tie review turn it into a warning.
 *  7. Template mode sends the plan's `expected_plan_captured_at`. ONLY the stale-plan
 *     409 offers a reload; it keeps the planner's edits and re-bases every untouched
 *     field onto the reloaded value (never sending, so never reverting, another
 *     person's change). Every other 409 is shown verbatim with no reload.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import ReplaceNestDialog, { replaceOutcomeToast, type ReplaceNestTarget } from './ReplaceNestDialog';
import api from '../../services/api';
import { ToastProvider } from '../ui';
import type { LaserNestPartRow, NestPartRowPreview, NestPartsTablePreview } from '../../types/nestParts';
import type {
  LaserNestPdfExtraction,
  LaserNestReplaceResult,
  LaserNestRevision,
  TemplateNestReplaceResult,
} from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    extractLaserNestFromPdf: jest.fn(),
    getLaserNestParts: jest.fn(),
    replaceLaserNest: jest.fn(),
    replaceWorkOrderTemplateNest: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

const CURRENT = {
  cnc_number: '99001',
  nest_name: 'Bracket sheet 1',
  planned_runs: 10,
  material: 'A36',
  thickness: '0.250',
  sheet_size: '60 x 120',
  revision: 'A',
  has_document: true,
  document_file_name: 'nest-4471.pdf',
};

const WO_TARGET: ReplaceNestTarget = {
  kind: 'work_order',
  laserNestId: 501,
  nest: CURRENT,
  completedRuns: 0,
  operationStatus: 'ready',
};

const TEMPLATE_TARGET: ReplaceNestTarget = {
  kind: 'template',
  templateId: 7,
  templateName: 'Bracket nest group',
  nestKey: 31,
  nest: CURRENT,
  planCapturedAt: '2026-12-01T15:00:00Z',
  planStored: true,
};

const makeRevision = (overrides: Partial<LaserNestRevision> = {}): LaserNestRevision => ({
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
  change_notes: 'Tighter nest',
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
  created_by: 3,
  created_by_name: 'Test Planner',
  created_at: '2026-12-08T18:00:00Z',
  ...overrides,
});

const makeResult = (overrides: Partial<LaserNestReplaceResult> = {}): LaserNestReplaceResult => ({
  nest: {
    id: 501,
    nest_name: 'Bracket sheet 1',
    cnc_number: '4471',
    planned_runs: 10,
    completed_runs: 0,
    remaining_runs: 10,
    material: '304 SS',
    thickness: '0.250',
    sheet_size: '60 x 120',
    revision: 'B',
  },
  revision: makeRevision(),
  matching_templates: [],
  tie_review_needed: false,
  warnings: [],
  ...overrides,
});

const extraction = (overrides: Partial<LaserNestPdfExtraction> = {}): LaserNestPdfExtraction => ({
  cnc_number: '99001',
  material: '304 SS',
  thickness: null,
  sheet_size: null,
  planned_runs: null,
  confidence: 'high',
  source: 'ai',
  warning: null,
  ...overrides,
});

const pdf = () => new File(['%PDF-1.4'], 'nest-4471-b.pdf', { type: 'application/pdf' });

function renderDialog(
  target: ReplaceNestTarget | null,
  props: Partial<React.ComponentProps<typeof ReplaceNestDialog>> = {}
) {
  const onReplaced = jest.fn();
  const onClose = jest.fn();
  const utils = render(
    <ToastProvider>
      <ReplaceNestDialog target={target} onClose={onClose} onReplaced={onReplaced} {...props} />
    </ToastProvider>
  );
  return { ...utils, onReplaced, onClose };
}

async function choosePdf() {
  fireEvent.change(screen.getByLabelText(/nest pdf/i), { target: { files: [pdf()] } });
  await waitFor(() => expect(mockApi.extractLaserNestFromPdf).toHaveBeenCalled());
  await waitFor(() => expect(screen.queryByText(/reading the pdf/i)).not.toBeInTheDocument());
}

async function fillReason(user: ReturnType<typeof userEvent.setup>, notes = 'Re-nested to save a sheet') {
  await user.selectOptions(screen.getByLabelText(/^reason/i), 'program_optimized');
  await user.type(screen.getByLabelText(/what changed/i), notes);
}

const row = (field: string) => screen.getByTestId(`replace-nest-row-${field}`);

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.extractLaserNestFromPdf.mockResolvedValue(extraction());
  mockApi.getLaserNestParts.mockResolvedValue([]);
  mockApi.replaceLaserNest.mockResolvedValue(makeResult());
});

describe('ReplaceNestDialog — work-order nest', () => {
  it('prefills New from the extraction, falling back to Current where it read nothing, and highlights changes', async () => {
    renderDialog(WO_TARGET);
    expect(row('material')).toHaveAttribute('data-changed', 'false');

    await choosePdf();

    // Read from the PDF: material changed, CNC # the same.
    expect(within(row('material')).getByRole('textbox')).toHaveValue('304 SS');
    expect(row('material')).toHaveAttribute('data-changed', 'true');
    expect(within(row('material')).getByText('Changed')).toBeInTheDocument();
    expect(row('cnc_number')).toHaveAttribute('data-changed', 'false');
    // Null in the extraction -> the current value, unchanged.
    expect(within(row('thickness')).getByRole('textbox')).toHaveValue('0.250');
    expect(within(row('planned_runs')).getByRole('textbox')).toHaveValue('10');
    expect(row('planned_runs')).toHaveAttribute('data-changed', 'false');
    // The PDF row is a change of its own.
    expect(row('document')).toHaveAttribute('data-changed', 'true');
  });

  it('never lets the file name stand in for the CNC #', async () => {
    renderDialog(WO_TARGET);
    await choosePdf();

    // The server reads the CNC # from the sheet only; a file name like "VRF-100-D.pdf" is no guess.
    expect(mockApi.extractLaserNestFromPdf).toHaveBeenCalledWith(expect.any(File), { filenameIsCncHint: false });
  });

  it('sends ONLY the changed fields in values', async () => {
    const user = userEvent.setup();
    const { onReplaced } = renderDialog(WO_TARGET);
    await choosePdf();

    const runs = within(row('planned_runs')).getByRole('textbox');
    await user.clear(runs);
    await user.type(runs, '8');
    await fillReason(user);
    await user.click(screen.getByRole('button', { name: /replace nest/i }));

    await waitFor(() => expect(mockApi.replaceLaserNest).toHaveBeenCalledTimes(1));
    const [nestId, payload] = mockApi.replaceLaserNest.mock.calls[0];
    expect(nestId).toBe(501);
    expect(payload.values).toEqual({ material: '304 SS', planned_runs: 8 });
    expect(payload.reason_code).toBe('program_optimized');
    expect(payload.change_notes).toBe('Re-nested to save a sheet');
    expect(payload.acknowledge_runs_started).toBe(false);
    expect(payload.file.name).toBe('nest-4471-b.pdf');
    await waitFor(() => expect(onReplaced).toHaveBeenCalledWith({ kind: 'work_order', result: makeResult() }));
    expect(await screen.findByText('Nest 4471 replaced: Rev A → Rev B.')).toBeInTheDocument();
  });

  it('sends a cleared nullable field as null', async () => {
    const user = userEvent.setup();
    mockApi.extractLaserNestFromPdf.mockResolvedValue(extraction({ material: null }));
    renderDialog(WO_TARGET);
    await choosePdf();
    await user.clear(within(row('sheet_size')).getByRole('textbox'));
    await fillReason(user);
    await user.click(screen.getByRole('button', { name: /replace nest/i }));

    await waitFor(() => expect(mockApi.replaceLaserNest).toHaveBeenCalled());
    expect(mockApi.replaceLaserNest.mock.calls[0][1].values).toEqual({ sheet_size: null });
  });

  it('requires the PDF, a reason and notes before sending anything', async () => {
    const user = userEvent.setup();
    renderDialog(WO_TARGET);

    await user.click(screen.getByRole('button', { name: /replace nest/i }));

    expect(await screen.findByText('Choose the new nest PDF.')).toBeInTheDocument();
    expect(await screen.findByText('Choose a reason')).toBeInTheDocument();
    expect(screen.getByText('Describe what changed in this nest')).toBeInTheDocument();
    expect(mockApi.replaceLaserNest).not.toHaveBeenCalled();
  });

  it('offers human reason labels', () => {
    renderDialog(WO_TARGET);
    const select = screen.getByLabelText(/^reason/i);
    const labels = within(select)
      .getAllByRole('option')
      .map(option => option.textContent);
    expect(labels).toEqual([
      'Choose a reason…',
      'Program optimized',
      'Material change',
      'Parts added/removed',
      'Customer revision',
      'Error correction',
      'Other',
    ]);
  });

  it('requires the acknowledgment on a partly-cut nest and sends it', async () => {
    const user = userEvent.setup();
    renderDialog({ ...WO_TARGET, completedRuns: 4, operationStatus: 'in_progress' });
    await choosePdf();
    await fillReason(user);

    const ack = screen.getByLabelText('4 of 10 runs were already cut on Rev A; the rest will run on the new revision.');
    const submit = screen.getByRole('button', { name: /replace nest/i });
    expect(submit).toBeDisabled();

    await user.click(ack);
    expect(submit).toBeEnabled();
    await user.click(submit);

    await waitFor(() => expect(mockApi.replaceLaserNest).toHaveBeenCalled());
    expect(mockApi.replaceLaserNest.mock.calls[0][1].acknowledge_runs_started).toBe(true);
  });

  it('shows the 409 detail verbatim and asks for the acknowledgment the server requires', async () => {
    const user = userEvent.setup();
    const detail =
      'Laser nest 4471 has 0 of 10 runs recorded (operation ready). Replacing it changes the program for the ' +
      'runs still to cut; the record keeps what was already cut. Confirm with acknowledge_runs_started=true to ' +
      'replace it anyway.';
    mockApi.replaceLaserNest.mockRejectedValueOnce({ response: { status: 409, data: { detail } } });
    const { onReplaced } = renderDialog(WO_TARGET);
    await choosePdf();
    await fillReason(user);
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /replace nest/i }));

    expect(await screen.findByTestId('replace-nest-error')).toHaveTextContent(detail);
    expect(onReplaced).not.toHaveBeenCalled();
    const ack = screen.getByRole('checkbox', { name: /work has already started on this nest on rev a/i });
    expect(screen.getByRole('button', { name: /replace nest/i })).toBeDisabled();

    await user.click(ack);
    await user.click(screen.getByRole('button', { name: /replace nest/i }));
    await waitFor(() => expect(mockApi.replaceLaserNest).toHaveBeenCalledTimes(2));
    expect(mockApi.replaceLaserNest.mock.calls[1][1].acknowledge_runs_started).toBe(true);
  });

  it('turns the toast into a warning carrying the server warnings', async () => {
    const user = userEvent.setup();
    const warning =
      'The sheet (material, thickness or size) of laser nest 4471 changed, and its operation has a material tie.';
    mockApi.replaceLaserNest.mockResolvedValue(makeResult({ tie_review_needed: true, warnings: [warning] }));
    renderDialog(WO_TARGET);
    await choosePdf();
    await fillReason(user);
    await user.click(screen.getByRole('button', { name: /replace nest/i }));

    expect(await screen.findByText(`Nest 4471 replaced: Rev A → Rev B. ${warning}`)).toBeInTheDocument();
  });

  it('keeps the current values and says so when the extraction fails', async () => {
    mockApi.extractLaserNestFromPdf.mockRejectedValue(new Error('timeout'));
    renderDialog(WO_TARGET);
    fireEvent.change(screen.getByLabelText(/nest pdf/i), { target: { files: [pdf()] } });

    expect(await screen.findByTestId('replace-nest-extraction-note')).toHaveTextContent(/could not read values/i);
    expect(within(row('material')).getByRole('textbox')).toHaveValue('A36');
    expect(row('material')).toHaveAttribute('data-changed', 'false');
  });

  it('never overwrites a value the planner typed', async () => {
    const user = userEvent.setup();
    renderDialog(WO_TARGET);
    const material = within(row('material')).getByRole('textbox');
    await user.clear(material);
    await user.type(material, '316L');

    await choosePdf();

    // The extraction read '304 SS'; the planner's own entry wins.
    expect(material).toHaveValue('316L');
  });

  it('keeps the form value when a later PDF reads nothing for a field', async () => {
    renderDialog(WO_TARGET);
    await choosePdf();
    expect(within(row('material')).getByRole('textbox')).toHaveValue('304 SS');

    mockApi.extractLaserNestFromPdf.mockResolvedValueOnce(extraction({ material: null }));
    fireEvent.change(screen.getByLabelText(/nest pdf/i), { target: { files: [pdf()] } });
    await waitFor(() => expect(mockApi.extractLaserNestFromPdf).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByText(/reading the pdf/i)).not.toBeInTheDocument());

    // Not reset to Current ('A36'): the first PDF's reading stays.
    expect(within(row('material')).getByRole('textbox')).toHaveValue('304 SS');
  });

  it('does not take a re-spelling of the value the form holds', async () => {
    const user = userEvent.setup();
    mockApi.extractLaserNestFromPdf.mockResolvedValue(
      extraction({
        cnc_number: ' 99001 ',
        material: 'a36',
        thickness: '0.25',
        sheet_size: '60  X 120',
        planned_runs: 10,
      })
    );
    renderDialog(WO_TARGET);
    await choosePdf();

    expect(within(row('thickness')).getByRole('textbox')).toHaveValue('0.250');
    expect(within(row('material')).getByRole('textbox')).toHaveValue('A36');
    expect(within(row('sheet_size')).getByRole('textbox')).toHaveValue('60 x 120');
    for (const field of ['cnc_number', 'material', 'thickness', 'sheet_size', 'planned_runs']) {
      expect(row(field)).toHaveAttribute('data-changed', 'false');
    }

    await fillReason(user);
    await user.click(screen.getByRole('button', { name: /replace nest/i }));
    await waitFor(() => expect(mockApi.replaceLaserNest).toHaveBeenCalled());
    expect(mockApi.replaceLaserNest.mock.calls[0][1].values).toEqual({});
  });

  it('refuses a non-PDF file before extracting', () => {
    renderDialog(WO_TARGET);
    fireEvent.change(screen.getByLabelText(/nest pdf/i), {
      target: { files: [new File(['x'], 'nest.dxf', { type: 'application/dxf' })] },
    });
    expect(screen.getByText('The replacement nest must be a PDF.')).toBeInTheDocument();
    expect(mockApi.extractLaserNestFromPdf).not.toHaveBeenCalled();
  });
});

describe('ReplaceNestDialog — template nest', () => {
  const templateResult = (): TemplateNestReplaceResult => ({
    template_id: 7,
    template_name: 'Bracket nest group',
    plan_captured_at: '2026-12-08T18:00:00Z',
    nest: {
      nest_key: 31,
      source_operation_id: 3,
      nest_name: 'Bracket sheet 1',
      cnc_number: '4471',
      cnc_file_name: null,
      planned_runs: 10,
      material: '304 SS',
      thickness: '0.250',
      sheet_size: '60 x 120',
      revision: 'B',
      document_id: 12,
      document_file_name: 'nest-4471-b.pdf',
      has_document: true,
      revisions: [],
    },
    revision: makeRevision({ subject_type: 'template_nest', template_id: 7, template_nest_key: 31 }),
    tie_review_needed: false,
    warnings: [],
  });

  it('replaces through the template verb with the plan guard', async () => {
    const user = userEvent.setup();
    mockApi.replaceWorkOrderTemplateNest.mockResolvedValue(templateResult());
    const { onReplaced } = renderDialog(TEMPLATE_TARGET);
    // No runs on a template nest: no acknowledgment.
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    await choosePdf();
    await fillReason(user);
    await user.click(screen.getByRole('button', { name: /replace nest/i }));

    await waitFor(() => expect(mockApi.replaceWorkOrderTemplateNest).toHaveBeenCalledTimes(1));
    const [templateId, nestKey, payload] = mockApi.replaceWorkOrderTemplateNest.mock.calls[0];
    expect(templateId).toBe(7);
    expect(nestKey).toBe(31);
    expect(payload.expected_plan_captured_at).toBe('2026-12-01T15:00:00Z');
    expect(payload.values).toEqual({ material: '304 SS' });
    expect(payload.file?.name).toBe('nest-4471-b.pdf');
    expect(mockApi.replaceLaserNest).not.toHaveBeenCalled();
    await waitFor(() => expect(onReplaced).toHaveBeenCalledWith({ kind: 'template', result: templateResult() }));
  });

  it('shows a stale-plan 409 verbatim and offers a reload that keeps the dialog open', async () => {
    const user = userEvent.setup();
    const detail =
      "Template 'Bracket nest group' was changed by someone else since you loaded it (refreshed, or a nest in it " +
      'replaced). Reload it to see the plan it holds now, then refresh again if you still need to.';
    mockApi.replaceWorkOrderTemplateNest.mockRejectedValueOnce({ response: { status: 409, data: { detail } } });
    const onReloadRequested = jest.fn().mockResolvedValue(undefined);
    renderDialog(TEMPLATE_TARGET, { onReloadRequested });
    await choosePdf();
    await fillReason(user);
    await user.click(screen.getByRole('button', { name: /replace nest/i }));

    expect(await screen.findByTestId('replace-nest-error')).toHaveTextContent(detail);
    await user.click(screen.getByRole('button', { name: /reload template/i }));
    expect(onReloadRequested).toHaveBeenCalledTimes(1);
    // The planner's edits survive the reload.
    expect(screen.getByLabelText(/what changed/i)).toHaveValue('Re-nested to save a sheet');
  });

  it('shows any other template 409 verbatim with no reload offer', async () => {
    const user = userEvent.setup();
    const detail =
      'That work-order nest replacement is not of nest 4471: it replaced a different PDF / CNC number. Apply it ' +
      'only to the template nests it lists under matching_templates, or upload the new PDF instead.';
    mockApi.replaceWorkOrderTemplateNest.mockRejectedValueOnce({ response: { status: 409, data: { detail } } });
    const onReloadRequested = jest.fn();
    renderDialog(TEMPLATE_TARGET, { onReloadRequested });
    await choosePdf();
    await fillReason(user);
    await user.click(screen.getByRole('button', { name: /replace nest/i }));

    expect(await screen.findByTestId('replace-nest-error')).toHaveTextContent(detail);
    expect(screen.queryByRole('button', { name: /reload template/i })).not.toBeInTheDocument();
    expect(onReloadRequested).not.toHaveBeenCalled();
  });

  it("re-bases untouched fields on reload so another person's change is kept, not reverted", async () => {
    const user = userEvent.setup();
    // Planner X's PDF reads nothing new; X changes only the planned runs.
    mockApi.extractLaserNestFromPdf.mockResolvedValue(extraction({ material: null }));
    const detail =
      "Template 'Bracket nest group' was changed by someone else since you loaded it (refreshed, or a nest in it " +
      'replaced). Reload it to see the plan it holds now, then try again.';
    mockApi.replaceWorkOrderTemplateNest.mockRejectedValueOnce({ response: { status: 409, data: { detail } } });
    mockApi.replaceWorkOrderTemplateNest.mockResolvedValueOnce(templateResult());

    const props = { onClose: jest.fn(), onReplaced: jest.fn(), onReloadRequested: jest.fn() };
    const { rerender } = render(
      <ToastProvider>
        <ReplaceNestDialog target={TEMPLATE_TARGET} {...props} />
      </ToastProvider>
    );
    await choosePdf();
    const runs = within(row('planned_runs')).getByRole('textbox');
    await user.clear(runs);
    await user.type(runs, '8');
    await fillReason(user);
    await user.click(screen.getByRole('button', { name: /replace nest/i }));
    expect(await screen.findByTestId('replace-nest-error')).toHaveTextContent(detail);
    await user.click(screen.getByRole('button', { name: /reload template/i }));
    expect(props.onReloadRequested).toHaveBeenCalledTimes(1);

    // Meanwhile planner Y changed the material; the reload hands the dialog the fresh plan.
    rerender(
      <ToastProvider>
        <ReplaceNestDialog
          target={{
            ...TEMPLATE_TARGET,
            nest: { ...CURRENT, material: '304 SS', revision: 'B' },
            planCapturedAt: '2026-12-08T17:30:00Z',
          }}
          {...props}
        />
      </ToastProvider>
    );

    // X never touched material: it now shows Y's value and is not a change.
    expect(within(row('material')).getByRole('textbox')).toHaveValue('304 SS');
    expect(row('material')).toHaveAttribute('data-changed', 'false');
    // X's own edit survives.
    expect(within(row('planned_runs')).getByRole('textbox')).toHaveValue('8');
    expect(screen.queryByTestId('replace-nest-error')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /replace nest/i }));
    await waitFor(() => expect(mockApi.replaceWorkOrderTemplateNest).toHaveBeenCalledTimes(2));
    const payload = mockApi.replaceWorkOrderTemplateNest.mock.calls[1][2];
    expect(payload.values).toEqual({ planned_runs: 8 });
    expect(payload.expected_plan_captured_at).toBe('2026-12-08T17:30:00Z');
  });

  it('sends no guard for a template whose plan is not stored yet', async () => {
    const user = userEvent.setup();
    mockApi.replaceWorkOrderTemplateNest.mockResolvedValue(templateResult());
    renderDialog({ ...TEMPLATE_TARGET, planStored: false });
    await choosePdf();
    await fillReason(user);
    await user.click(screen.getByRole('button', { name: /replace nest/i }));
    await waitFor(() => expect(mockApi.replaceWorkOrderTemplateNest).toHaveBeenCalled());
    expect(mockApi.replaceWorkOrderTemplateNest.mock.calls[0][2].expected_plan_captured_at).toBeNull();
  });
});

describe('replaceOutcomeToast', () => {
  it('is a success without warnings', () => {
    expect(replaceOutcomeToast(makeRevision(), [], false)).toEqual({
      type: 'success',
      message: 'Nest 4471 replaced: Rev A → Rev B.',
    });
  });

  it('is a warning when a tie review is needed even with no warning text', () => {
    const toast = replaceOutcomeToast(makeRevision(), [], true);
    expect(toast.type).toBe('warning');
    expect(toast.message).toMatch(/review it/);
  });
});

// ---------------------------------------------------------------------------
// PR 6b: the parts diff (display only — the server clears and re-proposes the links on replace)
// ---------------------------------------------------------------------------

const storedPart = (overrides: Partial<LaserNestPartRow> = {}): LaserNestPartRow => ({
  id: 1,
  laser_nest_id: 501,
  row_index: 1,
  status: 'confirmed',
  part_id: 70,
  part_number: 'ZZ-100-TEST-A-7',
  find_number: '7',
  reference_raw: 'ZZ-100-TEST-A ITEM 7',
  sheet_qty: 4,
  total_qty: 8,
  version: 1,
  ...overrides,
});

const partsTable = (rows: Array<Partial<NestPartRowPreview>>): NestPartsTablePreview => ({
  text_found: true,
  table_found: true,
  job: 'ZZ-100-TEST-A-ZZ000001',
  cnc_number: '99001',
  runs: 2,
  cnc_mismatch: false,
  warnings: [],
  unit: null,
  unit_candidates: [],
  rows: rows.map((row, index) => ({
    row_index: index + 1,
    label_no: index + 1,
    reference_raw: `ZZ-100-TEST-A ITEM ${row.find_number ?? '?'}`,
    flags: [],
    sheet_qty: 0,
    total_qty: 0,
    missing_qty: 0,
    status: 'unmatched',
    candidates: [],
    ...row,
  })),
});

describe('ReplaceNestDialog — parts diff', () => {
  it('lists added, removed and changed parts against the nest, and hints at the parts reason', async () => {
    const user = userEvent.setup();
    mockApi.getLaserNestParts.mockResolvedValue([
      storedPart(),
      storedPart({ id: 2, row_index: 2, find_number: '9', part_number: 'ZZ-100-TEST-A-9', sheet_qty: 2 }),
    ]);
    mockApi.extractLaserNestFromPdf.mockResolvedValue(
      extraction({
        parts_table: partsTable([
          { find_number: '7', sheet_qty: 6, total_qty: 8 },
          { find_number: '12', sheet_qty: 2, total_qty: 4 },
        ]),
      })
    );
    renderDialog(WO_TARGET);
    await waitFor(() => expect(mockApi.getLaserNestParts).toHaveBeenCalledWith(501));
    await choosePdf();

    const diff = await screen.findByTestId('replace-nest-parts-diff');
    expect(diff).toHaveTextContent('Added #12');
    expect(diff).toHaveTextContent('Removed #9 ZZ-100-TEST-A-9');
    expect(diff).toHaveTextContent('Qty changed #7: 4 → 6 this nest');
    expect(screen.getByTestId('replace-nest-parts-reason-hint')).toBeInTheDocument();

    // The hint is a suggestion, never an auto-set: picking the parts reason clears it.
    await user.selectOptions(screen.getByLabelText(/^reason/i), 'part_change');
    expect(screen.queryByTestId('replace-nest-parts-reason-hint')).not.toBeInTheDocument();
  });

  it('says the parts are the same when nothing moved', async () => {
    mockApi.getLaserNestParts.mockResolvedValue([storedPart()]);
    mockApi.extractLaserNestFromPdf.mockResolvedValue(
      extraction({ parts_table: partsTable([{ find_number: '7', sheet_qty: 4, total_qty: 8 }]) })
    );
    renderDialog(WO_TARGET);
    await waitFor(() => expect(mockApi.getLaserNestParts).toHaveBeenCalled());
    await choosePdf();
    expect(await screen.findByTestId('replace-nest-parts-same')).toBeInTheDocument();
    expect(screen.queryByTestId('replace-nest-parts-reason-hint')).not.toBeInTheDocument();
  });

  it('claims no difference when the current parts cannot be read', async () => {
    mockApi.getLaserNestParts.mockRejectedValue(new Error('404'));
    mockApi.extractLaserNestFromPdf.mockResolvedValue(
      extraction({ parts_table: partsTable([{ find_number: '7', sheet_qty: 4, total_qty: 8 }]) })
    );
    renderDialog(WO_TARGET);
    await choosePdf();
    expect(await screen.findByTestId('replace-nest-parts-new-only')).toHaveTextContent('lists 1 part');
    expect(screen.queryByTestId('replace-nest-parts-diff')).not.toBeInTheDocument();
  });

  it('shows no parts section for an extraction with no parts table (an older server)', async () => {
    renderDialog(WO_TARGET);
    await choosePdf();
    expect(screen.queryByTestId('replace-nest-parts')).not.toBeInTheDocument();
  });

  it('does not read parts for a template nest and diffs against the parts the caller passed', async () => {
    mockApi.extractLaserNestFromPdf.mockResolvedValue(
      extraction({ parts_table: partsTable([{ find_number: '7', sheet_qty: 4, total_qty: 8 }]) })
    );
    renderDialog({ ...TEMPLATE_TARGET, nest: { ...CURRENT, parts: [] } });
    await choosePdf();
    expect(mockApi.getLaserNestParts).not.toHaveBeenCalled();
    expect(await screen.findByTestId('replace-nest-parts-diff')).toHaveTextContent('Added #7');
  });
});
