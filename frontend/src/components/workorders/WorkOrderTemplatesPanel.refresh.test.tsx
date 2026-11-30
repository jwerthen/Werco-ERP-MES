/**
 * WorkOrderTemplatesPanel — Refresh from work order, and the captured-plan copy.
 *
 * A template keeps its own captured copy of a work order's plan (owner decision
 * 2026-11-30). What is pinned here:
 *
 * 1. Each row says WHEN its plan was captured, in Central time — so a planner can
 *    tell a stale template from a fresh one.
 * 2. **Refresh** re-captures the plan through `POST .../refresh`, defaulting to the
 *    current source, optionally from another work order, with an optional reason,
 *    and ALWAYS carrying the row's `plan_captured_at` as the compare-and-swap guard.
 * 3. It is server-gated, so non-optimistic: the catalog is re-read on success; a
 *    refusal surfaces the server's `detail` verbatim; a stale 409 closes the dialog
 *    and re-reads (retrying it would refuse forever), anything else keeps it open.
 * 4. A deleted source cannot be captured from, so it is not offered as the default.
 * 5. `plan_snapshot_unreadable` names Refresh as the fix, and Refresh stays enabled
 *    on that unusable row.
 * 6. No copy claims the template follows its source any more.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import WorkOrderTemplatesPanel from './WorkOrderTemplatesPanel';
import api from '../../services/api';
import { ToastProvider } from '../ui';
import { formatCentralDateTime } from '../../utils/centralTime';
import { comboBoxListbox, typeInComboBox } from '../../test-utils/comboBox';
import type { WorkOrderTemplate, WorkOrderTemplatePlan } from '../../types';

jest.mock('../../services/api', () => ({
  __esModule: true,
  default: {
    listWorkOrderTemplates: jest.fn(),
    updateWorkOrderTemplate: jest.fn(),
    deleteWorkOrderTemplate: jest.fn(),
    useWorkOrderTemplate: jest.fn(),
    refreshWorkOrderTemplate: jest.fn(),
    getWorkOrders: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

const CAPTURED_AT = '2026-11-30T15:14:00Z';

const makePlan = (overrides: Partial<WorkOrderTemplatePlan> = {}): WorkOrderTemplatePlan => ({
  available: true,
  unavailable_reason: null,
  source_work_order_deleted: false,
  source_work_order_number: 'WO-20260501-004',
  source_status: 'complete',
  work_order_type: 'production',
  sequential_operations: true,
  priority: 3,
  operation_count: 4,
  nest_count: 0,
  planned_runs_total: 0,
  open_material_tie_count: 0,
  work_centers: ['BRAKE-2', 'WELD-1'],
  source_quantity_ordered: 50,
  plan_captured_at: CAPTURED_AT,
  plan_snapshot_version: 1,
  plan_stored: true,
  ...overrides,
});

const makeTemplate = (overrides: Partial<WorkOrderTemplate> = {}): WorkOrderTemplate => ({
  id: 7,
  name: 'Bracket brake set',
  notes: null,
  source_work_order_id: 42,
  default_quantity: 12,
  created_at: '2026-08-20T12:00:00Z',
  updated_at: '2026-08-20T12:00:00Z',
  created_by: 3,
  plan: makePlan(),
  ...overrides,
});

const DELETED_SOURCE_TEMPLATE = makeTemplate({
  id: 9,
  name: 'Old weld fixture',
  source_work_order_id: 77,
  plan: makePlan({ source_work_order_deleted: true, source_work_order_number: 'WO-20260420-007' }),
});

const UNREADABLE_TEMPLATE = makeTemplate({
  id: 12,
  name: 'Legacy press set',
  plan: makePlan({
    available: false,
    unavailable_reason: 'plan_snapshot_unreadable',
    operation_count: 0,
    work_centers: [],
    plan_captured_at: null,
  }),
});

const list = (templates: WorkOrderTemplate[]) => ({ templates, total: templates.length });

/**
 * Work orders the picker offers (`GET /work-orders/`, untyped `any[]` on the client).
 * The template's own source (id 42, COMPLETE) is deliberately absent: the default
 * list excludes finished jobs, which is exactly the case the pinned default covers.
 */
const PICKABLE_WORK_ORDERS = [{ id: 88, work_order_number: 'WO-20261120-002', part_number: 'BRK-100' }];

function renderPanel() {
  return render(
    <ToastProvider>
      <WorkOrderTemplatesPanel onUsed={jest.fn()} />
    </ToastProvider>
  );
}

const rowFor = (name: string) => screen.getByText(name).closest('tr') as HTMLElement;

async function openRefresh(name: string) {
  await screen.findByText(name);
  await userEvent.click(within(rowFor(name)).getByRole('button', { name: new RegExp(`Refresh template ${name}`) }));
  return screen.findByRole('dialog');
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getWorkOrders.mockResolvedValue(PICKABLE_WORK_ORDERS);
});

