/**
 * ChangeActionDialog — the verify / implemented / withdraw / supersede forms. Non-optimistic:
 * each sends `expected_version`, waits for the server, and on a refusal shows its `detail` and
 * keeps the dialog (and the typed values) up.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import api from '../../../services/api';
import { ToastProvider } from '../../ui';
import { ChangeActionDialog, type ChangeAction } from './ChangeActionDialog';
import { makeEntry, makeSuggestion } from '../../../test-utils/partChangeFixtures';
import { comboBoxOptions, openComboBox, selectComboBoxOption } from '../../../test-utils/comboBox';
import type { PartChangeEntryDetail } from '../../../types/partChange';

jest.mock('../../../services/api', () => ({
  __esModule: true,
  default: {
    getPartChangeLog: jest.fn(),
    getWorkOrders: jest.fn(),
    respondPartChangeEntry: jest.fn(),
    verifyPartChangeEntry: jest.fn(),
    markPartChangeImplemented: jest.fn(),
    withdrawPartChangeEntry: jest.fn(),
    supersedePartChangeEntry: jest.fn(),
  },
}));

const mockApi = api as jest.Mocked<typeof api>;

const renderDialog = (action: ChangeAction, entry: PartChangeEntryDetail = makeEntry()) => {
  const onDone = jest.fn();
  const onClose = jest.fn();
  render(
    <ToastProvider>
      <ChangeActionDialog action={action} entry={entry} onClose={onClose} onDone={onDone} />
    </ToastProvider>
  );
  return { onDone, onClose };
};

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.getWorkOrders.mockResolvedValue([
    { id: 31, work_order_number: 'WO-0031', part_id: 7, unit_number: 'U-101', status: 'complete' },
    { id: 32, work_order_number: 'WO-0032', part_id: 7, unit_number: null, status: 'in_progress' },
    // Not this part: never offered.
    { id: 99, work_order_number: 'WO-0099', part_id: 8, unit_number: 'U-900', status: 'complete' },
  ]);
  mockApi.getPartChangeLog.mockResolvedValue({
    items: [
      makeEntry({ id: 20, label: 'CL-0020', title: 'Relief cut added' }),
      makeEntry({ id: 21, label: 'CL-0021', status: 'withdrawn' }),
    ],
    total: 2,
    status_counts: {},
  });
});

describe('ChangeActionDialog: verify', () => {
  it('picks a work order of THIS part, defaults its unit #, and sends both', async () => {
    mockApi.verifyPartChangeEntry.mockResolvedValue(makeEntry({ status: 'verified', version: 2 }));
    const { onDone } = renderDialog('verify');
    const picker = screen.getByRole('combobox', { name: /work order/i });
    await waitFor(() => expect(picker).not.toBeDisabled());
    expect(mockApi.getWorkOrders).toHaveBeenCalledWith({ part_id: 7, all_statuses: true, limit: 200 });

    const submit = screen.getByRole('button', { name: /mark verified/i });
    expect(submit).toBeDisabled();
    selectComboBoxOption(picker, /WO-0031/);
    expect(screen.getByRole('textbox', { name: /^unit #/i })).toHaveValue('U-101');
    fireEvent.click(submit);
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(mockApi.verifyPartChangeEntry).toHaveBeenCalledWith(11, {
      expected_version: 1,
      work_order_id: 31,
      unit_number: 'U-101',
      note: null,
    });
  });

  it("offers only THIS part's work orders, never another part's", async () => {
    renderDialog('verify');
    const picker = screen.getByRole('combobox', { name: /work order/i });
    await waitFor(() => expect(picker).not.toBeDisabled());
    openComboBox(picker);
    const names = comboBoxOptions(picker).map(option => option.textContent ?? '');
    expect(names.some(name => name.includes('WO-0031'))).toBe(true);
    expect(names.some(name => name.includes('WO-0032'))).toBe(true);
    expect(names.some(name => name.includes('WO-0099'))).toBe(false);
  });

  it("also offers the component's work orders and the laser job carrying the nest", async () => {
    mockApi.verifyPartChangeEntry.mockResolvedValue(makeEntry({ status: 'verified', version: 2 }));
    renderDialog(
      'verify',
      makeEntry({
        component_part_id: 8,
        laser_nest_id: 4,
        nest_work_orders: [{ id: 55, work_order_number: 'WO-0055', unit_number: null, status: 'complete' }],
      })
    );
    const picker = screen.getByRole('combobox', { name: /work order/i });
    await waitFor(() => expect(picker).not.toBeDisabled());
    expect(mockApi.getWorkOrders).toHaveBeenCalledWith({ part_id: 7, all_statuses: true, limit: 200 });
    expect(mockApi.getWorkOrders).toHaveBeenCalledWith({ part_id: 8, all_statuses: true, limit: 200 });
    openComboBox(picker);
    const names = comboBoxOptions(picker).map(option => option.textContent ?? '');
    for (const number of ['WO-0031', 'WO-0032', 'WO-0099', 'WO-0055']) {
      expect(names.filter(name => name.includes(number))).toHaveLength(1);
    }
    selectComboBoxOption(picker, /WO-0055/);
    fireEvent.click(screen.getByRole('button', { name: /mark verified/i }));
    await waitFor(() => expect(mockApi.verifyPartChangeEntry).toHaveBeenCalled());
    expect(mockApi.verifyPartChangeEntry.mock.calls[0][1]).toMatchObject({ work_order_id: 55 });
  });

  it('a this-unit-only change needs its unit # and starts from it', async () => {
    mockApi.verifyPartChangeEntry.mockResolvedValue(makeEntry({ status: 'verified', version: 2 }));
    renderDialog('verify', makeEntry({ scope: 'this_unit_only', unit_number: 'U-101' }));
    const picker = screen.getByRole('combobox', { name: /work order/i });
    await waitFor(() => expect(picker).not.toBeDisabled());
    const unit = screen.getByRole('textbox', { name: /^unit #/i });
    expect(unit).toHaveValue('U-101');

    // Picking a work order with a different unit does NOT overwrite the entry's own unit.
    selectComboBoxOption(picker, /WO-0032/);
    expect(unit).toHaveValue('U-101');

    const submit = screen.getByRole('button', { name: /mark verified/i });
    fireEvent.change(unit, { target: { value: '   ' } });
    expect(submit).toBeDisabled();
    fireEvent.change(unit, { target: { value: 'U-101' } });
    expect(submit).not.toBeDisabled();
    fireEvent.click(submit);
    await waitFor(() => expect(mockApi.verifyPartChangeEntry).toHaveBeenCalled());
    expect(mockApi.verifyPartChangeEntry.mock.calls[0][1]).toMatchObject({ work_order_id: 32, unit_number: 'U-101' });
  });

  it('a work order with no unit # sends unit_number null, not an empty string', async () => {
    mockApi.verifyPartChangeEntry.mockResolvedValue(makeEntry({ status: 'verified', version: 2 }));
    renderDialog('verify');
    const picker = screen.getByRole('combobox', { name: /work order/i });
    await waitFor(() => expect(picker).not.toBeDisabled());
    selectComboBoxOption(picker, /WO-0032/);
    fireEvent.click(screen.getByRole('button', { name: /mark verified/i }));
    await waitFor(() => expect(mockApi.verifyPartChangeEntry).toHaveBeenCalled());
    expect(mockApi.verifyPartChangeEntry.mock.calls[0][1]).toMatchObject({ work_order_id: 32, unit_number: null });
  });

  it('a refused verify shows the server detail and keeps the dialog open', async () => {
    mockApi.verifyPartChangeEntry.mockRejectedValue({
      response: { status: 403, data: { detail: 'You recorded or edited this change and cannot verify it.' } },
    });
    const { onDone, onClose } = renderDialog('verify');
    const picker = screen.getByRole('combobox', { name: /work order/i });
    await waitFor(() => expect(picker).not.toBeDisabled());
    selectComboBoxOption(picker, /WO-0031/);
    fireEvent.click(screen.getByRole('button', { name: /mark verified/i }));
    expect(await screen.findByText('You recorded or edited this change and cannot verify it.')).toBeInTheDocument();
    expect(onDone).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: /mark verified/i })).toBeInTheDocument();
  });

  it("a badge-only session sees the server's badge-only refusal verbatim and the dialog stays open", async () => {
    mockApi.verifyPartChangeEntry.mockRejectedValue({
      response: { status: 403, data: { detail: 'Sign in with your PIN or password to do this.' } },
    });
    const { onDone, onClose } = renderDialog('verify');
    const picker = screen.getByRole('combobox', { name: /work order/i });
    await waitFor(() => expect(picker).not.toBeDisabled());
    selectComboBoxOption(picker, /WO-0031/);
    fireEvent.click(screen.getByRole('button', { name: /mark verified/i }));
    expect(await screen.findByText('Sign in with your PIN or password to do this.')).toBeInTheDocument();
    expect(onDone).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe('ChangeActionDialog: implemented', () => {
  it('cannot be submitted without naming an engineering change; withdrawn ones are not offered', async () => {
    mockApi.markPartChangeImplemented.mockResolvedValue(makeSuggestion({ status: 'implemented', version: 2 }));
    const { onDone } = renderDialog('implemented', makeSuggestion());
    const submit = screen.getByRole('button', { name: /mark implemented/i });
    expect(submit).toBeDisabled();
    const picker = screen.getByRole('combobox', { name: /implemented by/i });
    await waitFor(() => expect(picker).not.toBeDisabled());
    expect(mockApi.getPartChangeLog).toHaveBeenCalledWith(7, { kind: 'engineering_change', limit: 200 });
    fireEvent.click(picker);
    expect(screen.queryByRole('option', { name: /CL-0021/ })).not.toBeInTheDocument();
    selectComboBoxOption(picker, /CL-0020/);
    fireEvent.click(submit);
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(mockApi.markPartChangeImplemented).toHaveBeenCalledWith(12, {
      expected_version: 1,
      implemented_by_entry_id: 20,
      note: null,
    });
  });
});

describe('ChangeActionDialog: withdraw and supersede', () => {
  it('withdraw requires a reason', async () => {
    mockApi.withdrawPartChangeEntry.mockResolvedValue(makeEntry({ status: 'withdrawn', version: 2 }));
    const { onDone } = renderDialog('withdraw');
    const submit = screen.getByRole('button', { name: /^withdraw$/i });
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByRole('textbox', { name: /^reason/i }), { target: { value: 'Customer dropped it' } });
    fireEvent.click(submit);
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(mockApi.withdrawPartChangeEntry).toHaveBeenCalledWith(11, {
      expected_version: 1,
      reason: 'Customer dropped it',
    });
  });

  it('supersede sends the reason and the optional replacing change', async () => {
    mockApi.supersedePartChangeEntry.mockResolvedValue(makeEntry({ status: 'superseded', version: 2 }));
    const { onDone } = renderDialog('supersede');
    const picker = screen.getByRole('combobox', { name: /replaced by/i });
    await waitFor(() => expect(picker).not.toBeDisabled());
    selectComboBoxOption(picker, /CL-0020/);
    fireEvent.change(screen.getByRole('textbox', { name: /^reason/i }), { target: { value: 'New slot size' } });
    fireEvent.click(screen.getByRole('button', { name: /^supersede$/i }));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(mockApi.supersedePartChangeEntry).toHaveBeenCalledWith(11, {
      expected_version: 1,
      reason: 'New slot size',
      superseded_by_entry_id: 20,
    });
  });
});

describe('ChangeActionDialog: respond', () => {
  it('offers only decisions other than the current status; Reply only sends no decision', async () => {
    mockApi.respondPartChangeEntry.mockResolvedValue(makeSuggestion({ status: 'under_review', version: 2 }));
    const { onDone } = renderDialog('respond', makeSuggestion({ status: 'under_review' }));
    const decision = screen.getByRole('combobox', { name: /decision/i }) as HTMLSelectElement;
    expect(Array.from(decision.options).map(option => option.value)).toEqual(['', 'approved', 'rejected']);

    const submit = screen.getByRole('button', { name: /save response/i });
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByRole('textbox', { name: /^response/i }), { target: { value: '  Looking at it  ' } });
    fireEvent.click(submit);
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(mockApi.respondPartChangeEntry).toHaveBeenCalledWith(12, {
      expected_version: 1,
      response_text: 'Looking at it',
      decision: null,
    });
  });

  it('a stale version (409) shows the server detail and keeps the typed response', async () => {
    mockApi.respondPartChangeEntry.mockRejectedValue({
      response: { status: 409, data: { detail: 'This entry was changed by someone else. Reload and try again.' } },
    });
    const { onDone, onClose } = renderDialog('respond', makeSuggestion());
    fireEvent.change(screen.getByRole('textbox', { name: /^response/i }), {
      target: { value: 'Approved for next run' },
    });
    fireEvent.click(screen.getByRole('button', { name: /save response/i }));
    expect(
      await screen.findByText('This entry was changed by someone else. Reload and try again.')
    ).toBeInTheDocument();
    expect(onDone).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByRole('textbox', { name: /^response/i })).toHaveValue('Approved for next run');
  });
});
