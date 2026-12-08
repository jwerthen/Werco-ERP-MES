/**
 * ApplyNestToTemplatesDialog — "This nest is also in these templates — update them too?"
 *
 * Every template starts unchecked; only the checked ones are updated, each with
 * `apply_revision_id` = the work-order replacement and NOTHING else (no file, no
 * reason: the server takes them from the revision). Outcomes are reported per
 * template; a partial success is a warning toast, none at all an error.
 */

import React from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import ApplyNestToTemplatesDialog from './ApplyNestToTemplatesDialog';
import api from '../../services/api';
import { ToastProvider } from '../ui';
import type { LaserNestRevision, MatchingTemplateNest, TemplateNestReplaceResult } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    replaceWorkOrderTemplateNest: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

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
  change_notes: 'Tighter nest',
  changed_fields: {},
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
};

const TEMPLATES: MatchingTemplateNest[] = [
  { template_id: 7, template_name: 'Bracket nest group', nest_key: 31, nest_label: '4471' },
  { template_id: 8, template_name: 'Gusset nest group', nest_key: 44, nest_label: '4471' },
  { template_id: 9, template_name: 'Spare frame nests', nest_key: 52, nest_label: '4471' },
];

const templateResult = (templateId: number, nestKey: number): TemplateNestReplaceResult => ({
  template_id: templateId,
  template_name: `Template ${templateId}`,
  plan_captured_at: '2026-12-08T18:01:00Z',
  nest: {
    nest_key: nestKey,
    source_operation_id: 1,
    nest_name: 'Bracket sheet 1',
    cnc_number: '4471',
    cnc_file_name: null,
    planned_runs: 10,
    material: 'A36',
    thickness: null,
    sheet_size: null,
    revision: 'C',
    document_id: 12,
    document_file_name: 'nest-4471-b.pdf',
    has_document: true,
    revisions: [],
  },
  revision: { ...REVISION, id: 901 + templateId, subject_type: 'template_nest', revision_label: 'C' },
  tie_review_needed: false,
  warnings: [],
});

function renderDialog() {
  const onClose = jest.fn();
  const onApplied = jest.fn();
  render(
    <ToastProvider>
      <ApplyNestToTemplatesDialog revision={REVISION} templates={TEMPLATES} onClose={onClose} onApplied={onApplied} />
    </ToastProvider>
  );
  return { onClose, onApplied };
}

beforeEach(() => jest.clearAllMocks());

describe('ApplyNestToTemplatesDialog', () => {
  it('lists every matching template unchecked, and Update stays disabled until one is checked', () => {
    renderDialog();
    for (const name of ['Bracket nest group', 'Gusset nest group', 'Spare frame nests']) {
      expect(screen.getByRole('checkbox', { name: new RegExp(name) })).not.toBeChecked();
    }
    expect(screen.getByRole('button', { name: /update/i })).toBeDisabled();
  });

  it('applies the revision to the checked templates only, by apply_revision_id', async () => {
    const user = userEvent.setup();
    mockApi.replaceWorkOrderTemplateNest.mockImplementation(async (templateId, nestKey) =>
      templateResult(templateId, nestKey)
    );
    const { onApplied } = renderDialog();

    await user.click(screen.getByRole('checkbox', { name: /bracket nest group/i }));
    await user.click(screen.getByRole('checkbox', { name: /spare frame nests/i }));
    await user.click(screen.getByRole('button', { name: /update 2 templates/i }));

    await waitFor(() => expect(mockApi.replaceWorkOrderTemplateNest).toHaveBeenCalledTimes(2));
    expect(mockApi.replaceWorkOrderTemplateNest).toHaveBeenNthCalledWith(1, 7, 31, { apply_revision_id: 900 });
    expect(mockApi.replaceWorkOrderTemplateNest).toHaveBeenNthCalledWith(2, 9, 52, { apply_revision_id: 900 });
    expect(
      await screen.findByText('Updated 2 templates: “Bracket nest group”, “Spare frame nests”.')
    ).toBeInTheDocument();
    expect(within(screen.getByTestId('apply-template-outcome-7')).getByText('Updated to Rev C.')).toBeInTheDocument();
    expect(onApplied).toHaveBeenCalledTimes(1);
  });

  it('reports a partial failure per template and as a warning toast', async () => {
    const user = userEvent.setup();
    const refusal = "Template 'Gusset nest group' has no stored plan to change.";
    mockApi.replaceWorkOrderTemplateNest
      .mockResolvedValueOnce(templateResult(7, 31))
      .mockRejectedValueOnce({ response: { status: 409, data: { detail: refusal } } });
    const { onApplied } = renderDialog();

    await user.click(screen.getByRole('checkbox', { name: /bracket nest group/i }));
    await user.click(screen.getByRole('checkbox', { name: /gusset nest group/i }));
    await user.click(screen.getByRole('button', { name: /update 2 templates/i }));

    const failed = await screen.findByTestId('apply-template-outcome-8');
    expect(failed).toHaveTextContent(`Not updated: ${refusal}`);
    expect(screen.getByTestId('apply-template-outcome-7')).toHaveTextContent('Updated to Rev C.');
    expect(
      await screen.findByText(
        `Updated 1 of 2 templates (“Bracket nest group”). Not updated — “Gusset nest group”: ${refusal}`
      )
    ).toBeInTheDocument();
    expect(onApplied).toHaveBeenCalledTimes(1);
  });

  it('shows the server warnings of a qualified success and makes the toast a warning', async () => {
    const user = userEvent.setup();
    const tieWarning = 'The sheet of nest 4471 changed, and the template carries a material tie on it.';
    mockApi.replaceWorkOrderTemplateNest.mockResolvedValueOnce({
      ...templateResult(7, 31),
      tie_review_needed: true,
      warnings: [tieWarning],
    });
    renderDialog();

    await user.click(screen.getByRole('checkbox', { name: /bracket nest group/i }));
    await user.click(screen.getByRole('button', { name: /update 1 template$/i }));

    const outcome = await screen.findByTestId('apply-template-outcome-7');
    expect(outcome).toHaveTextContent('Updated to Rev C.');
    expect(within(outcome).getByText(tieWarning)).toBeInTheDocument();
    const toast = await screen.findByText(
      `Updated 1 template: “Bracket nest group”. Needs review — “Bracket nest group”: ${tieWarning}`
    );
    // A qualified success is announced like a warning, not a plain success.
    expect(toast.closest('[role="alert"]')).not.toBeNull();
  });

  it('is an error, with nothing re-read, when no template could be updated', async () => {
    const user = userEvent.setup();
    mockApi.replaceWorkOrderTemplateNest.mockRejectedValue({
      response: { status: 503, data: { detail: 'Unable to save audit record' } },
    });
    const { onApplied } = renderDialog();

    await user.click(screen.getByRole('checkbox', { name: /bracket nest group/i }));
    await user.click(screen.getByRole('button', { name: /update 1 template$/i }));

    expect(
      await screen.findByText('No template was updated. “Bracket nest group”: Unable to save audit record')
    ).toBeInTheDocument();
    expect(onApplied).not.toHaveBeenCalled();
  });

  it('Skip closes without any request', async () => {
    const user = userEvent.setup();
    const { onClose } = renderDialog();
    await user.click(screen.getByRole('button', { name: /skip/i }));
    expect(onClose).toHaveBeenCalled();
    expect(mockApi.replaceWorkOrderTemplateNest).not.toHaveBeenCalled();
  });
});