describe('WorkOrderTemplatesPanel: the captured plan is dated and described as kept', () => {
  it('shows "Plan captured <Central date/time>" on each row', async () => {
    mockApi.listWorkOrderTemplates.mockResolvedValue(list([makeTemplate()]));
    renderPanel();

    const captured = await screen.findByTestId('template-captured-7');
    expect(captured).toHaveTextContent(`Plan captured ${formatCentralDateTime(CAPTURED_AT)}`);
  });

  it('no longer says the template follows a live work order', async () => {
    mockApi.listWorkOrderTemplates.mockResolvedValue(list([makeTemplate()]));
    renderPanel();
    await screen.findByText('Bracket brake set');

    expect(screen.getByText(/keeps the plan as it was captured from a work order/i)).toBeInTheDocument();
    expect(screen.queryByText(/points at a live work order/i)).not.toBeInTheDocument();
  });

  it('words a deleted source as provenance, not a problem', async () => {
    mockApi.listWorkOrderTemplates.mockResolvedValue(list([DELETED_SOURCE_TEMPLATE]));
    renderPanel();

    const note = await screen.findByTestId('template-source-deleted-9');
    expect(note).toHaveTextContent('Saved from WO-20260420-007, since deleted.');
    expect(note.className).not.toMatch(/text-fd-red/);
  });

  it('points an unreadable plan at Refresh, and keeps Refresh enabled on that row', async () => {
    mockApi.listWorkOrderTemplates.mockResolvedValue(list([UNREADABLE_TEMPLATE]));
    renderPanel();

    const reason = await screen.findByTestId('template-unavailable-12');
    expect(reason).toHaveTextContent(/cannot be read by this version.*Refresh it from a work order/i);
    const row = rowFor('Legacy press set');
    expect(within(row).getByRole('button', { name: /Use template Legacy press set/ })).toBeDisabled();
    expect(within(row).getByRole('button', { name: /Refresh template Legacy press set/ })).toBeEnabled();
  });
});

describe('WorkOrderTemplatesPanel: Refresh from work order', () => {
  it('re-captures from the current source by default, sending the CAS guard, then re-reads', async () => {
    const template = makeTemplate();
    mockApi.listWorkOrderTemplates.mockResolvedValue(list([template]));
    mockApi.refreshWorkOrderTemplate.mockResolvedValue(
      makeTemplate({ plan: makePlan({ plan_captured_at: '2026-11-30T18:00:00Z' }) })
    );
    renderPanel();

    const dialog = await openRefresh('Bracket brake set');
    expect(within(dialog).getByTestId('refresh-template-explainer')).toHaveTextContent(
      `Plan captured ${formatCentralDateTime(CAPTURED_AT)} from WO-20260501-004`
    );
    // The current source is the default — pinned, so it is selectable even when the
    // open-work-order list (which excludes completed jobs) does not return it.
    await waitFor(() => expect(within(dialog).getByLabelText(/Capture the plan from/i)).toHaveValue('WO-20260501-004'));
    expect(mockApi.listWorkOrderTemplates).toHaveBeenCalledTimes(1);

    await userEvent.click(within(dialog).getByRole('button', { name: 'Refresh plan' }));

    await waitFor(() => expect(mockApi.refreshWorkOrderTemplate).toHaveBeenCalledTimes(1));
    // The current source is the server's default, so it is OMITTED — the body is
    // exactly "re-capture from where it came from", guarded by what the row showed.
    expect(mockApi.refreshWorkOrderTemplate).toHaveBeenCalledWith(7, { expected_plan_captured_at: CAPTURED_AT });
    expect(
      await screen.findByText('Template "Bracket brake set" now holds the plan captured from WO-20260501-004.')
    ).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(mockApi.listWorkOrderTemplates).toHaveBeenCalledTimes(2);
  });

  it('sends no CAS guard for a legacy template whose plan is not stored yet', async () => {
    const legacy = makeTemplate({
      plan: makePlan({ plan_stored: false, plan_captured_at: null, plan_snapshot_version: null }),
    });
    mockApi.listWorkOrderTemplates.mockResolvedValue(list([legacy]));
    mockApi.refreshWorkOrderTemplate.mockResolvedValue(makeTemplate());
    renderPanel();

    const dialog = await openRefresh('Bracket brake set');
    await waitFor(() => expect(within(dialog).getByLabelText(/Capture the plan from/i)).toHaveValue('WO-20260501-004'));
    await userEvent.click(within(dialog).getByRole('button', { name: 'Refresh plan' }));

    await waitFor(() => expect(mockApi.refreshWorkOrderTemplate).toHaveBeenCalledTimes(1));
    expect(mockApi.refreshWorkOrderTemplate).toHaveBeenCalledWith(7, {});
  });

  it('sends no CAS guard even if an unstored plan carried a capture time', async () => {
    const legacy = makeTemplate({ plan: makePlan({ plan_stored: false }) });
    mockApi.listWorkOrderTemplates.mockResolvedValue(list([legacy]));
    mockApi.refreshWorkOrderTemplate.mockResolvedValue(makeTemplate());
    renderPanel();

    const dialog = await openRefresh('Bracket brake set');
    await waitFor(() => expect(within(dialog).getByLabelText(/Capture the plan from/i)).toHaveValue('WO-20260501-004'));
    await userEvent.click(within(dialog).getByRole('button', { name: 'Refresh plan' }));

    await waitFor(() => expect(mockApi.refreshWorkOrderTemplate).toHaveBeenCalledWith(7, {}));
  });

  it('captures from another work order with a reason when the planner picks one', async () => {
    mockApi.listWorkOrderTemplates.mockResolvedValue(list([makeTemplate()]));
    mockApi.refreshWorkOrderTemplate.mockResolvedValue(
      makeTemplate({
        source_work_order_id: 88,
        plan: makePlan({ source_work_order_number: 'WO-20261120-002' }),
      })
    );
    renderPanel();

    const dialog = await openRefresh('Bracket brake set');
    const picker = within(dialog).getByLabelText(/Capture the plan from/i);
    await waitFor(() => expect(picker).toBeEnabled());
    typeInComboBox(picker, 'WO-20261120');
    fireEvent.click(within(comboBoxListbox(picker)).getByRole('option', { name: /WO-20261120-002/ }));
    await userEvent.type(within(dialog).getByLabelText(/Reason/i), '  Rev C bend sequence  ');

    await userEvent.click(within(dialog).getByRole('button', { name: 'Refresh plan' }));

    await waitFor(() =>
      expect(mockApi.refreshWorkOrderTemplate).toHaveBeenCalledWith(7, {
        work_order_id: 88,
        reason: 'Rev C bend sequence',
        expected_plan_captured_at: CAPTURED_AT,
      })
    );
    // Named off the RESPONSE — the job the server actually captured from.
    expect(
      await screen.findByText('Template "Bracket brake set" now holds the plan captured from WO-20261120-002.')
    ).toBeInTheDocument();
  });

  it('closes and re-reads on a stale 409, showing the server detail verbatim', async () => {
    mockApi.listWorkOrderTemplates.mockResolvedValue(list([makeTemplate()]));
    const detail =
      "Template 'Bracket brake set' was refreshed by someone else since you loaded it. Reload it to see the " +
      'plan it holds now, then refresh again if you still need to.';
    mockApi.refreshWorkOrderTemplate.mockRejectedValue({ response: { status: 409, data: { detail } } });
    renderPanel();

    const dialog = await openRefresh('Bracket brake set');
    await waitFor(() => expect(within(dialog).getByLabelText(/Capture the plan from/i)).toHaveValue('WO-20260501-004'));
    await userEvent.click(within(dialog).getByRole('button', { name: 'Refresh plan' }));

    expect(await screen.findByText(detail)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(mockApi.listWorkOrderTemplates).toHaveBeenCalledTimes(2);
  });

  it('keeps the dialog open on any other refusal so the planner can correct it', async () => {
    mockApi.listWorkOrderTemplates.mockResolvedValue(list([makeTemplate()]));
    mockApi.refreshWorkOrderTemplate.mockRejectedValue({
      response: { status: 404, data: { detail: 'Work order not found' } },
    });
    renderPanel();

    const dialog = await openRefresh('Bracket brake set');
    await waitFor(() => expect(within(dialog).getByLabelText(/Capture the plan from/i)).toHaveValue('WO-20260501-004'));
    await userEvent.click(within(dialog).getByRole('button', { name: 'Refresh plan' }));

    expect(await screen.findByText('Work order not found')).toBeInTheDocument();
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(mockApi.listWorkOrderTemplates).toHaveBeenCalledTimes(1);
  });

  it('does not default to a deleted source, and refuses to submit until a work order is picked', async () => {
    mockApi.listWorkOrderTemplates.mockResolvedValue(list([DELETED_SOURCE_TEMPLATE]));
    renderPanel();

    const dialog = await openRefresh('Old weld fixture');
    expect(within(dialog).getByTestId('refresh-template-source-deleted')).toHaveTextContent(
      /Saved from WO-20260420-007, since deleted/i
    );
    await waitFor(() => expect(within(dialog).getByLabelText(/Capture the plan from/i)).toBeEnabled());
    expect(within(dialog).getByLabelText(/Capture the plan from/i)).toHaveValue('');

    await userEvent.click(within(dialog).getByRole('button', { name: 'Refresh plan' }));

    expect(within(dialog).getByTestId('refresh-template-error')).toHaveTextContent(
      'Pick the work order to capture the plan from.'
    );
    expect(mockApi.refreshWorkOrderTemplate).not.toHaveBeenCalled();
  });

  it('sends no CAS guard for a template that has no captured plan yet', async () => {
    mockApi.listWorkOrderTemplates.mockResolvedValue(list([UNREADABLE_TEMPLATE]));
    mockApi.refreshWorkOrderTemplate.mockResolvedValue(makeTemplate({ id: 12, name: 'Legacy press set' }));
    renderPanel();

    const dialog = await openRefresh('Legacy press set');
    await waitFor(() => expect(within(dialog).getByLabelText(/Capture the plan from/i)).toHaveValue('WO-20260501-004'));
    await userEvent.click(within(dialog).getByRole('button', { name: 'Refresh plan' }));

    await waitFor(() => expect(mockApi.refreshWorkOrderTemplate).toHaveBeenCalledWith(12, {}));
  });
});
